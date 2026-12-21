"""Run real JMeter against the fixed isolated services; retain HTTP samples and final DB evidence."""
import argparse
import csv
import json
import math
import os
import subprocess
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from pathlib import Path

from load_test_clients import mysql_command, redis, require_credentials
from load_test_paths import JMETER_HOME, new_result_directory

ROOT = Path(__file__).resolve().parents[1]
BUSINESS = 'xin_loadtest_20261201_business'
MEMBER = 'xin_loadtest_20261201_member'


def sql(database, query):
    # The database is selected from fixed isolated constants, never request input.
    assert database in (BUSINESS, MEMBER)
    # SQL goes over stdin: 2000 passenger fixtures can exceed Linux's per-argument exec limit.
    command = mysql_command('--default-character-set=utf8mb4', '-NB', database)
    result = subprocess.run(command, input=query + ';\n', text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError('Isolated SQL failed: ' + result.stderr[-2000:])
    return result.stdout.strip()


def request(url, payload=None, token=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['token'] = token
    req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


def has_admission_shards():
    return sql(BUSINESS, "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='sk_token_shard'") == '1'


def budget_fixture_sql(date, count, sharded):
    # Fixture quota follows the same even distribution as the app and is assigned before any orders exist.
    if sharded:
        return "UPDATE sk_token_shard SET remaining=%d+(shard_no<%d) WHERE date='%s' AND train_code='G1001'" % (count // 32, count % 32, date)
    return "UPDATE sk_token SET count=%d WHERE date='%s' AND train_code='G1001'" % (count, date)


def admission_balances(date):
    if not has_admission_shards():
        return {}
    return dict(tuple(map(int, line.split('\t'))) for line in sql(BUSINESS,
                "SELECT shard_no,remaining FROM sk_token_shard WHERE date='%s' AND train_code='G1001' ORDER BY shard_no" % date).splitlines())


def remaining_budget(date):
    shards = admission_balances(date)
    if shards:
        return sum(shards.values())
    return int(sql(BUSINESS, "SELECT count FROM sk_token WHERE date='%s' AND train_code='G1001'" % date))


def verify_data(date, accepted_ids):
    # Recompute availability from persisted seat bitmaps rather than comparing aggregate counts alone.
    seat_rows = [line.split('\t') for line in sql(BUSINESS,
                 "SELECT seat_type,sell,carriage_index,`row`,col FROM daily_train_seat WHERE date='%s' AND train_code='G1001'" % date).splitlines()]
    seats = [(row[0], row[1]) for row in seat_rows]
    stock = [list(map(int, line.split('\t'))) for line in sql(BUSINESS,
             "SELECT start_index,end_index,ydz,edz,rw,yw FROM daily_train_ticket WHERE date='%s' AND train_code='G1001'" % date).splitlines()]
    stock_ok = all(row[2 + kind] == sum(seat_type == str(kind + 1) and '1' not in bitmap[row[0]:row[1]]
                                      for seat_type, bitmap in seats)
                   for row in stock for kind in range(4))
    orders = [line.split('\t') for line in sql(BUSINESS,
              "SELECT id,status FROM confirm_order WHERE date='%s' AND train_code='G1001'" % date).splitlines()]
    ids_ok = Counter(accepted_ids) == Counter(order_id for order_id, status in orders)
    fields = ('memberId', 'passengerId', 'carriageIndex', 'seatRow', 'seatCol', 'startStation', 'endStation', 'seatType')
    expected = []
    for line in sql(BUSINESS, "SELECT payload FROM ticket_outbox b JOIN confirm_order o ON o.id=b.order_id WHERE o.date='%s' AND o.status='S'" % date).splitlines():
        expected.extend(tuple(str(ticket[field]) for field in fields) for ticket in json.loads(line)['tickets'])
    actual = []
    query = "SELECT JSON_OBJECT('memberId',member_id,'passengerId',passenger_id,'carriageIndex',carriage_index,'seatRow',seat_row,'seatCol',seat_col,'startStation',start_station,'endStation',end_station,'seatType',seat_type) FROM ticket WHERE train_date='%s' AND train_code='G1001'" % date
    for line in sql(MEMBER, query).splitlines():
        ticket = json.loads(line)
        actual.append(tuple(str(ticket[field]) for field in fields))
    stations = dict((name, int(index)) for name, index in (line.split('\t') for line in sql(BUSINESS,
                    "SELECT name,`index` FROM daily_train_station WHERE date='%s' AND train_code='G1001'" % date).splitlines()))
    occupied = {}
    no_overlap = True
    for ticket in actual:
        coordinate = ticket[2:5]
        if ticket[5] not in stations or ticket[6] not in stations or stations[ticket[5]] >= stations[ticket[6]]:
            no_overlap = False
            continue
        segments = set(range(stations[ticket[5]], stations[ticket[6]]))
        previous = occupied.setdefault(coordinate, set())
        if previous & segments: no_overlap = False
        previous.update(segments)
    bitmaps_match_tickets = True
    for kind, bitmap, carriage, row, col in seat_rows:
        coordinate = (carriage, row, col)
        if {index for index, value in enumerate(bitmap) if value == '1'} != occupied.pop(coordinate, set()):
            bitmaps_match_tickets = False
    if occupied: bitmaps_match_tickets = False
    successful = [order_id for order_id, status in orders if status == 'S']
    # Keep each query below MySQL's packet limit even on the 300,000-order endurance run.
    receipt_count = sum(int(sql(MEMBER, "SELECT COUNT(*) FROM ticket_receipt WHERE state='S' AND order_id IN ("
                                + ','.join(successful[index:index + 4000]) + ')'))
                        for index in range(0, len(successful), 4000))
    reserved = int(sql(BUSINESS, "SELECT COALESCE(SUM(JSON_LENGTH(tickets)),0) FROM confirm_order WHERE date='%s' AND train_code='G1001' AND status IN ('I','P','W','S')" % date))
    shards = admission_balances(date)
    budget = sum(shards.values()) if shards else int(sql(BUSINESS, "SELECT count FROM sk_token WHERE date='%s' AND train_code='G1001'" % date))
    checks = {'all_interval_stock_matches_seat_bitmaps': stock_ok,
            'accepted_order_ids_match_database_exactly': ids_ok,
            'successful_ticket_items_match_outbox_exactly': Counter(expected) == Counter(actual),
            'no_duplicate_ticket_items': all(count == 1 for count in Counter(actual).values()),
            'every_successful_order_has_member_receipt': receipt_count == len(successful),
            'no_overlapping_ticket_seat_segments': no_overlap,
            'seat_occupancy_matches_issued_tickets_exactly': bitmaps_match_tickets,
            'all_orders_terminal': all(status in ('S', 'E', 'F', 'C') for order_id, status in orders),
            'admission_budget_reconciles_with_active_orders': budget == len(seats) * len(stations) - reserved}
    if shards:
        original_quota = len(seats) * len(stations)
        expected = {shard: original_quota // 32 + (shard < original_quota % 32) for shard in range(32)}
        allocations_valid = True
        for row in sql(BUSINESS, "SELECT admission_shares,JSON_LENGTH(tickets) FROM confirm_order WHERE date='%s' AND train_code='G1001' AND status IN ('I','P','W','S')" % date).splitlines():
            shares, quantity = row.split('\t')
            allocation = json.loads(shares) if shares != 'NULL' else {}
            allocations_valid &= bool(allocation) and sum(allocation.values()) == int(quantity)
            for shard, amount in allocation.items():
                shard = int(shard)
                allocations_valid &= shard in expected and isinstance(amount, int) and amount > 0
                if shard in expected:
                    expected[shard] -= amount
        checks['each_order_debits_exact_passenger_quantity'] = allocations_valid
        checks['all_shard_balances_reconcile_exactly'] = shards == expected and all(amount >= 0 for amount in shards.values())
    return checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--threads', type=int, required=True)
    parser.add_argument('--date', required=True)
    parser.add_argument('--passengers', type=int, choices=range(1, 6), default=1)
    parser.add_argument('--runner', choices=('host', 'linux'), default='host')
    parser.add_argument('--linux-services', action='store_true')
    args = parser.parse_args()
    require_credentials('MYSQL_PWD', 'REDIS_PASSWORD')
    # Strict date parsing prevents SQL input interpolation from accepting arbitrary strings.
    import datetime
    datetime.date.fromisoformat(args.date)
    # Each run owns a private directory under results, including its local credentials.
    run = new_result_directory('reliability-' + args.date + '-' + str(args.threads) + '-' + uuid.uuid4().hex[:6])
    if int(sql(BUSINESS, "SELECT COUNT(*) FROM daily_train WHERE date='%s'" % args.date)):
        raise RuntimeError('Use a fresh date; existing data must remain intact')
    first = request('http://127.0.0.1:18001/member/member/login', {'mobile': '13800000001', 'code': '8888'})
    assert first['success'], first
    generated = request('http://127.0.0.1:18002/business/admin/daily-train/gen-daily/' + args.date,
                        token=first['content']['token'])
    assert generated['success'], generated
    ticket_id = sql(BUSINESS, "SELECT id FROM daily_train_ticket WHERE train_code='G1001' AND date='%s' AND start_index=1 AND end_index=3" % args.date)
    if not ticket_id:
        raise RuntimeError('Expected G1001 fixture not found')
    def prepare(number):
        # Login and fixture preparation occur before the measured synchronized requests.
        login = request('http://127.0.0.1:18001/member/member/login',
                        {'mobile': '138%08d' % number, 'code': '8888'})
        assert login['success'], login
        key = 'reliability:captcha:' + uuid.uuid4().hex
        tickets = [{'passengerId': str(930000000000000000 + number + passenger * 100000),
                    'passengerName': 'test%d' % (number + passenger * 100000), 'seatTypeCode': '2'}
                   for passenger in range(args.passengers)]
        payload = {'date': args.date, 'trainCode': 'G1001', 'start': '北京', 'end': '上海',
                   'dailyTrainTicketId': ticket_id, 'imageCodeToken': key, 'imageCode': 'test',
                   'tickets': tickets}
        fixture = ','.join("(%d,%d,'test%d','%018d','1')" %
                           (int(t['passengerId']), int(login['content']['id']), number + i * 100000, number + i * 100000)
                           for i, t in enumerate(tickets))
        return ((login['content']['token'], json.dumps(payload, ensure_ascii=False, separators=(',', ':'))),
                'SET %s test EX 1800\r\n' % key, fixture)
    with ThreadPoolExecutor(max_workers=16) as pool:
        prepared = list(pool.map(prepare, range(1, args.threads + 1)))
    users = [p[0] for p in prepared]
    captcha = [p[1] for p in prepared]
    sql(MEMBER, 'INSERT IGNORE INTO passenger(id,member_id,name,id_card,type) VALUES ' + ','.join(p[2] for p in prepared))
    redis('--pipe', commands=''.join(captcha))
    with (run / 'users.csv').open('w') as file:
        csv.writer(file).writerows(users)
    os.chmod(run / 'users.csv', 0o600)
    plan = ET.parse(ROOT / 'load-tests/concurrent-orders.jmx')
    for prop in plan.iter('stringProp'):
        if prop.get('name') == 'HTTPSampler.port':
            prop.text = '18002'
        if prop.get('name') == 'HTTPSampler.domain' and args.runner == 'linux':
            prop.text = 'business' if args.linux_services else 'host.docker.internal'
        if prop.get('name') == 'HTTPSampler.port' and args.linux_services:
            prop.text = '8002'
    plan.write(run / 'plan.jmx', encoding='UTF-8', xml_declaration=True)
    cmd = [str(JMETER_HOME / 'bin/jmeter'), '-n',
           '-t', str(run / 'plan.jmx'), '-Jthreads=%d' % args.threads, '-Jinput=' + str(run / 'users.csv'),
           '-l', str(run / 'samples.jtl'), '-j', str(run / 'jmeter.log'),
           '-Jjmeter.save.saveservice.output_format=xml', '-Jjmeter.save.saveservice.response_data=true']
    if args.runner == 'linux':
        # Run the same JMeter distribution with independent Linux sockets, retaining the original synchronized plan.
        cmd = ['docker', 'run', '--rm', '--memory', '2g', '--pids-limit', '4096',
               '-v', f'{JMETER_HOME}:/jmeter:ro',
               '-v', str(ROOT) + ':' + str(ROOT) + ':ro', '-v', str(run) + ':' + str(run),
               '-e', 'HEAP=-Xms128m -Xmx512m -Xss256k', '--entrypoint', '/bin/sh',
               'neo4j:5.26.0', '/jmeter/bin/jmeter'] + cmd[1:]
        if args.linux_services:
            cmd[3:3] = ['--network', 'xin-reliability-linux']
    start = time.monotonic()
    with (run / 'console.log').open('w') as log:
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True)
    # Poll actual terminal work; JMeter HTTP acceptance alone is not ticket completion.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        pending = int(sql(BUSINESS, "SELECT COUNT(*) FROM confirm_order WHERE date='%s' AND status IN ('I','P','W')" % args.date))
        if pending == 0:
            break
        time.sleep(1)
    elapsed = time.monotonic() - start
    evidence = {'threads': args.threads, 'runner': args.runner, 'linux_services': args.linux_services,
                'date': args.date, 'elapsed_seconds': elapsed,
                'orders': sql(BUSINESS, "SELECT status,COUNT(*) FROM confirm_order WHERE date='%s' GROUP BY status" % args.date),
                'stock': sql(BUSINESS, "SELECT start_index,end_index,edz FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' ORDER BY start_index,end_index" % args.date),
                'seats': sql(BUSINESS, "SELECT sell,COUNT(*) FROM daily_train_seat WHERE date='%s' AND train_code='G1001' GROUP BY sell" % args.date),
                'tickets': sql(MEMBER, "SELECT COUNT(*) FROM ticket WHERE train_date='%s' AND train_code='G1001'" % args.date),
                'pending': pending}
    samples = list(ET.parse(run / 'samples.jtl').getroot())
    counts = {}
    rejection_messages = {}
    accepted_ids = []
    for sample in samples:
        body = sample.findtext('responseData', '')
        try:
            parsed = json.loads(body)
            if parsed.get('success') and parsed.get('content'):
                category = 'accepted'
                accepted_ids.append(str(parsed['content']))
            elif not parsed.get('success') and parsed.get('message') == '当前抢票人数过多，请5秒后重试':
                category = 'business_rejected'
            else:
                category = 'unexpected_business_response'
            if not parsed.get('success'):
                message = parsed.get('message', '')
                rejection_messages[message] = rejection_messages.get(message, 0) + 1
        except (ValueError, AttributeError):
            category = 'unclassified'
        if sample.get('s') != 'true':
            category = 'http_or_transport_error'
        counts[category] = counts.get(category, 0) + 1
    durations = sorted(int(s.get('t')) for s in samples)
    starts = [int(s.get('ts')) for s in samples]
    measured_seconds = (max(int(s.get('ts')) + int(s.get('t')) for s in samples) - min(starts)) / 1000
    completion_ms = sql(BUSINESS, "SELECT TIMESTAMPDIFF(MICROSECOND,create_time,update_time)/1000 FROM confirm_order WHERE date='%s' AND status='S' ORDER BY TIMESTAMPDIFF(MICROSECOND,create_time,update_time)" % args.date)
    latencies = [float(value) for value in completion_ms.splitlines() if value]
    completion_window = sql(BUSINESS, "SELECT COALESCE(TIMESTAMPDIFF(MICROSECOND,MIN(create_time),MAX(update_time))/1000000,0) FROM confirm_order WHERE date='%s' AND status='S'" % args.date)
    consistency = verify_data(args.date, accepted_ids)
    evidence.update({'responses': counts, 'rejection_messages': rejection_messages, 'samples': len(samples),
                     'request_window_seconds': measured_seconds,
                     'request_qps': len(samples) / measured_seconds,
                     'accepted_qps': counts.get('accepted', 0) / measured_seconds,
                     'completion_latencies_ms': latencies,
                     'completion_p95_ms': latencies[math.ceil(len(latencies) * .95) - 1] if latencies else None,
                     'completion_p99_ms': latencies[math.ceil(len(latencies) * .99) - 1] if latencies else None,
                     'final_ticket_tps': len(latencies) * args.passengers / float(completion_window) if float(completion_window) > 0 else None,
                     'consistency': consistency,
                     'mean_ms': sum(durations) / len(durations),
                     'p95_ms': durations[math.ceil(len(durations) * .95) - 1],
                     'p99_ms': durations[math.ceil(len(durations) * .99) - 1]})
    (run / 'evidence.json').write_text(json.dumps(evidence, indent=2, ensure_ascii=False))
    print(run)
    print(json.dumps(evidence, ensure_ascii=False))
    if (len(samples) != args.threads or pending or not all(consistency.values()) or
            any(key not in ('accepted', 'business_rejected') for key in counts) or any(value < 0 for value in latencies)):
        raise RuntimeError('Acceptance failed; inspect saved evidence and JTL before proceeding')


if __name__ == '__main__':
    main()
