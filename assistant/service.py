"""Processing shared by every notes source: manual paste, Zoom, and others later."""

import logging

from . import db
from .config import Config
from .extract import ExtractionError, MeetingContext, extract

log = logging.getLogger(__name__)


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
            for todo in result.todos:
                db.add_todo(conn, todo.text, todo.owner, todo.due or default_due, meeting["id"], meeting["tags"])
            if not meeting["attendees"]:
                db.set_attendees(conn, meeting["id"], result.attendees)
            conn.execute("UPDATE notes SET status = 'done' WHERE id = ?", (note_id,))
    except Exception as e:
        if not isinstance(e, ExtractionError):
            log.exception("Could not process note %s", note_id)
        message = str(e) if isinstance(e, ExtractionError) else "Unexpected error; see the terminal."
        with db.connect(config.db_path) as conn:
            conn.execute("UPDATE notes SET status = 'failed', error = ? WHERE id = ?", (message, note_id))
