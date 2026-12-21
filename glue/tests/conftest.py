import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest


@pytest.fixture(autouse=True)
def _no_azure_network(monkeypatch):
    """Tests use a dummy storage key, but a code path that forgets a fake would still send a request to the real account name; fail fast instead."""
    from azure.storage.blob import BlobClient, ContainerClient

    def blocked(*a, **k):
        raise RuntimeError("Azure Blob calls are blocked in tests; fake RecordingBlobs instead")

    for name in ("start_copy_from_url", "abort_copy", "get_blob_properties", "delete_blob", "upload_blob", "download_blob"):
        monkeypatch.setattr(BlobClient, name, blocked)
    monkeypatch.setattr(ContainerClient, "list_blobs", blocked)


@pytest.fixture(autouse=True)
def _session_secret(monkeypatch):
    """Every test client signs people in with tests.test_app.as_user, whose cookie is signed with this secret, whichever way the test built its Settings."""
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret")
