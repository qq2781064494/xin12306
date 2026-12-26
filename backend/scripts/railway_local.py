#!/usr/bin/env python3
"""Compatibility entrypoint for the unified Nacos-backed project launcher."""

import argparse
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stop", action="store_true")
    args = parser.parse_args()
    project = ROOT.parent
    # All deployment choices belong to devctl/Nacos, including batch and frontend URLs.
    command = [str(project / ".venv/bin/python"), str(project / "tools/devctl"),
               "stop" if args.stop else "start", "--services", "ticketing,frontend"]
    return subprocess.call(command, cwd=project)


if __name__ == "__main__":
    raise SystemExit(main())
