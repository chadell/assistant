import pytest

from assistant import extract, service


@pytest.fixture(autouse=True)
def no_real_claude_checks(monkeypatch):
    """Opening Settings checks the Claude key, adding notes checks for duplicates, and merging asks for a title.

    None of them may reach Claude. A merge keeps the target's title unless a test says otherwise.
    """
    monkeypatch.setattr(extract, "check_claude", lambda config: None)
    monkeypatch.setattr(service, "find_duplicates", lambda *a: [])
    monkeypatch.setattr(service, "merged_title", lambda first, second, config: first)
