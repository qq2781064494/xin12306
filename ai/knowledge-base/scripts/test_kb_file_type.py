"""Check upload metadata independently of content parsers and the retrieval index."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from kb_file_type import detect_file_type


class FileTypeTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # The stored object has no extension, even when the client filename has several.
        self.path = Path(directory.name) / "opaque"

    def test_pdf_signature_overrides_a_misleading_suffix(self):
        self.path.write_bytes(b"%PDF-1.7\n%%EOF")
        result = detect_file_type(self.path, "rules.v1.TXT")
        self.assertEqual(result, {"file_type": "pdf", "extension": "txt",
                                  "mime_type": "application/pdf", "type_status": "mismatch"})
        self.assertEqual(detect_file_type(self.path, "rules")["type_status"], "detected")

    def test_office_containers_use_member_names_only(self):
        for kind, part in (("docx", "word/document.xml"), ("pptx", "ppt/presentation.xml"),
                           ("xlsx", "xl/workbook.xml")):
            with self.subTest(kind=kind):
                with ZipFile(self.path, "w") as archive:
                    archive.writestr("[Content_Types].xml", "")
                    archive.writestr(part, "")
                with patch.object(ZipFile, "open", side_effect=AssertionError("read archive member")):
                    result = detect_file_type(self.path, "topic." + kind.upper())
                self.assertEqual((result["file_type"], result["type_status"]), (kind, "detected"))

    def test_renamed_zip_and_legacy_office(self):
        with ZipFile(self.path, "w") as archive:
            archive.writestr("notes.txt", "example")
        result = detect_file_type(self.path, "notes.docx")
        self.assertEqual((result["file_type"], result["type_status"]), ("zip", "mismatch"))
        self.path.write_bytes(bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1"))
        result = detect_file_type(self.path, "slides.ppt")
        self.assertEqual((result["file_type"], result["type_status"]), ("ppt", "uncertain"))

    def test_empty_binary_and_invalid_zip_are_uncertain(self):
        for data in (b"", b"\x00binary", b"PK\x03\x04truncated", b"\xff\xfe"):
            with self.subTest(data=data):
                self.path.write_bytes(data)
                result = detect_file_type(self.path, "guide.pdf")
                self.assertEqual((result["file_type"], result["type_status"]), ("unknown", "uncertain"))

    def test_text_sample_boundary_and_html(self):
        # Deliberately split a UTF-8 character across the end of the sample.
        self.path.write_bytes(b"x" * 8191 + "\u6587".encode())
        for extension in ("txt", "md", "jsonl"):
            result = detect_file_type(self.path, "guide." + extension)
            self.assertEqual((result["file_type"], result["type_status"]), (extension, "detected"))
        self.assertEqual(detect_file_type(self.path, "guide.pdf")["type_status"], "mismatch")
        self.path.write_bytes(b"\xef\xbb\xbf  <!DOCTYPE html>")
        result = detect_file_type(self.path, "guide.htm")
        self.assertEqual((result["file_type"], result["type_status"]), ("html", "detected"))
