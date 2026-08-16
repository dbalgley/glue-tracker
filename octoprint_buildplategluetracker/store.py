"""Transactional persistence for the build plate glue tracker.

This module intentionally has no OctoPrint imports.  The small public surface is
usable from the plugin, unit tests, and future migration utilities.
"""

from __future__ import absolute_import

import hashlib
import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


SIDES = ("A", "B")
TERMINAL_OUTCOMES = ("success", "failed", "cancelled")


class TrackerError(ValueError):
    """Raised when a requested tracker transition is invalid."""


def opposite_side(side):
    side = str(side or "").upper()
    if side not in SIDES:
        raise TrackerError("Side must be A or B.")
    return "B" if side == "A" else "A"


class TrackerStore(object):
    """SQLite-backed tracker state with serialized, atomic mutations."""

    SCHEMA_VERSION = 1

    def __init__(self, database_path, clock=None):
        self.database_path = os.fspath(database_path)
        self._clock = clock
        self._lock = threading.RLock()
        self._initialized = False

    def _now(self):
        value = self._clock() if self._clock else datetime.now(timezone.utc)
        if isinstance(value, str):
            return value
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc).replace(microsecond=0)
        return value.isoformat().replace("+00:00", "Z")

    @contextmanager
    def _connection(self, write=False):
        connection = sqlite3.connect(self.database_path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if write:
                connection.commit()
        except Exception:
            if write:
                connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        with self._lock:
            if self._initialized:
                return
            parent = os.path.dirname(os.path.abspath(self.database_path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            with self._connection(write=True) as connection:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS metadata (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS plates (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                        next_side TEXT NOT NULL DEFAULT 'A'
                            CHECK (next_side IN ('A', 'B')),
                        archived INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS side_counts (
                        plate_id INTEGER NOT NULL REFERENCES plates(id),
                        side TEXT NOT NULL CHECK (side IN ('A', 'B')),
                        cycle_count INTEGER NOT NULL DEFAULT 0
                            CHECK (cycle_count >= 0),
                        lifetime_count INTEGER NOT NULL DEFAULT 0
                            CHECK (lifetime_count >= 0),
                        last_glued_at TEXT,
                        PRIMARY KEY (plate_id, side)
                    );

                    CREATE TABLE IF NOT EXISTS attempts (
                        id TEXT PRIMARY KEY,
                        plate_id INTEGER NOT NULL REFERENCES plates(id),
                        side TEXT NOT NULL CHECK (side IN ('A', 'B')),
                        name TEXT,
                        path TEXT,
                        origin TEXT,
                        size INTEGER,
                        started_at TEXT NOT NULL,
                        ended_at TEXT,
                        outcome TEXT,
                        counted INTEGER NOT NULL DEFAULT 0,
                        advanced INTEGER NOT NULL DEFAULT 0,
                        undone INTEGER NOT NULL DEFAULT 0,
                        terminal_signature TEXT
                    );

                    CREATE UNIQUE INDEX IF NOT EXISTS one_in_flight_attempt
                    ON attempts((1)) WHERE outcome IS NULL;

                    CREATE TABLE IF NOT EXISTS reminders (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        attempt_id TEXT REFERENCES attempts(id),
                        plate_id INTEGER NOT NULL REFERENCES plates(id),
                        side TEXT NOT NULL CHECK (side IN ('A', 'B')),
                        status TEXT NOT NULL,
                        title TEXT NOT NULL,
                        message TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        dismissed INTEGER NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS activity (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        revision INTEGER NOT NULL,
                        timestamp TEXT NOT NULL,
                        action TEXT NOT NULL,
                        plate_id INTEGER,
                        plate_name TEXT,
                        side TEXT,
                        summary TEXT NOT NULL,
                        details TEXT NOT NULL DEFAULT '{}'
                    );
                    """
                )
                self._set_meta(connection, "schema_version", self.SCHEMA_VERSION)
                if self._get_meta(connection, "revision") is None:
                    self._set_meta(connection, "revision", 0)
                active_count = connection.execute(
                    "SELECT COUNT(*) FROM plates WHERE archived = 0"
                ).fetchone()[0]
                if not active_count:
                    now = self._now()
                    cursor = connection.execute(
                        "INSERT INTO plates(name, next_side, created_at, updated_at) "
                        "VALUES (?, 'A', ?, ?)",
                        ("Build Plate 1", now, now),
                    )
                    plate_id = cursor.lastrowid
                    self._create_side_rows(connection, plate_id)
                    self._set_meta(connection, "selected_plate_id", plate_id)
                    revision = self._bump_revision(connection)
                    self._log(
                        connection,
                        revision,
                        "plate_added",
                        plate_id,
                        "Build Plate 1",
                        None,
                        "Build Plate 1 added",
                    )
                self._ensure_selected_plate(connection)
            self._initialized = True

    def _ensure_initialized(self):
        if not self._initialized:
            self.initialize()

    @staticmethod
    def _get_meta(connection, key):
        row = connection.execute(
            "SELECT value FROM metadata WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None

    @staticmethod
    def _set_meta(connection, key, value):
        connection.execute(
            "INSERT INTO metadata(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def _bump_revision(self, connection):
        current = int(self._get_meta(connection, "revision") or 0)
        current += 1
        self._set_meta(connection, "revision", current)
        return current

    @staticmethod
    def _create_side_rows(connection, plate_id):
        connection.executemany(
            "INSERT OR IGNORE INTO side_counts(plate_id, side) VALUES (?, ?)",
            [(plate_id, "A"), (plate_id, "B")],
        )

    def _ensure_selected_plate(self, connection):
        selected = self._get_meta(connection, "selected_plate_id")
        row = None
        if selected is not None:
            row = connection.execute(
                "SELECT id FROM plates WHERE id = ? AND archived = 0", (selected,)
            ).fetchone()
        if row is None:
            row = connection.execute(
                "SELECT id FROM plates WHERE archived = 0 ORDER BY id LIMIT 1"
            ).fetchone()
            if row is None:
                raise TrackerError("At least one active plate is required.")
            selected = row[0]
            self._set_meta(connection, "selected_plate_id", selected)
        return int(selected)

    @staticmethod
    def _validate_side(side):
        side = str(side or "").upper()
        if side not in SIDES:
            raise TrackerError("Side must be A or B.")
        return side

    @staticmethod
    def _validate_name(name):
        name = str(name or "").strip()
        if not name:
            raise TrackerError("Plate name is required.")
        if len(name) > 80:
            raise TrackerError("Plate name must be 80 characters or fewer.")
        return name

    @staticmethod
    def _plate(connection, plate_id, include_archived=False):
        query = "SELECT * FROM plates WHERE id = ?"
        params = (int(plate_id),)
        if not include_archived:
            query += " AND archived = 0"
        row = connection.execute(query, params).fetchone()
        if row is None:
            raise TrackerError("Plate was not found.")
        return row

    @staticmethod
    def _in_flight(connection):
        return connection.execute(
            "SELECT a.*, p.name AS plate_name FROM attempts a "
            "JOIN plates p ON p.id = a.plate_id "
            "WHERE a.outcome IS NULL ORDER BY a.started_at DESC LIMIT 1"
        ).fetchone()

    @staticmethod
    def _job(payload):
        payload = payload or {}
        size = payload.get("size")
        try:
            size = int(size) if size is not None else None
        except (TypeError, ValueError):
            size = None
        return {
            "name": payload.get("name") or payload.get("filename") or "Unknown print",
            "path": payload.get("path") or payload.get("file"),
            "origin": payload.get("origin"),
            "size": size,
        }

    @staticmethod
    def _same_job(row, job):
        return (
            (row["path"] or row["name"]) == (job["path"] or job["name"])
            and (row["origin"] or "") == (job["origin"] or "")
        )

    def _log(
        self,
        connection,
        revision,
        action,
        plate_id,
        plate_name,
        side,
        summary,
        details=None,
    ):
        connection.execute(
            "INSERT INTO activity(revision, timestamp, action, plate_id, plate_name, "
            "side, summary, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                revision,
                self._now(),
                action,
                plate_id,
                plate_name,
                side,
                summary,
                json.dumps(details or {}, sort_keys=True),
            ),
        )

    @staticmethod
    def _clear_undo(connection):
        connection.execute("DELETE FROM metadata WHERE key = 'undoable_attempt_id'")

    def add_plate(self, name):
        self._ensure_initialized()
        name = self._validate_name(name)
        with self._lock, self._connection(write=True) as connection:
            if self._in_flight(connection):
                raise TrackerError("Wait for the current print to finish before changing plates.")
            now = self._now()
            try:
                cursor = connection.execute(
                    "INSERT INTO plates(name, next_side, created_at, updated_at) "
                    "VALUES (?, 'A', ?, ?)",
                    (name, now, now),
                )
            except sqlite3.IntegrityError:
                raise TrackerError("A plate with that name already exists.")
            plate_id = cursor.lastrowid
            self._create_side_rows(connection, plate_id)
            self._set_meta(connection, "selected_plate_id", plate_id)
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "plate_added",
                plate_id,
                name,
                None,
                "%s added" % name,
            )
            return {"changed": True, "plate_id": plate_id}

    def select_plate(self, plate_id):
        self._ensure_initialized()
        with self._lock, self._connection(write=True) as connection:
            if self._in_flight(connection):
                raise TrackerError("Wait for the current print to finish before changing plates.")
            plate = self._plate(connection, plate_id)
            current = self._ensure_selected_plate(connection)
            if current == plate["id"]:
                return {"changed": False}
            self._set_meta(connection, "selected_plate_id", plate["id"])
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "plate_selected",
                plate["id"],
                plate["name"],
                None,
                "%s selected" % plate["name"],
            )
            return {"changed": True}

    def rename_plate(self, plate_id, name):
        self._ensure_initialized()
        name = self._validate_name(name)
        with self._lock, self._connection(write=True) as connection:
            plate = self._plate(connection, plate_id)
            if plate["name"] == name:
                return {"changed": False}
            try:
                connection.execute(
                    "UPDATE plates SET name = ?, updated_at = ? WHERE id = ?",
                    (name, self._now(), plate["id"]),
                )
            except sqlite3.IntegrityError:
                raise TrackerError("A plate with that name already exists.")
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "plate_renamed",
                plate["id"],
                name,
                None,
                "%s renamed to %s" % (plate["name"], name),
            )
            return {"changed": True}

    def archive_plate(self, plate_id):
        self._ensure_initialized()
        with self._lock, self._connection(write=True) as connection:
            if self._in_flight(connection):
                raise TrackerError("Wait for the current print to finish before archiving a plate.")
            plate = self._plate(connection, plate_id)
            count = connection.execute(
                "SELECT COUNT(*) FROM plates WHERE archived = 0"
            ).fetchone()[0]
            if count <= 1:
                raise TrackerError("The last active plate cannot be archived.")
            connection.execute(
                "UPDATE plates SET archived = 1, updated_at = ? WHERE id = ?",
                (self._now(), plate["id"]),
            )
            if self._ensure_selected_plate(connection) == plate["id"]:
                self._set_meta(connection, "selected_plate_id", "")
                self._ensure_selected_plate(connection)
            self._clear_undo(connection)
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "plate_archived",
                plate["id"],
                plate["name"],
                None,
                "%s archived" % plate["name"],
            )
            return {"changed": True}

    def set_next_side(self, plate_id, side):
        self._ensure_initialized()
        side = self._validate_side(side)
        with self._lock, self._connection(write=True) as connection:
            plate = self._plate(connection, plate_id)
            in_flight = self._in_flight(connection)
            if in_flight and in_flight["plate_id"] == plate["id"]:
                raise TrackerError("Correct the current print side instead.")
            if plate["next_side"] == side:
                return {"changed": False}
            connection.execute(
                "UPDATE plates SET next_side = ?, updated_at = ? WHERE id = ?",
                (side, self._now(), plate["id"]),
            )
            self._clear_undo(connection)
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "set_next_side",
                plate["id"],
                plate["name"],
                side,
                "%s will use Side %s next" % (plate["name"], side),
            )
            return {"changed": True}

    def apply_glue(self, plate_id, side):
        self._ensure_initialized()
        side = self._validate_side(side)
        with self._lock, self._connection(write=True) as connection:
            plate = self._plate(connection, plate_id)
            in_flight = self._in_flight(connection)
            if in_flight and in_flight["plate_id"] == plate["id"]:
                raise TrackerError("Wait for the current print to finish before recording glue.")
            now = self._now()
            connection.execute(
                "UPDATE side_counts SET cycle_count = 0, last_glued_at = ? "
                "WHERE plate_id = ? AND side = ?",
                (now, plate["id"], side),
            )
            connection.execute(
                "UPDATE reminders SET dismissed = 1 WHERE plate_id = ? AND side = ?",
                (plate["id"], side),
            )
            self._clear_undo(connection)
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "glue_applied",
                plate["id"],
                plate["name"],
                side,
                "Fresh glue recorded for %s Side %s" % (plate["name"], side),
            )
            return {"changed": True}

    def adjust_count(self, plate_id, side, delta):
        self._ensure_initialized()
        side = self._validate_side(side)
        try:
            delta = int(delta)
        except (TypeError, ValueError):
            raise TrackerError("Count adjustment must be a whole number.")
        if not delta or abs(delta) > 10000:
            raise TrackerError("Count adjustment must be between -10000 and 10000.")
        with self._lock, self._connection(write=True) as connection:
            plate = self._plate(connection, plate_id)
            in_flight = self._in_flight(connection)
            if in_flight and in_flight["plate_id"] == plate["id"]:
                raise TrackerError("Wait for the current print to finish before correcting counts.")
            counts = connection.execute(
                "SELECT * FROM side_counts WHERE plate_id = ? AND side = ?",
                (plate["id"], side),
            ).fetchone()
            new_cycle = max(0, counts["cycle_count"] + delta)
            applied_delta = new_cycle - counts["cycle_count"]
            if not applied_delta:
                return {"changed": False}
            new_lifetime = max(0, counts["lifetime_count"] + applied_delta)
            connection.execute(
                "UPDATE side_counts SET cycle_count = ?, lifetime_count = ? "
                "WHERE plate_id = ? AND side = ?",
                (new_cycle, new_lifetime, plate["id"], side),
            )
            self._clear_undo(connection)
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "adjust_count",
                plate["id"],
                plate["name"],
                side,
                "%s Side %s count adjusted by %+d"
                % (plate["name"], side, applied_delta),
                {"delta": applied_delta},
            )
            return {"changed": True, "delta": applied_delta}

    def start_attempt(self, payload=None):
        self._ensure_initialized()
        job = self._job(payload)
        with self._lock, self._connection(write=True) as connection:
            existing = self._in_flight(connection)
            if existing and self._same_job(existing, job):
                return {"changed": False, "duplicate": True}
            if existing:
                connection.execute(
                    "UPDATE attempts SET outcome = 'interrupted', ended_at = ? WHERE id = ?",
                    (self._now(), existing["id"]),
                )
            selected_id = self._ensure_selected_plate(connection)
            plate = self._plate(connection, selected_id)
            token = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO attempts(id, plate_id, side, name, path, origin, size, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    token,
                    plate["id"],
                    plate["next_side"],
                    job["name"],
                    job["path"],
                    job["origin"],
                    job["size"],
                    self._now(),
                ),
            )
            self._clear_undo(connection)
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "print_started",
                plate["id"],
                plate["name"],
                plate["next_side"],
                "%s started on %s Side %s"
                % (job["name"], plate["name"], plate["next_side"]),
                {"attempt_id": token},
            )
            return {"changed": True, "attempt_id": token}

    def correct_inflight_side(self, side, token=None, plate_id=None):
        self._ensure_initialized()
        side = self._validate_side(side)
        with self._lock, self._connection(write=True) as connection:
            attempt = self._in_flight(connection)
            if not attempt:
                raise TrackerError("There is no print in progress to correct.")
            if token and str(token) != attempt["id"]:
                raise TrackerError("That print is no longer in progress.")
            if plate_id is not None and int(plate_id) != attempt["plate_id"]:
                raise TrackerError("The current print belongs to a different plate.")
            if attempt["side"] == side:
                return {"changed": False}
            connection.execute(
                "UPDATE attempts SET side = ? WHERE id = ?", (side, attempt["id"])
            )
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "inflight_side_corrected",
                attempt["plate_id"],
                attempt["plate_name"],
                side,
                "Current print corrected to %s Side %s"
                % (attempt["plate_name"], side),
                {"attempt_id": attempt["id"]},
            )
            return {"changed": True}

    @staticmethod
    def _terminal_signature(job, outcome, payload):
        payload = payload or {}
        material = {
            "name": job["name"],
            "path": job["path"],
            "origin": job["origin"],
            "size": job["size"],
            "time": payload.get("time"),
            "outcome": outcome,
        }
        encoded = json.dumps(material, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _seconds_between(later, earlier):
        try:
            later_dt = datetime.fromisoformat(str(later).replace("Z", "+00:00"))
            earlier_dt = datetime.fromisoformat(str(earlier).replace("Z", "+00:00"))
            return (later_dt - earlier_dt).total_seconds()
        except (TypeError, ValueError):
            return 999999

    @staticmethod
    def _status(count, threshold, warning_lead):
        if count >= threshold:
            return "due"
        if warning_lead and count >= max(0, threshold - warning_lead):
            return "warning"
        return "ok"

    def finish_attempt(self, outcome, payload=None, threshold=30, warning_lead=5):
        self._ensure_initialized()
        outcome = str(outcome or "").lower()
        if outcome not in TERMINAL_OUTCOMES:
            raise TrackerError("Unknown print outcome.")
        threshold = max(1, int(threshold))
        warning_lead = max(0, min(int(warning_lead), threshold - 1))
        job = self._job(payload)
        now = self._now()
        signature = self._terminal_signature(job, outcome, payload)

        with self._lock, self._connection(write=True) as connection:
            attempt = self._in_flight(connection)
            if attempt is None:
                last_signature = self._get_meta(connection, "last_terminal_signature")
                last_time = self._get_meta(connection, "last_terminal_at")
                if (
                    last_signature == signature
                    and self._seconds_between(now, last_time) <= 10
                ):
                    return {"changed": False, "duplicate": True}

                selected_id = self._ensure_selected_plate(connection)
                plate = self._plate(connection, selected_id)
                token = str(uuid.uuid4())
                connection.execute(
                    "INSERT INTO attempts(id, plate_id, side, name, path, origin, size, "
                    "started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        token,
                        plate["id"],
                        plate["next_side"],
                        job["name"],
                        job["path"],
                        job["origin"],
                        job["size"],
                        now,
                    ),
                )
                attempt = self._in_flight(connection)

            plate = self._plate(connection, attempt["plate_id"], include_archived=True)
            side = attempt["side"]
            connection.execute(
                "UPDATE side_counts SET cycle_count = cycle_count + 1, "
                "lifetime_count = lifetime_count + 1 WHERE plate_id = ? AND side = ?",
                (plate["id"], side),
            )
            advanced = outcome == "success"
            if advanced:
                connection.execute(
                    "UPDATE plates SET next_side = ?, updated_at = ? WHERE id = ?",
                    (opposite_side(side), now, plate["id"]),
                )
            connection.execute(
                "UPDATE attempts SET ended_at = ?, outcome = ?, counted = 1, "
                "advanced = ?, terminal_signature = ? WHERE id = ?",
                (now, outcome, int(advanced), signature, attempt["id"]),
            )

            count = connection.execute(
                "SELECT cycle_count FROM side_counts WHERE plate_id = ? AND side = ?",
                (plate["id"], side),
            ).fetchone()[0]
            status = self._status(count, threshold, warning_lead)
            action = "print_%s" % outcome
            if outcome == "success":
                summary = "%s completed on %s Side %s; use counted and next side is %s" % (
                    attempt["name"],
                    plate["name"],
                    side,
                    opposite_side(side),
                )
            else:
                summary = "%s %s on %s Side %s; use counted and side remains %s" % (
                    attempt["name"],
                    outcome,
                    plate["name"],
                    side,
                    side,
                )

            title = None
            message = None
            if status == "due":
                title = "Glue due on %s Side %s" % (plate["name"], side)
                message = "%d of %d uses recorded. Apply fresh glue before using this side again." % (
                    count,
                    threshold,
                )
            elif status == "warning":
                title = "Glue due soon on %s Side %s" % (plate["name"], side)
                message = "%d of %d uses recorded; %d remaining." % (
                    count,
                    threshold,
                    threshold - count,
                )
            elif advanced:
                title = "Flip %s to Side %s" % (plate["name"], opposite_side(side))
                message = "Successful print on Side %s was counted. Side %s is next." % (
                    side,
                    opposite_side(side),
                )

            if title and status in ("warning", "due"):
                if advanced:
                    message += " Side %s is next." % opposite_side(side)
                else:
                    message += " Side %s remains next." % side

            if title:
                connection.execute(
                    "UPDATE reminders SET dismissed = 1 WHERE dismissed = 0"
                )
                connection.execute(
                    "INSERT INTO reminders(attempt_id, plate_id, side, status, title, "
                    "message, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        attempt["id"],
                        plate["id"],
                        side,
                        status,
                        title,
                        message,
                        now,
                    ),
                )

            self._set_meta(connection, "last_terminal_signature", signature)
            self._set_meta(connection, "last_terminal_at", now)
            self._set_meta(connection, "undoable_attempt_id", attempt["id"])
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                action,
                plate["id"],
                plate["name"],
                side,
                summary,
                {
                    "attempt_id": attempt["id"],
                    "count": count,
                    "outcome": outcome,
                    "advanced": advanced,
                },
            )
            notification = None
            if title:
                notification = {
                    "title": title,
                    "message": message,
                    "type": "error" if status == "due" else "notice",
                    "status": status,
                }
            return {
                "changed": True,
                "attempt_id": attempt["id"],
                "notification": notification,
            }

    def undo_last_attempt(self):
        self._ensure_initialized()
        with self._lock, self._connection(write=True) as connection:
            if self._in_flight(connection):
                raise TrackerError("Wait for the current print to finish before undoing an attempt.")
            attempt_id = self._get_meta(connection, "undoable_attempt_id")
            if not attempt_id:
                raise TrackerError("There is no recent print attempt available to undo.")
            attempt = connection.execute(
                "SELECT a.*, p.name AS plate_name FROM attempts a JOIN plates p "
                "ON p.id = a.plate_id WHERE a.id = ? AND a.counted = 1 AND a.undone = 0",
                (attempt_id,),
            ).fetchone()
            if not attempt:
                self._clear_undo(connection)
                raise TrackerError("That print attempt can no longer be undone.")
            counts = connection.execute(
                "SELECT * FROM side_counts WHERE plate_id = ? AND side = ?",
                (attempt["plate_id"], attempt["side"]),
            ).fetchone()
            connection.execute(
                "UPDATE side_counts SET cycle_count = ?, lifetime_count = ? "
                "WHERE plate_id = ? AND side = ?",
                (
                    max(0, counts["cycle_count"] - 1),
                    max(0, counts["lifetime_count"] - 1),
                    attempt["plate_id"],
                    attempt["side"],
                ),
            )
            if attempt["advanced"]:
                connection.execute(
                    "UPDATE plates SET next_side = ?, updated_at = ? WHERE id = ?",
                    (attempt["side"], self._now(), attempt["plate_id"]),
                )
            connection.execute(
                "UPDATE attempts SET undone = 1 WHERE id = ?", (attempt["id"],)
            )
            connection.execute(
                "UPDATE reminders SET dismissed = 1 WHERE attempt_id = ?",
                (attempt["id"],),
            )
            self._clear_undo(connection)
            revision = self._bump_revision(connection)
            self._log(
                connection,
                revision,
                "undo_attempt",
                attempt["plate_id"],
                attempt["plate_name"],
                attempt["side"],
                "Last attempt on %s Side %s was undone"
                % (attempt["plate_name"], attempt["side"]),
                {"attempt_id": attempt["id"]},
            )
            return {"changed": True}

    def dismiss_reminder(self, reminder_id=None):
        self._ensure_initialized()
        with self._lock, self._connection(write=True) as connection:
            if reminder_id is None:
                row = connection.execute(
                    "SELECT id FROM reminders WHERE dismissed = 0 "
                    "ORDER BY id DESC LIMIT 1"
                ).fetchone()
                reminder_id = row[0] if row else None
            if reminder_id is None:
                return {"changed": False}
            cursor = connection.execute(
                "UPDATE reminders SET dismissed = 1 WHERE id = ? AND dismissed = 0",
                (int(reminder_id),),
            )
            if not cursor.rowcount:
                return {"changed": False}
            self._bump_revision(connection)
            return {"changed": True}

    def snapshot(
        self,
        threshold=30,
        warning_lead=5,
        notifications=True,
        history_limit=50,
        can_manage=None,
    ):
        self._ensure_initialized()
        threshold = max(1, int(threshold))
        warning_lead = max(0, min(int(warning_lead), threshold - 1))
        history_limit = max(10, min(int(history_limit), 500))
        with self._lock, self._connection() as connection:
            selected_id = self._ensure_selected_plate(connection)
            plate_rows = connection.execute(
                "SELECT * FROM plates WHERE archived = 0 ORDER BY name COLLATE NOCASE"
            ).fetchall()
            plates = []
            for plate in plate_rows:
                sides = {}
                rows = connection.execute(
                    "SELECT * FROM side_counts WHERE plate_id = ? ORDER BY side",
                    (plate["id"],),
                ).fetchall()
                for row in rows:
                    count = int(row["cycle_count"])
                    sides[row["side"]] = {
                        "side": row["side"],
                        "cycle_count": count,
                        "lifetime_count": int(row["lifetime_count"]),
                        "last_glued_at": row["last_glued_at"],
                        "threshold": threshold,
                        "remaining": threshold - count,
                        "progress": min(100, round((float(count) / threshold) * 100, 1)),
                        "status": self._status(count, threshold, warning_lead),
                    }
                plates.append(
                    {
                        "id": plate["id"],
                        "name": plate["name"],
                        "archived": bool(plate["archived"]),
                        "next_side": plate["next_side"],
                        "sides": sides,
                        "created_at": plate["created_at"],
                        "updated_at": plate["updated_at"],
                    }
                )
            selected_plate = next(
                (plate for plate in plates if plate["id"] == selected_id), None
            )

            attempt = self._in_flight(connection)
            in_flight = None
            if attempt:
                in_flight = {
                    "id": attempt["id"],
                    "token": attempt["id"],
                    "plate_id": attempt["plate_id"],
                    "plate_name": attempt["plate_name"],
                    "side": attempt["side"],
                    "used_side": attempt["side"],
                    "file": {
                        "name": attempt["name"],
                        "path": attempt["path"],
                        "origin": attempt["origin"],
                        "size": attempt["size"],
                    },
                    "name": attempt["name"],
                    "started_at": attempt["started_at"],
                }

            reminder_rows = connection.execute(
                "SELECT r.*, p.name AS plate_name FROM reminders r JOIN plates p "
                "ON p.id = r.plate_id WHERE r.dismissed = 0 ORDER BY r.id DESC LIMIT 10"
            ).fetchall()
            reminders = [
                {
                    "id": row["id"],
                    "reminder_id": row["id"],
                    "attempt_id": row["attempt_id"],
                    "plate_id": row["plate_id"],
                    "plate_name": row["plate_name"],
                    "side": row["side"],
                    "used_side": row["side"],
                    "status": row["status"],
                    "title": row["title"],
                    "message": row["message"],
                    "timestamp": row["created_at"],
                }
                for row in reminder_rows
            ]

            attempt_rows = connection.execute(
                "SELECT a.*, p.name AS plate_name FROM attempts a JOIN plates p "
                "ON p.id = a.plate_id WHERE a.outcome IS NOT NULL "
                "ORDER BY a.ended_at DESC, a.rowid DESC LIMIT ?",
                (history_limit,),
            ).fetchall()
            history = []
            for row in attempt_rows:
                if row["outcome"] == "interrupted":
                    summary = "%s was interrupted before a terminal event" % row["name"]
                else:
                    summary = "%s: %s on Side %s%s" % (
                        row["name"],
                        row["outcome"],
                        row["side"],
                        " (undone)" if row["undone"] else "",
                    )
                history.append(
                    {
                        "id": row["id"],
                        "timestamp": row["ended_at"] or row["started_at"],
                        "action": "print_%s" % row["outcome"],
                        "outcome": row["outcome"],
                        "plate_id": row["plate_id"],
                        "plate_name": row["plate_name"],
                        "side": row["side"],
                        "file": row["name"],
                        "summary": summary,
                        "counted": bool(row["counted"]),
                        "advanced": bool(row["advanced"]),
                        "undone": bool(row["undone"]),
                    }
                )

            activity_rows = connection.execute(
                "SELECT * FROM activity ORDER BY id DESC LIMIT ?", (history_limit,)
            ).fetchall()
            activity = []
            for row in activity_rows:
                try:
                    details = json.loads(row["details"] or "{}")
                except (TypeError, ValueError):
                    details = {}
                activity.append(
                    {
                        "id": row["id"],
                        "revision": row["revision"],
                        "timestamp": row["timestamp"],
                        "action": row["action"],
                        "plate_id": row["plate_id"],
                        "plate_name": row["plate_name"],
                        "side": row["side"],
                        "summary": row["summary"],
                        "details": details,
                    }
                )

            state = {
                "schema_version": self.SCHEMA_VERSION,
                "revision": int(self._get_meta(connection, "revision") or 0),
                "server_time": self._now(),
                "selected_plate_id": selected_id,
                "selected_plate": selected_plate,
                "plates": plates,
                "in_flight": in_flight,
                "reminder": reminders[0] if reminders else None,
                "reminders": reminders,
                "history": history,
                "activity": activity,
                "undo_available": bool(
                    self._get_meta(connection, "undoable_attempt_id")
                ),
                "settings": {
                    "threshold": threshold,
                    "warning_lead": warning_lead,
                    "notifications": bool(notifications),
                    "history_limit": history_limit,
                },
            }
            if can_manage is not None:
                state["can_manage"] = bool(can_manage)
            return state

