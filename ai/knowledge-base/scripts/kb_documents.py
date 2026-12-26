"""Local document catalog. File intake succeeds independently of parsing and publication."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from kb_core import identifier, now
from kb_file_type import detect_file_type

DEFAULT_CATEGORY = "默认分类"

# Each space has its own SQLite catalog. Category names are labels, never path components.
SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, published_run TEXT
);
CREATE TABLE IF NOT EXISTS versions (
    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
    number INTEGER NOT NULL, filename TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL, format_json TEXT NOT NULL, uploaded_at TEXT NOT NULL,
    title TEXT NOT NULL, category_id INTEGER REFERENCES categories(id),
    tags TEXT NOT NULL DEFAULT '[]', kind TEXT, source_url TEXT,
    draft_run TEXT, UNIQUE(document_id, number)
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id),
    created_at TEXT NOT NULL, status TEXT NOT NULL, error TEXT
);
CREATE TABLE IF NOT EXISTS releases (
    seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
    bundle_hash TEXT NOT NULL, index_hash TEXT NOT NULL
);
"""


@contextmanager
def library(root: Path, space: str, *, create=False):
    """A space is created only by an explicit intake or category operation."""
    directory = root / "library" / identifier(space)
    path = directory / "catalog.sqlite"
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        raise ValueError(f"Unknown document space: {space}")
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        if create:
            db.executescript(SCHEMA)
        store = DocumentLibrary(directory, db)
        store._migrate_default_categories()
        yield store
    finally:
        db.close()


def file_digest(path):
    """Stream large originals instead of reading a whole slide deck into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class DocumentLibrary:
    def __init__(self, directory, db):
        self.directory = directory
        self.db = db

    def _migrate_default_categories(self):
        """Upgrade legacy null categories once, preserving originals and publication snapshots."""
        if self.db.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM versions WHERE category_id IS NULL LIMIT 1").fetchone():
                category_id = self._ensure_category(None)
                self.db.execute("UPDATE versions SET category_id=?,draft_run=NULL WHERE category_id IS NULL",
                                (category_id,))
            self.db.execute("PRAGMA user_version = 1")

    def categories(self, add=None):
        """Administrators define a reusable set of labels independently of file formats."""
        if add is not None:
            if not add.strip():
                raise ValueError("Category name is required")
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO categories(name) VALUES (?)", (add.strip(),))
        return [dict(row) for row in self.db.execute("SELECT * FROM categories ORDER BY name")]

    def _ensure_category(self, name):
        """Resolve a user-entered label in the caller's transaction, defaulting an empty name."""
        name = (name or DEFAULT_CATEGORY).strip() or DEFAULT_CATEGORY
        self.db.execute("INSERT OR IGNORE INTO categories(name) VALUES (?)", (name,))
        return self.db.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()["id"]

    def versions(self, version_id=None):
        """Present working and searchable versions side by side, including failed jobs."""
        rows = self.db.execute("""
            SELECT v.*, c.name AS category, r.status AS run_status, r.error,
                   p.version_id AS published_version, d.published_run
            FROM versions v JOIN documents d ON v.document_id=d.id
            LEFT JOIN categories c ON c.id=v.category_id
            LEFT JOIN runs r ON r.id=v.draft_run
            LEFT JOIN runs p ON p.id=d.published_run
            WHERE (? IS NULL OR v.id=?) ORDER BY v.rowid DESC
        """, (version_id, version_id))
        result = []
        for row in rows:
            item = dict(row)
            item.update(json.loads(item.pop("format_json")))
            item["tags"] = json.loads(item["tags"])
            item["state"] = item.pop("run_status") or (
                "unclassified" if item["category_id"] is None else
                "ready" if self.can_extract(item) else "awaiting_parser"
            )
            item["raw_path"] = str(self.directory / "raw" / item["digest"])
            result.append(item)
        return result

    def version(self, version_id):
        matches = self.versions(version_id)
        if not matches:
            raise ValueError(f"Unknown document version: {version_id}")
        return matches[0]

    @staticmethod
    def can_extract(item):
        # Optional parser/converter failures are recorded by the job; intake still preserves originals.
        return item["type_status"] in {"detected", "uncertain"} and item["file_type"] in {
            "md", "html", "txt", "pdf", "pptx", "ppt",
        }

    def upload(self, filename, stream, document_id=None, *, category=None):
        """Accept a binary upload stream. Store by hash, never by the original file name."""
        name = Path(filename.replace("\\", "/")).name
        if not name or name in {".", ".."}:
            raise ValueError("An original file name is required")
        raw = self.directory / "raw"
        raw.mkdir(exist_ok=True)
        digest = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=raw) as staging:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                staging.write(chunk)
                digest.update(chunk)
            staging.flush()
            if not staging.tell():
                raise ValueError("Empty upload")
            key = digest.hexdigest()
            path = raw / key
            with self.db:
                # Serialize duplicate checks and numbering. An orphaned hash can be reused on retry.
                self.db.execute("BEGIN IMMEDIATE")
                previous = self.db.execute(
                    "SELECT id, document_id FROM versions WHERE digest=?", (key,)
                ).fetchone()
                if previous and document_id is not None and previous["document_id"] != document_id:
                    raise ValueError("This file is already registered under another document")
                target = document_id or uuid4().hex
                if document_id is not None and not self.db.execute(
                    "SELECT 1 FROM documents WHERE id=?", (target,)
                ).fetchone():
                    raise ValueError("Unknown target document")
                if path.exists():
                    if file_digest(path) != key:
                        raise ValueError("Stored original failed integrity check")
                else:
                    path.hardlink_to(staging.name)
                if previous:
                    saved = self.version(previous["id"])
                    # A repeated upload without an explicit choice retains its existing classification.
                    label = category.strip() if category else saved["category"]
                    category_id = self._ensure_category(label)
                    if saved["category_id"] != category_id:
                        self.db.execute("UPDATE versions SET category_id=?,draft_run=NULL WHERE id=?",
                                        (category_id, saved["id"]))
                    return {**self.version(previous["id"]), "duplicate": True}
                detected = detect_file_type(path, name)
                category_id = self._ensure_category(category)
                if document_id is None:
                    self.db.execute("INSERT INTO documents(id) VALUES (?)", (target,))
                number = self.db.execute(
                    "SELECT coalesce(max(number), 0) + 1 FROM versions WHERE document_id=?", (target,)
                ).fetchone()[0]
                version_id = uuid4().hex
                self.db.execute("""
                    INSERT INTO versions(id, document_id, number, filename, digest, size,
                                         format_json, uploaded_at, title, category_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                """, (version_id, target, number, name, key, staging.tell(),
                      json.dumps(detected), now(), Path(name).stem, category_id))
        return {**self.version(version_id), "duplicate": False}

    def classify(self, version_id, category=None, *, title=None, kind=None, tags=None, source_url=None):
        """A metadata change invalidates the draft, while the published snapshot stays readable."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            item = self.version(version_id)
            # Missing fields preserve the saved label; old unclassified uploads get the default.
            category_id = self._ensure_category(item["category"] if category is None else category)
            title = (title if title is not None else item["title"]).strip()
            if not title:
                raise ValueError("Document title is required")
            values = {
                "title": title, "category_id": category_id,
                "tags": item["tags"] if tags is None else list(dict.fromkeys(t.strip() for t in tags if t.strip())),
                "kind": item["kind"] if kind is None else kind.strip(),
                "source_url": item["source_url"] if source_url is None else source_url.strip(),
            }
            if any(item[key] != value for key, value in values.items()):
                self.db.execute("""
                    UPDATE versions SET category_id=:category_id, title=:title, tags=:tags,
                      kind=:kind, source_url=:source_url, draft_run=NULL WHERE id=:id
                """, {**values, "tags": json.dumps(values["tags"], ensure_ascii=False), "id": version_id})
        return self.version(version_id)
