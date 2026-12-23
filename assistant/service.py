"""Processing shared by every notes source: manual paste, Zoom, and others later."""

import logging
from collections.abc import Collection

from . import db
from .config import Config
from .duplicates import find_duplicates
from .extract import ExtractionError, MeetingContext, extract
from .merge import merged_title

log = logging.getLogger(__name__)

# Enough for a personal list, and keeps one request to Claude a reasonable size.
MAX_COMPARED = 300


def process_note(config: Config, note_id: int) -> None:
    """Extract a saved note's TODOs. Failures are recorded on the note so it can be retried."""
    # Three short steps, so the database is not locked while waiting for Claude.
    with db.connect(config.db_path) as conn:
        note = db.claim_note(conn, note_id)
        if note is None:
            return
        meeting = db.get_meeting(conn, note["meeting_id"])

    try:
        context = MeetingContext(meeting["title"], meeting["date"], meeting["attendees"])
        result = extract(note["content"], context, config)
        with db.connect(config.db_path) as conn:
            # Re-read: the meeting may have been edited or deleted in the meantime.
            meeting = db.get_meeting(conn, note["meeting_id"])
            if meeting is None:
                return
            default_due = db.default_due(conn)
            new_ids = [
                db.add_todo(conn, todo.text, todo.owner, todo.due or default_due, meeting["id"], meeting["tags"])
                for todo in result.todos
            ]
            if not meeting["attendees"]:
                db.set_attendees(conn, meeting["id"], result.attendees)
            conn.execute("UPDATE notes SET status = 'done' WHERE id = ?", (note_id,))
    except Exception as e:
        if not isinstance(e, ExtractionError):
            log.exception("Could not process note %s", note_id)
        message = str(e) if isinstance(e, ExtractionError) else "Unexpected error; see the terminal."
        with db.connect(config.db_path) as conn:
            conn.execute("UPDATE notes SET status = 'failed', error = ? WHERE id = ?", (message, note_id))
    else:
        # The note is saved as done by now, so the check cannot make it fail.
        _check_new_todos(config, new_ids)


def _check_new_todos(config: Config, todo_ids: list[int]) -> None:
    """Mark new TODOs that look like open ones. A failure only loses the marks, so it is logged and nothing more."""
    try:
        check_duplicates(config, todo_ids)
    except ExtractionError as e:
        log.warning("Could not check TODOs %s for duplicates: %s", todo_ids, e)
    except Exception:
        log.exception("Could not check TODOs %s for duplicates", todo_ids)


def check_duplicates(config: Config, only: Collection[int] | None = None) -> int:
    """Mark open TODOs that look like the same task. `only` limits it to pairs that include one of those TODOs.

    Returns how many new pairs were marked. Raises ExtractionError if Claude could not be asked.
    """
    with db.connect(config.db_path) as conn:
        todos = sorted(db.list_todos(conn, status="open"), key=lambda t: t["id"], reverse=True)
    if only is None:
        check, existing = todos[:MAX_COMPARED], []
    else:
        check = [t for t in todos if t["id"] in only]
        existing = [t for t in todos if t["id"] not in only][:MAX_COMPARED]
    if len(check) + len(existing) < len(todos):
        log.warning("Only the newest %s of %s open TODOs are checked for duplicates", MAX_COMPARED, len(todos))
    if not check or len(check) + len(existing) < 2:
        return 0

    pairs = find_duplicates(check, existing, config)
    sent = {t["id"]: t["text"] for t in check + existing}
    with db.connect(config.db_path) as conn:
        # Claude takes a while: drop pairs whose TODOs were edited, finished or deleted in the meantime.
        now = {t["id"]: t["text"] for t in db.list_todos(conn, status="open")}
        kept = [p for p in pairs if all(i in now and now[i] == sent.get(i) for i in p)]
        return db.add_duplicates(conn, kept)


def merge_todos(config: Config, source_id: int, target_id: int) -> tuple[dict, dict, str] | None:
    """Merge one TODO into another and ask Claude for a title that covers both.

    Returns what undoing it needs and, if Claude could not write the title, why. None if either TODO is missing.
    """
    def texts(conn) -> tuple[str, str] | None:
        rows = {r["id"]: r["text"] for r in conn.execute(
            "SELECT id, text FROM todos WHERE id IN (?, ?)", (source_id, target_id)
        )}
        return (rows[target_id], rows[source_id]) if len(rows) == 2 else None

    # As in process_note, the database is not held while Claude is asked.
    with db.connect(config.db_path) as conn:
        sent = texts(conn)
    if sent is None:
        return None
    title, problem = None, ""
    if " ".join(sent[0].lower().split()) != " ".join(sent[1].lower().split()):
        try:
            title = merged_title(*sent, config)
        except ExtractionError as e:
            problem = str(e)
        except Exception:
            log.exception("Could not write a title for merging TODO %s into %s", source_id, target_id)
            problem = "Unexpected error; see the terminal."
    with db.connect(config.db_path) as conn:
        now = texts(conn)
        if now is None:
            return None
        if now != sent:  # the title describes texts that are gone
            title = None
        deleted, merged = db.merge_todo(conn, source_id, target_id, title)
    return deleted, merged, problem
