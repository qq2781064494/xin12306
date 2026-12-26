"""Verify original-file persistence and catalog metadata independently of indexing."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kb_documents import DEFAULT_CATEGORY, library


class DocumentCatalogTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.content = b"# Guide\n\nOpening hours."

    def test_default_category_and_original_survive_invalid_metadata(self):
        with library(self.root, "main", create=True) as catalog:
            upload = catalog.upload("guide.md", BytesIO(self.content))
            self.assertEqual(upload["state"], "ready")
            self.assertEqual(upload["category"], DEFAULT_CATEGORY)
            self.assertEqual(Path(upload["raw_path"]).read_bytes(), self.content)
            with self.assertRaises(ValueError):
                catalog.classify(upload["id"], "Services", title="")

        # Reopening the catalog models a later request after the failed classification.
        with library(self.root, "main") as catalog:
            self.assertEqual(catalog.version(upload["id"])["category"], DEFAULT_CATEGORY)
            classified = catalog.classify(upload["id"], "Services", kind="Guide", tags=[" hours ", "hours"])
            self.assertEqual(classified["state"], "ready")
            self.assertEqual(classified["raw_path"], upload["raw_path"])
        with library(self.root, "main") as catalog:
            saved = catalog.version(upload["id"])
            self.assertEqual((saved["category"], saved["kind"], saved["tags"]), ("Services", "Guide", ["hours"]))
            self.assertEqual(Path(saved["raw_path"]).read_bytes(), self.content)

    def test_repeated_bytes_reuse_existing_version_and_changed_bytes_keep_history(self):
        with library(self.root, "main", create=True) as catalog:
            first = catalog.upload("guide.md", BytesIO(self.content))
            retry = catalog.upload("copy.md", BytesIO(self.content))
            self.assertTrue(retry["duplicate"])
            self.assertEqual(retry["id"], first["id"])
            updated = self.content + b" Open daily."
            second = catalog.upload("guide.md", BytesIO(updated), document_id=first["document_id"])
            self.assertEqual(second["document_id"], first["document_id"])
            self.assertEqual([row["number"] for row in catalog.versions()], [2, 1])
            self.assertEqual(Path(first["raw_path"]).read_bytes(), self.content)
            self.assertEqual(Path(second["raw_path"]).read_bytes(), updated)

    def test_legacy_null_categories_are_assigned_default_on_reopen(self):
        with library(self.root, "main", create=True) as catalog:
            original = catalog.upload("guide.md", BytesIO(self.content))
            with catalog.db:
                catalog.db.execute("UPDATE versions SET category_id=NULL WHERE id=?", (original["id"],))
                catalog.db.execute("PRAGMA user_version = 0")
        # Model a pre-fix catalog being opened by the new server, without uploading again.
        with library(self.root, "main") as catalog:
            saved = catalog.version(original["id"])
            self.assertEqual(saved["category"], DEFAULT_CATEGORY)
            self.assertEqual(saved["state"], "ready")
            self.assertEqual(Path(saved["raw_path"]).read_bytes(), self.content)
            self.assertEqual(catalog.db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_identical_uploads_in_different_spaces_have_separate_catalogs(self):
        with library(self.root, "first", create=True) as catalog:
            catalog.categories("Local")
            first = catalog.upload("guide.md", BytesIO(self.content))
        with library(self.root, "second", create=True) as catalog:
            self.assertEqual(catalog.categories(), [])
            self.assertEqual(catalog.versions(first["id"]), [])
            second = catalog.upload("guide.md", BytesIO(self.content))
            self.assertFalse(second["duplicate"])
            self.assertNotEqual(first["raw_path"], second["raw_path"])
            classified = catalog.classify(second["id"], "Local")
            self.assertEqual(classified["category"], "Local")
            self.assertEqual(len(catalog.categories()), 2)

    def test_pdf_accepts_metadata_before_extraction(self):
        # A type signature is sufficient for intake even when text extraction is deferred.
        original = b"%PDF-1.7\n%%EOF"
        with library(self.root, "main", create=True) as catalog:
            catalog.categories("Guides")
            pdf = catalog.upload("manual.pdf", BytesIO(original))
            classified = catalog.classify(pdf["id"], "Guides")
            self.assertEqual((classified["file_type"], classified["state"]), ("pdf", "ready"))
            self.assertIsNone(classified["published_run"])
            self.assertEqual(Path(classified["raw_path"]).read_bytes(), original)
