"""Configuration control tests: no external service, personal files or credentials."""

import json
from pathlib import Path
import tempfile
import unittest

import yaml
from xin_config import ConfigError, load, project_root
from xin_config.runtime import resolve


class FakeNacos:
    def __init__(self):
        self.documents = {}
        for path in (project_root() / "config/nacos").glob("*/*.yaml"):
            self.documents[path.parent.name, path.name] = yaml.safe_load(path.read_text())
        self.documents["IDENTITY", "member-jwt.yaml"]["auth.jwt-secret"] = "test-only-member-signing-key"
        self.calls = []

    def get_config(self, name, group, **options):
        self.calls.append((group, name, options))
        value = self.documents.get((group, name))
        return yaml.safe_dump(value) if value is not None else None


class ConfigurationTest(unittest.TestCase):
    def test_no_disk_snapshot_and_only_required_groups(self):
        client = FakeNacos()
        snapshot = load("knowledge", client=client)
        self.assertEqual(snapshot.get("kb.retrieval.max-hops"), 2)
        self.assertTrue(all(options["no_snapshot"] for _, _, options in client.calls))
        self.assertNotIn("MEMO", {group for group, _, _ in client.calls})

    def test_shared_references_preserve_types(self):
        values = resolve({"port": 1234, "listener": "${port}", "url": "http://host:${port}"})
        self.assertEqual(values["listener"], 1234)
        self.assertEqual(values["url"], "http://host:1234")

    def test_circular_or_missing_reference_is_rejected(self):
        for values in ({"a":"${a}"}, {"a":"${b}"}):
            with self.assertRaises(ConfigError):
                resolve(values)

    def test_duplicate_sources_are_rejected(self):
        client = FakeNacos()
        client.documents["KNOWLEDGE", "runtime.yaml"]["infra.mysql.host"] = "different-host"
        with self.assertRaises(ConfigError):
            load("knowledge", client=client)

    def test_missing_remote_config_does_not_fallback(self):
        client = FakeNacos()
        del client.documents["KNOWLEDGE", "runtime.yaml"]
        with self.assertRaises(ConfigError):
            load("knowledge", client=client)

    def test_invalid_type_does_not_echo_the_rejected_value(self):
        client = FakeNacos()
        client.documents["KNOWLEDGE", "runtime.yaml"]["kb.cache.mb"] = "sensitive-test-value"
        with self.assertRaises(ConfigError) as failure:
            load("knowledge", client=client)
        self.assertNotIn("sensitive-test-value", str(failure.exception))

    def test_snapshot_cannot_be_mutated_by_consumer(self):
        snapshot = load("knowledge", client=FakeNacos())
        sources = snapshot.get("kb.sources")
        sources[0]["project"] = "changed"
        self.assertEqual(snapshot.get("kb.sources")[0]["project"], "xin12306")
        self.assertNotIn("test-only-member-signing-key", json.dumps(snapshot.describe()))

    def test_unknown_key_is_rejected(self):
        client = FakeNacos()
        client.documents["KNOWLEDGE", "runtime.yaml"]["kb.retrival.budget"] = 4
        with self.assertRaises(ConfigError):
            load("knowledge", client=client)

    def test_memo_and_kb_have_one_protocol_version(self):
        root = project_root()
        memo = (root / "ai/memo/requirements.txt").read_text()
        knowledge = (root / "ai/knowledge-base/requirements-documents.txt").read_text()
        self.assertIn("mcp==1.26.0", memo)
        self.assertIn("mcp==1.26.0", knowledge)


if __name__ == "__main__":
    unittest.main()
