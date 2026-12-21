"""Diagnostic synchronized HTTP burst without order/database work; not a purchase acceptance test."""
import argparse
import json
import subprocess
import uuid
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import transport_metrics

from load_test_paths import JMETER_HOME, new_result_directory

parser = argparse.ArgumentParser()
parser.add_argument('--threads', type=int, required=True)
parser.add_argument('--port', type=int, default=18002)
parser.add_argument('--runner', choices=('host', 'linux', 'linux-bridge'), default='host')
parser.add_argument('--domain', default='127.0.0.1')
parser.add_argument('--server-container', help='Read listener counters from this container; linux uses its loopback')
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
# Network diagnostics retain their evidence under results alongside purchase tests.
run = new_result_directory('transport-control-%d-%s' % (args.threads, uuid.uuid4().hex[:6]))
plan = ET.parse(root / 'load-tests/concurrent-orders.jmx')
for parent in plan.iter():
    # Remove credential/data preparation; the hello route is intentionally public.
    children = list(parent)
    for index, child in enumerate(children):
        if child.tag in ('CSVDataSet', 'HeaderManager'):
            parent.remove(child)
            if index + 1 < len(children) and children[index + 1].tag == 'hashTree':
                parent.remove(children[index + 1])
for prop in plan.iter('stringProp'):
    name = prop.get('name')
    if name == 'HTTPSampler.port': prop.text = str(args.port)
    if name == 'HTTPSampler.domain': prop.text = args.domain
    if name == 'HTTPSampler.path': prop.text = '/business/hello'
    if name == 'HTTPSampler.method': prop.text = 'GET'
    if name == 'Argument.value': prop.text = ''
    if name == 'timeoutInMs': prop.text = '60000'
for prop in plan.iter('boolProp'):
    if prop.get('name') == 'HTTPSampler.postBodyRaw': prop.text = 'false'
plan.write(run / 'plan.jmx', encoding='UTF-8', xml_declaration=True)
command = [str(JMETER_HOME / 'bin/jmeter'), '-n',
                    '-t', str(run / 'plan.jmx'), '-Jthreads=%d' % args.threads,
                    '-l', str(run / 'samples.jtl'), '-j', str(run / 'jmeter.log'),
                    '-Jjmeter.save.saveservice.output_format=xml',
                    '-Jjmeter.save.saveservice.response_data=true']
if args.runner != 'host':
    # Keep the generator budget identical and vary whether packets use the bridge or server loopback.
    network = ('xin-reliability-linux' if args.runner == 'linux-bridge'
               else 'container:' + (args.server_container or 'xin12306-transport-control'))
    command = ['docker', 'run', '--rm', '--memory', '1536m', '--pids-limit', '4096', '--network', network,
               '-v', f'{JMETER_HOME}:/jmeter:ro',
               '-v', str(run) + ':/work', '-e', 'HEAP=-Xms128m -Xmx512m -Xss256k',
               '--entrypoint', '/bin/sh', 'neo4j:5.26.0', '/jmeter/bin/jmeter', '-n',
               '-t', '/work/plan.jmx', '-Jthreads=%d' % args.threads,
               '-l', '/work/samples.jtl', '-j', '/work/jmeter.log',
               '-Jjmeter.save.saveservice.output_format=xml', '-Jjmeter.save.saveservice.response_data=true']
print(run, flush=True)
before = transport_metrics.snapshot(args.server_container) if args.server_container else None
with (run / 'console.log').open('w') as log:
    subprocess.run(command,
                   stdout=log, stderr=subprocess.STDOUT, check=True)
after = transport_metrics.snapshot(args.server_container) if args.server_container else None
samples = list(ET.parse(run / 'samples.jtl').getroot())
result = {'threads': args.threads, 'domain': args.domain, 'port': args.port, 'runner': args.runner, 'samples': len(samples),
          'responses': dict(Counter(s.get('rc') for s in samples)),
          'failures': sum(s.get('s') != 'true' for s in samples),
          'http': transport_metrics.summarize(run / 'samples.jtl')}
if before is not None:
    result['tcp_before'] = before
    result['tcp_after'] = after
    result['tcp_delta'] = transport_metrics.difference(before, after)
(run / 'evidence.json').write_text(json.dumps(result, indent=2))
print(json.dumps(result), flush=True)
