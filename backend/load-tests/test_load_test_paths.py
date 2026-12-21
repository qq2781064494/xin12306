"""Verify result relocation without starting services or modifying benchmark evidence."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import load_test_paths


class LoadTestPathsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.results = self.root / 'results'
        # Keep every test artifact outside the real benchmark archive.
        override = patch.object(load_test_paths, 'RESULTS', self.results)
        override.start()
        self.addCleanup(override.stop)

    def test_new_run_is_private_and_creates_missing_results_parent(self):
        directory = load_test_paths.new_result_directory('strict-full-chain-example')
        self.assertEqual(directory.parent, self.results)
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)

    def test_duplicate_run_preserves_existing_evidence(self):
        directory = load_test_paths.new_result_directory('reliability-example')
        evidence = directory / 'evidence.json'
        evidence.write_text('{"passed": true}', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            load_test_paths.new_result_directory(directory.name)
        self.assertEqual(evidence.read_text(encoding='utf-8'), '{"passed": true}')

    def test_run_name_and_both_previous_layouts_find_the_archive(self):
        directory = load_test_paths.new_result_directory('reliability-example')
        # Historical runs span the repository-root and backend-only directory layouts.
        for recorded in (
            directory.name,
            self.root / 'old-checkout/load-tests' / directory.name,
            self.root / 'old-checkout/backend/load-tests' / directory.name,
            directory,
        ):
            with self.subTest(recorded=recorded):
                self.assertEqual(load_test_paths.resolve_result_directory(recorded), directory)

    def test_explicit_existing_directory_is_respected(self):
        selected = self.root / 'selected-run'
        selected.mkdir()
        self.assertEqual(load_test_paths.resolve_result_directory(selected), selected)

    def test_missing_run_fails_without_creating_an_archive(self):
        with self.assertRaises(FileNotFoundError):
            load_test_paths.resolve_result_directory('missing-run')
        self.assertFalse(self.results.exists())


if __name__ == '__main__':
    unittest.main()
