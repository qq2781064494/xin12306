"""Crash recovery, revoked submitters and consistent local backups use real SQLite files."""

import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from kb_access import AccessDenied, AccessStore, bootstrap
from kb_documents import library
from kb_tasks import TaskQueue


class TaskQueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.credential = bootstrap(self.root)
        self.access = AccessStore(self.root)
        with library(self.root, "manuals", create=True) as catalog:
            self.item = catalog.upload("guide.md", io.BytesIO(b"# Support\n\nReference ALPHA-101."))
        self.access.grant_space("local-maintainer", "manuals", "manage")
        self.context = self.access.authenticate(self.credential["token"])
        self.queue = TaskQueue(self.access)

    def enqueue(self):
        return self.queue.enqueue(self.context, "document.prepare", {"space": "manuals", "version": self.item["id"], "options": {}})

    def test_dedup_and_restart_execute_persisted_job(self):
        task = self.enqueue()
        self.assertEqual(self.enqueue(), task)
        recovered = TaskQueue(AccessStore(self.root))
        self.assertTrue(recovered.run_once())
        state = recovered.list(self.context)[0]
        self.assertEqual(state["state"], "succeeded", state)
        with library(self.root, "manuals") as catalog:
            job = catalog.db.execute("SELECT * FROM jobs WHERE id=?", (task,)).fetchone()
            self.assertEqual(job["status"], "complete")
            self.assertIn("run_id", json.loads(job["result"]))

    def test_expired_lease_is_reclaimed(self):
        task = self.enqueue()
        with self.access.connect() as db:
            db.execute("UPDATE tasks SET state='running',lease_until=?,lease_owner='old' WHERE id=?", (time.time()-1, task))
        self.assertTrue(self.queue.run_once())
        self.assertEqual(self.queue.list(self.context)[0]["state"], "succeeded")

    def test_revoked_submitter_does_not_run_and_legacy_job_is_failed(self):
        task = self.enqueue()
        from kb_tasks import DOCUMENT_JOBS_SCHEMA
        with library(self.root, "manuals") as catalog, catalog.db:
            catalog.db.execute(DOCUMENT_JOBS_SCHEMA)
            catalog.db.execute("INSERT INTO jobs VALUES (?,?,'queued','test',NULL,NULL)", (task, self.item["id"]))
        self.access.revoke(self.context, self.credential["id"])
        with patch("kb_tasks.prepare", side_effect=AssertionError("Revoked identity must not process documents")):
            self.queue.run_once()
        with self.access.connect() as db:
            self.assertEqual(db.execute("SELECT state FROM tasks WHERE id=?", (task,)).fetchone()[0], "failed")
        with library(self.root, "manuals") as catalog:
            self.assertEqual(catalog.db.execute("SELECT status FROM jobs WHERE id=?", (task,)).fetchone()[0], "failed")

    def test_backup_contains_consistent_databases_and_originals(self):
        task = self.queue.enqueue(self.context, "backup.create", {})
        self.queue.run_once()
        state = self.queue.list(self.context)[0]
        self.assertEqual(state["state"], "succeeded", state)
        target = self.root / "runtime" / "backups" / task
        manifest = json.loads((target / "manifest.json").read_text())
        self.assertEqual(manifest["spaces"], ["manuals"])
        self.assertTrue((target / "control.sqlite").is_file())
        self.assertTrue((target / "library" / "manuals" / "catalog.sqlite").is_file())
        self.assertIn(self.item["digest"], " ".join(manifest["files"]))
        self.assertNotIn(self.credential["token"], json.dumps(manifest))

    def test_failed_backup_does_not_publish_partial_snapshot(self):
        task = self.queue.enqueue(self.context, "backup.create", {})
        with patch("kb_tasks.backup_signature", side_effect=[{"before": 1}, {"after": 2}]):
            self.queue.run_once()
        self.assertFalse((self.root / "runtime" / "backups" / task).exists())
        self.assertEqual(self.queue.list(self.context)[0]["state"], "queued")

    def test_ordinary_user_cannot_enqueue_backup_or_arbitrary_command(self):
        self.access.create_principal("member", member_id="101")
        token = self.access.issue("member")
        context = self.access.authenticate(token["token"])
        with self.assertRaises(AccessDenied):
            self.queue.enqueue(context, "backup.create", {})
        with self.assertRaises(ValueError):
            self.queue.enqueue(context, "shell", {"command": "not executable"})


if __name__ == "__main__":
    unittest.main()
