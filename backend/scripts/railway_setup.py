#!/usr/bin/env python3
"""Back up local schemas and apply the incremental prerequisites for fixed timetables."""

import argparse
import datetime as dt
import gzip
import os
from pathlib import Path
import re
import subprocess
from railway_data import ROOT, mysql, sql_value


def exists(args, table, column=None, index=None):
    if index:
        table_name, key, value = "statistics", "INDEX_NAME", index
    elif column:
        table_name, key, value = "columns", "COLUMN_NAME", column
    else:
        table_name, key, value = "tables", None, None
    query = (f"SELECT COUNT(*) FROM information_schema.{table_name} "
             f"WHERE TABLE_SCHEMA={sql_value(args.database)} AND TABLE_NAME={sql_value(table)}")
    if key:
        query += f" AND {key}={sql_value(value)}"
    # 同名索引扩列时，列必须属于该索引，仅检查表列会跳过升级。
    if index and column:
        query += f" AND COLUMN_NAME={sql_value(column)}"
    return int(mysql(args, query=query).strip()) > 0


def migrate(args, filename, markers):
    present = [exists(args, *marker) for marker in markers]
    if all(present):
        print(f"{args.database}: already applied {filename}", flush=True)
        return
    if any(present):
        raise ValueError(f"Partially applied migration {filename}; inspect schema before proceeding")
    mysql(args, stdin=(ROOT / "sql" / "migrations" / filename).read_text(encoding="utf-8"))
    print(f"{args.database}: applied {filename}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--user")
    parser.add_argument("--password")
    parser.add_argument("--business-database")
    parser.add_argument("--member-database")
    args = parser.parse_args()
    from nacos_database import configure_arguments, database_settings
    business = configure_arguments(args)
    member = database_settings("member")
    args.business_database = args.business_database or business["database"]
    args.member_database = args.member_database or member["database"]
    if any(business[key] != member[key] for key in ("host", "port", "user", "password")):
        raise ValueError("Cross-schema setup requires the same maintenance identity; run separate schema migrations otherwise")
    if not all(re.fullmatch(r"[A-Za-z0-9_]+", name) for name in (args.business_database, args.member_database)):
        raise ValueError("Invalid database name")
    backup_dir = ROOT / "data" / "railway" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    env = dict(os.environ, MYSQL_PWD=args.password)
    # Back up before the first ALTER; never recreate or truncate a user's schema.
    command = ["mysqldump", "--protocol=TCP", f"--host={args.host}", f"--port={args.port}",
               f"--user={args.user}", "--single-transaction", "--skip-lock-tables",
               "--default-character-set=utf8mb4", "--databases", args.business_database, args.member_database]
    payload = subprocess.check_output(command, env=env)
    backup = backup_dir / f"before-fixed-timetable-{stamp}.sql.gz"
    with gzip.open(backup, "wb") as output:
        output.write(payload)
    print(f"Database backup: {backup}", flush=True)

    args.database = args.business_database
    for filename, markers in [
        ("20261202-business-reliability.sql", [("ticket_outbox",), ("order_acceptance",)]),
        ("20261202-business-bounded-retry.sql", [("order_retry",), ("ticket_outbox", "delivery_state")]),
        ("20261207-business-admission-shards.sql", [("sk_token_shard",), ("confirm_order", "admission_shares")]),
        ("20261207-business-background-indexes.sql", [("daily_train_seat", None, "seat_route_carriage"),
                                                   ("confirm_order", None, "order_runnable"),
                                                   ("order_acceptance", None, "acceptance_pending")]),
        ("20261207-business-full-route-seat-index.sql", [("daily_train_seat", None, "seat_route_bitmap_order")]),
        ("20261207-business-queued-admission.sql", [("queued_order_request",)]),
        ("20261221-business-fixed-timetable.sql", [("station", "telecode"), ("train", "source_date"),
                                                  ("train_station", "arrival_day_offset"),
                                                  ("daily_train_station", "arrival_day_offset"),
                                                  ("daily_train_ticket", "departure_date")]),
        ("20261221-business-timetable-batch.sql", [("timetable_batch_run",)]),
        # 与乘车日索引的调整在同一个 ALTER 中完成。
        ("20261229-business-ticket-search.sql", [("daily_train_ticket", None, "ticket_end")]),
        ("20261229-business-order-queue.sql", [("confirm_order", "create_time", "order_runnable")]),
    ]:
        migrate(args, filename, markers)
    args.database = args.member_database
    for filename, markers in [
        ("20261202-member-reliability.sql", [("ticket_receipt",)]),
        ("20261202-member-ticket-closure.sql", [("ticket_receipt", "state")]),
        ("20261221-member-fixed-timetable.sql", [("ticket", "departure_date"), ("ticket", "arrival_date")]),
    ]:
        migrate(args, filename, markers)


if __name__ == "__main__":
    main()
