"""SQLite persistence layer with WAL mode and schema migrations (Section 7.5)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reclaim.core.tools import default_db_path, ensure_user_private_dir
from reclaim.core.types import DeviceInfo, FileState

SCHEMA_VERSION = 1

_MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS devices (
            serial TEXT PRIMARY KEY,
            model TEXT NOT NULL DEFAULT '',
            android_version TEXT NOT NULL DEFAULT '',
            sdk_int INTEGER NOT NULL DEFAULT 0,
            last_seen_at REAL NOT NULL,
            last_folders_json TEXT NOT NULL DEFAULT '[]',
            last_profile TEXT NOT NULL DEFAULT 'balanced',
            window_layout_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            device_serial TEXT NOT NULL,
            mode TEXT NOT NULL,
            cloud_policy TEXT NOT NULL DEFAULT 'backup_first',
            settings_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running',
            archive_root TEXT NOT NULL DEFAULT '',
            started_at REAL NOT NULL,
            ended_at REAL,
            FOREIGN KEY (device_serial) REFERENCES devices(serial)
        );

        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            device_serial TEXT NOT NULL,
            path TEXT NOT NULL,
            media_type TEXT NOT NULL,
            size INTEGER NOT NULL,
            mtime INTEGER NOT NULL,
            sha256_original TEXT NOT NULL DEFAULT '',
            sha256_output TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL,
            skip_reason TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            retries INTEGER NOT NULL DEFAULT 0,
            bytes_before INTEGER NOT NULL DEFAULT 0,
            bytes_after INTEGER NOT NULL DEFAULT 0,
            encoder_used TEXT NOT NULL DEFAULT '',
            archive_path TEXT NOT NULL DEFAULT '',
            remote_temp_path TEXT NOT NULL DEFAULT '',
            export_path TEXT NOT NULL DEFAULT '',
            stage_timestamps_json TEXT NOT NULL DEFAULT '{}',
            updated_at REAL NOT NULL,
            UNIQUE(run_id, path),
            FOREIGN KEY (run_id) REFERENCES runs(run_id)
        );

        CREATE INDEX IF NOT EXISTS idx_files_run_state
            ON files(run_id, state);
        CREATE INDEX IF NOT EXISTS idx_files_idempotency
            ON files(device_serial, path, size, mtime, state);
        CREATE INDEX IF NOT EXISTS idx_files_sha_orig
            ON files(device_serial, sha256_original, state);

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT,
            device_serial TEXT,
            file_id INTEGER,
            level TEXT NOT NULL,
            event_type TEXT NOT NULL,
            message TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_events_run
            ON events(run_id, created_at);

        CREATE TABLE IF NOT EXISTS device_state (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_serial TEXT NOT NULL,
            run_id TEXT,
            setting_key TEXT NOT NULL,
            previous_value TEXT NOT NULL,
            applied_value TEXT NOT NULL,
            restored INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            restored_at REAL
        );

        CREATE INDEX IF NOT EXISTS idx_device_state_unrestored
            ON device_state(device_serial, restored);
        """,
    ),
]


@dataclass(slots=True)
class FileRow:
    id: int
    run_id: str
    device_serial: str
    path: str
    media_type: str
    size: int
    mtime: int
    sha256_original: str
    sha256_output: str
    state: FileState
    skip_reason: str
    error: str
    retries: int
    bytes_before: int
    bytes_after: int
    encoder_used: str
    archive_path: str
    remote_temp_path: str
    export_path: str
    stage_timestamps: dict[str, float]
    updated_at: float


class Database:
    """Thread-safe SQLite database wrapper using WAL mode and explicit migrations."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else default_db_path()
        if str(self.path) != ":memory:":
            ensure_user_private_dir(self.path.parent)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.path),
            check_same_thread=False,
            isolation_level=None,  # autocommit / explicit transactions
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_and_migrate()

    def _configure_and_migrate(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=10000;")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at REAL NOT NULL
                );
                """
            )
            cur = self._conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
            current_ver = int(cur.fetchone()[0])
            for version, sql in _MIGRATIONS:
                if version > current_ver:
                    self._conn.executescript(sql)
                    self._conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                        (version, time.time()),
                    )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def schema_version(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
            return int(cur.fetchone()[0])

    # ---- Devices & per-device preferences (FR-18) ----

    def upsert_device(self, device: DeviceInfo) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (serial, model, android_version, sdk_int, last_seen_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(serial) DO UPDATE SET
                    model = CASE WHEN excluded.model != '' THEN excluded.model ELSE devices.model END,
                    android_version = CASE WHEN excluded.android_version != '' THEN excluded.android_version ELSE devices.android_version END,
                    sdk_int = CASE WHEN excluded.sdk_int > 0 THEN excluded.sdk_int ELSE devices.sdk_int END,
                    last_seen_at = excluded.last_seen_at
                """,
                (device.serial, device.model, device.android_version, device.sdk_int, now),
            )

    def save_device_preferences(
        self,
        serial: str,
        last_folders: list[str] | None = None,
        last_profile: str | None = None,
        window_layout: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO devices (serial, last_seen_at) VALUES (?, ?)
                """,
                (serial, time.time()),
            )
            if last_folders is not None:
                self._conn.execute(
                    "UPDATE devices SET last_folders_json = ? WHERE serial = ?",
                    (json.dumps(last_folders), serial),
                )
            if last_profile is not None:
                self._conn.execute(
                    "UPDATE devices SET last_profile = ? WHERE serial = ?",
                    (last_profile, serial),
                )
            if window_layout is not None:
                self._conn.execute(
                    "UPDATE devices SET window_layout_json = ? WHERE serial = ?",
                    (json.dumps(window_layout), serial),
                )

    def get_device_preferences(self, serial: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_folders_json, last_profile, window_layout_json FROM devices WHERE serial = ?",
                (serial,),
            ).fetchone()
            if not row:
                return {"last_folders": [], "last_profile": "balanced", "window_layout": {}}
            return {
                "last_folders": json.loads(row["last_folders_json"] or "[]"),
                "last_profile": row["last_profile"] or "balanced",
                "window_layout": json.loads(row["window_layout_json"] or "{}"),
            }

    # ---- Runs ----

    def create_run(
        self,
        device_serial: str,
        mode: str,
        settings_snapshot: dict[str, Any],
        cloud_policy: str = "backup_first",
        archive_root: str = "",
        run_id: str | None = None,
    ) -> str:
        rid = run_id or time.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO devices (serial, last_seen_at) VALUES (?, ?)",
                (device_serial, now),
            )
            self._conn.execute(
                """
                INSERT INTO runs (run_id, device_serial, mode, cloud_policy, settings_json, status, archive_root, started_at)
                VALUES (?, ?, ?, ?, ?, 'running', ?, ?)
                """,
                (
                    rid,
                    device_serial,
                    mode,
                    cloud_policy,
                    json.dumps(settings_snapshot, default=str),
                    archive_root,
                    now,
                ),
            )
        return rid

    def finish_run(self, run_id: str, status: str = "completed") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE runs SET status = ?, ended_at = ? WHERE run_id = ?",
                (status, time.time(), run_id),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["settings"] = json.loads(d.pop("settings_json") or "{}")
            return d

    def list_runs(self, device_serial: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if device_serial:
                rows = self._conn.execute(
                    "SELECT * FROM runs WHERE device_serial = ? ORDER BY started_at DESC LIMIT ?",
                    (device_serial, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                d["settings"] = json.loads(d.pop("settings_json") or "{}")
                out.append(d)
            return out

    # ---- Files & State Machine ----

    def _row_to_file(self, row: sqlite3.Row) -> FileRow:
        return FileRow(
            id=int(row["id"]),
            run_id=row["run_id"],
            device_serial=row["device_serial"],
            path=row["path"],
            media_type=row["media_type"],
            size=int(row["size"]),
            mtime=int(row["mtime"]),
            sha256_original=row["sha256_original"],
            sha256_output=row["sha256_output"],
            state=FileState(row["state"]),
            skip_reason=row["skip_reason"],
            error=row["error"],
            retries=int(row["retries"]),
            bytes_before=int(row["bytes_before"]),
            bytes_after=int(row["bytes_after"]),
            encoder_used=row["encoder_used"],
            archive_path=row["archive_path"],
            remote_temp_path=row["remote_temp_path"],
            export_path=row["export_path"],
            stage_timestamps=json.loads(row["stage_timestamps_json"] or "{}"),
            updated_at=float(row["updated_at"]),
        )

    def add_file(
        self,
        run_id: str,
        device_serial: str,
        path: str,
        media_type: str,
        size: int,
        mtime: int,
        state: FileState = FileState.SELECTED,
    ) -> int:
        now = time.time()
        ts = {state.value: now}
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO files (
                    run_id, device_serial, path, media_type, size, mtime,
                    state, bytes_before, stage_timestamps_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, path) DO UPDATE SET
                    size = excluded.size,
                    mtime = excluded.mtime,
                    state = excluded.state,
                    updated_at = excluded.updated_at
                RETURNING id
                """,
                (
                    run_id,
                    device_serial,
                    path,
                    media_type,
                    size,
                    mtime,
                    state.value,
                    size,
                    json.dumps(ts),
                    now,
                ),
            )
            return int(cur.fetchone()[0])

    def transition_file(
        self,
        file_id: int,
        new_state: FileState,
        *,
        skip_reason: str | None = None,
        error: str | None = None,
        sha256_original: str | None = None,
        sha256_output: str | None = None,
        bytes_after: int | None = None,
        encoder_used: str | None = None,
        archive_path: str | None = None,
        remote_temp_path: str | None = None,
        export_path: str | None = None,
        increment_retry: bool = False,
    ) -> None:
        """Persist every state transition to SQLite before the next action starts (Section 7.1)."""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT stage_timestamps_json, retries FROM files WHERE id = ?",
                (file_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"File record {file_id} not found")
            ts = json.loads(row["stage_timestamps_json"] or "{}")
            ts[new_state.value] = now
            retries = int(row["retries"]) + (1 if increment_retry else 0)

            updates: list[str] = ["state = ?", "stage_timestamps_json = ?", "updated_at = ?", "retries = ?"]
            params: list[Any] = [new_state.value, json.dumps(ts), now, retries]

            optional_fields = [
                ("skip_reason", skip_reason),
                ("error", error),
                ("sha256_original", sha256_original),
                ("sha256_output", sha256_output),
                ("bytes_after", bytes_after),
                ("encoder_used", encoder_used),
                ("archive_path", archive_path),
                ("remote_temp_path", remote_temp_path),
                ("export_path", export_path),
            ]
            for col, val in optional_fields:
                if val is not None:
                    updates.append(f"{col} = ?")
                    params.append(val)

            params.append(file_id)
            self._conn.execute(
                f"UPDATE files SET {', '.join(updates)} WHERE id = ?",
                params,
            )

    def get_file(self, file_id: int) -> FileRow | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            return self._row_to_file(row) if row else None

    def get_run_files(self, run_id: str) -> list[FileRow]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM files WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
            return [self._row_to_file(r) for r in rows]

    def get_non_terminal_files(self, device_serial: str | None = None) -> list[FileRow]:
        """Return files from incomplete runs for crash-safe startup resume (Section 7.4)."""
        terminal = (FileState.DONE.value, FileState.SKIPPED.value, FileState.FAILED.value)
        with self._lock:
            if device_serial:
                rows = self._conn.execute(
                    """
                    SELECT * FROM files
                    WHERE device_serial = ? AND state NOT IN (?, ?, ?)
                    ORDER BY id ASC
                    """,
                    (device_serial, *terminal),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM files
                    WHERE state NOT IN (?, ?, ?)
                    ORDER BY id ASC
                    """,
                    terminal,
                ).fetchall()
            return [self._row_to_file(r) for r in rows]

    def is_already_processed(
        self,
        device_serial: str,
        path: str,
        size: int,
        mtime: int,
        sha256_original: str | None = None,
    ) -> bool:
        """Check idempotency key (device serial, path, size, mtime, sha256) (Section 7.4)."""
        with self._lock:
            # 1. Exact match against compressed output size/mtime at same path
            row = self._conn.execute(
                """
                SELECT 1 FROM files
                WHERE device_serial = ? AND path = ? AND state = 'DONE'
                  AND (bytes_after = ? OR (size = ? AND mtime = ?))
                LIMIT 1
                """,
                (device_serial, path, size, size, mtime),
            ).fetchone()
            if row:
                return True
            if sha256_original:
                row2 = self._conn.execute(
                    """
                    SELECT 1 FROM files
                    WHERE device_serial = ? AND path = ? AND state = 'DONE'
                      AND (sha256_output = ? OR sha256_original = ?)
                    LIMIT 1
                    """,
                    (device_serial, path, sha256_original, sha256_original),
                ).fetchone()
                if row2:
                    return True
            return False

    def get_processed_paths(self, device_serial: str) -> set[str]:
        """Fast lookup of paths previously completed on this device for UI badges."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT path FROM files WHERE device_serial = ? AND state = 'DONE'",
                (device_serial,),
            ).fetchall()
            return {r["path"] for r in rows}

    # ---- Device state restoration (FR-5, C6) ----

    def record_device_state(
        self,
        device_serial: str,
        setting_key: str,
        previous_value: str,
        applied_value: str,
        run_id: str | None = None,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO device_state (
                    device_serial, run_id, setting_key, previous_value, applied_value, restored, created_at
                )
                VALUES (?, ?, ?, ?, ?, 0, ?)
                RETURNING id
                """,
                (device_serial, run_id, setting_key, previous_value, applied_value, time.time()),
            )
            return int(cur.fetchone()[0])

    def get_unrestored_device_states(self, device_serial: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM device_state
                WHERE device_serial = ? AND restored = 0
                ORDER BY id DESC
                """,
                (device_serial,),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_device_state_restored(self, state_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE device_state SET restored = 1, restored_at = ? WHERE id = ?",
                (time.time(), state_id),
            )

    # ---- Audit Events ----

    def log_event(
        self,
        event_type: str,
        message: str,
        *,
        level: str = "INFO",
        run_id: str | None = None,
        device_serial: str | None = None,
        file_id: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO events (
                    run_id, device_serial, file_id, level, event_type, message, payload_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    device_serial,
                    file_id,
                    level,
                    event_type,
                    message,
                    json.dumps(payload or {}, default=str),
                    time.time(),
                ),
            )

    def get_events(self, run_id: str, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY id DESC LIMIT ?",
                (run_id, limit),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
                out.append(d)
            return list(reversed(out))
