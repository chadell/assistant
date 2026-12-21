import pytest

from assistant import extract, service


@pytest.fixture(autouse=True)
def no_real_claude_checks(monkeypatch):
    """Opening Settings checks the Claude key, and adding notes checks for duplicates. Neither may reach Claude."""
    monkeypatch.setattr(extract, "check_claude", lambda config: None)
    monkeypatch.setattr(service, "find_duplicates", lambda *a: [])
