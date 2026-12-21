"""Read-only completion audit: re-check JTL classifications, artifact identity and physical-seat invariants."""
import argparse
import importlib.util
import json
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from load_test_paths import RESULTS, resolve_result_directory

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('reliability', root / 'load-tests/run-reliability.py')
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)
parser = argparse.ArgumentParser()
parser.add_argument('directory', type=Path)
parser.add_argument('--closure-checks', action='store_true')
args = parser.parse_args()
# Accept current paths or a batch name retained in historical reports.
args.directory = resolve_result_directory(args.directory)
manifest = json.loads((args.directory / 'manifest.json').read_text())
audit = {'passed': bool(manifest.get('completed')), 'artifact_matches': {}, 'tiers': []}
for service in ('business', 'member'):
    actual_hash = subprocess.check_output(['docker', 'exec', 'xin-reliability-linux-' + service + '-1', 'sha256sum', '/app/' + service + '.jar'], text=True).split()[0]
    audit['artifact_matches'][service] = actual_hash == manifest['artifact_sha256'][service]
    audit['passed'] &= audit['artifact_matches'][service]
for tier in manifest['tiers']:
    lines = (args.directory / ('tier-%d.log' % tier['threads'])).read_text().splitlines()
    # Historical logs keep their original absolute paths; locate runs in this workspace.
    recorded_directory = next(Path(line) for line in lines
                              if Path(line).parent.name in ('load-tests', 'results')
                              and Path(line).name.startswith('reliability-'))
    result_directory = resolve_result_directory(recorded_directory)
    samples = list(ET.parse(result_directory / 'samples.jtl').getroot())
    accepted = []
    classified = True
    for sample in samples:
        try:
            response = json.loads(sample.findtext('responseData', ''))
            if sample.get('rc') != '200' or sample.get('s') != 'true': classified = False
            if response.get('success') and response.get('content'): accepted.append(str(response['content']))
            elif response.get('success') or response.get('message') != '当前抢票人数过多，请5秒后重试': classified = False
        except ValueError:
            classified = False
    checks = db.verify_data(tier['date'], accepted)
    checks['all_samples_present'] = len(samples) == tier['threads']
    checks['every_response_expected_and_no_transport_error'] = classified
    audit['tiers'].append({'threads': tier['threads'], 'date': tier['date'], 'checks': checks})
    audit['passed'] &= all(checks.values())
(args.directory / 'post-audit.json').write_text(json.dumps(audit, indent=2, ensure_ascii=False))
print(json.dumps(audit, ensure_ascii=False))
assert audit['passed'], 'Final evidence audit failed'
if args.closure_checks:
    # These are named scenario proofs, not a replacement for inspecting their HTTP/SQL assertions.
    cases = [
        'fault-2027-01-01-idempotency-15a4b0', 'fault-2027-01-03-mq-recovery-f639c4',
        'fault-2027-01-06-batch-rollback-fd8359', 'fault-2027-01-08-crash-c1f16c',
        'fault-2027-01-09-security-2b03cc', 'fault-2027-01-12-intervals-0eac14',
        'fault-2027-01-13-all-seat-types-20478f', 'fault-2027-01-14-cancel-581072',
        'fault-2027-01-15-cancel-race-cb9781', 'fault-2027-01-17-member-recovery-e83bbb',
        'fault-2027-01-18-missing-interval-045377', 'fault-2027-01-19-permanent-failure-b4b8b3',
        'fault-2027-01-20-processing-exhausted-dc29cf', 'fault-2027-01-21-multi-instance-711a03',
        'fault-2027-01-22-seat-order-f46f39', 'fault-2027-02-05-response-loss-19317a',
        'fault-2027-02-06-confirmed-after-exhaustion-171649']
    closure = {'passed': True, 'scope': 'documented isolated Linux execution profile', 'scenarios': {}}
    for case in cases:
        result = json.loads((RESULTS / case / 'evidence.json').read_text())
        valid = bool(result.get('passed')) and not result.get('error') and all(result['checks'].values())
        closure['scenarios'][case] = {'passed': valid, 'assertions': len(result['checks'])}
        closure['passed'] &= valid
    suite = ET.parse(root / 'business/target/surefire-reports/TEST-com.wei.xin12306.business.service.SeatSelectionTest.xml').getroot()
    closure['pure_unit_regressions'] = int(suite.get('tests')) == 2 and all(int(suite.get(key, '0')) == 0 for key in ('failures', 'errors', 'skipped'))
    queries = {
        'unfinished_orders': "SELECT COUNT(*) FROM confirm_order WHERE status IN ('I','P','W')",
        'pending_ticket_events': "SELECT COUNT(*) FROM ticket_outbox WHERE delivery_state='PENDING' AND sent_at IS NULL",
        'unsent_acceptance_events': 'SELECT COUNT(*) FROM order_acceptance WHERE sent_at IS NULL',
        'fault_backup_tables': "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name LIKE 'fault_interval_%'"}
    closure['remaining_work_counts'] = {name: int(db.sql(db.BUSINESS, query)) for name, query in queries.items()}
    closure['remaining_work_counts']['fault_triggers'] = int(db.sql(db.MEMBER,
        "SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=DATABASE() AND trigger_name LIKE 'fault_%'"))
    closure['passed'] &= closure['pure_unit_regressions'] and all(value == 0 for value in closure['remaining_work_counts'].values())
    (args.directory / 'completion-audit.json').write_text(json.dumps(closure, indent=2, ensure_ascii=False))
    print(json.dumps(closure, ensure_ascii=False))
    assert closure['passed'], 'Completion closure evidence failed'
