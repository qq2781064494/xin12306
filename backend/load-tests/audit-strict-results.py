"""Re-read strict-test raw responses and persisted inventory without replaying any requests."""
import argparse
import base64
import csv
import hashlib
import http.client
import importlib.util
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from load_test_paths import resolve_result_directory

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('strict_concurrency', ROOT / 'load-tests/strict-concurrency.py')
strict = importlib.util.module_from_spec(spec)
spec.loader.exec_module(strict)
parser = argparse.ArgumentParser()
parser.add_argument('directory', type=Path)
parser.add_argument('--replay', type=int, default=0, help='Resubmit this many identical copies of a committed request')
parser.add_argument('--expect-receipt-replay', action='store_true',
                    help='Require the HTTP retries to reuse the receipt without another broker publish')
parser.add_argument('--lost-ack-date', help='Use a fresh fixture date to disconnect before reading the first HTTP response')
parser.add_argument('--replay-tickets', action='store_true', help='Redeliver a committed Member ticket batch')
parser.add_argument('--reconcile-inputs', action='store_true',
                    help='Audit every original queued input, including requests without an HTTP acknowledgement')
args = parser.parse_args()
# Resolve archived batches by name as well as by their current explicit path.
args.directory = resolve_result_directory(args.directory)
manifest = json.loads((args.directory / 'manifest.json').read_text())
checks = {'run_completed': manifest.get('completed') is True,
          'run_reported_pass': manifest.get('passed') is True,
          'jmeter_exited_successfully': manifest.get('jmeter_exit_code') == 0,
          'all_round_fixtures_present': len(manifest['fixtures']) == manifest['rounds'],
          'all_dates_distinct': len({f['date'] for f in manifest['fixtures']}) == manifest['rounds'],
          'input_integrity': hashlib.sha256((args.directory / 'users.csv').read_bytes()).hexdigest() == manifest.get('input_sha256')}
for service in ('business', 'member'):
    digest = subprocess.check_output(['docker', 'exec', 'xin-reliability-linux-' + service + '-1', 'sha256sum', '/app/' + service + '.jar'], text=True).split()[0]
    checks[service + '_artifact_matches'] = digest == manifest['artifact_sha256'][service]
groups = strict.samples(args.directory / 'samples.jtl')
audit_args = SimpleNamespace(**manifest)
if manifest.get('steps_target_rps'):
    cohorts = [groups.pop('step-%d' % i, []) for i in range(1, len(manifest['steps_target_rps']) + 1)]
    expected = manifest.get('step_request_counts', [manifest['threads']] * len(cohorts))
    checks['exact_requests_per_step'] = [len(rows) for rows in cohorts] == expected
    groups['round-1'] = [row for cohort in cohorts for row in cohort]
    audit_args.threads = manifest['total_requests']
checks['exact_total_sample_count'] = sum(map(len, groups.values())) == audit_args.threads * manifest['rounds']
checks['resource_guard_not_triggered'] = not (args.directory / 'resource-abort.json').exists()
durations = [sample['elapsed'] for rows in groups.values() for sample in rows]
if args.reconcile_inputs:
    assert manifest['queued'] and manifest['scenario'] == 'full-chain' and manifest['rounds'] == 1
    member_ids = {}
    expected_ids = set()
    with (args.directory / 'users.csv').open() as inputs:
        for token, payload, *_ in csv.reader(inputs):
            if token not in member_ids:
                claims = json.loads(base64.urlsafe_b64decode(token.split('.')[1] + '==='))
                member_ids[token] = claims['id']
            # Compute the same idempotency key as HTTP ingress without storing the login or captcha.
            captcha = json.loads(payload)['imageCodeToken']
            expected_ids.add(hashlib.sha256(f'{member_ids[token]}:{captcha}'.encode()).hexdigest())
    ack_ids = {row['id'] for rows in groups.values() for row in rows if row['category'] == 'queued'}
    outcomes = strict.queue_outcomes([{'category': 'queued', 'id': key} for key in expected_ids])
    accepted = [order for state, order in outcomes.values() if state == 'ACCEPTED']
    data_checks = strict.db.verify_data(manifest['fixtures'][0]['date'], accepted)
    proof = {'expected_unique_request_ids': len(expected_ids), 'accepted': len(accepted),
             'acknowledged': len(ack_ids), 'unexpected_ack_count': len(ack_ids - expected_ids),
             'unacknowledged_inputs': {key: outcomes.get(key) for key in sorted(expected_ids - ack_ids)},
             'database_checks': data_checks}
    proof['passed'] = (checks['input_integrity'] and len(expected_ids) == audit_args.threads == len(accepted)
                       and ack_ids <= expected_ids and all(data_checks.values()))
    strict.save(args.directory / 'queued-input-audit.json', proof)
    checks['all_original_inputs_reconcile'] = proof['passed']
    print(json.dumps({'input_reconciliation': proof['passed'],
                      'accepted_from_original_inputs': len(accepted),
                      'unacknowledged_inputs': len(expected_ids - ack_ids)}), flush=True)
if args.lost_ack_date:
    assert args.expect_receipt_replay and args.replay and strict.dt.date.fromisoformat(args.lost_ack_date)
    users = strict.identities(1)
    fault_dir = args.directory / 'lost-ack'
    fault_dir.mkdir()
    ticket = strict.fixtures(args.lost_ack_date, 1, users[0]['token'])
    fixture = {'date': args.lost_ack_date, 'ticket_id': ticket, 'seats': 1}
    strict.plan_and_inputs(fault_dir, [fixture], users, 1, queued=True)
if args.replay:
    assert 1 <= args.replay <= 32 and manifest.get('queued') and manifest['rounds'] == 1
    replay_input = fault_dir if args.lost_ack_date else args.directory
    with (replay_input / 'users.csv').open() as inputs:
        token, payload, *_ = next(csv.reader(inputs))
    request = json.loads(payload)
    endpoint = 'http://127.0.0.1:18002/business/confirm-order/requests'
    # Discover the original receipt before retrying and capture a fresh JFR for only this replay.
    claims = json.loads(base64.urlsafe_b64decode(token.split('.')[1] + '==='))
    request_id = hashlib.sha256(f"{claims['id']}:{request['imageCodeToken']}".encode()).hexdigest()
    if args.lost_ack_date:
        # Write the original POST, then close the connection deliberately without reading any response.
        initial_shards = strict.db.admission_balances(request['date'])
        connection = http.client.HTTPConnection('127.0.0.1', 18002, timeout=5)
        try:
            connection.request('POST', '/business/confirm-order/requests', body=payload.encode(),
                               headers={'token': token, 'Content-Type': 'application/json'})
        finally:
            connection.close()
        deadline = time.monotonic() + 20
        orders = ''
        while time.monotonic() < deadline:
            outcomes = strict.queue_outcomes([{'category': 'queued', 'id': request_id}])
            if request_id in outcomes:
                state, order_id = outcomes[request_id]
                assert state == 'ACCEPTED' and order_id.isdigit()
                orders = strict.db.sql(strict.db.BUSINESS, f"SELECT status FROM confirm_order WHERE id={order_id}")
                if orders == 'S':
                    break
            time.sleep(.2)
        assert orders == 'S', 'Original request did not issue before the retry'
        assert sum(initial_shards.values()) - strict.db.remaining_budget(request['date']) == 1
    before = strict.db.request(endpoint + '/' + request_id, token=token)['content']
    assert before['status'] == 'ACCEPTED' and before['orderId']
    before_shards = strict.db.admission_balances(request['date'])
    replay_dir = args.directory / 'replay'
    replay_dir.mkdir(exist_ok=True)
    with strict.admission_metrics.record_admission(replay_dir, name=args.directory.name + '-replay'):
        with ThreadPoolExecutor(max_workers=min(args.replay, 16)) as pool:
            replies = list(pool.map(lambda _: strict.db.request(endpoint, request, token), range(args.replay)))
        # Allow the running consumer to process the confirmed copies before inspecting its profile.
        time.sleep(2)
    profile = strict.admission_metrics.profile_json(args.directory.name + '-replay')
    delivered = sum(event['count'] for event in profile if event['phase'] == 'queued.batch.delivery')
    transaction_attempts = sum(event['phase'] in ('queued.batch.transaction', 'queued.transaction') for event in profile)
    after = strict.db.request(endpoint + '/' + request_id, token=token)['content']
    replay = {'copies': args.replay, 'delivered': delivered, 'transaction_attempts': transaction_attempts,
              'same_request_id': all(reply['content']['requestId'] == request_id and reply['content']['status'] == 'QUEUED'
                                     for reply in replies),
              'original_receipt_preserved': after == before,
              'all_shards_unchanged': strict.db.admission_balances(request['date']) == before_shards}
    if args.expect_receipt_replay:
        phases = strict.admission_metrics.profile_json(args.directory.name + '-replay', 'xin.OrderHttpConfirmation')
        replay['receipt_replays'] = sum(row['phase'] == 'receipt.replay' and row['requestId'] == request_id
                                       for row in phases)
        replay['publisher_submissions'] = sum(row['phase'] == 'publisher.submit' for row in phases)
        path_verified = (replay['receipt_replays'] == args.replay and replay['publisher_submissions'] == 0
                         and delivered == 0)
    else:
        path_verified = delivered == args.replay
    strict.save(replay_dir / 'evidence.json', replay)
    if args.lost_ack_date:
        replay['closed_before_reading_original_ack'] = True
        replay['database_checks'] = strict.db.verify_data(request['date'], [before['orderId']])
        path_verified = path_verified and all(replay['database_checks'].values())
        strict.save(fault_dir / 'evidence.json', replay)
    checks['replay_verified_without_second_debit'] = (
        path_verified and transaction_attempts == 0 and replay['same_request_id']
        and replay['original_receipt_preserved'] and replay['all_shards_unchanged'])
if args.replay_tickets:
    assert manifest['rounds'] == 1 and manifest['passed']
    date = manifest['fixtures'][0]['date']
    # Replay the exact durable payloads through both authenticated Member endpoints.
    fault_spec = importlib.util.spec_from_file_location('fault_scenarios', ROOT / 'load-tests/fault-scenarios.py')
    fault = importlib.util.module_from_spec(fault_spec)
    fault_spec.loader.exec_module(fault)
    raw = strict.db.sql(strict.db.BUSINESS, "SELECT b.payload FROM ticket_outbox b JOIN confirm_order o ON o.id=b.order_id "
                        f"WHERE o.date='{date}' AND o.train_code='G1001' AND o.status='S' AND b.delivery_state='SENT' "
                        "ORDER BY o.id LIMIT 8")
    batch = [json.loads(payload) for payload in raw.splitlines()]
    assert len(batch) == 8
    ids = ','.join(str(int(order['orderId'])) for order in batch)
    receipt_query = f"SELECT order_id,payload_hash,state FROM ticket_receipt WHERE order_id IN ({ids}) ORDER BY order_id"
    before_receipts = strict.db.sql(strict.db.MEMBER, receipt_query)
    before_shards = strict.db.admission_balances(date)
    with ThreadPoolExecutor(max_workers=5) as pool:
        replies = list(pool.map(lambda _: fault.http('/member/feign/ticket/batch-orders',
                                                     {'orders': batch}, internal=True), range(5)))
    single = fault.http('/member/feign/ticket/batch', batch[0], internal=True)
    evidence = {'orders_replayed_per_call': len(batch), 'bulk_calls': len(replies),
                'all_member_replies_successful': all(status == 200 and response.get('success')
                                                     for status, response in replies + [single]),
                'original_receipts_preserved': before_receipts == strict.db.sql(strict.db.MEMBER, receipt_query),
                'all_shards_unchanged': before_shards == strict.db.admission_balances(date)}
    strict.save(args.directory / 'ticket-replay.json', evidence)
    checks['ticket_replay_idempotent'] = (evidence['all_member_replies_successful']
                                         and evidence['original_receipts_preserved'] and evidence['all_shards_unchanged'])
results = []
for fixture in manifest['fixtures']:
    # Recompute each invariant from current database rows and the original response IDs.
    result = strict.audit(fixture, groups.pop('round-%d' % fixture['round'], []), audit_args)
    results.append(result)
    if fixture['round'] % 10 == 0: print('Audited round %d/%d' % (fixture['round'], manifest['rounds']), flush=True)
checks['no_unknown_round_labels'] = not groups
checks['every_round_passes'] = all(r['passed'] for r in results)
audit = {'passed': all(checks.values()), 'checks': checks,
         'total_samples': sum(r['samples'] for r in results),
         'queued': sum(r['responses'].get('queued', 0) for r in results),
         'accepted': (sum(r['core_processing_orders'] for r in results) if manifest.get('queued')
                      else sum(r['responses'].get('accepted', 0) for r in results)),
         'business_rejected': sum(r['responses'].get('business_rejected', 0) for r in results),
         'successful_orders': sum(r['orders'].get('S', 0) for r in results),
         'no_seat_orders': sum(r['orders'].get('E', 0) for r in results),
         'max_start_spread_ms': max(r['start_spread_ms'] for r in results),
         'accepted_per_round_min': min(r['core_processing_orders'] for r in results),
         'accepted_per_round_max': max(r['core_processing_orders'] for r in results),
         'request_mean_ms': sum(durations) / len(durations) if durations else None,
         'request_p95_ms': strict.percentile(durations, .95),
         'request_p99_ms': strict.percentile(durations, .99),
         'rounds': results}
strict.save(args.directory / 'post-audit.json', audit)
print(json.dumps({k: v for k, v in audit.items() if k != 'rounds'}, ensure_ascii=False), flush=True)
assert audit['passed'], 'Strict test post-audit failed; inspect retained evidence'
