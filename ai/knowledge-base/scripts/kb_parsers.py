"""Local extraction with format-specific locators and explicit partial-page warnings."""

import codecs
import csv
import io
import json
import platform
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

PARSER_VERSION = "local-document-2"
DEFAULT_OPTIONS = {"ocr": True, "languages": "eng", "notes": False, "hidden_slides": False, "encoding": "auto"}


def parser_environment():
    """Record installed engines so a dependency update creates a new extraction snapshot."""
    engines = {"system": platform.platform(), "ocr": "tesseract" if shutil.which("tesseract") else
               "apple_vision" if platform.system() == "Darwin" else "unavailable"}
    for package in ("PyMuPDF", "python-pptx"):
        try:
            engines[package] = version(package)
        except PackageNotFoundError:
            engines[package] = "unavailable"
    return engines


def decode_text(raw, encoding="auto"):
    """Strict decoding keeps corrupt source bytes out of published quotations."""
    if encoding != "auto":
        return raw.decode(encoding)
    for bom, name in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                      (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(bom):
            return raw.decode(name)
    for name in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(name)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法解码，请在解析选项指定文件编码")


def text_sections(text, title):
    """Use headings and blank paragraphs, keeping source line ranges and fenced code intact."""
    lines = text.splitlines(keepends=True)
    next_text, upcoming = [""] * len(lines), ""
    for position in range(len(lines) - 1, -1, -1):
        next_text[position] = upcoming
        if lines[position].strip():
            upcoming = lines[position].strip()
    start, heading, fence, in_section = 0, title, "", False
    for i, line in enumerate([*lines, "# EOF"]):
        marker = re.match(r"^\s*(\x60{3,}|~{3,})", line)
        if marker:
            fence = "" if fence and marker[1].startswith(fence) else marker[1]
        match = re.match(r"^\s*(?:#{1,6}\s+(.+)|(第[一二三四五六七八九十百零\d]+[章节条].*))$", line.strip())
        following = next_text[i] if i < len(lines) and not line.strip() else ""
        list_follows = re.match(r"(?:\d+[．.、]|[（(][一二三四五六七八九十\d]+[）)])", following)
        # Blank lines inside an article or before list items do not detach the governing sentence.
        boundary = i == len(lines) or (not fence and (match or
            (not line.strip() and not in_section and not list_follows)))
        if not boundary:
            continue
        body = "".join(lines[start:i])
        if body.strip():
            yield {"title": heading, "text": body, "locator": {"line_start": start + 1, "line_end": i},
                   "kind": "paragraph", "source_method": "native_text"}
        # An article's leading qualifier stays in its quoted text.
        start = i if match and match[2] else i + 1
        if match:
            heading = (match[1] or match[2]).strip()
            in_section = i < len(lines)


def ocr_image(image, locator, options, workspace):
    """Tesseract emits words and boxes with no language-model service."""
    image_path = workspace / "ocr.png"
    image.save(image_path)
    if not shutil.which("tesseract") and platform.system() == "Darwin":
        from kb_core import ROOT
        binary = ROOT / "runtime/ocr/vision-ocr"
        binary.parent.mkdir(parents=True, exist_ok=True)
        if not binary.exists():
            with tempfile.TemporaryDirectory(dir=binary.parent) as temp:
                compiled_binary = Path(temp) / "vision-ocr"
                compiled = subprocess.run(["swiftc", "-module-cache-path", str(binary.parent / "modules"),
                    str(Path(__file__).with_name("vision_ocr.swift")), "-o", str(compiled_binary)],
                    capture_output=True, timeout=120)
                if compiled.returncode:
                    return [], {"locator": locator, "reason": "本地识字引擎编译失败，请检查 Command Line Tools"}
                # Concurrent command-line jobs can only observe a complete executable.
                compiled_binary.replace(binary)
        result = subprocess.run([str(binary), str(image_path)], capture_output=True, text=True, timeout=120)
        if result.returncode:
            return [], {"locator": locator, "reason": "本地图片识字失败"}
        rows = json.loads(result.stdout)
        blocks = [{"title": "", "text": row["text"], "source_method": "apple_vision",
                   "kind": "paragraph", "locator": {**locator, "ocr_bbox": row["bbox"],
                       "ocr_coordinates": "normalized_bottom_left"}} for row in rows]
        return blocks, None if blocks else {"locator": locator, "reason": "图片未读到文字"}
    if not shutil.which("tesseract"):
        return [], {"locator": locator, "reason": "本机未安装 Tesseract，图片文字待识别"}
    result = subprocess.run(["tesseract", str(image_path), "stdout", "-l", options["languages"], "tsv"],
                            capture_output=True, text=True, timeout=180)
    if result.returncode:
        return [], {"locator": locator, "reason": "OCR 失败，请检查语言包或原图"}
    paragraphs = defaultdict(list)
    for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
        if row.get("text", "").strip():
            paragraphs[(row["block_num"], row["par_num"])].append(row)
    blocks = []
    for rows in paragraphs.values():
        text = " ".join(row["text"].strip() for row in rows)
        boxes = [[int(row[k]) for k in ("left", "top", "width", "height")] for row in rows]
        blocks.append({"title": "", "text": text, "locator": {**locator, "ocr_word_boxes": boxes},
                       "kind": "paragraph", "source_method": "tesseract"})
    return blocks, None if blocks else {"locator": locator, "reason": "OCR 未读到文字"}


def pdf_blocks(path, options, workspace):
    import fitz
    from PIL import Image

    blocks, warnings = [], []
    with fitz.open(path) as pdf:
        if pdf.needs_pass:
            raise ValueError("PDF 已加密，请先提供可读取的文件")
        for number, page in enumerate(pdf, 1):
            text_blocks = [b for b in page.get_text("blocks", sort=True) if b[6] == 0 and b[4].strip()]
            try:
                tables = page.find_tables().tables
            except Exception:
                # A malformed drawing must not hide the page's otherwise usable text.
                tables = []
                warnings.append({"locator": {"page": number}, "reason": "表格结构未恢复，请核对原页"})
            regions = [tuple(table.bbox) for table in tables]
            for table in tables:
                rows = table.extract()
                blocks.append({"title": f"第 {number} 页表格", "text": "\n".join(
                    " | ".join((cell or "").replace("\n", " ") for cell in row) for row in rows),
                    "kind": "table", "source_method": "pdf_native",
                    "locator": {"page": number, "bbox": list(table.bbox), "table_rows": rows}})
            for x0, y0, x1, y1, text, *_ in text_blocks:
                # Table cells are already retained together with their column headers.
                if any(a <= (x0+x1)/2 <= c and b <= (y0+y1)/2 <= d for a,b,c,d in regions):
                    continue
                blocks.append({"title": f"第 {number} 页", "text": text, "kind": "paragraph",
                               "source_method": "pdf_native",
                               "locator": {"page": number, "bbox": [x0,y0,x1,y1]}})
            if not text_blocks and not tables:
                if options["ocr"]:
                    pix = page.get_pixmap(dpi=180, colorspace=fitz.csRGB)
                    image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    found, warning = ocr_image(image, {"page": number, "render_dpi": 180}, options, workspace)
                    for block in found:
                        block["title"] = f"第 {number} 页"
                    blocks.extend(found)
                    if warning:
                        warnings.append(warning)
                elif page.get_images():
                    warnings.append({"locator": {"page": number}, "reason": "扫描页等待 OCR"})
            elif page.get_images():
                for img in page.get_images():
                    for rect in page.get_image_rects(img[0]):
                        if rect.get_area() < page.rect.get_area() * .03:
                            continue
                        # Native text on top of an image is already captured. OCR isolated image regions.
                        if any(rect.contains(fitz.Point((b[0]+b[2])/2, (b[1]+b[3])/2)) for b in text_blocks):
                            continue
                        loc = {"page": number, "bbox": list(rect), "render_dpi": 180}
                        if options["ocr"]:
                            pix = page.get_pixmap(clip=rect, dpi=180, colorspace=fitz.csRGB)
                            image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                            found, warning = ocr_image(image, loc, options, workspace)
                            for block in found:
                                block["title"] = f"第 {number} 页图片"
                            blocks.extend(found)
                            if warning:
                                warnings.append(warning)
                        else:
                            warnings.append({"locator": loc, "reason": "图片文字待核对"})
    return blocks, warnings


def slide_blocks(path, options, workspace):
    from PIL import Image
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    blocks, warnings = [], []
    deck = Presentation(path)

    def shapes(items, slide_number, title, ancestors=()):
        for shape in items:
            loc = {"slide": slide_number, "shape_id": shape.shape_id,
                   "group_ids": list(ancestors), "bbox": [shape.left, shape.top, shape.width, shape.height],
                   "coordinate_system": "EMU"}
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                shapes(shape.shapes, slide_number, title, (*ancestors, shape.shape_id))
            elif shape.has_table:
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                blocks.append({"title": title, "text": "\n".join(" | ".join(row) for row in rows),
                               "locator": {**loc, "table_rows": rows}, "kind": "table",
                               "source_method": "pptx_native"})
            elif shape.has_text_frame and shape.text.strip():
                text = "\n".join("  " * p.level + p.text for p in shape.text_frame.paragraphs)
                blocks.append({"title": title, "text": text, "locator": loc, "kind": "paragraph",
                               "source_method": "pptx_native"})
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                if options["ocr"]:
                    try:
                        image = Image.open(io.BytesIO(shape.image.blob)).convert("RGB")
                        found, warning = ocr_image(image, loc, options, workspace)
                        for block in found:
                            block["title"] = title
                        blocks.extend(found)
                        if warning:
                            warnings.append(warning)
                    except (OSError, ValueError):
                        warnings.append({"locator": loc, "reason": "图片格式无法识别，请查看原页"})
                else:
                    warnings.append({"locator": loc, "reason": "图片等待 OCR 或人工核对"})
            elif shape.has_chart:
                warnings.append({"locator": loc, "reason": "图表需核对，当前保留相邻文字"})

    for number, slide in enumerate(deck.slides, 1):
        if slide._element.get("show") == "0" and not options["hidden_slides"]:
            continue
        title = (slide.shapes.title.text.strip() if slide.shapes.title else "") or f"第 {number} 页"
        shapes(slide.shapes, number, title)
        if options["notes"] and slide.has_notes_slide:
            text = slide.notes_slide.notes_text_frame.text
            if text.strip():
                blocks.append({"title": title + " · 备注", "text": text,
                               "locator": {"slide": number, "notes": True}, "kind": "notes",
                               "source_method": "pptx_native"})
    return blocks, warnings


def parse_document(item, folder, options):
    """Converters receive a generated filename and an isolated Office profile."""
    path, kind = Path(item["raw_path"]), item["file_type"]
    warnings = []
    if kind == "ppt":
        executable = shutil.which("soffice")
        if not executable:
            raise ValueError("旧版 PPT 需要 LibreOffice，请安装后重试")
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.ppt"
            shutil.copyfile(path, source)
            result = subprocess.run([executable, f"-env:UserInstallation={(Path(temp)/'profile').as_uri()}",
                "--headless", "--convert-to", "pptx", "--outdir", str(folder), str(source)],
                capture_output=True, timeout=120)
            path = folder / "source.pptx"
            if result.returncode or not path.is_file():
                raise ValueError("PPT 转换失败，原文件已保留")
        kind = "pptx"
    if kind == "pdf":
        blocks, warnings = pdf_blocks(path, options, folder)
    elif kind == "pptx":
        blocks, warnings = slide_blocks(path, options, folder)
    elif kind == "txt":
        blocks = list(text_sections(decode_text(path.read_bytes(), options["encoding"]), item["title"]))
    else:
        raise ValueError("Unsupported parser")
    blocks = [block for block in blocks if block["text"].strip()]
    if not blocks:
        details = "；".join(w["reason"] for w in warnings)
        raise ValueError("未取得正文，请核对扫描页、图片或文件编码后重新处理" + (f"：{details}" if details else ""))
    return {f"b{i}": block for i, block in enumerate(blocks, 1)}, warnings
