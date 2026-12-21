"""Exercise Redis admission recovery against the isolated Business database and broker."""
import argparse
import datetime as dt
import importlib.util
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from load_test_clients import redis, require_credentials


spec = importlib.util.spec_from_file_location('strict', Path(__file__).with_name('strict-concurrency.py'))
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)


def wait_for(read, predicate, timeout=30):
    deadline = time.monotonic() + timeout
    value = None
    while time.monotonic() < deadline:
        value = read()
        if predicate(value):
            return value
        time.sleep(.2)
    raise AssertionError(f'Expected condition did not arrive, last value {value!r}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--start-date', type=dt.date.fromisoformat, required=True)
    args = parser.parse_args()
    require_credentials('MYSQL_PWD', 'REDIS_PASSWORD')
    user = s.identities(1)[0]
    base = 'http://127.0.0.1:18002/business/confirm-order'
    endpoint = base + '/requests'
    member_container = 'xin-reliability-linux-member-1'

    def submit(payload):
        try:
            return 202, s.db.request(endpoint, payload, user['token'])['content']
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)['content']

    def status(request_id):
        return s.db.request(f'{endpoint}/{request_id}', token=user['token'])['content']

    def fixture(offset):
        date = (args.start_date + dt.timedelta(days=offset)).isoformat()
        ticket = s.fixtures(date, 1, user['token'])
        pool = s.provision_permits(date, ticket)
        return date, ticket, pool

    def new_request(date, ticket):
        order = s.order_input(date, ticket, 1)
        assert redis('SET', order['imageCodeToken'], 'test', 'EX', '7200') == 'OK'
        return order

    def order_state(order_id):
        return s.db.sql(s.db.BUSINESS, f'SELECT status FROM confirm_order WHERE id={int(order_id)}')

    def issue_after_release(date, ticket, pool, retries=(), original_ids=()):
        wait_for(lambda: redis('GET', pool), lambda n: n == '1')
        payload = retries[0] if retries else new_request(date, ticket)
        code, ack = submit(payload)
        assert code == 202 and ack['status'] == 'QUEUED'
        receipt = wait_for(lambda: status(ack['requestId']), lambda r: r['status'] == 'ACCEPTED')
        wait_for(lambda: order_state(receipt['orderId']), lambda state: state == 'S')
        wait_for(lambda: redis('HEXISTS', 'orders:permit:leases', ack['requestId']), lambda n: n == '0')
        assert redis('GET', pool) == '0'
        assert submit(payload) == (202, ack)
        assert status(ack['requestId']) == receipt
        # Captcha refresh preserves the original request ID. Redis must still return its existing receipt.
        assert redis('SET', payload['imageCodeToken'], 'new-code', 'EX', '7200') == 'OK'
        refreshed = dict(payload, imageCode='new-code')
        assert submit(refreshed) == (202, ack)
        assert redis('GET', pool) == '0' and status(ack['requestId']) == receipt
        assert all(s.db.verify_data(date, [*original_ids, receipt['orderId']]).values())
        return receipt['orderId']

    # Hold the real per-train processing lock so cancellation can win before seat allocation.
    date, ticket, pool = fixture(0)
    lock = 'CONFIRM_ORDER-' + date + '-G1001'
    assert redis('SET', lock, 'permit-recovery-test', 'EX', '60', 'NX') == 'OK'
    try:
        payload = new_request(date, ticket)
        code, ack = submit(payload)
        assert code == 202
        receipt = wait_for(lambda: status(ack['requestId']), lambda r: r['status'] == 'ACCEPTED')
        assert order_state(receipt['orderId']) == 'I'
        assert redis('GET', pool) == '0'
        contender = new_request(date, ticket)
        assert submit(contender)[0] == 409
        assert submit(payload) == (202, ack)
        cancel = f"{base}/cancel/{receipt['orderId']}"
        assert s.db.request(cancel, token=user['token'])['content'] == 1
        assert s.db.request(cancel, token=user['token'])['content'] == 0
    finally:
        redis('DEL', lock)
    winner = issue_after_release(date, ticket, pool, [contender], [receipt['orderId']])
    print(json.dumps({'scenario': 'cancel_refill', 'date': date, 'canceled': receipt['orderId'], 'issued': winner}), flush=True)

    # Pause Member so an acknowledged broker message cannot complete passenger validation before its permit expires.
    date, ticket, pool = fixture(1)
    payload = new_request(date, ticket)
    subprocess.run(['docker', 'pause', member_container], check=True, capture_output=True)
    try:
        code, ack = submit(payload)
        assert code == 202 and redis('GET', pool) == '0'
        assert submit(new_request(date, ticket))[0] == 409
        receipt = wait_for(lambda: status(ack['requestId']), lambda r: r['status'] == 'REJECTED')
        assert not receipt.get('orderId') and '超时' in receipt['message']
        wait_for(lambda: redis('GET', pool), lambda n: n == '1')
    finally:
        subprocess.run(['docker', 'unpause', member_container], check=True, capture_output=True)
    winner = issue_after_release(date, ticket, pool)
    assert status(ack['requestId']) == receipt
    print(json.dumps({'scenario': 'timeout_fenced', 'date': date, 'expired': ack['requestId'], 'issued': winner}), flush=True)

    # Close the Member receipt while the order is blocked on the real seat processing lock.
    date, ticket, pool = fixture(2)
    lock = 'CONFIRM_ORDER-' + date + '-G1001'
    assert redis('SET', lock, 'permit-recovery-test', 'EX', '60', 'NX') == 'OK'
    payload = new_request(date, ticket)
    try:
        code, ack = submit(payload)
        assert code == 202
        receipt = wait_for(lambda: status(ack['requestId']), lambda r: r['status'] == 'ACCEPTED')
        order_id = int(receipt['orderId'])
        assert order_state(order_id) == 'I'
        service_key = subprocess.check_output(['docker', 'exec', member_container, 'printenv', 'INTERNAL_SERVICE_KEY'],
                                              text=True).strip()
        closure = urllib.request.Request(f'http://127.0.0.1:18001/member/feign/ticket/close-unissued/{order_id}',
                                         method='POST', headers={'X-Service-Key': service_key})
        with urllib.request.urlopen(closure, timeout=5) as response:
            assert json.load(response)['content'] is False
    finally:
        redis('DEL', lock)
    wait_for(lambda: order_state(order_id), lambda state: state == 'W')
    assert redis('GET', pool) == '0'
    # Shorten the retry wait in the isolated fixture. The Business worker still runs closure and compensation.
    s.db.sql(s.db.BUSINESS, "UPDATE ticket_outbox SET attempts=100,next_attempt=NOW(3) WHERE order_id=%d" % order_id)
    wait_for(lambda: order_state(order_id), lambda state: state == 'F')
    winner = issue_after_release(date, ticket, pool, original_ids=[receipt['orderId']])
    print(json.dumps({'scenario': 'compensation_refill', 'date': date, 'compensated': order_id, 'issued': winner}), flush=True)


if __name__ == '__main__':
    main()
