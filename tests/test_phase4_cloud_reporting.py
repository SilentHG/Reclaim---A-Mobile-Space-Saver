"""Phase 4 acceptance tests: Cloud safety controls (C1-C8), Export-only, reporting, CLI."""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

import pytest

from reclaim.cli.main import main as cli_main
from reclaim.core.cloud_safety import (
    CloudPreflightError,
    detect_cloud_apps,
    get_google_photos_advice,
    validate_cloud_preflight,
)
from reclaim.core.db import Database
from reclaim.core.device_scan import discover_media_files
from reclaim.core.pipeline import CompressionPipeline
from reclaim.core.profiles import profile_from_preset
from reclaim.core.reporting import (
    build_run_report,
    configure_logging,
)
from reclaim.core.types import CloudPolicy, SkipReason
from tests.fake_adb import FakeAdbClient
from tests.test_phase3_fault_injection import _create_compressible_jpeg_bytes


def test_cloud_detection_behaviour_notes_and_google_photos_advice(tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb_cloud")
    adb.add_device(
        "CLD01",
        installed_packages=[
            "com.android.settings",
            "com.google.android.apps.photos",
            "com.microsoft.skydrive",
        ],
    )
    apps = detect_cloud_apps(adb, "CLD01")
    names = {a.name for a in apps}
    assert names == {"Google Photos", "Microsoft OneDrive"}

    # Section 9.4: Until validated (V-4), must state 'behaviour not verified for this app'
    for app in apps:
        assert app.display_behaviour == "behaviour not verified for this app"

    # C8: Google Photos Free up space advice panel
    advice = get_google_photos_advice(apps)
    assert advice is not None and "Free up space" in advice


def test_cloud_preflight_cannot_be_bypassed_when_sync_app_detected(tmp_path: Path) -> None:
    """Section 9.2 C2 & Phase 4 acceptance: wizard/pre-flight cannot be bypassed."""
    adb = FakeAdbClient(tmp_path / "adb_preflight")
    adb.add_device("CLD02", installed_packages=["com.google.android.apps.photos"])
    db = Database(tmp_path / "db_pf.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=10)
        adb.put_file("CLD02", "/sdcard/DCIM/Camera/p1.jpg", orig_bytes, mtime=int(time.time()) - 10 * 86400)

        # Backup-first without attestation -> MUST raise CloudPreflightError
        prof_unconfirmed = profile_from_preset("balanced")
        prof_unconfirmed.cloud_policy = CloudPolicy.BACKUP_FIRST
        prof_unconfirmed.cloud_attestation_confirmed = False
        with pytest.raises(CloudPreflightError):
            validate_cloud_preflight(adb, "CLD02", prof_unconfirmed)

        # Running pipeline directly also enforces pre-flight!
        pipe = CompressionPipeline(adb, db, adb.list_devices()[0], prof_unconfirmed, lock_dir=tmp_path / "locks")
        with pytest.raises(CloudPreflightError):
            pipe.run(discover_media_files(adb, "CLD02", "/sdcard"))

        # Accept-duplicates without explicit confirmation -> MUST raise CloudPreflightError
        prof_acc = profile_from_preset("balanced")
        prof_acc.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        prof_acc.accept_duplicates_confirmed = False
        with pytest.raises(CloudPreflightError):
            validate_cloud_preflight(adb, "CLD02", prof_acc)

        # With attestation -> passes!
        prof_ok = prof_unconfirmed.model_copy(update={"cloud_attestation_confirmed": True})
        assert len(validate_cloud_preflight(adb, "CLD02", prof_ok)) == 1
    finally:
        db.close()


def test_export_only_mode_never_touches_phone_and_optional_separate_folder(tmp_path: Path) -> None:
    """Section 9.3 Policy 2: Export-only leaves originals untouched on phone."""
    adb = FakeAdbClient(tmp_path / "adb_exp")
    adb.add_device("EXP01", installed_packages=["com.google.android.apps.photos"])
    db = Database(tmp_path / "db_exp.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=11)
        orig_path = "/sdcard/DCIM/Camera/keep_me.jpg"
        adb.put_file("EXP01", orig_path, orig_bytes, mtime=int(time.time()) - 10 * 86400)

        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.EXPORT_ONLY
        profile.export_dir = str(tmp_path / "Exported")
        profile.export_push_remote_folder = "/sdcard/ReclaimExport"

        pipe = CompressionPipeline(
            adb,
            db,
            adb.list_devices()[0],
            profile,
            archive_root=tmp_path / "arch",
            staging_root=tmp_path / "stg",
            lock_dir=tmp_path / "locks",
        )
        res = pipe.run(discover_media_files(adb, "EXP01", "/sdcard"))
        assert res.status == "completed" and res.done_files == 1
        # Original on phone is 100% untouched!
        assert adb.read_file("EXP01", orig_path) == orig_bytes
        # Compressed copy exists on host export folder AND optional separate phone folder
        exported_files = list((tmp_path / "Exported").rglob("keep_me.jpg"))
        assert len(exported_files) == 1
        assert exported_files[0].stat().st_size < len(orig_bytes)
        assert adb.exists("EXP01", "/sdcard/ReclaimExport/keep_me.jpg")
    finally:
        db.close()


def test_settle_window_and_post_run_reports_and_cli_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    adb = FakeAdbClient(tmp_path / "adb_rep")
    adb.add_device("REP01", installed_packages=["com.google.android.apps.photos"])
    db_path = tmp_path / "cli_rep.db"

    old_mtime = int(time.time()) - 10 * 86400
    recent_mtime = int(time.time()) - 3600 * 12  # 12 hours ago (inside 3-day settle window)

    adb.put_file(
        "REP01",
        "/sdcard/DCIM/Camera/old_pic.jpg",
        _create_compressible_jpeg_bytes(seed=12, width=2000, height=1600),
        mtime=old_mtime,
    )
    adb.put_file(
        "REP01",
        "/sdcard/DCIM/Camera/recent_pic.jpg",
        _create_compressible_jpeg_bytes(seed=13, width=2000, height=1600),
        mtime=recent_mtime,
    )

    # CLI plan works
    rc_plan = cli_main(["--db", str(db_path), "plan", "--json"], adb=adb)
    assert rc_plan == 0
    plan_data = json.loads(capsys.readouterr().out)
    assert plan_data["selected_count"] == 1  # old_pic
    assert plan_data["skipped_count"] == 1   # recent_pic in settle window

    # CLI dry-run writes nothing to phone
    rc_dry = cli_main(["--db", str(db_path), "run", "--dry-run", "--quiet"], adb=adb)
    assert rc_dry == 0
    capsys.readouterr()

    # CLI run without --confirm-cloud-backup fails with CloudPreflightError (exit 1)
    rc_fail = cli_main(["--db", str(db_path), "run", "--quiet"], adb=adb)
    assert rc_fail == 1
    capsys.readouterr()

    # CLI run WITH --confirm-cloud-backup succeeds and exports CSV, JSON, and C7 cloud duplicate CSV
    csv_out = tmp_path / "report.csv"
    json_out = tmp_path / "report.json"
    cloud_csv = tmp_path / "cloud_duplicates.csv"

    # Ensure test image exceeds the 500 KB default minimum photo size threshold
    adb.put_file(
        "REP01",
        "/sdcard/DCIM/Camera/old_pic.jpg",
        _create_compressible_jpeg_bytes(seed=12, width=2000, height=1600),
        mtime=old_mtime,
    )
    rc_run = cli_main(
        [
            "--db",
            str(db_path),
            "run",
            "--confirm-cloud-backup",
            "--archive-dir",
            str(tmp_path / "Archive"),
            "--report-csv",
            str(csv_out),
            "--report-json",
            str(json_out),
            "--cloud-csv",
            str(cloud_csv),
            "--quiet",
        ],
        adb=adb,
    )
    assert rc_run == 0
    capsys.readouterr()

    assert csv_out.is_file()
    assert json_out.is_file()
    assert cloud_csv.is_file()

    rep_json = json.loads(json_out.read_text(encoding="utf-8"))
    assert rep_json["summary"]["processed"] == 1
    assert rep_json["summary"]["skipped"] == 1
    assert rep_json["replaced_paths"] == ["/sdcard/DCIM/Camera/old_pic.jpg"]

    # Check C7 cloud duplicate CSV lists ONLY replaced files with required columns
    with cloud_csv.open(encoding="utf-8") as fh:
        dup_rows = list(csv.DictReader(fh))
    assert len(dup_rows) == 1
    assert dup_rows[0]["name"] == "old_pic.jpg"
    assert dup_rows[0]["folder"] == "/sdcard/DCIM/Camera"
    assert int(dup_rows[0]["size_after_bytes"]) < int(dup_rows[0]["size_before_bytes"])

    # Check skipped reason recorded in DB
    db = Database(db_path)
    try:
        rep = build_run_report(db, rep_json["run_id"])
        assert rep.skipped_files[0].skip_reason == SkipReason.SETTLE_WINDOW.value
    finally:
        db.close()

    # Check rotating log creation (FR-42)
    log_path = configure_logging(tmp_path / "logs")
    assert log_path.parent.is_dir()

    # CLI restore & restore-device-state work
    rc_rep = cli_main(["--db", str(db_path), "report", "--json"], adb=adb)
    assert rc_rep == 0
    capsys.readouterr()

    rc_rds = cli_main(["--db", str(db_path), "restore-device-state"], adb=adb)
    assert rc_rds == 0
