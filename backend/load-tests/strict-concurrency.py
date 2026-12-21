"""Exercise real admission and issuance with fresh dates in the fixed isolated schemas."""
import argparse
import csv
import datetime as dt
import hashlib
import http.client
import importlib.util
import json
import math
import os
import re
import subprocess
import threading
import time
import uuid
import urllib.error
import xml.etree.ElementTree as ET
from bisect import bisect_right
from contextlib import ExitStack, nullcontext
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import admission_metrics
import transport_metrics

from load_test_clients import redis, require_credentials
from load_test_paths import JMETER_HOME, new_result_directory

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('reliability', ROOT / 'load-tests/run-reliability.py')
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)


def save(path, value):
    # Replace snapshots atomically so an interrupted test still leaves a readable manifest.
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False))
    temporary.replace(path)


def fixtures(date, count, token):
    if int(db.sql(db.BUSINESS, "SELECT COUNT(*) FROM daily_train WHERE date='%s'" % date)):
        raise RuntimeError('Fresh dates required; existing data must remain intact: ' + date)
    response = db.request('http://127.0.0.1:18002/business/admin/daily-train/gen-daily/' + date, token=token)
    assert response['success'], response
    # Only this newly created date is changed; normal admission still uses seats * stations.
    seed = 800000000000000000 + (uuid.uuid4().int % 100000000000000000)
    columns = 'ABCDF'
    carriages, seats = [], []
    for index in range(count):
        carriage, position = index // 100 + 1, index % 100
        seats.append("(%d,'%s','G1001',%d,'%02d','%s','2',%d,'000',NOW(3),NOW(3))" %
                     (seed + index, date, carriage, position // 5 + 1, columns[position % 5], position + 1))
    for index in range(math.ceil(count / 100)):
        size = min(100, count - index * 100)
        carriages.append("(%d,'%s','G1001',%d,'2',%d,%d,%d,NOW(3),NOW(3))" %
                         (seed + count + index, date, index + 1, size, math.ceil(size / 5), min(size, 5)))
    sharded = bool(db.admission_balances(date))
    # Each SQL statement stays below max_allowed_packet. All rows still commit together.
    seat_inserts = ''.join(
        'INSERT INTO daily_train_seat(id,date,train_code,carriage_index,`row`,col,seat_type,carriage_seat_index,sell,create_time,update_time) VALUES '
        + ','.join(seats[start:start + 2000]) + ';\n' for start in range(0, len(seats), 2000))
    db.sql(db.BUSINESS, "START TRANSACTION; DELETE FROM daily_train_seat WHERE date='%s' AND train_code='G1001'; "
           "DELETE FROM daily_train_carriage WHERE date='%s' AND train_code='G1001'; " % (date, date) +
           'INSERT INTO daily_train_carriage(id,date,train_code,`index`,seat_type,seat_count,row_count,col_count,create_time,update_time) VALUES ' + ','.join(carriages) + '; ' +
           seat_inserts +
           "UPDATE daily_train_ticket SET ydz=0,edz=%d,rw=0,yw=0 WHERE date='%s' AND train_code='G1001'; " % (count, date) +
           db.budget_fixture_sql(date, count * 3, sharded) + '; COMMIT')
    ticket_id = db.sql(db.BUSINESS, "SELECT id FROM daily_train_ticket WHERE date='%s' AND train_code='G1001' AND start_index=1 AND end_index=3" % date)
    assert ticket_id and '\n' not in ticket_id
    assert all(db.verify_data(date, []).values()), 'Initial inventory does not reconcile'
    return ticket_id


def identities(threads):
    def login(number):
        # Only pre-test login retries transient local transport failures. JMeter orders are sent once.
        for attempt in range(3):
            try:
                response = db.request('http://127.0.0.1:18001/member/member/login',
                                      {'mobile': '138%08d' % number, 'code': '8888'})
                break
            except urllib.error.HTTPError:
                raise
            except (OSError, urllib.error.URLError, http.client.RemoteDisconnected):
                if attempt == 2:
                    raise
                time.sleep(.2 * (attempt + 1))
        assert response['success'], response
        return response['content']
    # Authentication is prepared before the measured purchase requests.
    with ThreadPoolExecutor(max_workers=16) as pool:
        users = list(pool.map(login, range(1, threads + 1)))
    values = ["(%d,%d,'strict%d','%018d','1')" % (930000000000000000 + number, int(user['id']), number, number)
              for number, user in enumerate(users, 1)]
    db.sql(db.MEMBER, 'INSERT IGNORE INTO passenger(id,member_id,name,id_card,type) VALUES ' + ','.join(values))
    return users


def order_input(date, ticket_id, member):
    key = 'strict:captcha:' + uuid.uuid4().hex
    return {'date': date, 'trainCode': 'G1001', 'start': '\u5317\u4eac', 'end': '\u4e0a\u6d77',
            'dailyTrainTicketId': ticket_id, 'imageCodeToken': key, 'imageCode': 'test',
            'tickets': [{'passengerId': str(930000000000000000 + member), 'passengerName': 'strict%d' % member,
                         'seatTypeCode': '2'}]}


def provision_permits(date, ticket_id):
    # Provision before any requests on this fixture. Use the actual committed stock for the tested itinerary.
    count = int(db.sql(db.BUSINESS, "SELECT edz FROM daily_train_ticket WHERE id=%d" % int(ticket_id)))
    route = order_input(date, ticket_id, 1)
    itinerary = '\n'.join(route[field] for field in ('date', 'trainCode', 'start', 'end'))
    pool = 'orders:permit:stock:%s:2:%s' % (ticket_id, hashlib.sha256(itinerary.encode()).hexdigest())
    result = redis('SET', pool, str(count), 'EX', '86400', 'NX')
    assert result.strip() == 'OK', 'Permit pool was already initialized'
    return pool


def pre_sell(date, ticket_id, token):
    endpoint = 'http://127.0.0.1:18002/business/confirm-order/requests'
    order_ids = []
    first_input = None
    for expected in ('S', 'E'):
        payload = order_input(date, ticket_id, 1)
        redis('SET', payload['imageCodeToken'], 'test', 'EX', '7200')
        ack = db.request(endpoint, payload, token)['content']
        request_id = ack['requestId']
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = db.sql(db.BUSINESS, "SELECT o.id,o.status FROM queued_order_request r JOIN confirm_order o "
                           "ON o.id=r.order_id WHERE r.request_id='%s'" % request_id)
            if state.endswith('\t' + expected):
                order_ids.append(state.split('\t', 1)[0])
                break
            time.sleep(.2)
        else:
            raise RuntimeError('Could not prepare a sold-out fixture')
        if first_input is None:
            first_input = (payload, request_id)
    original, request_id = first_input
    # An already committed request must still receive its original queue acknowledgement.
    replay = db.request(endpoint, original, token)['content']
    assert replay['status'] == 'QUEUED' and replay['requestId'] == request_id
    return order_ids


def plan_and_inputs(directory, dates, users, rounds, ingress=False, queued=False, rate=None, steps=(), step_counts=()):
    plan = ET.parse(ROOT / 'load-tests/concurrent-orders.jmx')
    correlate = ingress and queued
    # A global CSV and the per-iteration barrier keep all users on the same fresh-date round.
    for prop in plan.iter('stringProp'):
        if prop.get('name') == 'variableNames':
            prop.text = ('token,payload,round,step,arrival_ms' if steps else 'token,payload,round')
            if correlate:
                prop.text += ',bench_id'
        if prop.get('name') == 'LoopController.loops': prop.text = str(rounds)
        if prop.get('name') == 'HTTPSampler.domain': prop.text = 'business'
        if prop.get('name') == 'HTTPSampler.port': prop.text = '8002'
        if prop.get('name') == 'timeoutInMs': prop.text = '60000'
        if queued and prop.get('name') == 'HTTPSampler.path':
            prop.text = '/business/confirm-order/requests'
    if ingress:
        # Paced workers reuse threads, so use the input row ID for queued requests.
        headers = plan.find('.//HeaderManager/collectionProp')
        header = ET.SubElement(headers, 'elementProp', name='X-Bench-Request', elementType='Header')
        ET.SubElement(header, 'stringProp', name='Header.name').text = 'X-Bench-Request'
        ET.SubElement(header, 'stringProp', name='Header.value').text = '${bench_id}' if correlate else directory.name + '-${__threadNum}'
    if rate or steps:
        # Pace a shared thread group instead of releasing a simultaneous burst. CSV EOF ends the test.
        group = plan.find('.//ThreadGroup')
        group.find('.//stringProp[@name="LoopController.loops"]').text = '-1'
        group.find('./stringProp[@name="ThreadGroup.num_threads"]').text = str(min(100, len(users)))
        tree = next(tree for tree in plan.iter('hashTree') if tree.find('SyncTimer') is not None)
        index = list(tree).index(tree.find('SyncTimer'))
        tree.remove(tree[index])
        if steps:
            # One monotonic clock across all workers and phases, with no drain between rates.
            timer = ET.Element('JSR223Timer', guiclass='TestBeanGUI', testclass='JSR223Timer',
                               testname='Staircase arrival schedule', enabled='true')
            ET.SubElement(timer, 'stringProp', name='scriptLanguage').text = 'groovy'
            ET.SubElement(timer, 'stringProp', name='cacheKey').text = 'true'
            ET.SubElement(timer, 'stringProp', name='script').text = """
                props.putIfAbsent('xin.staircase.origin', System.nanoTime())
                long elapsed = (System.nanoTime() - (long) props.get('xin.staircase.origin')) / 1000000L
                return Math.max(0L, Long.parseLong(vars.get('arrival_ms')) - elapsed)
            """
        else:
            timer = ET.Element('ConstantThroughputTimer', guiclass='TestBeanGUI', testclass='ConstantThroughputTimer',
                               testname='Paced arrivals', enabled='true')
            throughput = ET.SubElement(timer, 'doubleProp')
            ET.SubElement(throughput, 'name').text = 'throughput'
            ET.SubElement(throughput, 'value').text = str(rate * 60.0)
            ET.SubElement(throughput, 'savedValue').text = '0.0'
            ET.SubElement(timer, 'intProp', name='calcMode').text = '4'
        tree.insert(index, timer)
    for sampler in plan.iter('HTTPSamplerProxy'):
        sampler.set('testname', 'step-${step}' if steps else 'round-${round}')
    plan.write(directory / 'plan.jmx', encoding='UTF-8', xml_declaration=True)
    with (directory / 'users.csv').open('w') as file:
        os.chmod(directory / 'users.csv', 0o600)
        writer = csv.writer(file)
        for number, fixture in enumerate(dates, 1):
            commands = []
            offset_ms = 0
            scheduled = []
            for step, step_rate in enumerate(steps or [None], 1):
                count = step_counts[step - 1] if steps else len(users)
                # Independent captcha/request IDs let the same real user pool cover each full plateau.
                scheduled.extend((index % len(users) + 1, users[index % len(users)], step,
                                  round(offset_ms + index * 1000 / step_rate) if step_rate else 0)
                                 for index in range(count))
                if step_rate:
                    offset_ms += count * 1000 / step_rate
            for sequence, (member, user, step, arrival_ms) in enumerate(scheduled, 1):
                payload = order_input(fixture['date'], fixture['ticket_id'], member)
                row = (user['token'], json.dumps(payload, ensure_ascii=False, separators=(',', ':')), number)
                if steps:
                    row += (step, arrival_ms)
                if correlate:
                    row += (f'{directory.name}-{sequence}',)
                writer.writerow(row)
                commands.append('SET %s test EX 7200\r\n' % payload['imageCodeToken'])
            redis('--pipe', commands=''.join(commands))


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def samples(path):
    groups = defaultdict(list)
    # Stream the 200,000-sample file without retaining XML response trees or credentials.
    for event, sample in ET.iterparse(path, events=('end',)):
        if sample.tag not in ('httpSample', 'sample'): continue
        body = sample.findtext('responseData', '')
        order = None
        try:
            parsed = json.loads(body)
            if sample.get('rc') == '202' and parsed.get('success') and parsed['content'].get('status') == 'QUEUED':
                category, order = 'queued', parsed['content']['requestId']
            elif sample.get('rc') == '409' and not parsed.get('success') and parsed['content'].get('status') == 'SOLD_OUT':
                category, order = 'sold_out', parsed['content']['requestId']
            elif sample.get('rc') == '409' and not parsed.get('success') and parsed['content'].get('status') == 'ADMISSION_BUSY':
                category, order = 'admission_busy', parsed['content']['requestId']
            elif parsed.get('success') and parsed.get('content'):
                category, order = 'accepted', str(parsed['content'])
            elif parsed.get('success') is False and parsed.get('message') == '\u5f53\u524d\u62a2\u7968\u4eba\u6570\u8fc7\u591a\uff0c\u8bf75\u79d2\u540e\u91cd\u8bd5':
                category = 'business_rejected'
            else: category = 'unexpected_business_response'
        except (ValueError, AttributeError): category = 'unclassified'
        if sample.get('s') != 'true' and category not in ('sold_out', 'admission_busy'):
            category = 'http_or_transport_error'
        groups[sample.get('lb')].append({'category': category, 'id': order, 'start': int(sample.get('ts')), 'elapsed': int(sample.get('t'))})
        sample.clear()
    return groups


def audit(fixture, requests, args):
    date = fixture['date']
    accepted = [r['id'] for r in requests if r['category'] == 'accepted']
    counts = dict(Counter(r['category'] for r in requests))
    queued = getattr(args, 'queued', False)
    outcomes = queue_outcomes(requests) if queued else {}
    if queued:
        accepted = [order for status, order in outcomes.values() if status == 'ACCEPTED']
        accepted.extend(fixture.get('pre_sold_order_ids', ()))
    allowed = ('accepted', 'business_rejected')
    if queued:
        allowed = ('queued', 'sold_out', 'admission_busy') if args.scenario == 'last-seat' else ('queued',)
    states = dict((status, int(count)) for status, count in (line.split('\t') for line in db.sql(db.BUSINESS,
                  "SELECT status,COUNT(*) FROM confirm_order WHERE date='%s' AND train_code='G1001' GROUP BY status" % date).splitlines()))
    consistency = db.verify_data(date, accepted)
    tickets = int(db.sql(db.MEMBER, "SELECT COUNT(*) FROM ticket WHERE train_date='%s' AND train_code='G1001'" % date))
    outbox = int(db.sql(db.BUSINESS, "SELECT COUNT(*) FROM ticket_outbox b JOIN confirm_order o ON o.id=b.order_id WHERE o.date='%s' AND (b.delivery_state<>'SENT' OR b.sent_at IS NULL)" % date))
    unsent = int(db.sql(db.BUSINESS, "SELECT COUNT(*) FROM order_acceptance a JOIN confirm_order o ON o.id=a.order_id WHERE o.date='%s' AND a.sent_at IS NULL" % date))
    retry_failures = int(db.sql(db.BUSINESS, "SELECT COUNT(*) FROM order_retry r JOIN confirm_order o ON o.id=r.order_id WHERE o.date='%s'" % date))
    durations = [r['elapsed'] for r in requests]
    start = min((r['start'] for r in requests), default=0)
    end = max((r['start'] + r['elapsed'] for r in requests), default=0)
    latencies = [float(value) for value in db.sql(db.BUSINESS, "SELECT TIMESTAMPDIFF(MICROSECOND,create_time,update_time)/1000 FROM confirm_order WHERE date='%s' AND status='S'" % date).splitlines()]
    window = float(db.sql(db.BUSINESS, "SELECT COALESCE(TIMESTAMPDIFF(MICROSECOND,MIN(create_time),MAX(update_time))/1000000,0) FROM confirm_order WHERE date='%s' AND status='S'" % date))
    checks = {'exact_request_count': len(requests) == args.threads,
              'no_unexpected_or_transport_errors': all(c in allowed for c in counts),
              'expected_success_count': states.get('S', 0) == fixture['seats'],
              'exact_issued_ticket_count': tickets == fixture['seats'],
              'no_pending_ticket_deliveries': outbox == 0,
              'all_acceptance_events_sent': unsent == 0,
              'no_processing_failures': retry_failures == 0,
              'no_failed_or_unfinished_orders': all(s in ('S', 'E') for s in states),
              'nonnegative_completion_latency': all(x >= 0 for x in latencies), **consistency}
    if queued:
        conflicts = [sample['id'] for sample in requests if sample['category'] in ('sold_out', 'admission_busy')]
        checks['every_request_acknowledged_or_rejected'] = counts.get('queued', 0) + len(conflicts) == args.threads
        rejected_in_db = queue_outcomes([{'id': key, 'category': 'queued'} for key in conflicts])
        checks['distinct_requests_and_admission_results'] = (len(outcomes) + len(set(conflicts)) == args.threads
                                                              and not rejected_in_db)
        if fixture.get('pre_sold_order_ids'):
            checks['all_requests_short_circuited'] = len(conflicts) == args.threads
        if fixture.get('permit_pool'):
            checks['exactly_one_request_enqueued'] = counts.get('queued', 0) == 1
        checks['every_receipt_has_a_terminal_admission_outcome'] = all(
            (status == 'ACCEPTED' and order.isdigit()) or (status == 'REJECTED' and order == 'NULL')
            for status, order in outcomes.values())
    if args.scenario == 'full-chain':
        checks['every_request_accepted'] = len(accepted) == args.threads
        checks['every_order_issued'] = states == {'S': args.threads}
    return {**fixture, 'samples': len(requests), 'responses': counts, 'orders': states, 'tickets': tickets,
            'queue_outcomes': dict(Counter(status for status, _ in outcomes.values())),
            'core_processing_orders': sum(states.values()), 'checks': checks, 'passed': all(checks.values()),
            'request_window_seconds': (end - start) / 1000, 'start_spread_ms': max((r['start'] for r in requests), default=0) - start,
            'request_mean_ms': sum(durations) / len(durations) if durations else None,
            'request_p95_ms': percentile(durations, .95), 'request_p99_ms': percentile(durations, .99),
            'completion_p95_ms': percentile(latencies, .95), 'completion_p99_ms': percentile(latencies, .99),
            'completion_window_seconds': window, 'final_ticket_tps': len(latencies) / window if window else None}


def queue_outcomes(requests):
    request_ids = {sample['id'] for sample in requests if sample['category'] == 'queued'}
    if not request_ids:
        return {}
    # Receipts use the broker request ID and map it to the order ID only after the admission commit.
    assert all(re.fullmatch('[0-9a-f]{64}', request_id) for request_id in request_ids)
    # Bound SQL and optimizer memory for long runs while matching receipts by exact HTTP acknowledgement ID.
    ordered = sorted(request_ids)
    outcomes = {}
    for start in range(0, len(ordered), 4000):
        ids = ','.join("'%s'" % request_id for request_id in ordered[start:start + 4000])
        result = db.sql(db.BUSINESS, 'SELECT request_id,status,order_id FROM queued_order_request WHERE request_id IN (' + ids + ')')
        outcomes.update((request_id, (status, order)) for request_id, status, order
                        in (row.split('\t') for row in result.splitlines()))
    return outcomes


def vm_memory():
    # /proc exposes the Docker VM budget, which is smaller than the physical Mac's RAM.
    result = subprocess.run(['docker', 'exec', 'xin-reliability-linux-business-1', 'cat', '/proc/meminfo'], capture_output=True, text=True, check=True)
    return {line.split(':')[0]: int(line.split()[1]) for line in result.stdout.splitlines()
            if line.split(':')[0] in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree')}


def monitor(directory, name, stopped, memory_floor_mb):
    with (directory / 'resources.jsonl').open('w') as output:
        while not stopped.is_set():
            command = ['docker', 'stats', '--no-stream', '--format', '{{json .}}',
                       'xin-reliability-linux-business-1', 'xin-reliability-linux-member-1',
                       'xin-reliability-linux-broker-1', 'xin-reliability-linux-namesrv-1', 'mysql']
            result = subprocess.run(command, capture_output=True, text=True)
            # The --rm load generator disappears before asynchronous issuance finishes.
            # Sample it separately so its removal cannot discard the application samples.
            generator = subprocess.run(['docker', 'stats', '--no-stream', '--format', '{{json .}}', name], capture_output=True, text=True)
            memory = vm_memory()
            output.write(json.dumps({'at': dt.datetime.now(dt.timezone.utc).isoformat(), 'vm_memory_kb': memory,
                                     'stats': result.stdout.splitlines() + generator.stdout.splitlines(),
                                     'service_sampler_exit_code': result.returncode}) + '\n')
            output.flush()
            if memory['MemAvailable'] < memory_floor_mb * 1024 and generator.returncode == 0:
                # Fail the run before shared dependencies are put at risk; never count a shortened run as a pass.
                save(directory / 'resource-abort.json', {'reason': 'Docker VM memory reserve exhausted', 'vm_memory_kb': memory})
                subprocess.run(['docker', 'exec', name, '/bin/sh', '/jmeter/bin/stoptest.sh'], capture_output=True, text=True)
                return
            stopped.wait(5)


def monitor_backlog(directory, date, stopped):
    with (directory / 'backlog.jsonl').open('w') as out:
        while not stopped.is_set():
            # Read all downstream stages in one SQL snapshot; a request moves from I/P to W to terminal.
            raw = db.sql(db.BUSINESS, "SELECT status,COUNT(*) FROM confirm_order WHERE date='%s' "
                         "AND train_code='G1001' GROUP BY status" % date)
            states = {state: int(count) for state, count in (row.split('\t') for row in raw.splitlines())}
            out.write(json.dumps({'epoch_ms': time.time_ns() // 1_000_000, 'states': states}) + '\n')
            out.flush()
            stopped.wait(1)


def queue_timing(directory, requests, date, steps=(), cohorts=None):
    # Reconstruct trends from HTTP ACKs and persisted timestamps. An HTTP response can arrive after its DB commit.
    acks = sorted(row['start'] + row['elapsed'] for row in requests if row['category'] == 'queued')
    raw = db.sql(db.BUSINESS, "SET time_zone='+08:00'; SELECT q.request_id,ROUND(UNIX_TIMESTAMP(q.completed_at)*1000),"
                 " IF(o.status='S',ROUND(UNIX_TIMESTAMP(o.update_time)*1000),NULL) FROM queued_order_request q "
                 "JOIN confirm_order o ON o.id=q.order_id WHERE o.date='%s' AND o.train_code='G1001'" % date)
    pairs = {request_id: (int(start), None if end == 'NULL' else int(end))
             for request_id, start, end in (row.split('\t') for row in raw.splitlines())}
    starts = {row['id']: row['start'] for row in requests if row['category'] == 'queued'}
    admitted = sorted(start for start, _ in pairs.values())
    issued = sorted(end for _, end in pairs.values() if end is not None)
    if not acks or not admitted:
        return {}
    first = min(row['start'] for row in requests)
    observed_end = max(acks[-1], admitted[-1], issued[-1] if issued else 0)
    timeline = []
    for tick in range(first, observed_end + 1000, 1000):
        counts = [bisect_right(values, tick) for values in (acks, admitted, issued)]
        timeline.append({'epoch_ms': tick, 'elapsed_seconds': (tick-first)/1000,
                         'queued': counts[0], 'admitted': counts[1], 'issued': counts[2],
                         'acked_without_admission': max(0, counts[0]-counts[1]),
                         'admitted_without_ticket': counts[1]-counts[2]})
    save(directory / 'queue-timeline.json', timeline)
    if steps:
        boundaries = [min(row['start'] for row in cohorts['step-%d' % index]) for index in range(1, len(steps) + 1)]
        boundaries.append(max(row['start'] for row in requests) + 1)
        stages = []
        for index, target in enumerate(steps):
            begin, end = boundaries[index:index + 2]
            cohort = cohorts['step-%d' % (index + 1)]
            # Output rates are counted in each wall-time window; latency follows each submitted request to its own result.
            counts = [bisect_right(values, end - 1) - bisect_right(values, begin - 1)
                      for values in (acks, admitted, issued)]
            at_end = [bisect_right(values, end - 1) for values in (acks, admitted, issued)]
            # Track the latter half separately so a short initial catch-up does not hide sustained growth.
            mid = (begin + end) // 2
            at_mid = [bisect_right(values, mid - 1) for values in (acks, admitted, issued)]
            half_p99 = [percentile([pairs[row['id']][1] - row['start'] for row in cohort
                                    if row['id'] in pairs and pairs[row['id']][1] is not None
                                    and lo <= row['start'] < hi], .99)
                        for lo, hi in ((begin, mid), (mid, end))]
            stages.append({'target_rps': target, 'samples': len(cohort), 'duration_seconds': (end-begin)/1000,
                           'submit_per_second': len(cohort)*1000/max(1, end-begin),
                           'ack_per_second': counts[0]*1000/max(1, end-begin),
                           'admission_per_second': counts[1]*1000/max(1, end-begin),
                           'ticket_per_second': counts[2]*1000/max(1, end-begin),
                           'http_p99_ms': percentile([row['elapsed'] for row in cohort], .99),
                           'submit_to_admission_p99_ms': percentile([pairs[row['id']][0] - row['start']
                                                                   for row in cohort if row['id'] in pairs], .99),
                           'submit_to_ticket_p99_ms': percentile([pairs[row['id']][1] - row['start']
                                                                 for row in cohort if row['id'] in pairs
                                                                 and pairs[row['id']][1] is not None], .99),
                           'acked_without_admission_end': max(0, at_end[0]-at_end[1]),
                           'admitted_without_ticket_end': at_end[1]-at_end[2],
                           'acked_without_admission_second_half_growth': max(0, at_end[0]-at_end[1])
                                                                       - max(0, at_mid[0]-at_mid[1]),
                           'admitted_without_ticket_second_half_growth': (at_end[1]-at_end[2])-(at_mid[1]-at_mid[2]),
                           'first_and_second_half_submit_to_ticket_p99_ms': half_p99})
        save(directory / 'staircase.json', stages)
    return {'input_start_span_seconds': (max(row['start'] for row in requests)-first)/1000,
            'admitted': len(admitted), 'issued': len(issued),
            'admission_window_seconds': (admitted[-1]-admitted[0])/1000,
            'admission_per_second': len(admitted)*1000/max(1,admitted[-1]-admitted[0]),
            'submit_to_admission_p99_ms': percentile([start - starts[key] for key, (start, _) in pairs.items() if key in starts], .99),
            'submit_to_ticket_p99_ms': percentile([end - starts[key] for key, (_, end) in pairs.items()
                                                   if key in starts and end is not None], .99),
            'peak_acked_without_admission_sampled': max(row['acked_without_admission'] for row in timeline),
            'peak_admitted_without_ticket_sampled': max(row['admitted_without_ticket'] for row in timeline),
            'last_ack_to_last_ticket_seconds': (issued[-1]-acks[-1])/1000 if issued else None,
            'final': timeline[-1]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--scenario', choices=('last-seat', 'full-chain'), required=True)
    parser.add_argument('--threads', type=int, default=2000)
    parser.add_argument('--rounds', type=int, default=1)
    parser.add_argument('--start-date', required=True)
    parser.add_argument('--completion-timeout', type=int, default=600)
    parser.add_argument('--memory-floor-mb', type=int, default=384)
    parser.add_argument('--admission-metrics', action='store_true', help='Record Hikari gauges and SQL counters around the burst')
    parser.add_argument('--issuance-metrics', action='store_true', help='Sample both pools and MySQL during the issuance staircase')
    parser.add_argument('--admission-jfr', action='store_true', help='Record stages from an admission-profile-enabled Business JVM')
    parser.add_argument('--member-jfr', action='store_true', help='Record Member ticket receipt and write phases')
    parser.add_argument('--ingress', action='store_true', help='Correlate a single burst with the isolated Tomcat access log')
    parser.add_argument('--transport-metrics', action='store_true', help='Record TCP listener counter deltas and JMeter connect timings')
    parser.add_argument('--queued', action='store_true', help='Run the durable HTTP 202 ingress and verify final admission receipts')
    parser.add_argument('--pre-sell', action='store_true', help='Sell the last seat and warm its hint before timing conflicts')
    parser.add_argument('--admission-permits', action='store_true', help='Provision Redis permits from last-seat fixture stock')
    pacing = parser.add_mutually_exclusive_group()
    pacing.add_argument('--rate', type=float, help='Target paced JMeter requests per second')
    pacing.add_argument('--steps', type=float, nargs='+', default=(),
                        help='Consecutive rates on the same train, with --threads requests at each rate')
    parser.add_argument('--step-seconds', type=int, help='Schedule this many seconds at each --steps rate using the same users')
    args = parser.parse_args()
    require_credentials('MYSQL_PWD', 'REDIS_PASSWORD')
    assert 1 <= args.threads <= 2000 and 1 <= args.rounds <= 100
    assert args.scenario != 'full-chain' or args.rounds == 1
    assert not args.ingress or args.rounds == 1
    assert not args.queued or args.rounds == 1
    assert not args.pre_sell or (args.queued and args.scenario == 'last-seat')
    assert not args.admission_permits or (args.queued and args.scenario == 'last-seat' and not args.pre_sell)
    assert args.rate is None or (args.queued and args.rate > 0)
    assert not args.steps or (args.queued and args.scenario == 'full-chain'
                              and all(math.isfinite(rate) and rate > 0 for rate in args.steps))
    assert args.step_seconds is None or (args.steps and args.step_seconds > 0)
    step_counts = [math.ceil(rate * args.step_seconds) if args.step_seconds else args.threads for rate in args.steps]
    request_count = sum(step_counts) if args.steps else args.threads
    first_date = dt.date.fromisoformat(args.start_date)
    # Store fresh evidence beside archived runs while keeping scripts at the top level.
    directory = new_result_directory('strict-' + args.scenario + '-' + args.start_date + '-' + uuid.uuid4().hex[:6])
    name = 'xin-strict-jmeter-' + uuid.uuid4().hex[:8]
    manifest = {'scenario': args.scenario, 'threads': args.threads, 'rounds': args.rounds,
                'started_at': dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(),
                'completed': False, 'passed': False, 'fixtures': [], 'results': [], 'artifact_sha256': {}, 'queued': args.queued}
    if args.steps:
        manifest['steps_target_rps'] = args.steps
        manifest['total_requests'] = request_count
        manifest['step_request_counts'] = step_counts
        manifest['step_target_seconds'] = args.step_seconds
    print(directory, flush=True)
    stopped = threading.Event()
    watcher = None
    backlog = None
    recording = ExitStack()
    try:
        manifest['vm_memory_before_kb'] = vm_memory()
        if manifest['vm_memory_before_kb']['MemAvailable'] < 1536 * 1024:
            raise RuntimeError('Docker VM needs at least 1536 MiB available before starting the load generator')
        manifest['harness_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        for service in ('business', 'member'):
            digest = subprocess.check_output(['docker', 'exec', 'xin-reliability-linux-' + service + '-1', 'sha256sum', '/app/' + service + '.jar'], text=True).split()[0]
            manifest['artifact_sha256'][service] = digest
        users = identities(args.threads)
        assert len({user['id'] for user in users}) == args.threads, 'Distinct real member IDs required'
        for offset in range(args.rounds):
            date = (first_date + dt.timedelta(days=offset)).isoformat()
            count = 1 if args.scenario == 'last-seat' else request_count
            ticket = fixtures(date, count, users[0]['token'])
            manifest['fixtures'].append({'round': offset + 1, 'date': date, 'seats': count, 'ticket_id': ticket})
            if args.pre_sell:
                manifest['fixtures'][-1]['pre_sold_order_ids'] = pre_sell(date, ticket, users[0]['token'])
            if args.admission_permits:
                manifest['fixtures'][-1]['permit_pool'] = provision_permits(date, ticket)
            save(directory / 'manifest.json', manifest)
            if offset % 10 == 0: print('Prepared round %d/%d' % (offset + 1, args.rounds), flush=True)
        plan_and_inputs(directory, manifest['fixtures'], users, args.rounds, args.ingress, args.queued,
                        args.rate, args.steps, step_counts)
        command = ['docker', 'run', '--rm', '--name', name, '--network', 'xin-reliability-linux', '--memory', '1536m', '--pids-limit', '4096',
                   '-v', f'{JMETER_HOME}:/jmeter:ro',
                   '-v', str(directory) + ':' + str(directory), '-e', 'HEAP=-Xms128m -Xmx512m -Xss256k',
                   '--entrypoint', '/bin/sh', 'neo4j:5.26.0', '/jmeter/bin/jmeter', '-n', '-t', str(directory / 'plan.jmx'),
                   '-Jthreads=%d' % args.threads, '-Jinput=' + str(directory / 'users.csv'),
                   '-l', str(directory / 'samples.jtl'), '-j', str(directory / 'jmeter.log'),
                   '-Jjmeter.save.saveservice.output_format=xml', '-Jjmeter.save.saveservice.response_data=true']
        if args.ingress and args.queued:
            command.append('-Jsample_variables=bench_id')
        manifest['measured_command'] = command
        save(directory / 'manifest.json', manifest)
        watcher = threading.Thread(target=monitor, args=(directory, name, stopped, args.memory_floor_mb), daemon=True)
        watcher.start()
        if args.queued:
            manifest['target_arrival_rps'] = args.rate
            backlog = threading.Thread(target=monitor_backlog, args=(directory, args.start_date, stopped), daemon=True)
            backlog.start()
        started = time.monotonic()
        print('Starting synchronized JMeter requests', flush=True)
        metrics = (admission_metrics.measure_issuance(db, directory) if args.issuance_metrics
                   else admission_metrics.measure(db, directory) if args.admission_metrics else nullcontext())
        if args.admission_jfr:
            recording.enter_context(admission_metrics.record_admission(directory))
        if args.member_jfr:
            recording.enter_context(admission_metrics.record_admission(directory, member=True))
        with metrics, (directory / 'console.log').open('w') as output:
            # Scope listener counters to the measured HTTP burst, outside fixture preparation and MQ drain.
            tcp_before = transport_metrics.snapshot(admission_metrics.CONTAINER) if args.transport_metrics else None
            outcome = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT)
            if tcp_before is not None:
                tcp_after = transport_metrics.snapshot(admission_metrics.CONTAINER)
                save(directory / 'transport.json', {
                    'tcp_before': tcp_before, 'tcp_after': tcp_after,
                    'tcp_delta': transport_metrics.difference(tcp_before, tcp_after),
                    'http': transport_metrics.summarize(directory / 'samples.jtl'),
                })
        manifest['jmeter_exit_code'] = outcome.returncode
        if args.ingress:
            # Tomcat flushes in the background. Keep partial evidence if any request failed before reaching it.
            deadline = time.monotonic() + 15
            while True:
                access = subprocess.check_output(['docker', 'exec', admission_metrics.CONTAINER, 'cat',
                                                  '/tmp/xin-ingress/access_log.log'], text=True)
                lines = [line for line in access.splitlines() if line.startswith(directory.name + '-')]
                if len(lines) >= request_count or time.monotonic() >= deadline:
                    break
                time.sleep(1)
            (directory / 'tomcat-access.log').write_text('\n'.join(lines) + '\n')
            manifest['ingress_log_rows'] = len(lines)
        # Acceptance is not completion: wait for both durable event streams to drain.
        groups = samples(directory / 'samples.jtl')
        cohorts = {}
        if args.steps:
            for index in range(1, len(args.steps) + 1):
                label = 'step-%d' % index
                cohorts[label] = groups.pop(label, [])
            groups['round-1'] = [sample for cohort in cohorts.values() for sample in cohort]
            args.threads = request_count
        queued_samples = [sample for rows in groups.values() for sample in rows if sample['category'] == 'queued'] if args.queued else []
        date_list = ','.join("'%s'" % f['date'] for f in manifest['fixtures'])
        deadline, last_notice = time.monotonic() + args.completion_timeout, 0
        while True:
            states = db.sql(db.BUSINESS, 'SELECT status,COUNT(*) FROM confirm_order WHERE date IN (' + date_list + ') GROUP BY status')
            pending = int(db.sql(db.BUSINESS, "SELECT COUNT(*) FROM confirm_order WHERE date IN (" + date_list + ") AND status IN ('I','P','W')"))
            events = int(db.sql(db.BUSINESS, 'SELECT COUNT(*) FROM order_acceptance a JOIN confirm_order o ON o.id=a.order_id WHERE o.date IN (' + date_list + ') AND a.sent_at IS NULL'))
            if time.monotonic() - last_notice >= 15:
                print(json.dumps({'states': states, 'pending': pending, 'unsent_acceptance': events}), flush=True)
                last_notice = time.monotonic()
            if (not pending and not events and (not queued_samples or len(queue_outcomes(queued_samples)) == len(queued_samples))) or time.monotonic() >= deadline: break
            time.sleep(2)
        recording.close()
        manifest['elapsed_seconds'] = time.monotonic() - started
        for fixture in manifest['fixtures']:
            result = audit(fixture, groups.pop('round-%d' % fixture['round'], []), args)
            manifest['results'].append(result)
            save(directory / 'manifest.json', manifest)
            print(json.dumps(result, ensure_ascii=False), flush=True)
        manifest['unexpected_sample_labels'] = list(groups)
        if args.queued and args.scenario == 'full-chain':
            manifest['queue_timing'] = queue_timing(directory, queued_samples, args.start_date,
                                                   args.steps if all(cohorts.values()) else (), cohorts)
        manifest['completed'] = True
        manifest['passed'] = (outcome.returncode == 0 and not groups and not (directory / 'resource-abort.json').exists()
                              and all(len(cohort) == expected for cohort, expected in zip(cohorts.values(), step_counts))
                              and all(r['passed'] for r in manifest['results']))
        manifest['input_sha256'] = hashlib.sha256((directory / 'users.csv').read_bytes()).hexdigest()
        if not manifest['passed']: raise RuntimeError('Strict acceptance failed; retained original JTL and database evidence')
    except Exception as error:
        manifest['error'] = str(error)
        raise
    finally:
        stopped.set()
        if watcher: watcher.join(timeout=15)
        if backlog: backlog.join(timeout=10)
        try:
            recording.close()
        except subprocess.SubprocessError as error:
            manifest['recording_error'] = str(error)
        # Even a database outage must leave classified HTTP evidence rather than only a polling traceback.
        if (directory / 'samples.jtl').exists():
            try:
                raw = samples(directory / 'samples.jtl')
                manifest['http_summary'] = {label: dict(Counter(r['category'] for r in rows)) for label, rows in raw.items()}
            except ET.ParseError as error:
                manifest['raw_jtl_parse_error'] = str(error)
        manifest['finished_at'] = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat()
        save(directory / 'manifest.json', manifest)
        print('Evidence: ' + str(directory), flush=True)


if __name__ == '__main__':
    main()
