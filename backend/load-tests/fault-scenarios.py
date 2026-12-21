"""Fault injection restricted to the named Linux test containers and fixed isolated schemas."""
import argparse
import copy
import importlib.util
import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from load_test_clients import mysql_command, redis, require_credentials
from load_test_paths import new_result_directory

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('reliability', ROOT / 'load-tests/run-reliability.py')
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)
ALLOWED = {'member', 'business', 'broker', 'namesrv'}
BUSINESS_TRANSPORT = None


def container(action, service):
    assert service in ALLOWED and action in ('start', 'stop', 'kill')
    command = ['docker', action]
    if action == 'stop': command += ['-t', '2']
    command += ['xin-reliability-linux-' + service + '-1']
    subprocess.run(command, check=True, capture_output=True)


def http(path, payload=None, token=None, internal=False):
    if path.startswith('/business/') and BUSINESS_TRANSPORT is not None:
        return BUSINESS_TRANSPORT.http_business(path, payload, token)
    port = 18001 if path.startswith('/member/') else 18002
    headers = {'Content-Type': 'application/json'}
    if token: headers['token'] = token
    if internal:
        # Read only the test member credential, keep it in memory and never print it.
        headers['X-Service-Key'] = subprocess.check_output(['docker', 'exec', 'xin-reliability-linux-member-1',
                                                           'printenv', 'INTERNAL_SERVICE_KEY'], text=True).strip()
    request = urllib.request.Request('http://127.0.0.1:%d%s' % (port, path), headers=headers,
                                     data=None if payload is None else json.dumps(payload).encode())
    try:
        response = urllib.request.urlopen(request, timeout=15)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        raw = response.read()
        try: result = json.loads(raw)
        except ValueError: result = {'success': False}
        return response.status, result


def poll(check, timeout=75):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value: return value
        time.sleep(.25)
    raise AssertionError('Timed out waiting for a verified state')


def state(order_id):
    return db.sql(db.BUSINESS, 'SELECT status FROM confirm_order WHERE id=%d' % int(order_id))


def main():
    global BUSINESS_TRANSPORT
    parser = argparse.ArgumentParser()
    parser.add_argument('--date', required=True)
    parser.add_argument('--scenario', choices=('idempotency', 'member-recovery', 'mq-recovery', 'crash', 'batch-rollback', 'security', 'intervals', 'all-seat-types', 'cancel', 'cancel-race', 'response-loss', 'missing-interval', 'processing-exhausted', 'permanent-failure', 'multi-instance', 'seat-order', 'confirmed-after-exhaustion'), required=True)
    args = parser.parse_args()
    require_credentials('MYSQL_PWD', 'REDIS_PASSWORD')
    import datetime
    datetime.date.fromisoformat(args.date)
    # Fault evidence uses the same archive layout as concurrency and reliability runs.
    run = new_result_directory('fault-' + args.date + '-' + args.scenario + '-' + uuid.uuid4().hex[:6])
    evidence = {'scenario': args.scenario, 'date': args.date, 'checks': {}, 'passed': False}

    def check(name, condition):
        evidence['checks'][name] = bool(condition)
        (run / 'evidence.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
        assert condition, name

    def accepted(payload):
        status, body = http('/business/confirm-order/do', payload, token)
        evidence.setdefault('acceptance_responses', []).append({'status': status, 'success': body.get('success'), 'message': body.get('message')})
        check('accepted_' + str(len(evidence['checks'])), status == 200 and body.get('success'))
        return int(body['content'])

    lock_process = None
    gate_key = None
    initial_budget = 30
    loss_stack = None
    backup_table = None
    peer = None
    try:
        check('fresh_date', db.sql(db.BUSINESS, "SELECT COUNT(*) FROM daily_train WHERE date='%s'" % args.date) == '0')
        if args.scenario == 'response-loss':
            from fault_proxy_support import ResponseLossStack
            loss_stack = ResponseLossStack(ROOT)
            loss_stack.start()
            BUSINESS_TRANSPORT = loss_stack
        if args.scenario == 'multi-instance':
            from fault_proxy_support import PeerBusiness
            peer = PeerBusiness(ROOT)
            peer.start()
        status, login = http('/member/member/login', {'mobile': '13800000001', 'code': '8888'})
        check('login', status == 200 and login.get('success'))
        token = login['content']['token']
        status, generated = http('/business/admin/daily-train/gen-daily/' + args.date, token=token)
        check('generated', status == 200 and generated.get('success'))
        ticket_id = db.sql(db.BUSINESS, "SELECT id FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' AND start_index=1 AND end_index=3" % args.date)
        key = 'fault:captcha:' + uuid.uuid4().hex
        redis('SET', key, 'test', 'EX', '600')
        payload = {'date': args.date, 'trainCode': 'G1001', 'start': '北京', 'end': '上海',
                   'dailyTrainTicketId': ticket_id, 'imageCodeToken': key, 'imageCode': 'test',
                   'tickets': [{'passengerId': '930000000000000001', 'passengerName': 'test1', 'seatTypeCode': '2'}]}
        if args.scenario in ('seat-order', 'cancel'):
            db.sql(db.MEMBER, "INSERT IGNORE INTO passenger(id,member_id,name,id_card,type) VALUES(930000000000100001,920000000000000001,'test100001','000000000000100001','1')")
            payload['tickets'].append({'passengerId': '930000000000100001', 'passengerName': 'test100001', 'seatTypeCode': '2'})
            if args.scenario == 'seat-order':
                payload['tickets'][0]['seat'] = 'F2'
                payload['tickets'][1]['seat'] = 'A1'
        if args.scenario == 'multi-instance':
            # Two live consumers contend for exactly one available seat.
            db.sql(db.BUSINESS, "DELETE FROM daily_train_seat WHERE date='%s' AND train_code='G1001' AND carriage_seat_index<>1" % args.date)
            db.sql(db.BUSINESS, "UPDATE daily_train_ticket SET edz=1 WHERE date='%s' AND train_code='G1001'" % args.date)
            db.sql(db.BUSINESS, db.budget_fixture_sql(args.date, 3, bool(db.admission_balances(args.date))))
            initial_budget = 3
        if args.scenario == 'intervals':
            payload.update(end='天津', dailyTrainTicketId=db.sql(db.BUSINESS, "SELECT id FROM daily_train_ticket WHERE date='%s' AND start_index=1 AND end_index=2 AND train_code='G1001'" % args.date))
        if args.scenario == 'all-seat-types':
            # Add one valid A-column seat for each otherwise absent type, only in this fresh date.
            seed = 940000000000000000 + datetime.date.fromisoformat(args.date).toordinal() * 1000
            for kind, carriage in ((1, 2), (3, 3), (4, 4)):
                db.sql(db.BUSINESS, "INSERT INTO daily_train_carriage(id,date,train_code,`index`,seat_type,seat_count,row_count,col_count) SELECT %d,date,train_code,%d,'%d',1,1,1 FROM daily_train_carriage WHERE date='%s' AND train_code='G1001' AND `index`=1" % (seed + kind, carriage, kind, args.date))
                db.sql(db.BUSINESS, "INSERT INTO daily_train_seat(id,date,train_code,carriage_index,`row`,col,seat_type,carriage_seat_index,sell) SELECT %d,date,train_code,%d,'01','A','%d',1,'000' FROM daily_train_seat WHERE date='%s' AND train_code='G1001' AND carriage_index=1 AND carriage_seat_index=1" % (seed + kind, carriage, kind, args.date))
            db.sql(db.BUSINESS, "UPDATE daily_train_ticket SET ydz=1,rw=1,yw=1 WHERE date='%s' AND train_code='G1001'" % args.date)
            initial_budget = 39
            db.sql(db.BUSINESS, db.budget_fixture_sql(args.date, 39, bool(db.admission_balances(args.date))))
        if args.scenario == 'cancel':
            before_cancel = db.admission_balances(args.date)
            gate_key = 'CONFIRM_ORDER-' + args.date + '-G1001'
            redis('SET', gate_key, 'fault-gate', 'NX', 'EX', '60')
        if args.scenario in ('batch-rollback', 'permanent-failure'):
            db.sql(db.MEMBER, "INSERT IGNORE INTO passenger(id,member_id,name,id_card,type) VALUES(930000000000100001,920000000000000001,'test100001','000000000000100001','1')")
            payload['tickets'].append({'passengerId': '930000000000100001', 'passengerName': 'test100001', 'seatTypeCode': '2'})
            # Inject a failure on the second passenger only, in this isolated date; all other traffic is unaffected.
            db.sql(db.MEMBER, "DELIMITER //\nCREATE TRIGGER fault_reliability_ticket BEFORE INSERT ON ticket FOR EACH ROW BEGIN IF NEW.train_date='%s' AND NEW.passenger_id=930000000000100001 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Injected second passenger failure'; END IF; END//\nDELIMITER ;\n" % args.date)
            if args.scenario == 'permanent-failure':
                payload.update(end='天津', dailyTrainTicketId=db.sql(db.BUSINESS, "SELECT id FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' AND start_index=1 AND end_index=2" % args.date))
        if args.scenario in ('missing-interval', 'processing-exhausted'):
            backup_table = 'fault_interval_' + args.date.replace('-', '')
            db.sql(db.BUSINESS, 'CREATE TABLE %s LIKE daily_train_ticket' % backup_table)
            db.sql(db.BUSINESS, "INSERT INTO %s SELECT * FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' AND start_index=1 AND end_index=2" % (backup_table, args.date))
            db.sql(db.BUSINESS, "DELETE FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' AND start_index=1 AND end_index=2" % args.date)
        if args.scenario == 'mq-recovery':
            container('stop', 'broker')
        if args.scenario in ('crash', 'multi-instance'):
            seat_id = db.sql(db.BUSINESS, "SELECT id FROM daily_train_seat WHERE date='%s' AND train_code='G1001' ORDER BY carriage_index,carriage_seat_index LIMIT 1" % args.date)
            command = mysql_command('-NB', db.BUSINESS)
            lock_process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
            lock_process.stdin.write('BEGIN; SELECT id FROM daily_train_seat WHERE id=%s FOR UPDATE; SELECT SLEEP(20); ROLLBACK;\n' % seat_id)
            lock_process.stdin.close()
            time.sleep(.5)
        if args.scenario == 'idempotency':
            barrier = threading.Barrier(10)
            def duplicate(_):
                barrier.wait()
                return http('/business/confirm-order/do', payload, token)
            with ThreadPoolExecutor(max_workers=10) as pool:
                replies = list(pool.map(duplicate, range(10)))
            check('concurrent_duplicates_success', all(status == 200 and reply.get('success') for status, reply in replies))
            ids = {str(reply['content']) for status, reply in replies}
            check('same_order_id', len(ids) == 1)
            order_id = int(next(iter(ids)))
            check('sequential_replay_same_id', accepted(payload) == order_id)
            changed = copy.deepcopy(payload)
            changed['tickets'][0]['seatTypeCode'] = '1'
            status, body = http('/business/confirm-order/do', changed, token)
            check('changed_replay_rejected', status == 400 and not body.get('success'))
        else:
            order_id = accepted(payload)
        evidence['order_id'] = order_id
        all_ids = [str(order_id)]
        if args.scenario == 'multi-instance':
            poll(lambda: int(db.sql(db.BUSINESS, "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_state='LOCK WAIT' AND trx_query LIKE '%daily_train_seat%'")) > 0, 10)
            lock_key = 'CONFIRM_ORDER-' + args.date + '-G1001'
            owner = redis('--raw', 'GET', lock_key)
            check('first_owner_holds_lock', bool(owner))
            redis('--raw', 'PEXPIRE', lock_key, '1000')
            def different_owner():
                value = redis('--raw', 'GET', lock_key)
                return value and value != owner
            poll(different_owner, 10)
            check('lock_expired_and_another_owner_acquired', True)
            second = copy.deepcopy(payload)
            second['imageCodeToken'] = 'fault:contender:' + uuid.uuid4().hex
            second['tickets'][0]['passengerId'] = '930000000000100001'
            redis('--raw', 'SET', second['imageCodeToken'], 'test', 'EX', '600')
            second_id = accepted(second)
            all_ids.append(str(second_id))
            lock_process.wait(timeout=30)
            poll(lambda: state(second_id) in ('S', 'E'))
            check('only_one_success_for_last_seat', sum(state(value) == 'S' for value in (order_id, second_id)) == 1)
        if args.scenario in ('missing-interval', 'processing-exhausted', 'permanent-failure'):
            if args.scenario == 'permanent-failure':
                poll(lambda: db.sql(db.BUSINESS, 'SELECT last_error IS NOT NULL FROM ticket_outbox WHERE order_id=%d' % order_id) == '1')
                check('failed_batch_has_no_member_receipt', db.sql(db.MEMBER, 'SELECT COUNT(*) FROM ticket_receipt WHERE order_id=%d' % order_id) == '0')
            else:
                poll(lambda: int(db.sql(db.BUSINESS, 'SELECT COALESCE(MAX(attempts),0) FROM order_retry WHERE order_id=%d' % order_id)) >= 1)
                check('missing_interval_processing_rolled_back', state(order_id) == 'I')
                check('no_partial_seat_update', db.sql(db.BUSINESS, "SELECT COUNT(*) FROM daily_train_seat WHERE date='%s' AND sell<>'000'" % args.date) == '0')
                check('no_partial_ticket_event', db.sql(db.BUSINESS, 'SELECT COUNT(*) FROM ticket_outbox WHERE order_id=%d' % order_id) == '0')
            if args.scenario != 'missing-interval':
                # A healthy adjacent journey must proceed even while the earlier order is retrying/failing.
                good = copy.deepcopy(payload)
                good.update(start='天津', end='上海', tickets=payload['tickets'][:1],
                            dailyTrainTicketId=db.sql(db.BUSINESS, "SELECT id FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' AND start_index=2 AND end_index=3" % args.date),
                            imageCodeToken='fault:healthy:' + uuid.uuid4().hex)
                redis('SET', good['imageCodeToken'], 'test', 'EX', '600')
                good_id = accepted(good)
                all_ids.append(str(good_id))
                poll(lambda: state(good_id) == 'S')
                check('healthy_order_not_starved', True)
            if args.scenario == 'permanent-failure':
                # Advance only the test event's due time; exercise all five real failed remote calls.
                for target in range(2, 6):
                    db.sql(db.BUSINESS, "UPDATE ticket_outbox SET next_attempt='2000-01-01' WHERE order_id=%d" % order_id)
                    poll(lambda: int(db.sql(db.BUSINESS, 'SELECT attempts FROM ticket_outbox WHERE order_id=%d' % order_id)) >= target)
                    time.sleep(.3)
                check('five_real_attempts', db.sql(db.BUSINESS, 'SELECT attempts FROM ticket_outbox WHERE order_id=%d' % order_id) == '5')
                db.sql(db.BUSINESS, "UPDATE ticket_outbox SET next_attempt='2000-01-01' WHERE order_id=%d" % order_id)
            elif args.scenario == 'processing-exhausted':
                poll(lambda: state(order_id) == 'F', 100)
                check('processing_retry_bound', db.sql(db.BUSINESS, 'SELECT attempts FROM order_retry WHERE order_id=%d' % order_id) == '5')
            if backup_table:
                db.sql(db.BUSINESS, 'INSERT INTO daily_train_ticket SELECT * FROM ' + backup_table)
        if args.scenario in ('cancel', 'cancel-race'):
            if args.scenario == 'cancel': check('init_held_for_cancel', state(order_id) == 'I')
            if args.scenario == 'cancel' and before_cancel:
                # The 30-token fixture spreads one token per shard, forcing a two-passenger split.
                shares = json.loads(db.sql(db.BUSINESS, 'SELECT admission_shares FROM confirm_order WHERE id=%d' % order_id))
                check('two_passengers_borrow_across_shards', len(shares) == 2 and list(shares.values()) == [1, 1])
                check('exact_shards_debited_before_cancel', db.admission_balances(args.date) == {
                    shard: amount - shares.get(str(shard), 0) for shard, amount in before_cancel.items()})
            with ThreadPoolExecutor(max_workers=10) as pool:
                cancellations = list(pool.map(lambda _: http('/business/confirm-order/cancel/' + str(order_id), token=token), range(10)))
            wins = sum(body.get('content') == 1 for status, body in cancellations)
            check('at_most_one_cancel_wins', wins <= 1)
            if args.scenario == 'cancel': check('cancel_won', wins == 1)
            if args.scenario == 'cancel' and before_cancel:
                check('cancel_refunds_each_original_shard_once', db.admission_balances(args.date) == before_cancel)
        if args.scenario == 'member-recovery':
            container('stop', 'member')
            poll(lambda: state(order_id) == 'W')
            poll(lambda: db.sql(db.BUSINESS, 'SELECT last_error IS NOT NULL FROM ticket_outbox WHERE order_id=%d' % order_id) == '1')
            check('actual_member_delivery_failure_observed', True)
            check('no_member_tickets_before_recovery', db.sql(db.MEMBER, "SELECT COUNT(*) FROM ticket WHERE train_date='%s'" % args.date) == '0')
            check('stock_reserved_while_member_down', db.sql(db.BUSINESS, "SELECT edz FROM daily_train_ticket WHERE id=%s" % ticket_id) == '9')
            container('start', 'member')
        if args.scenario == 'response-loss':
            poll(lambda: db.sql(db.BUSINESS, 'SELECT last_error IS NOT NULL FROM ticket_outbox WHERE order_id=%d' % order_id) == '1')
            check('caller_still_waiting_after_member_commit', state(order_id) == 'W')
            check('member_committed_one_ticket_before_retry', db.sql(db.MEMBER, "SELECT COUNT(*) FROM ticket WHERE train_date='%s'" % args.date) == '1')
            check('member_committed_receipt_before_retry', db.sql(db.MEMBER, 'SELECT COUNT(*) FROM ticket_receipt WHERE order_id=%d' % order_id) == '1')
            error = db.sql(db.BUSINESS, 'SELECT last_error FROM ticket_outbox WHERE order_id=%d' % order_id)
            evidence['delivery_error'] = error
            check('actual_read_timeout', 'timed out' in error.lower())
        if args.scenario == 'batch-rollback':
            poll(lambda: db.sql(db.BUSINESS, 'SELECT last_error IS NOT NULL FROM ticket_outbox WHERE order_id=%d' % order_id) == '1')
            check('whole_member_batch_rolled_back', db.sql(db.MEMBER, "SELECT COUNT(*) FROM ticket WHERE train_date='%s'" % args.date) == '0')
            check('receipt_rolled_back', db.sql(db.MEMBER, 'SELECT COUNT(*) FROM ticket_receipt WHERE order_id=%d' % order_id) == '0')
            db.sql(db.MEMBER, 'DROP TRIGGER fault_reliability_ticket')
        if args.scenario == 'crash':
            poll(lambda: int(db.sql(db.BUSINESS, "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_state='LOCK WAIT' AND trx_query LIKE '%daily_train_seat%'")) > 0, 10)
            container('kill', 'business')
            check('uncommitted_claim_rolled_back', state(order_id) == 'I')
            lock_process.wait(timeout=30)
            container('start', 'business')
        if args.scenario in ('permanent-failure', 'processing-exhausted'):
            poll(lambda: state(order_id) == 'F', 100)
            check('terminal_failure_after_bounded_retries', True)
            if args.scenario == 'permanent-failure':
                check('member_issuance_durably_closed', db.sql(db.MEMBER, 'SELECT state FROM ticket_receipt WHERE order_id=%d' % order_id) == 'C')
                check('outbox_compensated', db.sql(db.BUSINESS, 'SELECT delivery_state FROM ticket_outbox WHERE order_id=%d' % order_id) == 'COMPENSATED')
                db.sql(db.MEMBER, 'DROP TRIGGER fault_reliability_ticket')
                late = json.loads(db.sql(db.BUSINESS, 'SELECT payload FROM ticket_outbox WHERE order_id=%d' % order_id))
                late_status, late_body = http('/member/feign/ticket/batch', late, internal=True)
                check('late_issuance_cannot_resurrect_closed_order', late_status == 400 and 'closed' in late_body.get('message', '').lower())
        elif args.scenario in ('cancel', 'cancel-race'):
            poll(lambda: state(order_id) in ('C', 'S'), 100)
            check('cancel_or_issue_terminal', state(order_id) in ('C', 'S'))
        else:
            poll(lambda: state(order_id) == 'S', 100)
            check('terminal_success', True)
        if args.scenario in ('intervals', 'all-seat-types'):
            remaining = [('天津', '上海', '2'), ('北京', '上海', '2')] if args.scenario == 'intervals' else [('北京', '上海', kind) for kind in ('1', '3', '4')]
            first_batch = json.loads(db.sql(db.BUSINESS, 'SELECT payload FROM ticket_outbox WHERE order_id=%d' % order_id))
            first_seat = first_batch['tickets'][0]
            for index, (start, end, kind) in enumerate(remaining):
                next_payload = copy.deepcopy(payload)
                next_payload.update(start=start, end=end, dailyTrainTicketId=db.sql(db.BUSINESS, "SELECT id FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' AND `start`='%s' AND `end`='%s'" % (args.date, start, end)))
                next_payload['tickets'][0]['seatTypeCode'] = kind
                next_payload['imageCodeToken'] = 'fault:next:' + uuid.uuid4().hex
                redis('SET', next_payload['imageCodeToken'], 'test', 'EX', '600')
                next_id = accepted(next_payload)
                all_ids.append(str(next_id))
                poll(lambda: state(next_id) == 'S')
                batch = json.loads(db.sql(db.BUSINESS, 'SELECT payload FROM ticket_outbox WHERE order_id=%d' % next_id))
                next_seat = batch['tickets'][0]
                if args.scenario == 'intervals':
                    same_seat = all(first_seat[field] == next_seat[field] for field in ('carriageIndex', 'seatRow', 'seatCol'))
                    check('adjacent_reuses_seat' if index == 0 else 'overlap_uses_different_seat', same_seat if index == 0 else not same_seat)
        if args.scenario == 'confirmed-after-exhaustion':
            # Simulate a lost acknowledgement at the retry boundary after the real member commit.
            db.sql(db.BUSINESS, "UPDATE confirm_order SET status='W' WHERE id=%d AND status='S'" % order_id)
            db.sql(db.BUSINESS, "UPDATE ticket_outbox SET delivery_state='PENDING',sent_at=NULL,attempts=5,next_attempt='2000-01-01' WHERE order_id=%d" % order_id)
            poll(lambda: state(order_id) == 'S')
            check('already_issued_receipt_never_closed', db.sql(db.MEMBER, 'SELECT state FROM ticket_receipt WHERE order_id=%d' % order_id) == 'S')
            check('exhausted_delivery_confirmed_instead_of_compensated', db.sql(db.BUSINESS, 'SELECT delivery_state FROM ticket_outbox WHERE order_id=%d' % order_id) == 'SENT')
            check('already_sold_inventory_not_released', db.sql(db.BUSINESS, 'SELECT edz FROM daily_train_ticket WHERE id=%s' % ticket_id) == '9')
            check('already_committed_ticket_not_duplicated', db.sql(db.MEMBER, "SELECT COUNT(*) FROM ticket WHERE train_date='%s'" % args.date) == '1')
        consistency = db.verify_data(args.date, all_ids)
        for name, value in consistency.items(): check(name, value)
        if args.scenario == 'seat-order':
            issued = json.loads(db.sql(db.BUSINESS, 'SELECT payload FROM ticket_outbox WHERE order_id=%d' % order_id))['tickets']
            check('reverse_seat_layout_preserved', [(ticket['seatRow'], ticket['seatCol']) for ticket in issued] == [('02', 'F'), ('01', 'A')])
        if args.scenario == 'idempotency':
            # Simulate successful member commit with lost delivery acknowledgement: resend the durable payload.
            db.sql(db.BUSINESS, "UPDATE ticket_outbox SET sent_at=NULL,delivery_state='PENDING',next_attempt='2000-01-01' WHERE order_id=%d" % order_id)
            poll(lambda: db.sql(db.BUSINESS, 'SELECT sent_at IS NOT NULL FROM ticket_outbox WHERE order_id=%d' % order_id) == '1')
            check('duplicate_delivery_no_extra_tickets', all(db.verify_data(args.date, [str(order_id)]).values()))
            batch = json.loads(db.sql(db.BUSINESS, 'SELECT payload FROM ticket_outbox WHERE order_id=%d' % order_id))
            batch['tickets'][0]['passengerName'] = 'tampered'
            status, body = http('/member/feign/ticket/batch', batch, internal=True)
            check('changed_ticket_replay_rejected', status == 400 and not body.get('success'))
        if args.scenario == 'mq-recovery':
            check('unsent_event_retained', db.sql(db.BUSINESS, 'SELECT sent_at IS NULL FROM order_acceptance WHERE order_id=%d' % order_id) == '1')
            container('start', 'broker')
            poll(lambda: db.sql(db.BUSINESS, 'SELECT sent_at IS NOT NULL FROM order_acceptance WHERE order_id=%d' % order_id) == '1', 100)
            check('event_delivered_after_broker_recovery', True)
        if args.scenario == 'security':
            status, body = http('/business/confirm-order/do', payload)
            check('anonymous_rejected', status == 401)
            status, body = http('/business/confirm-order/do', payload, 'malformed-token')
            check('malformed_token_rejected', status == 401)
            _, other = http('/member/member/login', {'mobile': '13800000002', 'code': '8888'})
            foreign_token = other['content']['token']
            status, body = http('/business/confirm-order/query-line-count/' + str(order_id), token=foreign_token)
            check('foreign_order_query_rejected', status == 400 and not body.get('success'))
            status, body = http('/business/confirm-order/cancel/' + str(order_id), token=foreign_token)
            check('foreign_order_cancel_no_change', status == 200 and body.get('content') == 0 and state(order_id) == 'S')
            status, body = http('/member/feign/ticket/batch', {'orderId': order_id, 'tickets': []})
            check('internal_endpoint_requires_service_key', status == 401)
            invalid = [('empty_tickets', {'tickets': []}),
                       ('null_ticket', {'tickets': [None]}),
                       ('too_many_tickets', {'tickets': payload['tickets'] * 6}),
                       ('duplicate_passenger', {'tickets': payload['tickets'] * 2}),
                       ('negative_queue', {'lineNumber': -1}),
                       ('large_queue', {'lineNumber': 1000000}),
                       ('wrong_interval', {'start': '天津'}),
                       ('invalid_seat_type', {'tickets': [dict(payload['tickets'][0], seatTypeCode='99')]}),
                       ('foreign_passenger', {'tickets': [dict(payload['tickets'][0], passengerId='930000000000000002')]})]
            for name, changes in invalid:
                candidate = copy.deepcopy(payload)
                candidate.update(changes)
                candidate['imageCodeToken'] = 'fault:invalid:' + uuid.uuid4().hex
                redis('SET', candidate['imageCodeToken'], 'test', 'EX', '600')
                status, body = http('/business/confirm-order/do', candidate, token)
                evidence.setdefault('invalid_responses', {})[name] = {'status': status, 'success': body.get('success'), 'message': body.get('message')}
                check(name + '_rejected', status == 400 and not body.get('success'))
            check('invalid_requests_create_no_orders', db.sql(db.BUSINESS, "SELECT COUNT(*) FROM confirm_order WHERE date='%s'" % args.date) == '1')
            check('invalid_requests_leave_no_acceptance_rows', db.sql(db.BUSINESS, 'SELECT COUNT(*) FROM order_acceptance WHERE order_id NOT IN (SELECT id FROM confirm_order)') == '0')
        reserved = int(db.sql(db.BUSINESS, "SELECT COALESCE(SUM(JSON_LENGTH(tickets)),0) FROM confirm_order WHERE date='%s' AND train_code='G1001' AND status IN ('I','P','W','S')" % args.date))
        expected_budget = initial_budget - reserved
        check('token_debit_exactly_once', db.remaining_budget(args.date) == expected_budget)
        evidence['passed'] = True
    except Exception as error:
        evidence['error'] = str(error)
        raise
    finally:
        # Always restore only the named test services and remove only this harness's fault trigger.
        if args.scenario in ('batch-rollback', 'permanent-failure'): db.sql(db.MEMBER, 'DROP TRIGGER IF EXISTS fault_reliability_ticket')
        if backup_table:
            db.sql(db.BUSINESS, 'INSERT IGNORE INTO daily_train_ticket SELECT * FROM ' + backup_table)
            db.sql(db.BUSINESS, 'DROP TABLE ' + backup_table)
        if lock_process and lock_process.poll() is None: lock_process.wait(timeout=30)
        if gate_key:
            redis('EVAL', "if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end",
                  '1', gate_key, 'fault-gate')
        if loss_stack:
            BUSINESS_TRANSPORT = None
            loss_stack.close(run)
        if peer: peer.close(run)
        for service in ('namesrv', 'broker', 'member', 'business'):
            running = subprocess.check_output(['docker', 'inspect', 'xin-reliability-linux-' + service + '-1', '--format', '{{.State.Running}}'], text=True).strip()
            if running != 'true': container('start', service)
        (run / 'evidence.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
        print(run)
        print(json.dumps(evidence, ensure_ascii=False))


if __name__ == '__main__':
    main()
