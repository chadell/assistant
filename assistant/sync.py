"""Import new Zoom meeting summaries in the background."""

import logging
import queue
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from . import db
from .config import Config
from .health import Health, Monitor
from .service import process_note
from .zoom import Zoom, ZoomError

log = logging.getLogger(__name__)
WORKERS = 3
FIRST_SYNC_DAYS = 7


@dataclass
class Status:
    running: bool = False
    finished: bool = False
    imported: int = 0
    processed: int = 0
    errors: list[str] = field(default_factory=list)


class ZoomSync:
    """One integration. Others need the same attributes: name, url, description, health, active, ready,
    needs_sign_in, busy, status, start, check, ensure_checked."""

    name = "Zoom"
    url = "/settings/zoom"
    description = "Imports the AI summaries of meetings you host"

    def __init__(self, config: Config, zoom: Zoom):
        self.config = config
        self.zoom = zoom
        self.status = Status()
        self._lock = threading.Lock()
        self._monitor = Monitor(zoom.check, ZoomError)

    @property
    def active(self) -> bool:
        with db.connect(self.config.db_path) as conn:
            return db.get_setting(conn, "zoom_active") != "0"

    @active.setter
    def active(self, value: bool) -> None:
        with db.connect(self.config.db_path) as conn:
            db.set_setting(conn, "zoom_active", "1" if value else "0")

    @property
    def ready(self) -> bool:
        return self.active and self.zoom.connected

    @property
    def needs_sign_in(self) -> bool:
        return self.active and self.zoom.configured and not self.zoom.connected

    @property
    def busy(self) -> bool:
        return self.status.running or self._monitor.checking

    @property
    def health(self) -> Health:
        if not self.zoom.configured:
            return Health("idle", "Not set up")
        if not self.active:
            return Health("idle", "Off")
        if not self.zoom.connected:
            return Health("bad", "Not connected", "Select Connect to sign in to Zoom and allow access.")
        return self._monitor.health

    def check(self) -> None:
        self._monitor.check(self.ready)

    def ensure_checked(self) -> None:
        self._monitor.ensure_checked(self.ready)

    def forget(self) -> None:
        """Clear what is shown about earlier syncs and checks."""
        self.status = Status()
        self.check()

    def default_since(self) -> date:
        """The day before the last complete sync, so late summaries are not missed."""
        with db.connect(self.config.db_path) as conn:
            last = db.get_setting(conn, "zoom_last_sync")
        return date.fromisoformat(last) - timedelta(days=1) if last else date.today() - timedelta(days=FIRST_SYNC_DAYS)

    def start(self, since: date | None = None) -> None:
        """Start a sync, unless the integration is off, not connected, or already syncing."""
        if not self.ready:
            return
        with self._lock:
            if self.status.running:
                return
            self.status = Status(running=True)
        # Daemon threads let the app quit mid-sync; unfinished notes can be retried after a restart.
        threading.Thread(target=self._run, args=(since or self.default_since(),), daemon=True).start()

    def _run(self, since: date) -> None:
        status, today = self.status, date.today()
        try:
            note_ids = self._import_new(since)
            if not status.errors:
                with db.connect(self.config.db_path) as conn:
                    db.set_setting(conn, "zoom_last_sync", today.isoformat())
            self._process(note_ids)
        except ZoomError as e:
            status.errors.append(str(e))
        except Exception:
            log.exception("Zoom sync failed")
            status.errors.append("Unexpected error; see the app's log.")
        finally:
            status.finished, status.running = True, False

    def _import_new(self, since: date) -> list[int]:
        note_ids = []
        with db.connect(self.config.db_path) as conn:
            known = db.imported_ids(conn, "zoom")
        try:
            for item in self.zoom.list_summaries(datetime.combine(since, time.min)):
                uuid = item["meeting_uuid"]
                if uuid in known:
                    continue
                known.add(uuid)
                title = (item.get("meeting_topic") or "").strip() or "Zoom meeting"
                try:
                    content = self.zoom.get_summary(uuid)
                except ZoomError as e:
                    self.status.errors.append(f"{title}: {e}")
                    continue
                if not content:
                    self.status.errors.append(f"{title}: the summary is empty. It will be tried again next time.")
                    continue
                started = datetime.fromisoformat(item["meeting_start_time"]).astimezone()
                with db.connect(self.config.db_path) as conn:
                    note_ids.append(
                        db.import_meeting(
                            conn, source="zoom", external_id=uuid, title=title, date=started.date().isoformat(),
                            content=content,
                            # The topic is included because unrelated meetings share a personal meeting room's number.
                            recurring_key=f"zoom:{item.get('meeting_id')}:{title.lower()}",
                        )
                    )
                self.status.imported += 1
        except ZoomError as e:
            # Still process what was imported before the failure.
            self.status.errors.append(str(e))
            self._monitor.problem = str(e)
        else:
            self._monitor.problem = ""
        return note_ids

    def _process(self, note_ids: list[int]) -> None:
        todo = queue.SimpleQueue()
        for note_id in note_ids:
            todo.put(note_id)
        progress = threading.Lock()

        def work():
            while True:
                try:
                    note_id = todo.get_nowait()
                except queue.Empty:
                    return
                try:
                    process_note(self.config, note_id)
                except Exception:
                    log.exception("Could not process note %s", note_id)
                with progress:
                    self.status.processed += 1

        workers = [threading.Thread(target=work, daemon=True) for _ in range(min(WORKERS, len(note_ids)))]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
