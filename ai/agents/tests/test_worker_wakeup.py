"""真实 SQLite 事务、命名管道和空闲领取循环；不调用票务或模型。"""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from travel.storage import Store, jobs, schema
from travel.worker import Worker


class WakeupTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pipe = Path(folder.name) / "work"
        self.store = Store("sqlite:///" + folder.name + "/jobs.db", wake_path=self.pipe, clock=lambda: 100)
        self.addCleanup(self.store.engine.dispose)
        schema.create_all(self.store.engine)

    async def test_only_committed_runnable_work_and_released_new_revision_signal(self):
        with patch("travel.storage.notify") as signal:
            with self.assertRaises(ValueError), self.store.transaction() as tx:
                tx.schedule({"id": "trip"}, {"id": "scope"}, "solve")
                raise ValueError()
            with self.store.transaction() as tx:
                tx.schedule({"id": "trip"}, {"id": "scope"}, "deadline", due=101)
            signal.assert_not_called()
            with self.store.transaction() as tx:
                for _ in range(2):
                    tx.schedule({"id": "trip"}, {"id": "scope"}, "solve")
                signal.assert_not_called()
            signal.assert_called_once_with(self.pipe)
            old = self.store.claim("first")
            with self.store.transaction() as tx:
                tx.schedule({"id": "trip"}, {"id": "scope"}, "solve")
            self.assertIsNone(self.store.claim("busy"))
            signal.reset_mock()
            with self.store.transaction() as tx:
                self.assertFalse(tx.settle(old))
            signal.assert_called_once_with(self.pipe)
            new = self.store.claim("second")
            self.assertGreater(new.revision, old.revision)
            self.assertGreater(new.epoch, old.epoch)

    async def start_idle(self, hold, poll_seconds):
        worker = Worker(self.store, None, None, simulated=True)
        worker.process = hold
        loop, idle, claim = asyncio.get_running_loop(), asyncio.Event(), self.store.claim

        def observed(owner):
            job = claim(owner)
            if job is None:
                loop.call_soon_threadsafe(idle.set)
            return job

        self.store.claim = observed
        task = asyncio.create_task(worker.serve(poll_seconds))

        async def shutdown():
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.addAsyncCleanup(shutdown)
        await asyncio.wait_for(idle.wait(), 5)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "平台只支持数据库扫描")
    async def test_live_worker_never_claims_a_fifth_job_while_four_are_running(self):
        started, release = asyncio.Queue(), asyncio.Event()

        async def hold(lease):
            started.put_nowait(lease.id)
            await release.wait()

        await self.start_idle(hold, 300)
        async with asyncio.timeout(5):
            with self.store.transaction() as tx:
                for i in range(5):
                    tx.schedule({"id": "trip"}, {"id": "scope"}, "search", str(i))
            ids = {await started.get() for _ in range(4)}
            with self.store.transaction() as tx:
                self.assertEqual(ids, set(tx.conn.scalars(jobs.select().where(jobs.c.owner.is_not(None)))))
            release.set()
            self.assertNotIn(await started.get(), ids)

    async def test_non_pipe_is_untouched_and_timeout_still_recovers(self):
        self.pipe.write_text("保留")
        started = asyncio.Queue()
        await self.start_idle(started.put, .2)
        with self.store.transaction() as tx:
            tx.schedule({"id": "trip"}, {"id": "scope"}, "verify")
        self.assertEqual("verify", (await asyncio.wait_for(started.get(), 5)).kind)
        self.assertEqual("保留", self.pipe.read_text())
