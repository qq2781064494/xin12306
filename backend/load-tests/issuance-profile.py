"""Summarize issuance stages and sampled queue states from a strict staircase run."""
import argparse
import datetime as dt
import json
import math
import subprocess
from collections import defaultdict
from pathlib import Path

from load_test_paths import resolve_result_directory

parser = argparse.ArgumentParser()
parser.add_argument('directory', type=Path)
parser.add_argument('--jfr', default='jfr', help='Path to the JDK jfr command')
args = parser.parse_args()
# Keep historical batch names usable independently of the caller's working directory.
directory = resolve_result_directory(args.directory)


def epoch(value):
    return dt.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp() * 1000


def peak(values):
    return max(values, default=0)


def summarize(begin, end, events, backlog):
    groups = defaultdict(list)
    for event in events:
        if begin <= epoch(event['startTime']) < end:
            groups[event['phase']].append(event)
    states = [row['states'] for row in backlog if begin <= row['epoch_ms'] < end]
    stages = {}
    for phase, samples in sorted(groups.items()):
        durations = sorted(float(event['nanos'][2:-1]) * 1000 for event in samples)
        stages[phase] = {'calls': len(samples), 'items': sum(event.get('count', 1) for event in samples),
                         'mean_ms': sum(durations) / len(durations), 'p99_ms': durations[math.ceil(.99 * len(durations)) - 1]}
    return {'peak_waiting_for_seat': peak(row.get('I', 0) + row.get('P', 0) for row in states),
            'peak_waiting_for_ticket': peak(row.get('W', 0) for row in states), 'stages': stages}


def pool_by_role(begin, end, events):
    roles = {}
    for event in events:
        name = (event.get('eventThread') or {}).get('javaName') or ''
        role = next((role for prefix, role in (
            ('ConsumeMessageThread_xin-queued-admission', 'queue_consumer'),
            ('order-seat-', 'seat_worker'),
            ('order-ticket-dispatch-', 'scheduler'),
            ('order-ticket-', 'ticket_worker'),
            ('scheduling-', 'scheduler'),
        ) if name.startswith(prefix)), 'other')
        phase = event['phase']
        at = epoch(event['startTime'])
        elapsed = float(event['nanos'][2:-1]) * 1000
        # Hikari records hold at return. Clip the occupied interval at both window boundaries.
        overlap = max(0, min(end, at) - max(begin, at - elapsed))
        if not overlap and not begin <= at < end:
            continue
        row = roles.setdefault(role, {'connection_ms': 0, 'pool.acquire': [], 'pool.hold': []})
        if phase == 'pool.hold':
            row['connection_ms'] += overlap
        if begin <= at < end:
            row[phase].append(elapsed)
    total = sum(row['connection_ms'] for row in roles.values())
    for row in roles.values():
        row['average_connections'] = row['connection_ms'] / (end - begin)
        row['hold_share'] = row['connection_ms'] / total if total else 0
        for phase in ('pool.acquire', 'pool.hold'):
            samples = sorted(row[phase])
            row[phase] = {'samples': len(samples), 'mean_ms': sum(samples) / len(samples),
                          'p99_ms': samples[math.ceil(.99 * len(samples)) - 1]} if samples else None
    return roles


def database_snapshots(path):
    # Retain only complete snapshots. The last line may be incomplete after interruption.
    snapshots = {}
    snapshot = defaultdict(dict)
    with path.open() as samples:
        for line in samples:
            at, kind, *fields = line.rstrip('\n').split('\t')
            if kind == 'END':
                snapshots[int(at)] = snapshot
                snapshot = defaultdict(dict)
            elif kind == 'SQL':
                schema, digest, calls, elapsed, locks, rows, sql = fields
                snapshot['sql'][schema, digest, sql] = tuple(map(int, (calls, elapsed, locks, rows)))
            elif kind == 'LOCK':
                table, index, count = fields
                snapshot['locks'][f'{table}.{index}'] = int(count)
            else:
                name, *values = fields
                snapshot[kind.lower()][name] = tuple(map(int, values))
    return snapshots


def database_window(begin, end, snapshots, pools):
    # MySQL counters are cumulative. Keep the actual sampling window next to each delta.
    first, last = (min(snapshots, key=lambda stamp: abs(stamp - boundary)) for boundary in (begin, end))
    before, after = snapshots[first], snapshots[last]

    def delta(kind):
        return {key: tuple(new - old for new, old in zip(values, before[kind].get(key, (0,) * len(values))))
                for key, values in after[kind].items()}

    sql = []
    for (schema, digest, statement), (calls, elapsed, locks, rows) in delta('sql').items():
        if calls > 0:
            sql.append({'schema': schema, 'digest': digest, 'statement': statement, 'calls': calls,
                        'mean_ms': elapsed / calls / 1e9, 'total_ms': elapsed / 1e9,
                        'sql_lock_ms': locks / 1e9, 'rows_examined': rows})
    window = [snapshot for at, snapshot in snapshots.items() if first <= at <= last]
    lock_samples = defaultdict(int)
    for entry in window:
        for location, count in entry['locks'].items():
            lock_samples[location] += count
    pool_stats = {}
    for name, samples in pools.items():
        rows = [row for row in samples if begin <= row[0] < end]
        pool_stats[name] = {'samples': len(rows), 'max_active': peak(row[1] for row in rows),
                            'max_waiting': peak(row[4] for row in rows),
                            'samples_waiting': sum(row[4] > 0 for row in rows)}
    return {'window_ms': last - first, 'status_delta': {key: value[0] for key, value in delta('status').items()},
            'status_peak': {key: peak(entry['status'].get(key, (0,))[0] for entry in window)
                            for key in ('Innodb_os_log_pending_fsyncs', 'Innodb_data_pending_fsyncs', 'Threads_running')},
            'files': {name: dict(zip(('reads', 'read_ps', 'writes', 'write_ps', 'misc', 'misc_ps'), values))
                      for name, values in delta('file').items()},
            'lock_wait_samples': lock_samples, 'pools': pool_stats,
            'sql': sorted(sql, key=lambda row: -row['total_ms'])}


events = []
pool_events = []
for file, kind in [('admission.jfr', 'xin.AdmissionTiming'), ('member-issuance.jfr', 'xin.MemberTicketTiming')]:
    raw = subprocess.check_output([args.jfr, 'print', '--json', '--events', kind, str(directory / file)])
    for row in json.loads(raw)['recording']['events']:
        value = row['values']
        phase = value.get('phase') or ''
        if phase.startswith(('seat.', 'ticket.', 'member.ticket.', 'member.receipt.', 'queued.db.')):
            events.append(value)
        elif phase in ('pool.acquire', 'pool.hold'):
            pool_events.append(value)
backlog = [json.loads(line) for line in (directory / 'backlog.jsonl').read_text().splitlines()]
report = {'entire_recording': summarize(0, float('inf'), events, backlog)}
if (directory / 'staircase.json').exists():
    # Use the original sample start of each phase, independent of clock skew and stage completion time.
    import xml.etree.ElementTree as ET
    arrivals = defaultdict(list)
    for _, row in ET.iterparse(directory / 'samples.jtl'):
        if row.tag in ('httpSample', 'sample') and row.get('lb', '').startswith('step-'):
            arrivals[row.get('lb')].append(int(row.get('ts')))
            row.clear()
    rates = json.loads((directory / 'manifest.json').read_text())['steps_target_rps']
    boundaries = [min(arrivals['step-%d' % index]) for index in range(1, len(rates) + 1)]
    boundaries.append(max(max(points) for points in arrivals.values()) + 1)
    report['steps'] = [{'target_rps': rate, **summarize(boundaries[i], boundaries[i + 1], events, backlog),
                        'business_pool_by_role': pool_by_role(boundaries[i], boundaries[i + 1], pool_events)}
                       for i, rate in enumerate(rates)]
    if (directory / 'issuance-sql-samples.tsv').exists():
        snapshots = database_snapshots(directory / 'issuance-sql-samples.tsv')
        pools = {}
        for name in ('business-hikari', 'member-druid'):
            with (directory / f'{name}-pool.csv').open() as samples:
                pools[name] = [list(map(int, line.split(',')[:5])) for line in samples]
        for index, step in enumerate(report['steps']):
            step['database'] = database_window(boundaries[index], boundaries[index + 1], snapshots, pools)
(directory / 'issuance-profile.json').write_text(json.dumps(report, indent=2) + '\n')
