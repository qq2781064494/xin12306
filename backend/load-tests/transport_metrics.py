"""Measure HTTP bursts and TCP listener counters in the Business network namespace."""
import math
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter


COUNTERS = ('ListenOverflows', 'ListenDrops', 'TCPReqQFullDoCookies', 'TCPReqQFullDrop',
            'SyncookiesSent', 'TCPSynRetrans', 'TCPTimeouts')


def snapshot(container):
    # These counters are namespace-wide and count kernel events, including repeated attempts.
    lines = subprocess.check_output(['docker', 'exec', container, 'cat', '/proc/net/netstat'], text=True).splitlines()
    fields = [line.split()[1:] for line in lines if line.startswith('TcpExt:')]
    header, values = fields
    counts = dict(zip(header, map(int, values), strict=True))
    return {name: counts[name] for name in COUNTERS}


def difference(before, after):
    return {name: after[name] - value for name, value in before.items()}


def summarize(path):
    starts, ends, duration, connect, first_byte = [], [], [], [], []
    responses = Counter()
    for _, sample in ET.iterparse(path, events=('end',)):
        if sample.tag not in ('httpSample', 'sample'):
            continue
        starts.append(int(sample.get('ts')))
        duration.append(int(sample.get('t')))
        connect.append(int(sample.get('ct')))
        first_byte.append(int(sample.get('lt')))
        ends.append(starts[-1] + duration[-1])
        responses[sample.get('rc')] += 1
        sample.clear()
    if not starts:
        return {'samples': 0, 'responses': {}}

    def quantiles(values):
        ordered = sorted(values)
        return {f'p{p}': ordered[math.ceil(len(values) * p / 100) - 1] for p in (50, 95, 99, 100)}

    # Keep the same denominator as the last-seat reports, including HTTP 409 responses.
    window = max(ends) - min(starts)
    return {'samples': len(starts), 'responses': dict(responses), 'window_ms': window,
            'start_spread_ms': max(starts) - min(starts), 'http_qps': len(starts) * 1000 / max(1, window),
            'http_ms': quantiles(duration), 'connect_ms': quantiles(connect), 'first_byte_ms': quantiles(first_byte),
            'connect_over_1000ms': sum(t > 1000 for t in connect)}
