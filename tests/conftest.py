import pytest

from assistant import extract


@pytest.fixture(autouse=True)
def no_real_claude_checks(monkeypatch):
    """Opening Settings checks the Claude key, which must not reach the network from tests."""
    monkeypatch.setattr(extract, "check_claude", lambda config: None)
