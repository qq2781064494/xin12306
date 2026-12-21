"""Fault helpers run within the existing isolated container; never export its environment."""
import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


class ResponseLossStack:
    def __init__(self, root):
        self.root = root
        self.temp = tempfile.TemporaryDirectory(prefix='xin-response-loss-')
        self.name = 'xin-reliability-linux-business-1'
        self.marker = '--reliability.proxy-id=' + uuid.uuid4().hex
        self.inner = '/tmp/xin-response-' + uuid.uuid4().hex
        self.clone = None
        self.process = None
        self.log = None
        self.main_stopped = False

    def docker(self, *args):
        return subprocess.run(['docker', *args], check=True, capture_output=True, text=True).stdout

    def start(self):
        directory = Path(self.temp.name)
        # This is outside measured load tests; release idle heap before adding test-only JVMs to the 1GiB container.
        self.docker('exec', self.name, 'jcmd', '1', 'GC.run')
        subprocess.run(['javac', '-encoding', 'UTF-8', '-d', str(directory), str(self.root / 'load-tests/ResponseLossProxy.java'),
                        str(self.root / 'load-tests/InternalHttpProbe.java')], check=True, capture_output=True)
        self.docker('exec', self.name, 'mkdir', self.inner)
        for file in ('ResponseLossProxy.class', 'InternalHttpProbe.class'):
            self.docker('cp', str(directory / file), self.name + ':' + self.inner + '/' + file)
        self.log = (directory / 'proxy.log').open('w')
        self.process = subprocess.Popen(['docker', 'exec', self.name, 'java', '-Xmx64m', '-cp', self.inner,
                                         'ResponseLossProxy', self.marker], stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if 'RESPONSE_PROXY_READY' in (directory / 'proxy.log').read_text(): break
            if self.process.poll() is not None: raise AssertionError('Response proxy exited before readiness')
            time.sleep(.25)
        else: raise AssertionError('Response proxy failed readiness')
        self.clone = PeerBusiness(self.root, extra_args=['--member.service-url=http://127.0.0.1:18011',
                                                       '--spring.cloud.openfeign.client.config.default.readTimeout=1000'])
        self.clone.start()
        # Freeze only PID 1, not the whole container: the peer and proxy must own this event deterministically.
        self.docker('kill', '--signal', 'SIGSTOP', self.name)
        self.main_stopped = True
        status = self.docker('exec', self.name, 'cat', '/proc/1/status')
        if not any(line.startswith('State:') and 'T' in line for line in status.splitlines()):
            raise AssertionError('Original application did not enter stopped state')

    def http_business(self, path, payload, token):
        # Keep the clone's test traffic in its existing Linux network; no new published ports or credentials file.
        wire = 'http://127.0.0.1:8003' + path + '\n' + ('GET' if payload is None else 'POST') + '\n' + (token or '') + '\n'
        if payload is not None: wire += json.dumps(payload)
        result = subprocess.run(['docker', 'exec', '-i', self.name, 'java', '-Xmx32m', '-cp', self.inner, 'InternalHttpProbe'],
                                input=wire, text=True, check=True, capture_output=True)
        status, body = result.stdout.split('\n', 1)
        try: decoded = json.loads(body)
        except ValueError: decoded = {'success': False}
        return int(status), decoded

    def close(self, run):
        if self.main_stopped:
            self.docker('kill', '--signal', 'SIGCONT', self.name)
            self.main_stopped = False
        if self.clone: self.clone.close(run)
        rows = self.docker('exec', self.name, 'jcmd', '-l').splitlines()
        matches = [row.split()[0] for row in rows if self.marker in row]
        if len(matches) == 1 and matches[0] != '1':
            self.docker('exec', self.name, 'kill', '-TERM', matches[0])
            if self.process: self.process.wait(timeout=10)
        if self.log: self.log.close()
        path = Path(self.temp.name) / 'proxy.log'
        if path.exists(): (run / 'response-proxy.log').write_text(path.read_text())
        self.docker('exec', self.name, 'rm', '-r', '--', self.inner)
        self.temp.cleanup()


class PeerBusiness:
    """Run a second JVM inside the existing test container without exporting its environment."""
    def __init__(self, root, extra_args=None):
        self.root = root
        self.temp = tempfile.TemporaryDirectory(prefix='xin-peer-business-')
        self.name = 'xin-reliability-linux-business-1'
        self.marker = '--reliability.peer-id=' + uuid.uuid4().hex
        self.pid = None
        self.process = None
        self.log = None
        self.extra_args = extra_args or []

    def find_pid(self):
        rows = subprocess.check_output(['docker', 'exec', self.name, 'jcmd', '-l'], text=True)
        matches = [row.split()[0] for row in rows.splitlines() if self.marker in row]
        if len(matches) > 1: raise AssertionError('Peer process identity is ambiguous')
        return matches[0] if matches else None

    def start(self):
        self.log = (Path(self.temp.name) / 'peer.log').open('w')
        # Exec stays in the already-authorized container; no image, mounts, credentials or network are copied.
        self.process = subprocess.Popen(['docker', 'exec', self.name, 'java', '-Xms32m', '-Xmx192m',
                                         '-Duser.timezone=Asia/Shanghai', '-jar', '/app/business.jar',
                                         '--server.port=8003', self.marker] + self.extra_args, stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            self.pid = self.find_pid()
            logs = (Path(self.temp.name) / 'peer.log').read_text()
            if 'Tomcat started on port(s): 8003' in logs and self.pid: return
            if self.process.poll() is not None: raise AssertionError('Peer JVM exited before readiness')
            time.sleep(.5)
        raise AssertionError('Peer Business failed readiness')

    def close(self, run):
        # Match the unique command marker again before signalling; never signal the main application PID 1.
        self.pid = self.find_pid()
        if self.pid and self.pid != '1':
            subprocess.run(['docker', 'exec', self.name, 'kill', '-TERM', self.pid], check=True, capture_output=True)
            try: self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                if self.find_pid() == self.pid:
                    subprocess.run(['docker', 'exec', self.name, 'kill', '-KILL', self.pid], check=True, capture_output=True)
                self.process.wait(timeout=10)
        if self.log: self.log.close()
        path = Path(self.temp.name) / 'peer.log'
        if path.exists(): (run / 'peer-business.log').write_text(path.read_text())
        self.temp.cleanup()
