"""隔离新栈和固定压测栈共用订单构造、同步/阶梯计划及 JTL 分类。"""

import json
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path


def order_input(date, ticket_id, member):
    key = 'strict:captcha:' + uuid.uuid4().hex
    return {'date': date, 'trainCode': 'G1001', 'start': '\u5317\u4eac', 'end': '\u4e0a\u6d77',
            'dailyTrainTicketId': ticket_id, 'imageCodeToken': key, 'imageCode': 'test',
            'tickets': [{'passengerId': str(930000000000000000 + member), 'passengerName': 'strict%d' % member,
                         'seatTypeCode': '2'}]}


def write_plan(directory, users, rounds, ingress, queued, rate, steps, *, host="business", port=8002):
    # 历史 Linux 栈默认直达 Business；一次性隔离栈由调用方指定本次网关的回环端口。
    plan = ET.parse(Path(__file__).with_name('concurrent-orders.jmx'))
    correlate = ingress and queued
    # A global CSV and the per-iteration barrier keep all users on the same fresh-date round.
    for prop in plan.iter('stringProp'):
        if prop.get('name') == 'variableNames':
            prop.text = ('token,payload,round,step,arrival_ms' if steps else 'token,payload,round')
            if correlate:
                prop.text += ',bench_id'
        if prop.get('name') == 'LoopController.loops': prop.text = str(rounds)
        if prop.get('name') == 'HTTPSampler.domain': prop.text = host
        if prop.get('name') == 'HTTPSampler.port': prop.text = str(port)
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
