"""Registered, parameterized self-service reads; identity is never a tool argument."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from kb_access import AccessDenied

# Table and column names come from the project schema, never from a caller's SQL.
QUERIES = {
    "my_passengers": ("member", "passenger", "id,name,type"),
    "my_tickets": ("member", "ticket", "id,train_date,train_code,start_station,end_station,seat_type"),
    "my_orders": ("business", "confirm_order", "id,date,train_code,start,end,status"),
}


class DependencyUnavailable(Exception):
    def __init__(self, status="unconfigured", reason="Business data source is not configured"):
        super().__init__(reason)
        self.status = status


def self_query(root, access, context, query_id, params=None, *, configuration=None):
    """A single executor serves tools and HTTP with the same bound member predicate."""
    access.revalidate(context)
    context.require("database.self")
    if context.member_id is None:
        raise AccessDenied("No verified member identity is bound to this credential")
    if query_id not in QUERIES:
        raise ValueError("Unknown query_id; arbitrary SQL is not enabled")
    params = params or {}
    if not isinstance(params, dict) or set(params) - {"limit", "offset", "id"}:
        raise ValueError("Only limit, offset and id filters are supported")
    limit, offset = params.get("limit", 20), params.get("offset", 0)
    if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or not 0 <= offset <= 10000:
        raise ValueError("Invalid query budget")
    object_id = params.get("id")
    if object_id is not None and (not str(object_id).isdigit() or len(str(object_id)) > 20):
        raise ValueError("Invalid record filter")
    if configuration is None:
        from kb_config import setting
        configuration = setting("kb.business-data", {})
        from xin_config import current
        from kb_core import ROOT
        if current("knowledge") is None and Path(root).resolve() != ROOT.resolve():
            # Temporary, explicitly supplied library roots are isolated test fixtures.
            # The executable production service initializes Nacos before reaching here.
            path = Path(root) / "config" / "business-data.json"
            if path.is_file():
                configuration = json.loads(path.read_text())
    source_name, table, columns = QUERIES[query_id]
    source = configuration.get(source_name)
    if not source:
        raise DependencyUnavailable()
    dialect = source.get("driver", "mysql")
    if dialect not in {"mysql", "sqlite"}:
        raise DependencyUnavailable(reason="Unsupported configured data source")
    placeholder = "?" if dialect == "sqlite" else "%s"
    projection = ",".join("`" + c + "`" for c in columns.split(","))
    sql = f"SELECT {projection} FROM `{table}` WHERE member_id={placeholder}"
    bindings = [context.member_id]
    if object_id is not None:
        sql += f" AND id={placeholder}"
        bindings.append(str(object_id))
    sql += f" ORDER BY id DESC LIMIT {placeholder} OFFSET {placeholder}"
    bindings.extend([limit + 1, offset])
    access.audit(context, "database." + query_id)
    try:
        if dialect == "sqlite":
            # SQLite mode is useful for isolated local datasets and integration fixtures.
            path = Path(source["path"]).resolve()
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                rows = [dict(row) for row in db.execute(sql, bindings)]
        else:
            import pymysql
            from kb_config import setting
            password = setting("kb.connector-passwords", {}).get(source_name)
            if password is None:
                raise DependencyUnavailable(reason="Business data source credential is not configured")
            with closing(pymysql.connect(host=source["host"], port=source.get("port", 3306),
                    user=source["user"], password=password, database=source["database"],
                    connect_timeout=3, read_timeout=3, write_timeout=3,
                    cursorclass=pymysql.cursors.DictCursor)) as db:
                with db.cursor() as cursor:
                    cursor.execute("SET SESSION TRANSACTION READ ONLY")
                    cursor.execute(sql, bindings)
                    rows = list(cursor.fetchall())
    except DependencyUnavailable:
        raise
    except (OSError, sqlite3.Error, KeyError):
        raise DependencyUnavailable("unavailable", "Business data source is unavailable") from None
    except Exception:
        # Provider errors can contain schema/host details; keep them out of an ordinary response.
        raise DependencyUnavailable("unavailable", "Business data source query failed") from None
    access.revalidate(context)
    for row in rows:
        for key, value in row.items():
            if value is not None and (key == "id" or not isinstance(value, (str, int, float, bool))):
                row[key] = str(value)
    return {"query_id": query_id, "rows": rows[:limit], "truncated": len(rows) > limit,
            "next_offset": offset + limit if len(rows) > limit else None,
            "data_scope": "current_member", "source": source_name, "live": True}
