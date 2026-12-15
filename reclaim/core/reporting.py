"""End-of-run reporting (CSV, JSON, C7 cloud duplicate list) and rotating logging (FR-41, FR-42)."""

from __future__ import annotations

import csv
import datetime
import json
import logging
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from reclaim.core.db import Database, FileRow
from reclaim.core.strings import format_skip_reason
from reclaim.core.tools import app_log_dir, ensure_user_private_dir
from reclaim.core.types import FileState


def configure_logging(log_dir: Path | None = None, level: int = logging.INFO) -> Path:
    """FR-42: Persistent, rotating log file."""
    target_dir = ensure_user_private_dir(log_dir or app_log_dir())
    log_path = target_dir / "reclaim.log"

    root_logger = logging.getLogger("reclaim")
    root_logger.setLevel(level)
    if not any(isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
        handler = RotatingFileHandler(
            log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        handler.setFormatter(fmt)
        root_logger.addHandler(handler)
    return log_path


@dataclass
class FolderSummary:
    folder: str
    done_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    bytes_before: int = 0
    bytes_after: int = 0

    @property
    def bytes_saved(self) -> int:
        return max(0, self.bytes_before - self.bytes_after)


@dataclass
class RunReport:
    run_id: str
    device_serial: str
    mode: str
    cloud_policy: str
    status: str
    archive_root: str
    started_at: float
    ended_at: float | None
    done_files: list[FileRow] = field(default_factory=list)
    skipped_files: list[FileRow] = field(default_factory=list)
    failed_files: list[FileRow] = field(default_factory=list)
    per_folder: dict[str, FolderSummary] = field(default_factory=dict)
    bytes_before_total: int = 0
    bytes_after_total: int = 0

    @property
    def bytes_saved_total(self) -> int:
        return max(0, self.bytes_before_total - self.bytes_after_total)

    @property
    def replaced_paths(self) -> list[str]:
        if self.mode != "replace":
            return []
        return [r.path for r in self.done_files]


def build_run_report(db: Database, run_id: str) -> RunReport:
    """Assemble FR-41 end-of-run report from SQLite."""
    run = db.get_run(run_id)
    if not run:
        raise KeyError(f"Run '{run_id}' not found in database.")
    rows = db.get_run_files(run_id)
    report = RunReport(
        run_id=run_id,
        device_serial=run["device_serial"],
        mode=run["mode"],
        cloud_policy=run["cloud_policy"],
        status=run["status"],
        archive_root=run["archive_root"],
        started_at=float(run["started_at"]),
        ended_at=float(run["ended_at"]) if run["ended_at"] else None,
    )

    for r in rows:
        folder = r.path.rsplit("/", 1)[0] if "/" in r.path else "/"
        fs = report.per_folder.setdefault(folder, FolderSummary(folder=folder))
        if r.state == FileState.DONE:
            report.done_files.append(r)
            fs.done_count += 1
            fs.bytes_before += r.bytes_before
            fs.bytes_after += r.bytes_after
            report.bytes_before_total += r.bytes_before
            report.bytes_after_total += r.bytes_after
        elif r.state == FileState.SKIPPED:
            report.skipped_files.append(r)
            fs.skipped_count += 1
        elif r.state == FileState.FAILED:
            report.failed_files.append(r)
            fs.failed_count += 1
    return report


def _iso_mtime(mtime: int) -> str:
    if mtime <= 0:
        return ""
    return datetime.datetime.fromtimestamp(mtime, tz=datetime.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def report_to_dict(report: RunReport) -> dict[str, Any]:
    return {
        "run_id": report.run_id,
        "device_serial": report.device_serial,
        "mode": report.mode,
        "cloud_policy": report.cloud_policy,
        "status": report.status,
        "archive_root": report.archive_root,
        "started_at": report.started_at,
        "ended_at": report.ended_at,
        "summary": {
            "processed": len(report.done_files),
            "skipped": len(report.skipped_files),
            "failed": len(report.failed_files),
            "bytes_before": report.bytes_before_total,
            "bytes_after": report.bytes_after_total,
            "bytes_saved": report.bytes_saved_total,
        },
        "per_folder": [
            {
                "folder": f.folder,
                "processed": f.done_count,
                "skipped": f.skipped_count,
                "failed": f.failed_count,
                "bytes_before": f.bytes_before,
                "bytes_after": f.bytes_after,
                "bytes_saved": f.bytes_saved,
            }
            for f in sorted(report.per_folder.values(), key=lambda x: x.folder)
        ],
        "replaced_paths": report.replaced_paths,
        "files": [
            {
                "path": r.path,
                "state": r.state.value,
                "media_type": r.media_type,
                "bytes_before": r.bytes_before,
                "bytes_after": r.bytes_after,
                "bytes_saved": max(0, r.bytes_before - r.bytes_after) if r.state == FileState.DONE else 0,
                "encoder_used": r.encoder_used,
                "skip_reason": r.skip_reason,
                "skip_reason_label": format_skip_reason(r.skip_reason),
                "error": r.error,
                "archive_path": r.archive_path,
                "export_path": r.export_path,
                "mtime_utc": _iso_mtime(r.mtime),
            }
            for r in (*report.done_files, *report.skipped_files, *report.failed_files)
        ],
    }


def export_report_json(report: RunReport, dest_path: Path) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(json.dumps(report_to_dict(report), indent=2), encoding="utf-8")
    return dest_path


def export_report_csv(report: RunReport, dest_path: Path) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "path",
        "folder",
        "name",
        "media_type",
        "state",
        "date_utc",
        "bytes_before",
        "bytes_after",
        "bytes_saved",
        "encoder_used",
        "skip_reason",
        "error",
        "archive_path",
    ]
    with dest_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in (*report.done_files, *report.skipped_files, *report.failed_files):
            folder, name = r.path.rsplit("/", 1) if "/" in r.path else ("/", r.path)
            writer.writerow(
                {
                    "path": r.path,
                    "folder": folder,
                    "name": name,
                    "media_type": r.media_type,
                    "state": r.state.value,
                    "date_utc": _iso_mtime(r.mtime),
                    "bytes_before": r.bytes_before,
                    "bytes_after": r.bytes_after,
                    "bytes_saved": max(0, r.bytes_before - r.bytes_after) if r.state == FileState.DONE else 0,
                    "encoder_used": r.encoder_used,
                    "skip_reason": format_skip_reason(r.skip_reason) if r.skip_reason else "",
                    "error": r.error,
                    "archive_path": r.archive_path,
                }
            )
    return dest_path


def export_cloud_duplicate_csv(report: RunReport, dest_path: Path) -> Path:
    """Section 9.2 C7: Post-run duplicate report listing every replaced file as CSV."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["name", "folder", "date_utc", "size_before_bytes", "size_after_bytes", "path"]
    with dest_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in report.done_files:
            if report.mode != "replace":
                continue
            folder, name = r.path.rsplit("/", 1) if "/" in r.path else ("/", r.path)
            writer.writerow(
                {
                    "name": name,
                    "folder": folder,
                    "date_utc": _iso_mtime(r.mtime),
                    "size_before_bytes": r.bytes_before,
                    "size_after_bytes": r.bytes_after,
                    "path": r.path,
                }
            )
    return dest_path
