"""Stop on the first failed tier; bind every final JMeter result to the running artifact hashes."""
import datetime
import argparse
import json
import subprocess
import sys
import uuid
from pathlib import Path

from load_test_paths import new_result_directory

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--start-date', default='2027-01-23', help='First of six fresh, isolated test dates')
args = parser.parse_args()
start_date = datetime.date.fromisoformat(args.start_date)
# Keep the aggregate report in results; its individual tier logs refer to sibling runs.
directory = new_result_directory('final-tiered-20261202-' + uuid.uuid4().hex[:6])
manifest = {'completed': False, 'tiers': [], 'artifact_sha256': {}}
for service in ('business', 'member'):
    output = subprocess.check_output(['docker', 'exec', 'xin-reliability-linux-' + service + '-1',
                                      'sha256sum', '/app/' + service + '.jar'], text=True)
    manifest['artifact_sha256'][service] = output.split()[0]
try:
    for offset, threads in enumerate((1, 20, 100, 500, 1000, 2000)):
        date = (start_date + datetime.timedelta(days=offset)).isoformat()
        command = [sys.executable, str(root / 'load-tests/run-reliability.py'), '--threads', str(threads),
                   '--date', date, '--runner', 'linux', '--linux-services']
        with (directory / ('tier-%d.log' % threads)).open('w') as log:
            result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT)
        lines = (directory / ('tier-%d.log' % threads)).read_text().splitlines()
        # Summaries contain no credentials; the raw per-tier JTL remains at its original unique path.
        evidence = next((json.loads(line) for line in reversed(lines) if line.startswith('{"threads":')), None)
        manifest['tiers'].append({'threads': threads, 'date': date, 'exit_code': result.returncode, 'evidence': evidence})
        (directory / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
        print(json.dumps({'threads': threads, 'exit_code': result.returncode, 'evidence': evidence}, ensure_ascii=False), flush=True)
        if result.returncode: raise RuntimeError('Tier failed; inspect %s before proceeding' % directory)
    manifest['completed'] = True
finally:
    (directory / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    print(directory, flush=True)
