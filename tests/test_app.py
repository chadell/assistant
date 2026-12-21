import json
import subprocess
import time
from dataclasses import replace
from datetime import date, timedelta

import httpx2
import pytest
from fastapi.testclient import TestClient

from assistant import db, extract as extract_module, service
from assistant.config import Config, load_config
from assistant.display import COLORS, group_todos, nice_date, timeline
from assistant.extract import ExtractedTodo, Extraction, ExtractionError, MeetingContext, extract
from assistant.people import clean_owner
from assistant.web import create_app

real_check_claude = extract_module.check_claude  # before conftest replaces it
RealClient = extract_module.anthropic.Anthropic


@pytest.fixture
def config(tmp_path):
    return Config(tmp_path / "test.db", user_name="Sam Lee", api_key="test-key")


@pytest.fixture
def client(config):
    return TestClient(create_app(config), base_url="http://localhost")


@pytest.fixture
def fake_extract(monkeypatch):
    result = Extraction(
        attendees=["Dana"],
        todos=[
            ExtractedTodo(text="Send the budget", owner="Me", due="2026-01-09"),
            ExtractedTodo(text="Book the venue", owner="Dana", due=None),
            ExtractedTodo(text="Fix the door", owner=None, due=None),
        ],
    )
    monkeypatch.setattr(service, "extract", lambda *a: result)


def new_meeting(client, **data):
    data = {"title": "1:1 Dana", "meeting_date": "2026-01-05", **data}
    return client.post("/meetings", data=data)


def rows(config, sql):
    with db.connect(config.db_path) as conn:
        return [tuple(r) for r in conn.execute(sql)]


def test_notes_become_filterable_todos(client, config, fake_extract):
    page = new_meeting(client, notes="raw <b>notes</b>", tags="budget, Budget, q1", series="Dana 1:1").text
    assert "raw &lt;b&gt;notes&lt;/b&gt;" in page
    assert "Dana" in page  # attendee detected

    mine = client.get("/").text
    assert "Send the budget" in mine and "Book the venue" not in mine
    assert "Book the venue" in client.get("/?owner=person:Dana").text
    others = client.get("/?owner=others").text
    assert "Book the venue" in others and "Fix the door" not in others
    assert "Fix the door" in client.get("/?owner=unassigned").text
    assert "Send the budget" in client.get("/?tag=budget&tag=q1").text
    assert "Send the budget" not in client.get("/?tag=budget&tag=nope").text


def test_series_shows_all_todos_and_raw_notes(client, fake_extract):
    new_meeting(client, notes="first notes", series="Dana 1:1")
    new_meeting(client, notes="second notes", series="dana 1:1", meeting_date="2026-01-12")
    page = client.get("/series/1").text
    assert "first notes" in page and "second notes" in page
    assert page.count('>Send the budget</span>') == 2


def test_manual_attendees_are_kept(client, config, fake_extract):
    new_meeting(client, notes="x", attendees="Robin")
    assert rows(config, "SELECT name FROM attendees") == [("Robin",)]


def test_failed_extraction_keeps_notes_and_retries_once(client, config, monkeypatch, fake_extract):
    working = service.extract

    def fail(*a):
        raise ExtractionError("No key")

    monkeypatch.setattr(service, "extract", fail)
    page = new_meeting(client, notes="precious").text
    assert "precious" in page and "No key" in page

    monkeypatch.setattr(service, "extract", working)
    client.post("/notes/1/retry")
    client.post("/notes/1/retry")  # must not duplicate
    assert rows(config, "SELECT count(*) FROM todos") == [(3,)]
    assert rows(config, "SELECT status FROM notes") == [("done",)]


@pytest.mark.parametrize("value, expected", [
    ("Sam", "Me"), ("sam  lee", "Me"), ("me", "Me"), ("Dana and Sam", "Me"), ("Dana, Sam", "Me"), ("Dana, Robin", "Dana"),
    ("Samuel", "Samuel"), ("Sam Smith", "Sam Smith"), ("Sales and Marketing", "Sales and Marketing"), (" ", None),
])
def test_owner_names(value, expected):
    assert clean_owner(value, "Sam Lee") == expected


def test_existing_todos_are_recognised_once_the_name_is_set(config):
    unnamed = TestClient(create_app(replace(config, user_name="")), base_url="http://localhost")
    unnamed.post("/todos", data={"text": "Shared job", "owner": "Sam and Dana"})
    page = unnamed.get("/").text
    assert "Shared job" not in page and "Your name is not set" in page

    named = TestClient(create_app(config), base_url="http://localhost")
    page = named.get("/").text
    assert "Shared job" in page and "Your name is not set" not in page
    assert 'value="person:' not in page  # no combined or duplicate names in the filter


def test_todo_lifecycle(client, config):
    client.post("/todos", data={"text": "Call bank", "owner": "sam lee", "due": "2020-01-01", "tags": "home"})
    assert "days overdue" in client.get("/").text
    client.post("/todos/1", data={"text": "Call the bank", "owner": "", "due": "", "tags": "money"})
    assert rows(config, "SELECT text, owner, due FROM todos") == [("Call the bank", None, None)]
    client.post("/todos/1/toggle")
    assert "Call the bank" not in client.get("/?owner=all").text
    assert "Call the bank" in client.get("/?owner=all&status=done").text
    client.post("/todos/1/delete")
    assert rows(config, "SELECT * FROM todos") == []
    assert client.post("/todos", data={"text": "x", "due": "soon"}).status_code == 422


def test_renaming_a_tag_to_an_existing_one_merges(client, config):
    client.post("/todos", data={"text": "a", "tags": "one, two"})
    client.post("/todos", data={"text": "b", "tags": "one"})
    client.post("/tags/1", data={"name": "TWO", "color": "blue"})
    assert rows(config, "SELECT name FROM tags") == [("two",)]
    assert rows(config, "SELECT count(*) FROM todo_tags") == [(2,)]


def test_deleting_a_meeting_deletes_only_its_own_data(client, config, fake_extract):
    new_meeting(client, notes="first", title='Say "hi" <now>', series="Dana 1:1", tags="budget")
    new_meeting(client, notes="second", series="Dana 1:1", meeting_date="2026-01-12")
    client.post("/todos", data={"text": "Unrelated"})
    page = client.get("/meetings").text
    prompt = 'data-confirm="Delete “Say &#34;hi&#34; &lt;now&gt;” (2026-01-05) with its notes and 3 TODOs?'
    assert prompt in page and prompt in client.get("/meetings/1").text

    r = client.post("/meetings/1/delete", data={"next": "/meetings?q=1"}, follow_redirects=False)
    assert r.headers["location"] == "/meetings?q=1"
    assert rows(config, "SELECT id FROM meetings") == [(2,)]
    assert rows(config, "SELECT content FROM notes") == [("second",)]
    assert rows(config, "SELECT meeting_id, count(*) FROM todos GROUP BY 1") == [(None, 1), (2, 3)]
    assert rows(config, "SELECT count(*) FROM todo_tags") == [(0,)]
    assert rows(config, "SELECT name FROM series") == [("Dana 1:1",)]


def test_meeting_search_and_pages(client, fake_extract):
    new_meeting(client, notes="discussed 100% rollout")
    assert "1:1 Dana" in client.get("/meetings?q=100%25").text
    assert "No meetings found" in client.get("/meetings?q=zzz").text
    for path in ("/meetings/new", "/series", "/tags"):
        assert client.get(path).status_code == 200
    assert client.get("/meetings/99").status_code == 404


def test_reloading_settings(tmp_path):
    env = tmp_path / ".env"
    env.write_text("ASSISTANT_PORT=8005\n")
    app = TestClient(create_app(load_config(tmp_path), lambda: load_config(tmp_path)), base_url="http://localhost")
    app.post("/todos", data={"text": "Mine after all", "owner": "Sam"})
    assert "Not set up" in app.get("/settings").text

    env.write_text("ASSISTANT_PORT=8005\nASSISTANT_USER_NAME=Sam Lee\nANTHROPIC_API_KEY=sk-secret\nASSISTANT_CLAUDE=api\nZOOM_CLIENT_ID=abc\n")
    page = app.post("/settings/reload").text
    assert "Settings reloaded." in page and "Your name: Sam Lee" in page and "Not connected" in page and "API key: set" in page
    assert "sk-secret" not in page
    assert "Mine after all" in app.get("/").text

    env.write_text("ASSISTANT_PORT=8006\nASSISTANT_USER_NAME=Sam Lee\n")
    assert "after you restart" in app.post("/settings/reload").text
    env.write_text("ASSISTANT_PORT=oops\n")
    assert "must be a number" in app.post("/settings/reload").text
    assert "Your name: Sam Lee" in app.get("/settings").text


def test_errors_are_readable_pages(client):
    for path in ("/nope", "/meetings/99"):
        r = client.get(path)
        assert r.status_code == 404 and "Page not found" in r.text and "<nav>" in r.text
    r = client.post("/todos", data={"text": "x", "due": "soon"})
    assert r.status_code == 422 and "Deadline must be a valid date." in r.text
    r = client.get("/meetings/abc")
    assert r.status_code == 422 and "not valid: meeting id" in r.text


def test_other_sites_cannot_use_the_app(client, config):
    r = client.post("/todos", data={"text": "x"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    ok = client.post("/todos", data={"text": "x", "next": "//evil.example"},
                     headers={"origin": "http://localhost"}, follow_redirects=False)
    assert ok.headers["location"] == "/"


def test_settings_come_from_the_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "shell")
    assert load_config(tmp_path).api_key == "shell"
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=file\nASSISTANT_PORT=8005\n")
    config = load_config(tmp_path)
    assert (config.api_key, config.port) == ("file", 8005)


def call_claude(monkeypatch, config, reply, status=200, stop="end_turn", run=None):
    """Run the real SDK against a fake HTTP server."""
    sent = {}
    config.claude_via = "api"

    def handler(request):
        sent.update(json.loads(request.content or "{}"), path=request.url.path)
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "bad"}})
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": config.model,
            "content": [{"type": "text", "text": reply}], "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    monkeypatch.setattr(extract_module.anthropic, "Anthropic", lambda **kw: RealClient(
        **kw, http_client=httpx2.Client(transport=httpx2.MockTransport(handler))))
    if run:
        return run(config), sent
    return extract("the notes", MeetingContext("Sync", "2026-01-05", ["Dana"]), config), sent


def test_extract_request_and_normalisation(monkeypatch, config):
    reply = json.dumps({"attendees": ["Sam Lee", "Dana"], "todos": [
        {"text": " Ship it ", "owner": "Sam and Dana", "due": "2026-01-09"},
        {"text": "Review", "owner": "Dana", "due": "Friday"},
    ]})
    result, sent = call_claude(monkeypatch, config, reply)
    assert [t.model_dump() for t in result.todos] == [
        {"text": "Ship it", "owner": "Me", "due": "2026-01-09"},
        {"text": "Review", "owner": "Dana", "due": None},
    ]
    assert result.attendees == ["Dana"]
    assert "2026-01-05 (Monday)" in sent["messages"][0]["content"]
    assert sent["output_config"]["format"]["type"] == "json_schema"


@pytest.mark.parametrize("kw, message", [
    ({"reply": "", "status": 401}, "API key"),
    ({"reply": '{"attendees": [', "stop": "max_tokens"}, "incomplete"),
])
def test_extract_errors_are_readable(monkeypatch, config, kw, message):
    with pytest.raises(ExtractionError, match=message):
        call_claude(monkeypatch, config, **kw)


def test_claude_is_reached_through_the_subscription_by_default(tmp_path):
    assert load_config(tmp_path).claude_via == "subscription"
    (tmp_path / ".env").write_text("ASSISTANT_CLAUDE=API\n")
    assert load_config(tmp_path).claude_via == "api"
    (tmp_path / ".env").write_text("ASSISTANT_CLAUDE=other\n")
    with pytest.raises(ValueError, match="ASSISTANT_CLAUDE"):
        load_config(tmp_path)


def run_claude_code(monkeypatch, config, stdout, returncode=0, run=None):
    """Run the subscription path against a fake claude command."""
    calls = []

    def fake_run(command, **kw):
        calls.append({"command": command, **kw})
        return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(extract_module, "find_claude", lambda: "/bin/claude")
    monkeypatch.setattr(extract_module.subprocess, "run", fake_run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-be-passed")
    config.claude_via = "subscription"
    if run:
        return run(config), calls
    return extract("the notes", MeetingContext("Sync", "2026-01-05", ["Dana"]), config), calls


def test_extract_with_claude_code(monkeypatch, config):
    output = {"is_error": False, "structured_output": {"attendees": ["Dana"], "todos": [
        {"text": "Ship it", "owner": "Dana", "due": "2026-01-09"}]}}
    result, calls = run_claude_code(monkeypatch, config, json.dumps(output))
    assert [t.model_dump() for t in result.todos] == [{"text": "Ship it", "owner": "Dana", "due": "2026-01-09"}]
    command, call = calls[0]["command"], calls[0]
    assert command[:2] == ["/bin/claude", "-p"]
    assert command[command.index("--tools") + 1] == "" and "--json-schema" in command
    assert "2026-01-05 (Monday)" in call["input"] and "the notes" in call["input"]
    assert "ANTHROPIC_API_KEY" not in call["env"]


@pytest.mark.parametrize("stdout, returncode, message", [
    ('{"is_error": true, "result": "Not logged in · Please run /login"}', 1, "not signed in"),
    ('{"is_error": true, "result": "You have hit your usage limit"}', 1, "usage limit"),
    ('{"is_error": false, "result": "no schema"}', 0, "incomplete"),
    ("crash", 1, "claude command failed"),
])
def test_claude_code_errors_are_readable(monkeypatch, config, stdout, returncode, message):
    with pytest.raises(ExtractionError, match=message):
        run_claude_code(monkeypatch, config, stdout, returncode)


def test_claude_code_check(monkeypatch, config):
    run_claude_code(monkeypatch, config, '{"loggedIn": true}', run=real_check_claude)
    with pytest.raises(ExtractionError, match="not signed in"):
        run_claude_code(monkeypatch, config, '{"loggedIn": false}', run=real_check_claude)
    monkeypatch.setattr(extract_module, "find_claude", lambda: None)
    with pytest.raises(ExtractionError, match="not found"):
        real_check_claude(config)


def test_claude_check(monkeypatch, config):
    _, sent = call_claude(monkeypatch, config, "", run=real_check_claude)
    assert sent["path"] == "/v1/models/claude-opus-5-5"
    for status, message in ((401, "API key"), (404, "ASSISTANT_MODEL")):
        with pytest.raises(ExtractionError, match=message):
            call_claude(monkeypatch, config, "", status=status, run=real_check_claude)


def test_settings_show_claude_problems(client, monkeypatch):
    def fail(config):
        raise ExtractionError("Claude rejected the API key.")

    monkeypatch.setattr(extract_module, "check_claude", fail)
    page = client.get("/settings").text
    for _ in range(500):
        if "Claude rejected the API key." in page:
            break
        time.sleep(0.01)
        page = client.get("/settings").text
    assert "Not working" in page and "Claude rejected the API key." in page
    assert client.get("/integrations").url.path == "/settings"


def test_logo_is_served(client):
    assert '/static/logo.svg"' in client.get("/").text
    assert client.get("/static/logo.svg").headers["content-type"].startswith("image/svg+xml")


def test_tags_get_distinct_colors_that_can_be_changed(client, config):
    names = [f"tag{i}" for i in range(len(COLORS))]
    client.post("/todos", data={"text": "a", "tags": ", ".join(names)})
    assert {c for (c,) in rows(config, "SELECT color FROM tags")} == set(COLORS)

    client.post("/tags/1", data={"name": "tag0", "color": "pink"})
    assert '<span class="tag c-pink">tag0</span>' in client.get("/").text
    assert client.post("/tags/1", data={"name": "tag0", "color": "x"}).status_code == 422


def test_every_color_has_a_style(client):
    css = client.get("/static/style.css").text
    assert all(f".c-{c} " in css for c in COLORS)


def test_new_todo_form_starts_hidden(client, fake_extract):
    new_meeting(client)
    for path in ("/", "/meetings/1"):
        page = client.get(path).text
        assert 'id="new-todo" hidden' in page and "+ TODO</button>" in page


@pytest.mark.parametrize("value, expected", [
    ("2026-12-19", "Yesterday"), ("2026-12-20", "Today"), ("2026-12-21", "Tomorrow"), ("2026-12-24", "Thursday"),
    ("2026-12-27", "27 Dec"), ("2027-01-08", "8 Jan 2027"),
])
def test_nice_date(value, expected):
    assert nice_date(value, "2026-12-20") == expected


def test_todos_are_grouped_by_urgency():
    def todo(due, done=None):
        return {"due": due, "done_at": done}

    todos = [todo(None), todo("2026-12-19"), todo("2026-12-20"), todo("2026-12-27"), todo("2026-12-28"), todo(None, "x")]
    assert [name for name, _ in group_todos(todos, "2026-12-20")] == [
        "Overdue", "Today", "Next 7 days", "Later", "No deadline", "Done"]


def test_progress_notes_on_a_todo(client, config):
    client.post("/todos", data={"text": "Book the venue"})
    client.post("/todos/1/notes", data={"content": "Called them"})
    response = client.post(
        "/todos/1/notes", data={"content": "Waiting for <a quote>", "next": "/?status=all#todo-1"}, follow_redirects=False
    )
    assert response.headers["location"] == "/?status=all#todo-1"

    page = client.get("/").text
    assert "Today: Waiting for &lt;a quote&gt;" in page and "2 notes" in page
    assert page.index("Waiting for") < page.index("Called them")  # newest first

    client.post("/todo-notes/1/delete")
    assert rows(config, "SELECT content FROM todo_notes") == [("Waiting for <a quote>",)]
    assert client.post("/todos/1/notes", data={"content": "  "}).status_code == 422
    assert client.post("/todos/99/notes", data={"content": "x"}).status_code == 404

    client.post("/todos/1/delete")
    assert rows(config, "SELECT * FROM todo_notes") == []


def test_warns_when_the_code_changed_since_the_start(client, monkeypatch):
    assert "was updated while" not in client.get("/").text
    monkeypatch.setattr("assistant.web.code_version", lambda: 0)
    assert "was updated while" in client.get("/").text


def test_erase_everything(client, config, fake_extract):
    new_meeting(client, notes="n", tags="t", series="s")
    client.post("/todos/1/notes", data={"content": "x"})
    tables = [t for (t,) in rows(config, "SELECT name FROM sqlite_master WHERE type = 'table'")]

    def total():
        return sum(rows(config, f"SELECT count(*) FROM {t}")[0][0] for t in tables)

    before = total()
    assert client.post("/settings/erase", data={"confirmation": "delete"}).status_code == 422
    assert total() == before

    page = client.post("/settings/erase", data={"confirmation": "DELETE", "keep_backup": "true"}).text
    assert "a backup is in the data folder" in page and total() == 0
    [copy] = config.db_path.parent.glob("backup-before-erase-*.db")
    assert copy.stat().st_mode & 0o777 == 0o600
    with db.connect(copy) as conn:
        assert conn.execute("SELECT count(*) FROM meetings").fetchone()[0] == 1

    new_meeting(client, notes="n")  # the app still works
    client.post("/settings/erase", data={"confirmation": "DELETE"})
    assert total() == 0 and len(list(config.db_path.parent.glob("backup-*"))) == 1


def test_erase_waits_for_notes_being_processed(client, config, fake_extract):
    new_meeting(client, notes="n")
    with db.connect(config.db_path) as conn:
        conn.execute("UPDATE notes SET status = 'running'")
    response = client.post("/settings/erase", data={"confirmation": "DELETE", "keep_backup": "true"})
    assert response.status_code == 409 and "still being processed" in response.text
    assert rows(config, "SELECT count(*) FROM meetings") == [(1,)]
    assert not list(config.db_path.parent.glob("backup-*"))


def test_pdf_page_uses_the_filters_and_hides_notes_by_default(client):
    client.post("/todos", data={"text": "Mine", "tags": "budget"})
    client.post("/todos", data={"text": "Other topic"})
    client.post("/todos", data={"text": "Theirs", "owner": "Dana", "tags": "budget"})
    client.post("/todos/1/notes", data={"content": "Private remark"})
    assert 'href="/todos/pdf?owner=mine&amp;status=open&amp;tag=budget"' in client.get("/?tag=budget").text

    page = client.get("/todos/pdf?tag=budget").text
    assert "TODOs: Sam Lee" in page and "Mine" in page
    assert not any(text in page for text in ("Other topic", "Theirs", "Private remark"))
    assert "Private remark" in client.get("/todos/pdf?notes=true").text

    everyone = client.get("/todos/pdf?owner=all").text
    assert "Theirs" in everyone and "Dana" in everyone and ">Me<" not in everyone


def test_priority_can_be_set_and_orders_todos(client, config):
    for text, priority in (("Minor", "low"), ("Urgent", "high")):
        client.post("/todos", data={"text": text, "priority": priority})
    client.post("/todos", data={"text": "Normal"})
    assert rows(config, "SELECT priority FROM todos") == [("low",), ("high",), ("medium",)]
    page = client.get("/").text
    assert page.index(">Urgent<") < page.index(">Normal<") < page.index(">Minor<")

    client.post("/todos/1/priority", data={"priority": "high"})
    client.post("/todos/1", data={"text": "Edited"})  # editing keeps the priority
    assert rows(config, "SELECT priority FROM todos WHERE id = 1") == [("high",)]
    assert client.post("/todos/1/priority", data={"priority": "max"}).status_code == 422


def test_default_deadline(client, config, fake_extract):
    def due_in(days):
        return (date.today() + timedelta(days=days)).isoformat()

    new_meeting(client, notes="n")
    dues = "SELECT due FROM todos ORDER BY id"
    assert rows(config, dues) == [("2026-01-09",), (due_in(14),), (due_in(14),)]  # a stated deadline wins
    assert f'name="due" value="{due_in(14)}"' in client.get("/").text

    client.post("/settings/deadline", data={"days": "0"})
    client.post("/todos", data={"text": "a"})
    assert rows(config, dues)[-1] == (None,)
    assert "1 open TODO without" in client.get("/settings").text
    client.post("/settings/deadline", data={"days": "7", "apply": "true"})
    assert rows(config, dues) == [("2026-01-09",), (due_in(14),), (due_in(14),), (due_in(7),)]
    assert client.post("/settings/deadline", data={"days": "-1"}).status_code == 422


def test_timeline_places_deadlines():
    def todo(due, done=None):
        return {"due": due, "done_at": done}

    result = timeline(
        [todo("2026-12-20"), todo("2027-03-20"), todo("2026-12-01"), todo("2027-03-21"), todo(None), todo("2026-12-01", "x")],
        "2026-12-20",
    )
    assert [(r["left"], r["overdue"]) for r in result["rows"]] == [(0, True), (0, False), (100, False)]
    assert (result["undated"], result["later"], result["finished"]) == (1, 1, 1)
    assert [m["name"] for m in result["months"]] == ["Dec", "Jan", "Feb", "Mar"]
    assert timeline([], "2026-11-30")["end"] == "2027-02-28"
    assert [m["name"] for m in timeline([], "2026-12-01")["months"]] == ["Dec", "Jan", "Feb"]


def test_timeline_view_keeps_the_filters(client):
    client.post("/todos", data={"text": "Plan", "due": date.today().isoformat(), "tags": "a"})
    page = client.get("/?view=timeline&tag=a").text
    assert 'class="timeline card"' in page and "/?owner=mine&amp;status=open&amp;tag=a&amp;view=list#todo-1" in page
    assert "owner=all&amp;status=open&amp;tag=a&amp;view=timeline" in page


def test_deleted_todo_can_be_restored_once(client, config, fake_extract):
    new_meeting(client, notes="n", tags="budget")
    client.post("/todos/1/notes", data={"content": "Asked them"})
    client.post("/todos/1/priority", data={"priority": "high"})
    everything = """SELECT t.text, t.owner, t.due, t.priority, t.meeting_id, t.created_at, n.content, g.name FROM todos t
        JOIN todo_notes n ON n.todo_id = t.id JOIN todo_tags x ON x.todo_id = t.id JOIN tags g ON g.id = x.tag_id"""
    before = rows(config, everything)
    assert len(before) == 1

    page = client.post("/todos/1/delete").text
    assert "Deleted “Send the budget”" in page and rows(config, everything) == []
    assert "Deleted “" not in client.get("/").text  # offered once
    key = page.split('name="key" value="')[1].split('"')[0]
    client.post("/undo-delete", data={"key": key})
    assert rows(config, everything) == before
    assert client.post("/undo-delete", data={"key": key}).status_code == 409
    assert client.post("/todos/99/delete").status_code == 404


def test_undo_after_the_meeting_is_deleted(client, config, fake_extract):
    new_meeting(client, notes="n")
    key = client.post("/todos/1/delete").text.split('name="key" value="')[1].split('"')[0]
    client.post("/meetings/1/delete")
    assert client.post("/undo-delete", data={"key": key}).status_code == 409
    assert rows(config, "SELECT * FROM todos") == []


def test_overdue_alert_counts_only_my_open_todos(client):
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    for owner, due in (("Me", yesterday), ("Dana", yesterday), ("Me", date.today().isoformat())):
        client.post("/todos", data={"text": "x", "owner": owner, "due": due})
    assert "1 day overdue" in client.get("/").text
    assert "<title>(1) " in client.get("/tags").text
    client.post("/todos/1/toggle")
    assert "overdue" not in client.get("/").text
