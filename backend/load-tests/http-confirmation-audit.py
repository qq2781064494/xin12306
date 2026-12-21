"""Match a traced JMeter run to broker callbacks and Tomcat response commits."""
import argparse
import datetime as dt
import json
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from load_test_paths import resolve_result_directory


def p99(values):
    return sorted(values)[(len(values) * 99 + 99) // 100 - 1] if values else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--jfr', default='jfr')
    args = parser.parse_args()
    # Recorded batch names remain valid after moving the archive to another checkout.
    directory = resolve_result_directory(args.directory)
    access = {}
    duplicates = 0
    for line in (directory / 'tomcat-access.log').read_text().splitlines():
        key, begin, end, _, status, request_id, commit, connection, length = line.split()
        duplicates += key in access
        access[key] = (int(begin), int(end), int(status), request_id, int(commit), connection, int(length))
    raw = subprocess.check_output([args.jfr, 'print', '--json', '--events', 'xin.OrderHttpConfirmation',
                                   str(directory / 'admission.jfr')])
    events = defaultdict(dict)
    for row in json.loads(raw)['recording']['events']:
        entry = row['values']
        events[entry['requestId']][entry['phase']] = (
            dt.datetime.fromisoformat(entry['startTime']).timestamp() * 1000)

    phases = Counter()
    samples = 0
    errors = []
    no_access = 0
    missing_phases = 0
    http_status = Counter()
    connection_status = Counter()
    earliest = []
    client_wait = []
    broker_wait = []
    write_wait = []
    for _, sample in ET.iterparse(directory / 'samples.jtl'):
        if sample.tag != 'httpSample':
            continue
        samples += 1
        key = sample.get('bench__id')  # JMeter's XML writer escapes underscores in attribute names.
        row = access.get(key)
        if row:
            begin, end, status, request_id, commit, connection, length = row
            trace = events[request_id]
            http_status.update([status])
            connection_status.update([connection])
            phases.update(trace.keys())
            if all(phase in trace for phase in ('publisher.submit', 'broker.send_ok', 'response.result_set',
                                                 'response.async_complete')) and commit >= 0:
                broker_wait.append(trace['broker.send_ok'] - trace['publisher.submit'])
                write_wait.append(begin + commit - trace['broker.send_ok'])
            else:
                missing_phases += 1
            if status == 202 and commit >= 0 and length > 0:
                earliest.append(commit)
                if sample.get('s') == 'true':
                    client_wait.append(int(sample.get('ts')) + int(sample.get('lt')) - begin - commit)
        else:
            no_access += 1
        if sample.get('s') != 'true':
            errors.append({'bench_id': key, 'client': sample.get('rm'), 'elapsed_ms': int(sample.get('t')),
                           'tomcat': row, 'confirmation_phases': events.get(row[3], {}) if row else {}})
        sample.clear()
    report = {'sample_count': samples, 'tomcat_rows': len(access), 'duplicate_tomcat_ids': duplicates,
              'samples_missing_access_log': no_access, 'samples_missing_confirmation_phases': missing_phases,
              'client_errors': errors, 'tomcat_status': http_status, 'tomcat_connection_status': connection_status,
              'phases': phases, 'broker_submit_to_ack_p99_ms': p99(broker_wait),
              'broker_ack_to_tomcat_commit_p99_ms': p99(write_wait), 'tomcat_commit_p99_ms': p99(earliest),
              'tomcat_commit_to_client_first_byte_p99_ms': p99(client_wait)}
    (directory / 'http-confirmation-audit.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    assert samples == len(access) and not (duplicates or errors or no_access or missing_phases)
    assert http_status == {202: samples}


if __name__ == '__main__':
    main()
