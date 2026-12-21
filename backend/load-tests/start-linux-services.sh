#!/bin/sh
# Keep service credentials outside the repository; Compose never starts the base image's Neo4j process.
set -eu
# Compose and its sibling JAR paths belong to the Java workspace.
BACKEND_DIR=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
cd "$BACKEND_DIR"
export INTERNAL_SERVICE_KEY="$(openssl rand -hex 32)"
# Member and Business must share a signing key for this run.
JWT_SECRET="${JWT_SECRET:-$(openssl rand -hex 32)}"
export JWT_SECRET
exec docker compose -f load-tests/compose-linux.yml up --detach --wait --wait-timeout 90 --pull never --no-build
