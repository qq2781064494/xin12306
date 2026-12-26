"""Run the shared HTTP management and authenticated MCP service without an Agent."""

import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="Explicit local listener override")
    parser.add_argument("--host", help="Explicit local listener override")
    parser.add_argument("--config-file", type=Path, help="Explicit test/development configuration snapshot")
    args = parser.parse_args()
    from xin_config import configure
    snapshot = configure("knowledge", fixture=args.config_file)
    from document_server import app
    import uvicorn
    uvicorn.run(app, host=args.host or snapshot.get("kb.server.host"), port=args.port or snapshot.get("kb.server.port"))


if __name__ == "__main__":
    main()
