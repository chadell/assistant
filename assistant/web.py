import logging
import secrets
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import db, display, extract
from .config import Config, load_config
from .health import Monitor
from .people import ME, clean_owner, split_list
from .service import check_duplicates, merge_todos, process_note
from .sync import ZoomSync
from .zoom import Zoom, ZoomError

HERE = Path(__file__).parent
log = logging.getLogger(__name__)
Text = Annotated[str, Form()]
Tags = Annotated[list[str], Query()]


def required(value: str, label: str) -> str:
    if not (value := value.strip()):
        raise HTTPException(422, f"{label} is required.")
    return value


def iso_date(value: str, label: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(422, f"{label} must be a valid date.") from None


def back(target: str) -> RedirectResponse:
    """Redirect after a form post, only ever to a path in this app."""
    safe = target.startswith("/") and not target.startswith("//") and "\\" not in target
    return RedirectResponse(target if safe else "/", status_code=303)


def code_version() -> float:
    return max(f.stat().st_mtime for f in HERE.glob("*.py"))


def create_app(config: Config, load: Callable[[], Config] = load_config) -> FastAPI:
    """`load` reads the settings again when the user asks for it."""
    db.init(config.db_path)
    started_with = code_version()

    def recognise_user():
        """Find the user in TODOs saved before their name was set or changed."""
        with db.connect(config.db_path) as conn:
            db.rewrite_owners(conn, lambda owner: clean_owner(owner, config.user_name))

    recognise_user()
    zoom = Zoom(config)
    sync = ZoomSync(config, zoom)
    all_integrations = [sync]
    claude = Monitor(lambda: extract.check_claude(config), extract.ExtractionError)
    # The last deleted TODO, kept in memory so that it can be restored. "show" is for the next page only.
    # After a merge, "merged" holds what puts the surviving TODO back as it was.
    undo = {"key": None, "deleted": None, "merged": None, "show": False}
    # A message for the next page only, such as the result of a duplicate check.
    notice = {"text": "", "error": False}
    app = FastAPI(title="Assistant", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters |= {
        "initials": display.initials, "person_color": display.person_color, "nice_date": display.nice_date,
        "overdue_by": display.overdue_by,
    }

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        # There is no login, so stop other websites from posting forms to this app.
        origin = request.headers.get("origin")
        if request.method == "POST" and origin and urlsplit(origin).netloc != request.headers.get("host"):
            return PlainTextResponse("Cross-site request blocked.", status_code=403)
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def connect():
        return db.connect(config.db_path)

    def render(request: Request, name: str, status_code: int = 200, **context):
        with connect() as conn:
            shared = {
                "all_tags": db.list_tags(conn),
                "all_series": db.list_series(conn),
                "owners": db.list_owners(conn),
                "default_due": db.default_due(conn),
                "overdue": db.count_overdue(conn, ME),
            }
        shared["undo"] = dict(undo) if undo["show"] else None
        undo["show"] = False
        shared["notice"] = dict(notice) if notice["text"] else None
        notice.update(text="", error=False)
        shared["tag_colors"] = {t["name"]: t["color"] for t in shared["all_tags"]}
        here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        context = {"config": config, "today": date.today().isoformat(), "here": here, "ME": ME, "PRIORITIES": display.PRIORITIES,
                   # Changes with the files, so browsers never use an outdated style or script.
                   "asset_version": int(max(f.stat().st_mtime for f in (HERE / "static").iterdir())),
                   # Pages change at once but code only on a restart, so mixing the two can fail.
                   "outdated": code_version() != started_with,
                   "zoom": zoom, "sync": sync, "integrations": all_integrations, "claude": claude, **shared, **context}
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, error: StarletteHTTPException):
        if error.status_code == 404:
            title, message = "Page not found", "This page does not exist, or the item was deleted."
        else:
            title, message = "That did not work", error.detail
        return render(request, "error.html", error.status_code, title=title, message=message)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError):
        fields = ", ".join(sorted({str(e["loc"][-1]).replace("_", " ") for e in error.errors()}))
        message = f"Some information is missing or not valid: {fields}."
        return render(request, "error.html", 422, title="That did not work", message=message)

    def found(item):
        if item is None:
            raise HTTPException(404, "Not found")
        return item

    def tag_links(path: str, selected: list[str], **params) -> dict[str, str]:
        """For each tag, the URL that toggles it while keeping the other filters."""
        with connect() as conn:
            names = [t["name"] for t in db.list_tags(conn)]
        links = {}
        for name in names:
            tags = [t for t in selected if t != name] if name in selected else [*selected, name]
            links[name] = f"{path}?{urlencode({**params, 'tag': tags}, doseq=True)}"
        return links

    # --- TODOs ---

    # "owner" is one of these, or "person:<name>".
    views = {
        "mine": {"owner": ME},
        "others": {"others": ME},
        "unassigned": {"unassigned": True},
        "all": {},
    }

    def find_todos(conn, owner: str, status: str, tags: list[str], duplicates: bool = False, q: str = "") -> list[dict]:
        who = views.get(owner, {"owner": owner.removeprefix("person:")})
        return db.list_todos(conn, status=status, tags=tags, duplicates=duplicates, search=q, **who)

    @app.get("/")
    def home(
        request: Request, owner: str = "mine", status: str = "open", tag: Tags = [], view: str = "list",
        duplicates: bool = False, q: str = "",
    ):
        status = status if status in ("open", "done", "all") else "open"
        q = q.strip()
        with connect() as conn:
            todos = find_todos(conn, owner, status, tag, duplicates, q)
            counts = {
                name: len(db.list_todos(conn, status=status, tags=tag, duplicates=duplicates, search=q, **filters))
                for name, filters in views.items()
            }
            duplicate_count = db.count_duplicates(conn)

        filters = {"owner": owner, "status": status} | ({"q": q} if q else {})
        shown_as = ({"view": "timeline"} if view == "timeline" else {}) | ({"duplicates": "true"} if duplicates else {})

        def link(**changes) -> str:
            """None drops a parameter."""
            params = {**filters, "tag": tag, **shown_as, **changes}
            return "/?" + urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)

        return render(
            request, "home.html", groups=display.group_todos(todos, date.today().isoformat()), owner=owner,
            status=status, selected=tag, counts=counts, link=link,
            timeline=display.timeline(todos, date.today().isoformat()) if view == "timeline" else None,
            tag_links=tag_links("/", tag, **filters, **shown_as),
            pdf_url="/todos/pdf?" + urlencode({**filters, "tag": tag}, doseq=True),
            duplicates=duplicates, duplicate_count=duplicate_count, q=q,
        )

    @app.get("/todos/pdf")
    def todos_pdf(request: Request, owner: str = "mine", status: str = "open", tag: Tags = [], notes: bool = False,
                  q: str = ""):
        """A page made for saving as a PDF, with the same filters as the main page."""
        status = status if status in ("open", "done", "all") else "open"
        q = q.strip()
        with connect() as conn:
            todos = find_todos(conn, owner, status, tag, q=q)
        me = config.user_name or ME
        people = {"mine": me, "others": f"Everyone except {me}", "unassigned": "Unassigned", "all": "Everyone"}
        return render(
            request, "todos_pdf.html", groups=display.group_todos(todos, date.today().isoformat()), me=me,
            who=people.get(owner, owner.removeprefix("person:")), owner=owner, status=status, selected=tag, notes=notes,
            home_url="/?" + urlencode({"owner": owner, "status": status, "tag": tag} | ({"q": q} if q else {}), doseq=True),
            q=q,
        )

    def check_priority(priority: str) -> None:
        if priority not in display.PRIORITIES:
            raise HTTPException(422, "Priority must be low, medium or high.")

    @app.post("/todos")
    def create_todo(
        text: Text, owner: Text = ME, due: Text = "", tags: Text = "", next: Text = "/",
        meeting_id: Annotated[int | None, Form()] = None, priority: Text = "medium",
    ):
        text = required(text, "Text")
        check_priority(priority)
        due = iso_date(due, "Deadline") if due else None
        with connect() as conn:
            names = split_list(tags)
            if meeting_id is not None:
                names += found(db.get_meeting(conn, meeting_id))["tags"]
            db.add_todo(conn, text, clean_owner(owner, config.user_name), due, meeting_id, names, priority)
        return back(next)

    @app.post("/todos/{todo_id}")
    def update_todo(todo_id: int, text: Text, owner: Text = "", due: Text = "", tags: Text = "", next: Text = "/"):
        values = (required(text, "Text"), clean_owner(owner, config.user_name), iso_date(due, "Deadline") if due else None)
        with connect() as conn:
            if not conn.execute(
                "UPDATE todos SET text = ?, owner = ?, due = ? WHERE id = ?", (*values, todo_id)
            ).rowcount:
                raise HTTPException(404, "Not found")
            db.set_tags(conn, "todo", todo_id, split_list(tags))
        return back(next)

    @app.post("/todos/{todo_id}/priority")
    def set_priority(todo_id: int, priority: Text, next: Text = "/"):
        check_priority(priority)
        with connect() as conn:
            conn.execute("UPDATE todos SET priority = ? WHERE id = ?", (priority, todo_id))
        return back(next)

    @app.post("/todos/{todo_id}/toggle")
    def toggle_todo(todo_id: int, next: Text = "/"):
        with connect() as conn:
            conn.execute(
                "UPDATE todos SET done_at = CASE WHEN done_at IS NULL THEN CURRENT_TIMESTAMP END WHERE id = ?",
                (todo_id,),
            )
        return back(next)

    @app.post("/todos/{todo_id}/delete")
    def delete_todo(todo_id: int, next: Text = "/"):
        with connect() as conn:
            deleted = found(db.delete_todo(conn, todo_id))
        # merged=None, or the Undo of this delete would also undo an earlier merge.
        undo.update(key=secrets.token_hex(8), deleted=deleted, merged=None, show=True)
        return back(next)

    @app.post("/todos/{todo_id}/merge")
    def merge_todo(todo_id: int, into: Annotated[int, Form()], next: Text = "/"):
        if into == todo_id:
            raise HTTPException(422, "A TODO cannot be merged into itself.")
        deleted, merged, problem = found(merge_todos(config, todo_id, into))
        undo.update(key=secrets.token_hex(8), deleted=deleted, merged=merged, show=True)
        if problem:
            notice.update(
                text=f"Claude could not write a title for the merged TODO, so its title was kept. {problem}", error=True
            )
        return back(next)

    @app.post("/undo-delete")
    def undo_delete(key: Text, next: Text = "/"):
        if key != undo["key"]:
            raise HTTPException(409, "This can no longer be undone. Only the last deleted or merged TODO can.")
        # One transaction: if either step is refused, nothing changes.
        with connect() as conn:
            if undo["merged"] and not db.unmerge_todo(conn, undo["merged"]):
                raise HTTPException(
                    409, "This merge can no longer be undone, because the merged TODO was changed or deleted since."
                )
            # After unmerge_todo, so the surviving TODO has its old text again and the pair between the two comes back.
            if not db.restore_todo(conn, undo["deleted"]):
                raise HTTPException(409, "This TODO cannot be restored, because its meeting was deleted.")
        undo.update(key=None, deleted=None, merged=None, show=False)
        return back(next)

    @app.post("/duplicates/check")
    def find_duplicate_todos(next: Text = "/"):
        try:
            found_pairs = check_duplicates(config)
        except extract.ExtractionError as e:
            notice.update(text=f"Could not check for duplicates. {e}", error=True)
        except Exception:
            log.exception("Could not check for duplicates")
            notice.update(text="Could not check for duplicates. Unexpected error; see the terminal.", error=True)
        else:
            notice.update(text=(
                f"Found {found_pairs} new possible duplicate{'s' if found_pairs != 1 else ''}." if found_pairs
                else "No new possible duplicates found."
            ), error=False)
        return back(next)

    @app.post("/todos/{todo_id}/duplicates/{other_id}/dismiss")
    def not_a_duplicate(todo_id: int, other_id: int, next: Text = "/"):
        with connect() as conn:
            if not db.dismiss_duplicate(conn, todo_id, other_id):
                raise HTTPException(404, "Not found")
        return back(next)

    @app.post("/todos/{todo_id}/notes")
    def add_todo_note(todo_id: int, content: Text, next: Text = "/"):
        content = required(content, "Note")
        with connect() as conn:
            found(conn.execute("SELECT 1 FROM todos WHERE id = ?", (todo_id,)).fetchone())
            conn.execute("INSERT INTO todo_notes (todo_id, content) VALUES (?, ?)", (todo_id, content))
        return back(next)

    @app.post("/todo-notes/{note_id}/delete")
    def delete_todo_note(note_id: int, next: Text = "/"):
        with connect() as conn:
            conn.execute("DELETE FROM todo_notes WHERE id = ?", (note_id,))
        return back(next)

    # --- Meetings ---

    @app.get("/meetings")
    def meetings(request: Request, q: str = "", tag: Tags = []):
        with connect() as conn:
            items = db.list_meetings(conn, search=q.strip(), tags=tag)
        return render(
            request, "meetings.html", meetings=items, q=q, selected=tag, tag_links=tag_links("/meetings", tag, q=q)
        )

    @app.get("/meetings/new")
    def new_meeting(request: Request, series: str = ""):
        return render(request, "meeting_new.html", series=series)

    @app.post("/meetings")
    def create_meeting(
        title: Text, meeting_date: Text, series: Text = "", attendees: Text = "", tags: Text = "", notes: Text = ""
    ):
        note_id = None
        with connect() as conn:
            meeting_id = db.save_meeting(
                conn, title=required(title, "Title"), date=iso_date(meeting_date, "Date"),
                series=series.strip(), attendees=split_list(attendees), tags=split_list(tags),
            )
            if notes.strip():
                note_id = db.add_note(conn, meeting_id, notes)
        if note_id:
            process_note(config, note_id)
        return back(f"/meetings/{meeting_id}")

    @app.get("/meetings/{meeting_id}")
    def meeting(request: Request, meeting_id: int):
        with connect() as conn:
            item = found(db.get_meeting(conn, meeting_id))
            todos = db.list_todos(conn, status="all", meeting_id=meeting_id)
        return render(request, "meeting.html", meeting=item, todos=todos)

    @app.post("/meetings/{meeting_id}")
    def update_meeting(
        meeting_id: int, title: Text, meeting_date: Text, series: Text = "", attendees: Text = "", tags: Text = ""
    ):
        with connect() as conn:
            found(db.get_meeting(conn, meeting_id))
            db.save_meeting(
                conn, meeting_id=meeting_id, title=required(title, "Title"), date=iso_date(meeting_date, "Date"),
                series=series.strip(), attendees=split_list(attendees), tags=split_list(tags),
            )
        return back(f"/meetings/{meeting_id}")

    @app.post("/meetings/{meeting_id}/notes")
    def add_notes(meeting_id: int, notes: Text):
        required(notes, "Notes")
        with connect() as conn:
            found(db.get_meeting(conn, meeting_id))
            note_id = db.add_note(conn, meeting_id, notes)
        process_note(config, note_id)
        return back(f"/meetings/{meeting_id}")

    @app.post("/notes/{note_id}/retry")
    def retry_note(note_id: int, next: Text = "/"):
        process_note(config, note_id)
        return back(next)

    @app.post("/meetings/{meeting_id}/reprocess")
    def reprocess_meeting(meeting_id: int):
        with connect() as conn:
            found(db.get_meeting(conn, meeting_id))
            note_ids = db.reset_meeting_extraction(conn, meeting_id)
        for note_id in note_ids:
            process_note(config, note_id)
        return back(f"/meetings/{meeting_id}")

    @app.post("/meetings/{meeting_id}/delete")
    def delete_meeting(meeting_id: int, next: Text = "/meetings"):
        with connect() as conn:
            db.delete_meeting(conn, meeting_id)
        return back(next)

    # --- Settings and integrations ---

    @app.get("/settings")
    def settings(request: Request, message: str = ""):
        text = {
            "reloaded": "Settings reloaded.",
            "deadline": "Default deadline saved.",
            "port": "Settings reloaded. The new port is used after you restart the assistant.",
            "erased": "Everything was deleted. Your .env file was not changed.",
            "backup": "Everything was deleted. Your .env file was not changed, and a backup is in the data folder.",
            "none": "Nothing to sync: no integration is both active and connected.",
        }.get(message, "")
        for integration in all_integrations:
            integration.ensure_checked()
        claude.ensure_checked()
        with connect() as conn:
            due_days = db.default_due_days(conn)
            undated = conn.execute("SELECT count(*) FROM todos WHERE due IS NULL AND done_at IS NULL").fetchone()[0]
        return render(request, "settings.html", message=text, due_days=due_days, undated=undated)

    @app.post("/settings/deadline")
    def set_default_deadline(days: Text = "", apply: Annotated[bool, Form()] = False):
        days = days.strip() or "0"
        if not (days.isascii() and days.isdigit() and int(days) <= 365):
            raise HTTPException(422, "The default deadline must be between 0 and 365 days.")
        with connect() as conn:
            db.set_setting(conn, "default_due_days", str(int(days)))
            if apply:
                conn.execute("UPDATE todos SET due = ? WHERE due IS NULL AND done_at IS NULL", (db.default_due(conn),))
        return back("/settings?message=deadline")

    @app.get("/integrations")
    @app.get("/integrations/zoom")
    def old_addresses():
        return RedirectResponse("/settings", status_code=308)

    @app.post("/settings/claude/check")
    def claude_check():
        claude.check()
        return back("/settings")

    @app.post("/sync")
    def sync_all():
        ready = [i for i in all_integrations if i.ready]
        for integration in ready:
            integration.start()
        return back("/settings" if ready else "/settings?message=none")

    @app.post("/settings/reload")
    def reload_settings():
        try:
            new = load()
        except ValueError as e:
            raise HTTPException(422, f"The settings were not changed. {e}") from None
        config.update(new)
        recognise_user()
        for integration in all_integrations:
            integration.check()
        claude.check()
        return back(f"/settings?message={'port' if new.port != config.port else 'reloaded'}")

    @app.post("/settings/erase")
    def erase_everything(confirmation: Text = "", keep_backup: Annotated[bool, Form()] = False):
        if confirmation.strip() != "DELETE":
            raise HTTPException(422, "Nothing was deleted. Type DELETE in capital letters to confirm.")
        busy = HTTPException(409, "Nothing was deleted, because meetings are still being processed. Try again in a minute.")
        if any(i.status.running for i in all_integrations):
            raise busy
        target = config.db_path.with_name(f"backup-before-erase-{datetime.now():%Y%m%d-%H%M%S-%f}.db")
        if keep_backup:
            db.backup(config.db_path, target)
        if not db.erase(config.db_path):
            target.unlink(missing_ok=True)
            raise busy
        undo.update(key=None, deleted=None, merged=None, show=False)
        notice.update(text="", error=False)
        zoom.disconnect()
        sync.forget()
        return back(f"/settings?message={'backup' if keep_backup else 'erased'}")

    @app.post("/settings/zoom/active")
    def zoom_active(active: Annotated[bool, Form()], next: Text = "/settings"):
        sync.active = active
        sync.check()
        return back(next)

    def zoom_page(request: Request, error: str = ""):
        return render(request, "zoom.html", error=error, since=sync.default_since().isoformat())

    @app.get("/settings/zoom")
    def zoom_home(request: Request):
        sync.ensure_checked()
        return zoom_page(request)

    @app.post("/settings/zoom/connect")
    def zoom_connect():
        if not zoom.configured:
            return back("/settings/zoom")
        return RedirectResponse(zoom.authorize_url(), status_code=303)

    # This address is registered in the Zoom app, so changing it breaks existing setups.
    @app.get("/zoom/callback")
    def zoom_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        if error or not code:
            return zoom_page(request, f"Zoom did not approve the connection ({error or 'no code returned'}).")
        try:
            zoom.finish_sign_in(code, state)
        except ZoomError as e:
            return zoom_page(request, str(e))
        sync.check()
        return back("/settings/zoom")

    @app.post("/settings/zoom/disconnect")
    def zoom_disconnect():
        zoom.disconnect()
        sync.check()
        return back("/settings/zoom")

    @app.post("/settings/zoom/check")
    def zoom_check():
        sync.check()
        return back("/settings/zoom")

    @app.post("/settings/zoom/sync")
    def zoom_sync(since: Text = ""):
        start = date.fromisoformat(iso_date(since, "Date")) if since else None
        sync.start(start)
        return back("/settings/zoom")

    # --- Series ---

    @app.get("/series")
    def series_list(request: Request):
        return render(request, "series_list.html")

    @app.get("/series/{series_id}")
    def series_detail(request: Request, series_id: int, edit: bool = False):
        with connect() as conn:
            item = found(conn.execute("SELECT * FROM series WHERE id = ?", (series_id,)).fetchone())
            items = db.list_meetings(conn, series_id=series_id)
            todos = db.list_todos(conn, status="all", series_id=series_id)
        return render(request, "series.html", series=item, meetings=items, todos=todos, edit=edit)

    @app.post("/series/{series_id}")
    def rename_series(series_id: int, name: Text):
        name = required(name, "Name")
        with connect() as conn:
            if conn.execute("SELECT 1 FROM series WHERE name = ? AND id != ?", (name, series_id)).fetchone():
                raise HTTPException(409, "Another series already has that name.")
            conn.execute("UPDATE series SET name = ? WHERE id = ?", (name, series_id))
        return back(f"/series/{series_id}")

    @app.post("/series/{series_id}/delete")
    def delete_series(series_id: int):
        with connect() as conn:
            conn.execute("DELETE FROM series WHERE id = ?", (series_id,))
        return back("/series")

    # --- Tags ---

    @app.get("/tags")
    def tags_page(request: Request):
        return render(request, "tags.html", colors=display.COLORS)

    @app.post("/tags/{tag_id}")
    def update_tag(tag_id: int, name: Text, color: Text):
        names = split_list(name)
        if len(names) != 1:
            raise HTTPException(422, "Enter one tag name, without commas.")
        if color not in display.COLORS:
            raise HTTPException(422, "Choose one of the listed colours.")
        with connect() as conn:
            db.update_tag(conn, tag_id, names[0], color)
        return back("/tags")

    @app.post("/tags/{tag_id}/delete")
    def delete_tag(tag_id: int):
        with connect() as conn:
            conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
        return back("/tags")

    return app
