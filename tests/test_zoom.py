import json
import sqlite3
import stat
import time
from datetime import date, timedelta
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from assistant import db, service, zoom
from assistant.config import Config
from assistant.display import COLORS
from assistant.extract import ExtractedTodo, Extraction
from assistant.web import create_app

from .fake_zoom import CLIENT_ID, create_fake_zoom, meeting


@pytest.fixture
def fake(monkeypatch):
    app = create_fake_zoom()
    monkeypatch.setattr(zoom, "http_client", lambda: TestClient(app))
    result = Extraction(attendees=["Robin"], todos=[ExtractedTodo(text="Book room", owner="Me", due=None)])
    monkeypatch.setattr(service, "extract", lambda *a: result)
    return app


@pytest.fixture
def config(tmp_path):
    return Config(tmp_path / "test.db", user_name="Sam Lee", zoom_client_id=CLIENT_ID,
                  zoom_oauth_url="http://zoom.test/oauth", zoom_api_url="http://zoom.test/v2")


@pytest.fixture
def client(config, fake):
    return TestClient(create_app(config), base_url="http://127.0.0.1:8000")


def token_path(config):
    return config.db_path.with_name("zoom-token.json")


def connect(client, fake):
    start = client.post("/settings/zoom/connect", follow_redirects=False).headers["location"]
    approved = TestClient(fake).get(start, follow_redirects=False).headers["location"]
    parts = urlsplit(approved)
    client.get(f"{parts.path}?{parts.query}")
    return settled(client)


def settled(client, path="/settings/zoom"):
    """Load the page until no check or sync is running."""
    deadline = time.monotonic() + 10
    while 'http-equiv="refresh"' in (page := client.get(path)).text:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return page


def sync(client, **data):
    page = client.post("/settings/zoom/sync", data=data).text
    deadline = time.monotonic() + 10
    while "Syncing…" in page:
        assert time.monotonic() < deadline, "sync did not finish"
        time.sleep(0.02)
        page = client.get("/settings/zoom").text
    return page


def rows(config, sql):
    with db.connect(config.db_path) as conn:
        return [tuple(r) for r in conn.execute(sql)]


def test_sync_imports_each_meeting_once(client, config, fake):
    assert "Sync now" in connect(client, fake).text
    assert "Imported 3 new meetings" in sync(client)
    assert rows(config, "SELECT count(*), count(DISTINCT meeting_id) FROM todos") == [(3, 3)]
    assert rows(config, "SELECT DISTINCT source, status FROM notes") == [("zoom", "done")]

    assert "No new meetings" in sync(client)
    client.post("/meetings/1/delete")
    assert "No new meetings" in sync(client, since=(date.today() - timedelta(days=30)).isoformat())
    assert rows(config, "SELECT count(*) FROM meetings") == [(2,)]


def test_repeated_meetings_share_series_and_tags(client, config, fake):
    later = fake.state.meetings
    fake.state.meetings = later[:1]
    connect(client, fake)
    sync(client)
    assert rows(config, "SELECT * FROM series") == []
    client.post("/meetings/1", data={"title": "Renamed here", "meeting_date": "2026-01-05", "tags": "hiring"})
    # Same number but another topic, as in a personal meeting room, is not the same meeting.
    fake.state.meetings = later + [meeting("other==", 111, "Lunch", 0, "x")]
    sync(client, since=(date.today() - timedelta(days=7)).isoformat())
    assert rows(config, "SELECT m.title, s.name FROM meetings m LEFT JOIN series s ON s.id = series_id ORDER BY m.id") == [
        ("Renamed here", "1:1 with Robin"), ("1:1 with Robin", "1:1 with Robin"), ("Website kickoff", None), ("Lunch", None)]
    assert rows(config, "SELECT meeting_id FROM meeting_tags ORDER BY 1") == [(1,), (2,)]


def test_new_import_joins_a_series_with_the_same_name(client, config, fake):
    client.post("/meetings", data={"title": "x", "meeting_date": "2026-01-05", "series": "website kickoff"})
    connect(client, fake)
    sync(client)
    assert rows(config, "SELECT count(*) FROM meetings WHERE series_id = 1") == [(2,)]


def test_token_is_private_and_renewed(client, config, fake):
    connect(client, fake)
    path = token_path(config)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    old = json.loads(path.read_text())
    path.write_text(json.dumps({**old, "expires_at": 0}))
    assert "Imported 3" in sync(client)
    assert json.loads(path.read_text())["refresh_token"] != old["refresh_token"]
    client.post("/settings/zoom/disconnect")
    assert not path.exists() and fake.state.access == {old["access_token"]}  # the renewed one is revoked


def test_sign_in_needs_the_matching_state(client, config, fake):
    assert "expired" in client.get("/zoom/callback?code=stolen&state=wrong").text
    assert "access_denied" in client.get("/zoom/callback?error=access_denied").text
    assert not token_path(config).exists()


@pytest.mark.parametrize("error, message", [
    ((400, {"code": 200, "message": "Only available for Paid account."}), "paid plans"),
    ((403, {"code": 2305, "message": "Only share by email"}), "Only share by email"),
    ((429, {}), "rate limit"),
])
def test_zoom_errors_are_shown_and_retried(client, config, fake, error, message):
    connect(client, fake)
    fake.state.error = error
    page = sync(client)
    assert message in page and "No new meetings" not in page
    assert rows(config, "SELECT * FROM settings") == []  # the next sync covers the same period
    fake.state.error = None
    assert "Imported 3" in sync(client)


def test_empty_and_old_format_summaries(client, config, fake):
    fake.state.meetings = [
        meeting("empty==", 1, "Empty", 1, ""),
        meeting("old==", 2, "Old", 1, {"summary_overview": "Intro", "next_steps": ["Call Ana"],
                                       "summary_details": [{"label": "Plan", "summary": "Go"}]}),
    ]
    connect(client, fake)
    assert "Empty: the summary is empty" in sync(client)
    assert rows(config, "SELECT content FROM notes") == [("Intro\n\n## Plan\nGo\n\n## Next steps\n- Call Ana",)]


def test_existing_database_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA + "PRAGMA user_version = 1; INSERT INTO meetings (title, date) VALUES ('Kept', '2026-01-05'); INSERT INTO tags (name) VALUES ('old');")
    conn.close()
    db.init(path)
    db.init(path)
    with db.connect(path) as conn:
        assert [tuple(r) for r in conn.execute("SELECT title, recurring_key FROM meetings")] == [("Kept", None)]
        assert db.imported_ids(conn, "zoom") == set()
        assert conn.execute("SELECT color FROM tags").fetchone()[0] in COLORS
        assert conn.execute("SELECT count(*) FROM todo_duplicates").fetchone()[0] == 0


def test_zoom_page_before_setup(tmp_path):
    app = TestClient(create_app(Config(tmp_path / "x.db")), base_url="http://127.0.0.1")
    assert "ZOOM_CLIENT_ID" in app.get("/settings/zoom").text
    assert "http://127.0.0.1/zoom/callback" in app.get("/settings/zoom").text
    assert "Not set up" in app.get("/settings").text
    assert app.post("/settings/zoom/connect").status_code == 200


def test_main_sync_runs_only_active_connected_integrations(client, config, fake):
    assert "Nothing to sync" in client.post("/sync").text  # not connected yet
    connect(client, fake)
    page = client.post("/settings/zoom/active", data={"active": "false"}).text
    assert "Turn on" in page
    assert "Nothing to sync" in client.post("/sync").text
    client.post("/settings/zoom/sync")
    assert rows(config, "SELECT count(*) FROM meetings") == [(0,)]

    client.post("/settings/zoom/active", data={"active": "true"})
    assert "Nothing to sync" not in client.post("/sync").text
    deadline = time.monotonic() + 10
    while "Imported 3 new meetings" not in client.get("/settings").text:
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_changing_the_zoom_app_needs_a_new_sign_in(client, config, fake):
    connect(client, fake)
    config.zoom_client_id = "another-app"
    assert "Connect Zoom</button>" in client.get("/settings/zoom").text


def light(client):
    page = settled(client, "/settings").text.split("<h2>AI assistant")[0]
    return next(level for level in ("ok", "bad", "idle") if f'class="health {level}"' in page), page


def test_health_light(client, config, fake):
    level, page = light(client)
    assert level == "bad" and "Not connected" in page and 'action="/settings/zoom/connect"' in page
    connect(client, fake)
    assert 'action="/settings/zoom/connect"' not in light(client)[1]
    assert light(client)[0] == "ok"
    assert rows(config, "SELECT count(*) FROM meetings") == [(0,)]  # checking imports nothing

    fake.state.error = (400, {"code": 200, "message": "Only available for Paid account."})
    client.post("/settings/zoom/check")
    level, page = light(client)
    assert level == "bad" and "paid plans" in page
    fake.state.error = None
    sync(client)  # a working sync clears it
    assert light(client)[0] == "ok"

    client.post("/settings/zoom/active", data={"active": "false"})
    assert light(client)[0] == "idle"


def test_health_light_names_a_missing_scope(client, fake):
    fake.state.scope = "meeting:read:list_summaries"
    connect(client, fake)
    level, page = light(client)
    assert level == "bad" and "missing the scope meeting:read:summary." in page


def test_health_light_is_grey_before_setup(tmp_path):
    app = TestClient(create_app(Config(tmp_path / "x.db")), base_url="http://127.0.0.1")
    assert light(app)[0] == "idle"


def test_erase_disconnects_zoom(client, config, fake):
    connect(client, fake)
    assert token_path(config).exists()
    client.post("/settings/erase", data={"confirmation": "DELETE"})
    assert not token_path(config).exists() and not fake.state.access
    assert "Not connected" in client.get("/settings").text
