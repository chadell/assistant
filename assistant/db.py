"""SQLite storage. Every function takes an open connection; callers own the transaction."""

import random
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from .display import COLORS
from .display import PRIORITIES as PRIORITY_LEVELS  # PRIORITIES here is a migration

SCHEMA = """
CREATE TABLE series (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE meetings (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    series_id INTEGER REFERENCES series(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE attendees (
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (meeting_id, name)
);
-- Raw notes are kept verbatim. `source` and `external_id` identify imported notes.
CREATE TABLE notes (
    id INTEGER PRIMARY KEY,
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    external_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'done', 'failed')),
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source, external_id)
);
CREATE TABLE todos (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    owner TEXT COLLATE NOCASE,
    due TEXT,
    done_at TEXT,
    meeting_id INTEGER REFERENCES meetings(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE tags (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE meeting_tags (
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (meeting_id, tag_id)
);
CREATE TABLE todo_tags (
    todo_id INTEGER NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (todo_id, tag_id)
);
CREATE INDEX meetings_series ON meetings(series_id, date);
CREATE INDEX notes_meeting ON notes(meeting_id);
CREATE INDEX todos_meeting ON todos(meeting_id);
"""

ZOOM_SCHEMA = """
ALTER TABLE meetings ADD COLUMN recurring_key TEXT;
CREATE INDEX meetings_recurring ON meetings(recurring_key);
-- Everything ever imported, so that deleted meetings do not come back.
CREATE TABLE imports (
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    PRIMARY KEY (source, external_id)
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# The colours are spelled out because a migration must keep doing the same thing.
TAG_COLORS = """
ALTER TABLE tags ADD COLUMN color TEXT NOT NULL DEFAULT 'slate';
UPDATE tags SET color = CASE id % 7 WHEN 0 THEN 'blue' WHEN 1 THEN 'teal' WHEN 2 THEN 'violet' WHEN 3 THEN 'orange'
    WHEN 4 THEN 'cyan' WHEN 5 THEN 'pink' ELSE 'olive' END;
"""

TODO_NOTES = """
CREATE TABLE todo_notes (
    id INTEGER PRIMARY KEY,
    todo_id INTEGER NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX todo_notes_todo ON todo_notes(todo_id);
"""

PRIORITIES = """
ALTER TABLE todos ADD COLUMN priority TEXT NOT NULL DEFAULT 'medium' CHECK (priority IN ('low', 'medium', 'high'));
"""

# One row per pair, smaller id first. 'dismissed' means the user said they are not the same task, for good.
DUPLICATES = """
CREATE TABLE todo_duplicates (
    todo_id INTEGER NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
    other_id INTEGER NOT NULL REFERENCES todos(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'suspected' CHECK (status IN ('suspected', 'dismissed')),
    PRIMARY KEY (todo_id, other_id),
    CHECK (todo_id < other_id)
);
CREATE INDEX todo_duplicates_other ON todo_duplicates(other_id);
"""

# Append only: the database records how many of these it has applied.
MIGRATIONS = [SCHEMA, ZOOM_SCHEMA, TAG_COLORS, TODO_NOTES, PRIORITIES, DUPLICATES]


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    """Open a connection that commits on success and rolls back on error."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            conn.executescript(f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")
        # Anything still running was interrupted when the app last stopped.
        conn.execute(
            "UPDATE notes SET status = 'failed', error = 'Interrupted before it finished.' "
            "WHERE status IN ('pending', 'running')"
        )


def backup(path: Path, target: Path) -> None:
    """Copy the database to a new file that only the user can read."""
    target.touch(mode=0o600, exist_ok=False)
    with connect(path) as conn:
        copy = sqlite3.connect(target)
        try:
            conn.backup(copy)
        finally:
            copy.close()


def erase(path: Path) -> bool:
    """Delete everything. Returns False, changing nothing, while notes are being processed."""
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Ids start again from 1, so a late result could land in the wrong meeting.
        if conn.execute("SELECT 1 FROM notes WHERE status IN ('pending', 'running')").fetchone():
            return False
        conn.execute("PRAGMA defer_foreign_keys = ON")
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        for table in tables.fetchall():
            conn.execute(f'DELETE FROM "{table["name"]}"')
    with connect(path) as conn:
        conn.execute("VACUUM")  # Otherwise deleted text stays in the file.
    return True


# --- tags -------------------------------------------------------------------

_TAG_TABLES = {"meeting": ("meeting_tags", "meeting_id"), "todo": ("todo_tags", "todo_id")}


def _pick_color(conn) -> str:
    """A random colour among the least used ones, so that tags are easy to tell apart."""
    used = [r["color"] for r in conn.execute("SELECT color FROM tags")]
    fewest = min(used.count(c) for c in COLORS)
    return random.choice([c for c in COLORS if used.count(c) == fewest])


def set_tags(conn, kind: str, item_id: int, names: Iterable[str]) -> None:
    table, column = _TAG_TABLES[kind]
    conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (item_id,))
    for name in names:
        if not conn.execute("SELECT 1 FROM tags WHERE name = ?", (name,)).fetchone():
            conn.execute("INSERT INTO tags (name, color) VALUES (?, ?)", (name, _pick_color(conn)))
        conn.execute(
            f"INSERT OR IGNORE INTO {table} ({column}, tag_id) SELECT ?, id FROM tags WHERE name = ?",
            (item_id, name),
        )


def get_tags(conn, kind: str, item_id: int) -> list[str]:
    table, column = _TAG_TABLES[kind]
    rows = conn.execute(
        f"SELECT name FROM tags JOIN {table} ON tag_id = tags.id WHERE {column} = ? ORDER BY name",
        (item_id,),
    )
    return [r["name"] for r in rows]


def list_tags(conn) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT id, name, color,
             (SELECT count(*) FROM todo_tags JOIN todos ON todos.id = todo_id
              WHERE tag_id = tags.id AND done_at IS NULL) AS open_todos,
             (SELECT count(*) FROM meeting_tags WHERE tag_id = tags.id) AS meetings
           FROM tags ORDER BY name"""
    ).fetchall()


def update_tag(conn, tag_id: int, name: str, color: str) -> None:
    """Rename and recolour a tag, merging it into an existing tag of the same name."""
    other = conn.execute("SELECT id FROM tags WHERE name = ? AND id != ?", (name, tag_id)).fetchone()
    if other is None:
        conn.execute("UPDATE tags SET name = ?, color = ? WHERE id = ?", (name, color, tag_id))
        return
    for table, column in _TAG_TABLES.values():
        conn.execute(
            f"INSERT OR IGNORE INTO {table} ({column}, tag_id) "
            f"SELECT {column}, ? FROM {table} WHERE tag_id = ?",
            (other["id"], tag_id),
        )
    conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))


# --- todos ------------------------------------------------------------------


def add_todo(conn, text, owner=None, due=None, meeting_id=None, tags=(), priority="medium") -> int:
    todo_id = conn.execute(
        "INSERT INTO todos (text, owner, due, meeting_id, priority) VALUES (?, ?, ?, ?, ?)",
        (text, owner or None, due or None, meeting_id, priority),
    ).lastrowid
    set_tags(conn, "todo", todo_id, tags)
    return todo_id


def list_todos(
    conn, *, status="open", owner=None, others=None, unassigned=False, tags=(), meeting_id=None, series_id=None,
    duplicates=False, search="",
) -> list[dict]:
    """`others` excludes that owner and unassigned items. Several tags must all match.

    `duplicates` keeps only open TODOs that may be duplicated. Every word of `search` must appear in the TODO's text,
    owner, meeting title, progress notes or tags, ignoring case.
    """
    where, args = ["1 = 1"], []
    for word in search.split():
        where.append(
            """(t.text LIKE ? ESCAPE '\\' OR t.owner LIKE ? ESCAPE '\\' OR m.title LIKE ? ESCAPE '\\'
                OR EXISTS (SELECT 1 FROM todo_notes WHERE todo_id = t.id AND content LIKE ? ESCAPE '\\')
                OR EXISTS (SELECT 1 FROM todo_tags JOIN tags ON tags.id = tag_id
                           WHERE todo_id = t.id AND name LIKE ? ESCAPE '\\'))"""
        )
        args += [_like(word)] * 5
    if status != "all":
        where.append("t.done_at IS NULL" if status == "open" else "t.done_at IS NOT NULL")
    if owner:
        where.append("t.owner = ?")
        args.append(owner)
    if others:
        where.append("t.owner != ?")
        args.append(others)
    if unassigned:
        where.append("t.owner IS NULL")
    for tag in tags:
        where.append(
            "EXISTS (SELECT 1 FROM todo_tags JOIN tags ON tags.id = tag_id WHERE todo_id = t.id AND name = ?)"
        )
        args.append(tag)
    if meeting_id:
        where.append("t.meeting_id = ?")
        args.append(meeting_id)
    if series_id:
        where.append("m.series_id = ?")
        args.append(series_id)
    if duplicates:
        where.append(
            "t.done_at IS NULL AND EXISTS (SELECT 1 FROM todo_duplicates d "
            "WHERE t.id IN (d.todo_id, d.other_id) AND d.status = 'suspected')"
        )
    rows = conn.execute(
        f"""SELECT t.*, m.title AS meeting_title, m.date AS meeting_date
            FROM todos t LEFT JOIN meetings m ON m.id = t.meeting_id
            WHERE {" AND ".join(where)}
            ORDER BY t.done_at IS NOT NULL, t.done_at DESC, t.due IS NULL, t.due,
              CASE t.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, t.id""",
        args,
    ).fetchall()
    return [
        {**dict(r), "tags": get_tags(conn, "todo", r["id"]), "notes": get_todo_notes(conn, r["id"]),
         "duplicates": get_duplicates(conn, r["id"])}
        for r in rows
    ]


def get_todo_notes(conn, todo_id: int) -> list[sqlite3.Row]:
    """Progress notes, newest first, with the local date they were written."""
    return conn.execute(
        # By date first: notes moved from a merged TODO keep their date but get new ids.
        "SELECT id, content, date(created_at, 'localtime') AS day FROM todo_notes WHERE todo_id = ? "
        "ORDER BY created_at DESC, id DESC",
        (todo_id,),
    ).fetchall()


def _pair(todo_id: int, other_id: int) -> tuple[int, int]:
    return min(todo_id, other_id), max(todo_id, other_id)


def add_duplicates(conn, pairs: Iterable[tuple[int, int]]) -> int:
    """Mark pairs of TODOs as possible duplicates. Pairs already known, even dismissed ones, are left alone.

    Returns how many pairs are new.
    """
    added = 0
    for pair in pairs:
        added += conn.execute(
            "INSERT OR IGNORE INTO todo_duplicates (todo_id, other_id) VALUES (?, ?)", _pair(*pair)
        ).rowcount
    return added


def dismiss_duplicate(conn, todo_id: int, other_id: int) -> bool:
    """Remember that two TODOs are not the same task. Returns False if they were never marked."""
    return bool(
        conn.execute(
            "UPDATE todo_duplicates SET status = 'dismissed' WHERE todo_id = ? AND other_id = ?",
            _pair(todo_id, other_id),
        ).rowcount
    )


def get_duplicates(conn, todo_id: int) -> list[sqlite3.Row]:
    """The TODOs that may be the same task as this one."""
    return conn.execute(
        """SELECT t.id, t.text, t.owner, t.due, t.done_at, m.title AS meeting_title, m.date AS meeting_date
           FROM todo_duplicates d
           JOIN todos t ON t.id = CASE WHEN d.todo_id = ? THEN d.other_id ELSE d.todo_id END
           LEFT JOIN meetings m ON m.id = t.meeting_id
           WHERE ? IN (d.todo_id, d.other_id) AND d.status = 'suspected'
           ORDER BY t.id""",
        (todo_id, todo_id),
    ).fetchall()


def count_duplicates(conn) -> int:
    """Open TODOs that may be duplicated."""
    return conn.execute(
        """SELECT count(*) FROM todos t WHERE t.done_at IS NULL AND EXISTS (
             SELECT 1 FROM todo_duplicates d WHERE t.id IN (d.todo_id, d.other_id) AND d.status = 'suspected')"""
    ).fetchone()[0]


def count_overdue(conn, owner: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM todos WHERE owner = ? AND done_at IS NULL AND due < ?", (owner, date.today().isoformat())
    ).fetchone()[0]


def delete_todo(conn, todo_id: int) -> dict | None:
    """Delete a TODO and return what restore_todo needs to bring it back."""
    row = conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    if row is None:
        return None
    notes = conn.execute("SELECT content, created_at FROM todo_notes WHERE todo_id = ? ORDER BY id", (todo_id,))
    # The other TODO's text is kept too, because by the time of an undo its id may belong to another TODO.
    duplicates = conn.execute(
        """SELECT t.id, t.text, d.status FROM todo_duplicates d
           JOIN todos t ON t.id = CASE WHEN d.todo_id = ? THEN d.other_id ELSE d.todo_id END
           WHERE ? IN (d.todo_id, d.other_id)""",
        (todo_id, todo_id),
    )
    deleted = {
        "todo": dict(row), "tags": get_tags(conn, "todo", todo_id), "notes": [tuple(n) for n in notes],
        "duplicates": [tuple(d) for d in duplicates],
    }
    conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
    return deleted


def restore_todo(conn, deleted: dict) -> bool:
    """Returns False if its meeting has been deleted since."""
    todo = {k: v for k, v in deleted["todo"].items() if k != "id"}  # the old id may be in use again
    if todo["meeting_id"] and not conn.execute("SELECT 1 FROM meetings WHERE id = ?", (todo["meeting_id"],)).fetchone():
        return False
    todo_id = conn.execute(
        f"INSERT INTO todos ({', '.join(todo)}) VALUES ({', '.join('?' * len(todo))})", tuple(todo.values())
    ).lastrowid
    set_tags(conn, "todo", todo_id, deleted["tags"])
    conn.executemany(
        "INSERT INTO todo_notes (todo_id, content, created_at) VALUES (?, ?, ?)",
        [(todo_id, *note) for note in deleted["notes"]],
    )
    for other_id, text, status in deleted["duplicates"]:
        if conn.execute("SELECT 1 FROM todos WHERE id = ? AND text = ?", (other_id, text)).fetchone():
            conn.execute(
                "INSERT OR IGNORE INTO todo_duplicates (todo_id, other_id, status) VALUES (?, ?, ?)",
                (*_pair(todo_id, other_id), status),
            )
    return True


def _todo_state(conn, todo_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    return {"todo": dict(row), "tags": get_tags(conn, "todo", todo_id)} if row else None


def merge_todo(conn, source_id: int, target_id: int, text: str | None = None) -> tuple[dict, dict]:
    """Merge one TODO into another, which survives. `text` is its new title; None keeps the one it has.

    Returns what restore_todo and unmerge_todo need to undo it. Both TODOs must exist.
    """
    before = _todo_state(conn, target_id)
    target = before["todo"]
    # First, so that the pair between the two is saved with the target's old text, which restore_todo checks.
    deleted = delete_todo(conn, source_id)
    source = deleted["todo"]
    text = text or target["text"]
    dues = [d for d in (target["due"], source["due"]) if d]
    conn.execute(
        "UPDATE todos SET text = ?, owner = ?, due = ?, priority = ?, done_at = ? WHERE id = ?",
        (
            text,
            target["owner"] or source["owner"],
            min(dues) if dues else None,
            min(target["priority"], source["priority"], key=PRIORITY_LEVELS.index),
            target["done_at"] if target["done_at"] and source["done_at"] else None,  # open if either is
            target_id,
        ),
    )
    set_tags(conn, "todo", target_id, [*before["tags"], *deleted["tags"]])

    note_ids = [
        conn.execute(
            "INSERT INTO todo_notes (todo_id, content, created_at) VALUES (?, ?, ?)", (target_id, *note)
        ).lastrowid
        for note in deleted["notes"]
    ]
    # Dates as stored, because the note is fixed text.
    note = f"Merged from: {source['text']}"
    meeting = source["meeting_id"] and conn.execute(
        "SELECT title, date FROM meetings WHERE id = ?", (source["meeting_id"],)
    ).fetchone()
    if meeting:
        note += f" ({meeting['title']}, {meeting['date']})"
    if text != target["text"]:
        note += f"\nTitle before: {target['text']}"
    note_ids.append(
        conn.execute("INSERT INTO todo_notes (todo_id, content) VALUES (?, ?)", (target_id, note)).lastrowid
    )

    # The source's marks move to the target, except where the target already has one, which is kept as it is.
    pairs = []
    for other_id, _, status in deleted["duplicates"]:
        pair = _pair(target_id, other_id)
        if other_id != target_id and conn.execute(
            "INSERT OR IGNORE INTO todo_duplicates (todo_id, other_id, status) VALUES (?, ?, ?)", (*pair, status)
        ).rowcount:
            pairs.append(pair)

    merged = {
        "id": target_id, "before": before, "after": _todo_state(conn, target_id),
        "notes": note_ids, "duplicates": pairs,
    }
    return deleted, merged


def unmerge_todo(conn, merged: dict) -> bool:
    """Put a merged TODO back as it was. Returns False, changing nothing, if it was changed or deleted since."""
    target_id = merged["id"]
    if _todo_state(conn, target_id) != merged["after"]:
        return False
    old = merged["before"]["todo"]
    conn.execute(
        "UPDATE todos SET text = ?, owner = ?, due = ?, priority = ?, done_at = ? WHERE id = ?",
        (old["text"], old["owner"], old["due"], old["priority"], old["done_at"], target_id),
    )
    set_tags(conn, "todo", target_id, merged["before"]["tags"])
    # Notes added to the merged TODO since are kept.
    conn.executemany(
        "DELETE FROM todo_notes WHERE id = ? AND todo_id = ?", [(note_id, target_id) for note_id in merged["notes"]]
    )
    conn.executemany("DELETE FROM todo_duplicates WHERE todo_id = ? AND other_id = ?", merged["duplicates"])
    return True


def list_owners(conn) -> list[str]:
    rows = conn.execute(
        "SELECT owner FROM todos WHERE owner IS NOT NULL GROUP BY owner ORDER BY owner"
    )
    return [r["owner"] for r in rows]


def rewrite_owners(conn, clean: Callable[[str], str | None]) -> None:
    for row in conn.execute("SELECT id, owner FROM todos WHERE owner IS NOT NULL").fetchall():
        if (owner := clean(row["owner"])) != row["owner"]:
            conn.execute("UPDATE todos SET owner = ? WHERE id = ?", (owner, row["id"]))


# --- meetings ---------------------------------------------------------------


def save_meeting(conn, *, title, date, series="", attendees=(), tags=(), meeting_id=None) -> int:
    series_id = None
    if series:
        conn.execute("INSERT OR IGNORE INTO series (name) VALUES (?)", (series,))
        series_id = conn.execute("SELECT id FROM series WHERE name = ?", (series,)).fetchone()["id"]
    if meeting_id is None:
        meeting_id = conn.execute(
            "INSERT INTO meetings (title, date, series_id) VALUES (?, ?, ?)", (title, date, series_id)
        ).lastrowid
    else:
        conn.execute(
            "UPDATE meetings SET title = ?, date = ?, series_id = ? WHERE id = ?",
            (title, date, series_id, meeting_id),
        )
    set_attendees(conn, meeting_id, attendees)
    set_tags(conn, "meeting", meeting_id, tags)
    return meeting_id


def set_attendees(conn, meeting_id: int, names: Iterable[str]) -> None:
    conn.execute("DELETE FROM attendees WHERE meeting_id = ?", (meeting_id,))
    conn.executemany(
        "INSERT OR IGNORE INTO attendees (meeting_id, name) VALUES (?, ?)",
        [(meeting_id, n) for n in names],
    )


def _with_details(conn, row) -> dict:
    def rows(sql):
        return conn.execute(sql, (row["id"],)).fetchall()

    return {
        **dict(row),
        "attendees": [r["name"] for r in rows("SELECT name FROM attendees WHERE meeting_id = ? ORDER BY name")],
        "tags": get_tags(conn, "meeting", row["id"]),
        "notes": [dict(r) for r in rows("SELECT * FROM notes WHERE meeting_id = ? ORDER BY id")],
        "todo_count": rows("SELECT count(*) AS n FROM todos WHERE meeting_id = ?")[0]["n"],
        "open_todos": rows("SELECT count(*) AS n FROM todos WHERE meeting_id = ? AND done_at IS NULL")[0]["n"],
    }


_MEETING = "SELECT m.*, s.name AS series_name FROM meetings m LEFT JOIN series s ON s.id = m.series_id"


def get_meeting(conn, meeting_id: int) -> dict | None:
    row = conn.execute(f"{_MEETING} WHERE m.id = ?", (meeting_id,)).fetchone()
    return _with_details(conn, row) if row else None


def _like(text: str) -> str:
    """A LIKE pattern that finds `text` anywhere, with its wildcards taken literally."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_meetings(conn, *, search="", tags=(), series_id=None) -> list[dict]:
    where, args = ["1 = 1"], []
    if search:
        pattern = _like(search)
        where.append(
            """(m.title LIKE ? ESCAPE '\\' OR s.name LIKE ? ESCAPE '\\'
                OR EXISTS (SELECT 1 FROM notes WHERE meeting_id = m.id AND content LIKE ? ESCAPE '\\')
                OR EXISTS (SELECT 1 FROM attendees WHERE meeting_id = m.id AND name LIKE ? ESCAPE '\\'))"""
        )
        args += [pattern] * 4
    for tag in tags:
        where.append(
            "EXISTS (SELECT 1 FROM meeting_tags JOIN tags ON tags.id = tag_id WHERE meeting_id = m.id AND name = ?)"
        )
        args.append(tag)
    if series_id:
        where.append("m.series_id = ?")
        args.append(series_id)
    rows = conn.execute(
        f"{_MEETING} WHERE {' AND '.join(where)} ORDER BY m.date DESC, m.id DESC", args
    ).fetchall()
    return [_with_details(conn, r) for r in rows]


def delete_meeting(conn, meeting_id: int) -> None:
    """Delete a meeting with its TODOs, notes and attendees. Its series and tags are kept."""
    conn.execute("DELETE FROM todos WHERE meeting_id = ?", (meeting_id,))
    conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))


def list_series(conn) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT s.id, s.name, count(m.id) AS meetings, max(m.date) AS last_date,
             (SELECT count(*) FROM todos t JOIN meetings tm ON tm.id = t.meeting_id
              WHERE tm.series_id = s.id AND t.done_at IS NULL) AS open_todos
           FROM series s LEFT JOIN meetings m ON m.series_id = s.id
           GROUP BY s.id ORDER BY s.name"""
    ).fetchall()


# --- imports and settings ---------------------------------------------------


def imported_ids(conn, source: str) -> set[str]:
    return {r["external_id"] for r in conn.execute("SELECT external_id FROM imports WHERE source = ?", (source,))}


def import_meeting(conn, *, source, external_id, title, date, content, recurring_key) -> int:
    """Save an imported meeting and return its note. Repeats of a meeting share its series and tags."""
    conn.execute("INSERT INTO imports (source, external_id) VALUES (?, ?)", (source, external_id))
    previous = conn.execute(
        f"{_MEETING} WHERE m.recurring_key = ? ORDER BY m.date DESC, m.id DESC LIMIT 1", (recurring_key,)
    ).fetchone()
    if previous:
        series, tags = previous["series_name"] or title, get_tags(conn, "meeting", previous["id"])
    else:
        series = title if conn.execute("SELECT 1 FROM series WHERE name = ?", (title,)).fetchone() else ""
        tags = []
    meeting_id = save_meeting(conn, title=title, date=date, series=series, tags=tags)
    conn.execute("UPDATE meetings SET recurring_key = ? WHERE id = ?", (recurring_key, meeting_id))
    conn.execute(
        """UPDATE meetings SET series_id = (SELECT series_id FROM meetings WHERE id = ?)
           WHERE recurring_key = ? AND series_id IS NULL""",
        (meeting_id, recurring_key),
    )
    return add_note(conn, meeting_id, content, source, external_id)


def get_setting(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))


DEFAULT_DUE_DAYS = 14


def default_due_days(conn) -> int:
    """How many days new TODOs get when they have no deadline. 0 means they get none."""
    saved = get_setting(conn, "default_due_days")
    return DEFAULT_DUE_DAYS if saved is None else int(saved)


def default_due(conn) -> str | None:
    days = default_due_days(conn)
    return (date.today() + timedelta(days=days)).isoformat() if days else None


# --- notes ------------------------------------------------------------------


def add_note(conn, meeting_id: int, content: str, source="manual", external_id=None) -> int:
    return conn.execute(
        "INSERT INTO notes (meeting_id, content, source, external_id) VALUES (?, ?, ?, ?)",
        (meeting_id, content, source, external_id),
    ).lastrowid


def reset_meeting_extraction(conn, meeting_id: int) -> list[int]:
    """Delete a meeting's TODOs and mark its notes for extraction again. Returns those notes' ids.

    Notes still being extracted are left alone, so their TODOs are not added twice.
    """
    conn.execute("DELETE FROM todos WHERE meeting_id = ?", (meeting_id,))
    rows = conn.execute(
        "UPDATE notes SET status = 'pending', error = NULL "
        "WHERE meeting_id = ? AND status != 'running' RETURNING id",
        (meeting_id,),
    ).fetchall()
    return sorted(r["id"] for r in rows)


def claim_note(conn, note_id: int) -> sqlite3.Row | None:
    """Mark a note as running. Returns None if it is already done or being processed."""
    return conn.execute(
        "UPDATE notes SET status = 'running', error = NULL "
        "WHERE id = ? AND status IN ('pending', 'failed') RETURNING *",
        (note_id,),
    ).fetchone()
