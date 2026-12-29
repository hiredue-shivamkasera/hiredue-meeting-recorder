import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

# Presigning needs credentials but no network; these stand in for the instance role's temporary ones, and the developer's own ~/.aws profile must never be used by a test.
os.environ.update({"AWS_ACCESS_KEY_ID": "ASIATEST", "AWS_SECRET_ACCESS_KEY": "test", "AWS_SESSION_TOKEN": "test-session-token", "AWS_EC2_METADATA_DISABLED": "true", "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull})
os.environ.pop("AWS_PROFILE", None)


@pytest.fixture(autouse=True)
def _no_aws_network(monkeypatch):
    """A code path that forgets a fake would send a request to the real bucket or model; fail fast instead."""
    from botocore.httpsession import URLLib3Session

    def blocked(self, request):
        raise RuntimeError(f"AWS calls are blocked in tests: {request.method} {request.url.split('?')[0]}")

    monkeypatch.setattr(URLLib3Session, "send", blocked)


@pytest.fixture(autouse=True)
def _session_secret(monkeypatch):
    """Every test client signs people in with tests.test_app.as_user, whose cookie is signed with this secret, whichever way the test built its Settings."""
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret")
