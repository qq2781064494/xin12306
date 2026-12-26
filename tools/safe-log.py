#!/usr/bin/env python3
"""Read project-managed service logs with known credential values removed."""

import argparse
import json
from pathlib import Path
import re
from xin_config import project_root

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("service")
args = parser.parse_args()
if not re.fullmatch(r"[A-Za-z0-9_-]+", args.service):
    parser.error("Invalid service")
root = project_root()
secrets = set()


def collect(value, key=""):
    if isinstance(value, dict):
        for name, item in value.items():
            collect(item, key + "." + name)
    elif isinstance(value, list):
        for item in value:
            collect(item, key)
    elif isinstance(value, str) and len(value) >= 4:
        if any(marker in key.lower() for marker in ("password", "secret", "api_key", "api-key", "token", "credentials")):
            secrets.add(value)


for filename in ("bundle.json", "nacos-accounts.json"):
    path = root / "config/local" / filename
    if path.is_file():
        collect(json.loads(path.read_text()))
path = root / "runtime/devctl" / (args.service + ".log")
content = "\n".join(path.read_text(errors="replace").splitlines()[-70:])
for secret in sorted(secrets, key=len, reverse=True):
    content = content.replace(secret, "<redacted>")
content = re.sub(r"(://)[^/@\s]+:[^/@\s]+@", r"\1<redacted>@", content)
print(content)
