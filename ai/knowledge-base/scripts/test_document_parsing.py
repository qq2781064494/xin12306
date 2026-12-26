"""Regression cases for real Office/PDF bytes, cached OCR and extractive knowledge generation."""

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kb_core import ROOT, load
from kb_document_icm import prepare, check_draft
from kb_document_search import publish_demo, search_documents
from kb_documents import library
from kb_rule_curation import pieces

sys.path.insert(0, str(ROOT))


def create_samples(folder):
    """Generate independent fixtures. No railway questions or expected retrieval IDs are used."""
    import fitz
    from PIL import Image, ImageDraw, ImageFont
    from pptx import Presentation
    from pptx.util import Inches

    (folder / "manual.txt").write_bytes(
        "第一条 使用须知\n下列操作不得进行。\n\n（一）带电拆机；\n\n（二）未备份清除数据（恢复测试除外）。\n\n第二条 支持\n联系服务人员。".encode("gb18030"))
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((50, 70), "Vega service policy")
    page.insert_text((50, 100), "Warranty lasts five months.")
    pdf.save(folder / "policy.pdf")
    pdf.close()
    image = Image.new("RGB", (1000, 200), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 46)
    draw.text((20, 50), "Vega warranty expires in June.", fill="black", font=font)
    image.save(folder / "scan.png")
    pdf = fitz.open()
    page = pdf.new_page(width=1000, height=200)
    page.insert_image(page.rect, filename=str(folder / "scan.png"))
    pdf.save(folder / "scan.pdf")
    pdf.close()
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Vega maintenance"
    shape = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(7), Inches(1))
    shape.text = "Disconnect power before service."
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(4), Inches(6), Inches(1)).table
    for cell, text in zip([c for r in table.rows for c in r.cells], ["Item", "Limit", "Weight", "5 kg"]):
        cell.text = text
    slide.notes_slide.notes_text_frame.text = "Internal presenter note."
    deck.save(folder / "training.pptx")
    return folder


@unittest.skipUnless(importlib.util.find_spec("fitz") and importlib.util.find_spec("pptx"),
                     "Install requirements-documents.txt for document fixtures")
class ParsingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.files = self.root / "files"
        self.files.mkdir()
        create_samples(self.files)
        context = library(self.root, "manuals", create=True)
        self.store = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.store.categories("Guides")

    def draft(self, name, options=None):
        path = self.files / name
        with path.open("rb") as stream:
            item = self.store.upload(name, stream)
        self.store.classify(item["id"], "Guides")
        draft = prepare(self.store, item["id"], options=options)
        return item, draft, load(Path(draft["draft"]) / "blocks.json")

    def test_chinese_encoding_nested_negation_and_snapshot_integrity(self):
        item, draft, blocks = self.draft("manual.txt")
        check_draft(self.store, draft["run_id"])
        notes = list((Path(draft["draft"]) / "concepts").glob("*.md"))
        self.assertTrue(any("下列操作不得进行。" in n.read_text() and "恢复测试除外" in n.read_text() for n in notes))
        with patch("kb_document_icm.parse_document", side_effect=AssertionError("reparsed")):
            publish_demo(self.store, draft["run_id"])
        self.assertTrue(search_documents(self.store, "备份")["citations"])
        self.assertTrue(all("line_start" in b["locator"] for b in blocks.values()))
        self.assertEqual(len(pieces("1.1 编号\n1.2 编号")), 1)
        self.assertTrue(Path(item["raw_path"]).exists())

    def test_pdf_original_and_page_locator_survive_publication(self):
        _, draft, blocks = self.draft("policy.pdf")
        check_draft(self.store, draft["run_id"])
        publish_demo(self.store, draft["run_id"])
        result = search_documents(self.store, "Warranty")
        self.assertIn("five months", str(result["citations"]))
        self.assertEqual(result["citations"][0]["sources"][0]["locator"]["page"], 1)
        self.assertTrue(all("bbox" in block["locator"] for block in blocks.values()))

    def test_presentation_tables_and_optional_presenter_notes(self):
        item, draft, blocks = self.draft("training.pptx")
        self.assertNotIn("Internal presenter note.", str(blocks))
        self.assertIn("5 kg", str(blocks))
        self.assertTrue(all(b["locator"]["slide"] == 1 for b in blocks.values()))
        revised = prepare(self.store, item["id"], options={"notes": True})
        revised_blocks = load(Path(revised["draft"]) / "blocks.json")
        self.assertIn("Internal presenter note.", str(revised_blocks))
        check_draft(self.store, revised["run_id"])

    @unittest.skipUnless(shutil.which("soffice"), "LibreOffice is needed for legacy PPT")
    def test_legacy_ppt_conversion_keeps_original_and_slide_locations(self):
        # Generate real OLE PowerPoint bytes, then exercise the independent upload converter.
        result = subprocess.run([shutil.which("soffice"),
            f"-env:UserInstallation={(self.root / 'office-profile').as_uri()}",
            "--headless", "--convert-to", "ppt:MS PowerPoint 97", "--outdir", str(self.files),
            str(self.files / "training.pptx")], capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        original = (self.files / "training.ppt").read_bytes()
        self.assertTrue(original.startswith(bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")))
        item, draft, blocks = self.draft("training.ppt")
        self.assertEqual(Path(item["raw_path"]).read_bytes(), original)
        self.assertIn("Disconnect power", str(blocks))
        self.assertTrue(all(b["locator"]["slide"] == 1 for b in blocks.values()))
        check_draft(self.store, draft["run_id"])

    def test_changing_extraction_options_after_publication_builds_fresh_notes(self):
        item, draft, _ = self.draft("training.pptx")
        check_draft(self.store, draft["run_id"])
        publish_demo(self.store, draft["run_id"])
        self.store.classify(item["id"], "Guides", tags=["reviewed"])
        updated = prepare(self.store, item["id"], options={"notes": True})
        self.assertIn("Internal presenter note", str(load(Path(updated["draft"]) / "blocks.json")))
        check_draft(self.store, updated["run_id"])

    def test_utf16_bom_is_accepted_at_upload_and_decoded(self):
        (self.files / "unicode.txt").write_bytes("第一条 使用范围\n仅限校内使用。".encode("utf-16"))
        item, draft, blocks = self.draft("unicode.txt")
        self.assertEqual(item["file_type"], "txt")
        self.assertIn("仅限校内", str(blocks))
        check_draft(self.store, draft["run_id"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS offline OCR integration")
    def test_scanned_pdf_is_read_by_local_ocr_and_not_reprocessed_during_check(self):
        _, draft, blocks = self.draft("scan.pdf")
        self.assertTrue(any("Vega" in b["text"] for b in blocks.values()), draft)
        self.assertTrue(any(b["source_method"] in {"apple_vision", "tesseract"} for b in blocks.values()))
        with patch("kb_document_icm.parse_document", side_effect=AssertionError("reparsed")):
            check_draft(self.store, draft["run_id"])


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=Path)
    args = parser.parse_args()
    if args.samples:
        args.samples.mkdir(parents=True, exist_ok=True)
        create_samples(args.samples)
    else:
        unittest.main(argv=[sys.argv[0]])
