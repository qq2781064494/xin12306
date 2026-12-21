"""Capture connection-pool gauges and SQL counters around the existing JMeter burst."""
import json
import subprocess
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from load_test_clients import mysql_command


CONTAINER = 'xin-reliability-linux-business-1'
MEMBER_CONTAINER = 'xin-reliability-linux-member-1'


@contextmanager
def record_admission(directory, name=None, member=False):
    # Record custom timings through the database drain, including work after the last HTTP ACK.
    container = MEMBER_CONTAINER if member else CONTAINER
    event = 'xin.MemberTicketTiming' if member else 'xin.AdmissionTiming'
    command = ['docker', 'exec', container, 'jcmd', '1']
    settings = ['+' + event + '#enabled=true']
    if not member:
        settings.append('+xin.OrderHttpConfirmation#enabled=true')
    subprocess.run(command + ['JFR.start', 'name=admission', 'settings=none'] + settings, check=True)
    try:
        yield
    finally:
        output = 'member-issuance.jfr' if member else 'admission.jfr'
        recording = '/tmp/' + (name or directory.name) + ('-member' if member else '') + '.jfr'
        subprocess.run(command + ['JFR.stop', 'name=admission', 'filename=' + recording], check=True)
        subprocess.run(['docker', 'cp', container + ':' + recording, str(directory / output)], check=True)


def profile_json(name, event='xin.AdmissionTiming'):
    raw = subprocess.check_output(['docker', 'exec', CONTAINER, 'jfr', 'print', '--json',
                                   '--events', event, '/tmp/' + name + '.jfr'], text=True)
    return [event['values'] for event in json.loads(raw)['recording']['events']]


def snapshot(db, directory, label):
    # Global waits include activity from any schema. Statement digests below are scoped to the test schema.
    status = db.sql(db.BUSINESS, "SHOW GLOBAL STATUS WHERE Variable_name IN ('Innodb_row_lock_time', 'Innodb_row_lock_waits')")
    (directory / f'row-lock-{label}.tsv').write_text(status + '\n')
    digests = db.sql(db.BUSINESS, """
        SELECT DIGEST, COUNT_STAR, SUM_TIMER_WAIT, DIGEST_TEXT
        FROM performance_schema.events_statements_summary_by_digest
        WHERE SCHEMA_NAME = DATABASE()
          AND (DIGEST_TEXT LIKE '%`order_acceptance`%' OR DIGEST_TEXT LIKE 'UPDATE `sk_token%'
            OR DIGEST_TEXT LIKE 'SET SESSION TRANSACTION ISOLATION LEVEL%'
            OR DIGEST_TEXT LIKE 'SELECT @@SESSION%' OR DIGEST_TEXT = 'COMMIT')
        ORDER BY DIGEST
    """)
    (directory / f'admission-sql-{label}.tsv').write_text(digests + '\n')


def capture_lock_waits(db, directory, stop):
    # One session avoids Docker exec and MySQL connection startup on every sample.
    query = """
        SELECT UNIX_TIMESTAMP(NOW(3)), COALESCE(l.lock_table, '-'), COALESCE(l.lock_index, '-'),
               COALESCE(l.lock_data, '-'), COUNT(w.requested_lock_id)
        FROM (SELECT 1) AS tick
        LEFT JOIN information_schema.innodb_locks l ON l.lock_table LIKE CONCAT('%', DATABASE(), '%')
        LEFT JOIN information_schema.innodb_lock_waits w ON w.requested_lock_id = l.lock_id
        GROUP BY l.lock_table, l.lock_index, l.lock_data
        HAVING COUNT(w.requested_lock_id) > 0 OR l.lock_table IS NULL;
        SELECT 'sample-end';
    """
    command = mysql_command('-NB', '--unbuffered', db.BUSINESS)
    with (directory / 'innodb-lock-samples.tsv').open('w') as output, (directory / 'innodb-probe.log').open('w') as error:
        probe = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error, text=True)
        try:
            while not stop.is_set():
                probe.stdin.write(query)
                probe.stdin.flush()
                for line in probe.stdout:
                    if line.strip() == 'sample-end':
                        break
                    output.write(line)
                else:
                    raise RuntimeError('InnoDB lock sampler stopped before the end of a sample')
                output.flush()
                stop.wait(0.1)
        finally:
            probe.stdin.close()
            probe.wait(timeout=5)


@contextmanager
def pool_probe(directory, container=CONTAINER, prefix='hikari'):
    source = Path(__file__).with_name('JmxProbe.java')
    subprocess.run(['docker', 'cp', str(source), f'{container}:/tmp/JmxProbe.java'], check=True)
    output = directory / f'{prefix}-pool.csv'
    with output.open('w') as log, (directory / f'{prefix}-probe.log').open('w') as error:
        probe = subprocess.Popen(['docker', 'exec', '-i', container, 'java', '-Xmx48m', '--add-modules', 'jdk.attach',
                                  '/tmp/JmxProbe.java', '1', 'pool'], stdin=subprocess.PIPE, stdout=log, stderr=error)
        try:
            deadline = time.monotonic() + 20
            while not output.stat().st_size:
                if probe.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f'Connection pool sampler did not start. Inspect {prefix}-probe.log.')
                time.sleep(0.1)
            yield
        finally:
            probe.stdin.close()
            try:
                probe.wait(timeout=5)
            except subprocess.TimeoutExpired:
                probe.kill()
                probe.wait()


@contextmanager
def measure(db, directory):
    with pool_probe(directory):
        snapshot(db, directory, 'before')
        stop = threading.Event()
        sampler = threading.Thread(target=capture_lock_waits, args=(db, directory, stop), daemon=True)
        sampler.start()
        try:
            yield
        finally:
            stop.set()
            sampler.join(timeout=5)
            snapshot(db, directory, 'after')


def capture_issuance_sql(db, directory, stop):
    # Sample deltas on one connection. Only normalized digests and lock locations leave MySQL.
    query = f"""
        SET @epoch = ROUND(UNIX_TIMESTAMP(NOW(3))*1000);
        SELECT @epoch, 'SQL', SCHEMA_NAME, DIGEST, COUNT_STAR, SUM_TIMER_WAIT, SUM_LOCK_TIME,
               SUM_ROWS_EXAMINED, LEFT(DIGEST_TEXT, 280)
          FROM performance_schema.events_statements_summary_by_digest
         WHERE SCHEMA_NAME IN ('{db.BUSINESS}', '{db.MEMBER}')
           AND (DIGEST_TEXT REGEXP 'ticket_outbox|ticket_receipt|confirm_order|daily_train_(seat|ticket)|^INSERT INTO `ticket`|^COMMIT|^ROLLBACK');
        SELECT @epoch, 'STATUS', VARIABLE_NAME, VARIABLE_VALUE
          FROM performance_schema.global_status
         WHERE VARIABLE_NAME IN ('Innodb_row_lock_waits', 'Innodb_row_lock_time', 'Innodb_log_waits',
               'Innodb_buffer_pool_wait_free', 'Innodb_buffer_pool_reads', 'Innodb_buffer_pool_read_requests',
               'Innodb_os_log_pending_fsyncs', 'Innodb_os_log_fsyncs', 'Innodb_data_pending_fsyncs',
               'Innodb_data_fsyncs', 'Innodb_buffer_pool_pages_dirty', 'Threads_running');
        SELECT @epoch, 'FILE', EVENT_NAME, COUNT_READ, SUM_TIMER_READ, COUNT_WRITE, SUM_TIMER_WRITE,
               COUNT_MISC, SUM_TIMER_MISC FROM performance_schema.file_summary_by_event_name
         WHERE EVENT_NAME LIKE 'wait/io/file/innodb/%';
        SELECT @epoch, 'LOCK', l.lock_table, l.lock_index, COUNT(*)
          FROM information_schema.innodb_lock_waits w
          JOIN information_schema.innodb_locks l ON l.lock_id=w.requested_lock_id
         GROUP BY l.lock_table,l.lock_index;
        SELECT @epoch, 'END';
    """
    command = mysql_command('-NB', '--unbuffered', db.BUSINESS)
    with (directory / 'issuance-sql-samples.tsv').open('w') as output, (directory / 'issuance-sql-probe.log').open('w') as error:
        probe = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error, text=True)
        try:
            while not stop.is_set():
                probe.stdin.write(query)
                probe.stdin.flush()
                for line in probe.stdout:
                    output.write(line)
                    if line.rstrip().endswith('\tEND'):
                        break
                else:
                    raise RuntimeError('Issuance SQL sampler ended mid-snapshot')
                output.flush()
                stop.wait(1)
        finally:
            probe.stdin.close()
            probe.wait(timeout=5)


@contextmanager
def measure_issuance(db, directory):
    with ExitStack() as probes:
        probes.enter_context(pool_probe(directory, prefix='business-hikari'))
        probes.enter_context(pool_probe(directory, MEMBER_CONTAINER, prefix='member-druid'))
        stop = threading.Event()
        sampler = threading.Thread(target=capture_issuance_sql, args=(db, directory, stop), daemon=True)
        sampler.start()
        try:
            yield
        finally:
            stop.set()
            sampler.join(timeout=7)
