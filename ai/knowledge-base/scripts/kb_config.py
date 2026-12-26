"""Typed configuration boundary for CLI, HTTP, MCP and background work."""

from xin_config import configure, current


def initialize(*, fixture=None):
    snapshot = current("knowledge") if fixture is None else None
    snapshot = snapshot or configure("knowledge", fixture=fixture)
    from kb_document_runtime import DOCUMENT_CACHE
    # Cache capacities apply when the service is started with a validated snapshot.
    DOCUMENT_CACHE.max_entries = snapshot.get("kb.cache.entries", 4)
    DOCUMENT_CACHE.max_bytes = snapshot.get("kb.cache.mb", 512) * 1024 * 1024
    from kb_parsers import DEFAULT_OPTIONS
    DEFAULT_OPTIONS.update(ocr=snapshot.get("kb.parser.ocr", True),
                           languages=snapshot.get("kb.parser.languages", "eng"))
    return snapshot


def setting(key, default=None):
    snapshot = current("knowledge")
    # Internal library calls/tests may inject values without starting a service.
    # All executable service entrypoints initialize Nacos before accepting work.
    return snapshot.get(key, default) if snapshot else default
