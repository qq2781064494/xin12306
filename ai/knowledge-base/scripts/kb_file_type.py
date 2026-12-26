"""Identify an uploaded original without extracting archives or processing document text."""

from __future__ import annotations

import codecs
import re
from pathlib import Path
from zipfile import BadZipFile, ZipFile


MIME_TYPES = {
    "pdf": "application/pdf", "zip": "application/zip",
    "ppt": "application/vnd.ms-powerpoint", "doc": "application/msword",
    "xls": "application/vnd.ms-excel",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "txt": "text/plain", "md": "text/markdown", "html": "text/html",
    "csv": "text/csv", "json": "application/json", "jsonl": "application/x-ndjson",
    "js": "text/javascript", "unknown": "application/octet-stream",
}
OFFICE_PARTS = {
    "ppt/presentation.xml": "pptx", "word/document.xml": "docx", "xl/workbook.xml": "xlsx",
}
TEXT_FORMATS = {"txt", "md", "csv", "json", "jsonl", "js"}
ALIASES = {"htm": "html", "markdown": "md", "text": "txt"}


def _zip_kind(path: Path) -> tuple[str, str]:
    # Read the central directory only. A generic ZIP with a renamed suffix is still a ZIP.
    try:
        with ZipFile(path) as archive:
            names = set(archive.namelist())
    except (BadZipFile, UnicodeError, NotImplementedError):
        return "unknown", "uncertain"
    parts = names.intersection(OFFICE_PARTS)
    if not parts:
        return "zip", "detected"
    if len(parts) != 1:
        return "zip", "uncertain"
    kind = OFFICE_PARTS[parts.pop()]
    return kind, "detected" if "[Content_Types].xml" in names else "uncertain"


def _identify(path: Path, expected: str) -> tuple[str, str]:
    with path.open("rb") as source:
        header = source.read(8192)
    if header.startswith(b"%PDF-"):
        return "pdf", "detected" if re.match(rb"%PDF-\d\.\d", header) else "uncertain"
    if header.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return _zip_kind(path)
    if header.startswith(bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")):
        # OLE identifies a container shared by several older Office formats.
        return (expected if expected in {"ppt", "doc", "xls"} else "unknown"), "uncertain"

    # UTF-16/32 text contains NUL bytes; its BOM must be checked before binary detection.
    if expected in {"txt", "md"} and header.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE,
                                                       codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return expected, "detected"

    # A short sample can end halfway through a multi-byte character.
    try:
        decoder = codecs.getincrementaldecoder("utf-8-sig")()
        sample = decoder.decode(header, final=len(header) < 8192).lstrip()
    except UnicodeDecodeError:
        if expected in {"txt", "md"}:
            # Text decoding and explicit user encoding are handled by the extraction stage.
            return expected, "uncertain"
        return "unknown", "uncertain"
    if not sample or re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", sample):
        return "unknown", "uncertain"
    if re.match(r"<(?:!doctype\s+html|html|head|body)\b", sample, re.IGNORECASE):
        return "html", "detected"
    if expected in TEXT_FORMATS:
        return expected, "detected"
    return "txt", "uncertain"


def detect_file_type(path: Path, filename: str) -> dict:
    """Keep the client's suffix separate from the observed format of the stored bytes."""
    extension = Path(filename).suffix.lower().lstrip(".")
    expected = ALIASES.get(extension, extension)
    kind, status = _identify(path, expected)
    if expected and kind != "unknown" and kind != expected:
        status = "mismatch"
    return {"file_type": kind, "extension": extension, "mime_type": MIME_TYPES[kind], "type_status": status}
