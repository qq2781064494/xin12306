"""Explicit credentials for isolated management tests; production has no auth bypass."""

from contextlib import contextmanager

from kb_access import bootstrap


@contextmanager
def management_client(root):
    from fastapi.testclient import TestClient
    from document_server import create_app
    credential = bootstrap(root)
    with TestClient(create_app(root), headers={"Authorization": "Bearer " + credential["token"]}) as client:
        yield client
