"""Explicit local bootstrap for the authenticated knowledge service."""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "scripts"))
from kb_access import AccessStore, bootstrap
from kb_core import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("bootstrap")
    init.add_argument("--principal", default="local-maintainer")
    init.add_argument("--member-id")
    init.add_argument("--output", type=Path)
    issue = commands.add_parser("issue")
    issue.add_argument("principal")
    issue.add_argument("--output", type=Path, required=True)
    scheduler = commands.add_parser("scheduler")
    scheduler.add_argument("--credential-file", type=Path, required=True)
    scheduler.add_argument("--project", required=True)
    scheduler.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output or args.root / "runtime" / "bootstrap-credential.json"
    # Refuse replacement before creating any credential; stdout never contains its secret.
    if output.exists():
        parser.error("Credential output exists; choose another path")
    if args.command == "scheduler":
        store = AccessStore(args.root)
        context = store.authenticate(json.loads(args.credential_file.read_text())["token"])
        context.require("access.manage")
        context.require("sources.manage")
        store.require_project(context, args.project, refresh=True)
        principal = "knowledge-scheduler"
        with store.connect() as db:
            existing = db.execute("SELECT roles FROM principals WHERE id=?", (principal,)).fetchone()
        if existing and json.loads(existing[0]) != ["scheduler"]:
            parser.error("Scheduler identity is already used by another role")
        if not existing:
            store.create_principal(principal, roles=["scheduler"])
        store.grant_project(principal, args.project, "refresh")
        result = store.issue(principal, label="Quartz source refresh", lifetime=86400*90)
        store.audit(context, "scheduler.configure", object_id=args.project)
    else:
        result = (bootstrap(args.root, principal_id=args.principal, member_id=args.member_id)
                  if args.command == "bootstrap" else AccessStore(args.root).issue(args.principal))
    output.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(result, stream, indent=2)
    print("Credential written to " + str(output))


if __name__ == "__main__":
    main()
