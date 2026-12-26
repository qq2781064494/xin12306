#!/usr/bin/env python3
"""Check the complete Git index against known local credentials without printing them."""

import json
from pathlib import Path
import subprocess
from xin_config import project_root

root = project_root()
secrets = set()


def collect(value, key=""):
    if isinstance(value, dict):
        for name, item in value.items():
            collect(item, key + "." + name)
    elif isinstance(value, list):
        for item in value:
            collect(item, key)
    elif isinstance(value, str) and len(value) >= 12:
        if any(word in key.lower() for word in ("secret", "password", "api_key", "api-key", "token", "credentials")):
            secrets.add(value.encode())


for path in (root / "config/local/bundle.json", root / "config/local/nacos-accounts.json",
             root / "ai/knowledge-base/runtime/bootstrap-credential.json", root / "ai/knowledge-base/runtime/scheduler-credential.json"):
    if path.is_file():
        collect(json.loads(path.read_text()))
# Bootstrap and legacy service env files remain local, but their credentials must
# also be checked when copied accidentally into source files or documentation.
env_paths = {root / "backend/.env.local", root / "ai/memo/.env"}
env_paths.update(root.glob(".env*"))
env_paths.update((root / "config/local").glob("*.env"))
for path in env_paths:
    if path.is_file() and not path.name.endswith(".example"):
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                collect(value.strip().strip("\"'"), key)

# Scan the final indexed version of every tracked file, not only changed text.
paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
found = []
for path in filter(None, paths):
    content = subprocess.check_output(["git", "show", ":" + path], cwd=root)
    if any(value in content for value in secrets):
        found.append(path)
# This catches force-added env files, runtime data and local archives using the
# repository's own ignore policy, including nested module .gitignore files.
tracked_private = subprocess.check_output(
    ["git", "ls-files", "--cached", "--ignored", "--exclude-standard", "-z"], cwd=root
).decode().split("\0")
tracked_private = list(filter(None, tracked_private))
report = {"indexed_secret_paths": found, "tracked_private_paths": tracked_private,
          "indexed_files_checked": len(list(filter(None, paths))),
          "note":"Known credentials of 12+ characters only; not a complete secret scanner or history audit"}
print(json.dumps(report, ensure_ascii=False))
raise SystemExit(1 if found or tracked_private else 0)
