"""Exercise the same management API used by the browser, with isolated document storage."""

import importlib.util
import sys
import tempfile
import time
import unittest
from pathlib import Path

from kb_core import ROOT
from kb_documents import DEFAULT_CATEGORY, library
from document_test_support import management_client

sys.path.insert(0, str(ROOT))


@unittest.skipUnless(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"),
                     "Install requirements-documents.txt for API integration tests")
class DocumentAPITest(unittest.TestCase):
    def test_markdown_null_category_uses_default_and_can_prepare(self):
        from fastapi.testclient import TestClient
        from document_server import create_app

        with tempfile.TemporaryDirectory() as folder, management_client(Path(folder)) as client:
            client.post("/kb-api/spaces/manuals").raise_for_status()
            base = "/kb-api/manuals"
            original = b"# Guide\n\nKeep original evidence."
            upload = client.post(base + "/upload", files={"file": ("guide.md", original)})
            upload.raise_for_status()
            item = upload.json()
            path = base + f"/versions/{item['id']}"
            self.assertEqual(item["state"], "ready")
            self.assertEqual(item["category"], DEFAULT_CATEGORY)

            # Simulate an original saved by the older UI before default categories existed.
            with library(Path(folder), "manuals") as catalog, catalog.db:
                catalog.db.execute("UPDATE versions SET category_id=NULL WHERE id=?", (item["id"],))

            # Reproduce the browser's exact category:null request, including saved metadata.
            saved = client.put(path, json={"category": None, "title": "Guide revised", "tags": ["manual"]})
            saved.raise_for_status()
            self.assertEqual(saved.json()["state"], "ready")
            self.assertEqual(saved.json()["category"], DEFAULT_CATEGORY)
            self.assertEqual(saved.json()["title"], "Guide revised")
            self.assertEqual(saved.json()["tags"], ["manual"])
            self.assertEqual(client.get(path + "/raw").content, original)
            omitted = client.put(path, json={"kind": "Guide"})
            omitted.raise_for_status()
            self.assertEqual(omitted.json()["category"], DEFAULT_CATEGORY)
            submitted = client.post(path + "/prepare", json={})
            submitted.raise_for_status()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                state = next(j for j in client.get(base + "/jobs").json() if j["id"] == submitted.json()["id"])
                if state["status"] not in {"queued", "running"}:
                    break
                time.sleep(.02)
            self.assertEqual(state["status"], "complete", state)

            classified = client.put(path, json={"category": "Guides"})
            classified.raise_for_status()
            self.assertEqual(classified.json()["state"], "ready")
            for payload in ({"title": "Another title"}, {"category": None, "tags": ["updated"]}):
                updated = client.put(path, json=payload)
                updated.raise_for_status()
                self.assertEqual(updated.json()["category"], "Guides")
            # A typed label is saved immediately; malformed field types still fail validation.
            client.put(path, json={"category": "New label"}).raise_for_status()
            self.assertIn("New label", [c["name"] for c in client.get(base + "/categories").json()])
            self.assertEqual(client.put(path, json={"category": 42}).status_code, 422)

    def test_upload_accepts_typed_category_or_defaults_in_one_request(self):
        from fastapi.testclient import TestClient
        from document_server import create_app

        with tempfile.TemporaryDirectory() as folder, management_client(Path(folder)) as client:
            client.post("/kb-api/spaces/manuals").raise_for_status()
            base = "/kb-api/manuals"
            original = None
            for i, label in enumerate((None, "", "   ", "  临时资料  ")):
                raw = f"# Guide {i}\n\nIndependent content {i}.".encode()
                response = client.post(base + "/upload", data={} if label is None else {"category": label},
                                       files={"file": (f"guide-{i}.md", raw)})
                response.raise_for_status()
                item = response.json()
                self.assertEqual(item["category"], label.strip() if label and label.strip() else DEFAULT_CATEGORY)
                self.assertEqual(item["state"], "ready")
                self.assertEqual(client.get(base + f"/versions/{item['id']}/raw").content, raw)
                original = raw
            categories = client.get(base + "/categories").json()
            self.assertEqual({c["name"] for c in categories}, {DEFAULT_CATEGORY, "临时资料"})
            repeat = client.post(base + "/upload", files={"file": ("copy.md", original)}).json()
            self.assertTrue(repeat["duplicate"])
            self.assertEqual(repeat["category"], "临时资料")
            changed = client.post(base + "/upload", data={"category": "培训资料"},
                                  files={"file": ("copy.md", original)}).json()
            self.assertEqual(changed["id"], repeat["id"])
            self.assertEqual(changed["category"], "培训资料")

    def test_upload_process_edit_check_publish_and_replace_version(self):
        from fastapi.testclient import TestClient
        from document_server import create_app

        with tempfile.TemporaryDirectory() as folder, management_client(Path(folder)) as client:
            self.assertEqual(client.post("/kb-api/spaces/manuals").status_code, 200)
            base = "/kb-api/manuals"
            client.post(base + "/categories", json={"content": "Guides"}).raise_for_status()
            raw = "第一条 设备使用\n禁止带电拆卸。\n\n第二条 售后\n保修期为五个月。".encode()
            item = client.post(base + "/upload", files={"file": ("manual.txt", raw)}).json()
            self.assertEqual(client.get(base + f"/versions/{item['id']}/raw").content, raw)
            duplicate = client.post(base + "/upload", files={"file": ("copy.txt", raw)}).json()
            self.assertTrue(duplicate["duplicate"])

            def process(version):
                path = base + f"/versions/{version}"
                client.put(path, json={"category": "Guides", "tags": ["设备"]}).raise_for_status()
                job = client.post(path + "/prepare", json={"ocr": False}).json()["id"]
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    state = next(j for j in client.get(base + "/jobs").json() if j["id"] == job)
                    if state["status"] not in {"queued", "running"}:
                        break
                    time.sleep(.02)
                self.assertEqual(state["status"], "complete", state)
                return client.get(path + "/runs").json()[0]["id"]

            run = process(item["id"])
            draft_path = base + f"/runs/{run}"
            draft = client.get(draft_path).json()
            self.assertTrue(draft["extraction"]["id"])
            note = draft["notes"][0]
            client.post(draft_path + "/check").raise_for_status()
            client.put(draft_path + f"/notes/{note['id']}",
                       json={"content": note["content"] + "\n"}).raise_for_status()
            # Editing invalidates approval even when the change is only in the working notes.
            self.assertEqual(client.post(draft_path + "/publish").status_code, 400)
            client.post(draft_path + "/check").raise_for_status()
            client.post(draft_path + "/publish").raise_for_status()
            first = client.post(base + "/search", json={"question": "保修期"}).json()
            self.assertIn("五个月", str(first["citations"]))
            self.assertEqual(client.put(draft_path + f"/notes/{note['id']}",
                json={"content": note["content"]}).status_code, 400)

            changed = raw.decode().replace("五个月", "七个月").encode()
            newer = client.post(base + "/upload", data={"document_id": item["document_id"]},
                               files={"file": ("manual.txt", changed)}).json()
            next_run = process(newer["id"])
            before_publish = client.post(base + "/search", json={"question": "保修期"}).json()
            self.assertEqual(before_publish["release_id"], first["release_id"])
            client.post(base + f"/runs/{next_run}/check").raise_for_status()
            client.post(base + f"/runs/{next_run}/publish").raise_for_status()
            after = client.post(base + "/search", json={"question": "保修期"}).json()
            self.assertIn("七个月", str(after["citations"]))
            self.assertNotIn("五个月", str(after["citations"]))
            self.assertEqual(after["citations"][0]["version"], 2)


if __name__ == "__main__":
    unittest.main()
