"""Phase 3 acceptance & fault-injection test suite: safe replacement, crash recovery, restore."""

from __future__ import annotations

import hashlib
import math
import threading
import time
from pathlib import Path

import piexif
import pytest
from PIL import Image

from reclaim.core.adb import AdbDisconnectedError
from reclaim.core.archive import restore_run_originals
from reclaim.core.db import Database
from reclaim.core.device_scan import discover_media_files
from reclaim.core.device_state import restore_device_state
from reclaim.core.pipeline import (
    CompressionPipeline,
    ProgressSnapshot,
    preview_single_file,
    recover_incomplete_work,
)
from reclaim.core.profiles import profile_from_preset
from reclaim.core.types import CloudPolicy, DeviceConnectionState, FileState, SkipReason
from tests.fake_adb import FakeAdbClient


class SimulatedCrashError(RuntimeError):
    """Simulates a sudden process kill (SIGKILL / power loss) at a pipeline stage."""


def _create_compressible_jpeg_bytes(seed: int = 1, width: int = 1200, height: int = 900) -> bytes:
    img = Image.new("RGB", (width, height))
    px = img.load()
    assert px is not None
    for y in range(height):
        fy = y / height
        for x in range(width):
            fx = x / width
            r = int(127 + 85 * math.sin(fx * (5.0 + seed) + fy * 2.0))
            g = int(127 + 80 * math.cos(fy * 4.0 + seed))
            b = int(127 + 85 * math.sin((fx + fy) * 3.0))
            px[x, y] = (r, g, b)
    exif = piexif.dump(
        {
            "0th": {
                piexif.ImageIFD.Orientation: 1,
                piexif.ImageIFD.DateTime: b"2024:05:10 11:22:33",
            },
            "Exif": {piexif.ExifIFD.DateTimeOriginal: b"2024:05:10 11:22:33"},
            "GPS": {
                piexif.GPSIFD.GPSLatitudeRef: b"N",
                piexif.GPSIFD.GPSLatitude: ((40, 1), (42, 1), (0, 1)),
                piexif.GPSIFD.GPSLongitudeRef: b"W",
                piexif.GPSIFD.GPSLongitude: ((74, 1), (0, 1), (0, 1)),
            },
            "1st": {},
            "thumbnail": None,
        }
    )
    import io

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=99, subsampling=0, exif=exif)
    return buf.getvalue()


def _old_mtime() -> int:
    # 10 days ago (outside both 10-minute recent window and 3-day settle window)
    return int(time.time()) - 10 * 86400


def test_end_to_end_safe_replace_idempotency_and_restore(tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb")
    adb.add_device("SAFE01", model="Pixel_8", android_version="14")
    db = Database(tmp_path / "reclaim.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=1)
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        orig_mtime = _old_mtime()
        remote_path = "/sdcard/DCIM/Camera/Holiday Photo 01.jpg"
        adb.put_file("SAFE01", remote_path, orig_bytes, mtime=orig_mtime)

        dev = adb.list_devices()[0]
        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True

        snapshots: list[ProgressSnapshot] = []
        files = discover_media_files(adb, "SAFE01", "/sdcard")
        pipe = CompressionPipeline(
            adb,
            db,
            dev,
            profile,
            archive_root=tmp_path / "Archive",
            staging_root=tmp_path / "staging",
            progress_cb=snapshots.append,
            lock_dir=tmp_path / "locks",
        )
        result = pipe.run(files)
        assert result.status == "completed"
        assert result.done_files == 1
        assert result.failed_files == 0
        assert result.bytes_saved > 0
        assert len(snapshots) > 0

        # Verify phone file is smaller, mtime preserved, rescanned, and staging dir cleaned
        new_bytes = adb.read_file("SAFE01", remote_path)
        assert len(new_bytes) < len(orig_bytes) * 0.85
        assert adb.get_mtime("SAFE01", remote_path) == orig_mtime
        assert remote_path in adb.devices["SAFE01"].rescanned_paths
        assert not adb.exists("SAFE01", "/sdcard/.reclaim_tmp")

        # Re-running on the same folder must skip as ALREADY_PROCESSED
        files2 = discover_media_files(adb, "SAFE01", "/sdcard")
        pipe2 = CompressionPipeline(
            adb,
            db,
            dev,
            profile,
            archive_root=tmp_path / "Archive",
            staging_root=tmp_path / "staging",
            lock_dir=tmp_path / "locks",
        )
        res2 = pipe2.run(files2)
        assert res2.done_files == 0 and res2.skipped_files == 1

        # Restore originals (FR-32) -> phone must contain exact original bytes and mtime
        rest = restore_run_originals(adb, db, "SAFE01", result.run_id)
        assert rest.restored == [remote_path]
        assert not rest.failed
        restored_bytes = adb.read_file("SAFE01", remote_path)
        assert hashlib.sha256(restored_bytes).hexdigest() == orig_sha
        assert adb.get_mtime("SAFE01", remote_path) == orig_mtime
    finally:
        db.close()


@pytest.mark.parametrize(
    "crash_stage",
    [
        "BEFORE_PULL",
        "AFTER_PULL",
        "AFTER_ANALYSED",
        "BEFORE_ENCODE",
        "AFTER_ENCODED",
        "AFTER_VERIFIED_LOCAL",
        "AFTER_ARCHIVED",
        "BEFORE_PUSH_TEMP",
        "AFTER_PUSH_TEMP",
        "AFTER_VERIFIED_REMOTE",
        "BEFORE_MV",
        "AFTER_MV",
    ],
)
def test_fault_injection_crash_at_every_stage_zero_data_loss(tmp_path: Path, crash_stage: str) -> None:
    """Section 11 & 13: Kill at EVERY pipeline stage -> ZERO data loss and clean startup recovery."""
    adb = FakeAdbClient(tmp_path / f"adb_{crash_stage}")
    adb.add_device("FAULT1", model="Pixel_8", android_version="14")
    db = Database(tmp_path / f"db_{crash_stage}.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=2)
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        orig_mtime = _old_mtime()
        remote_path = "/sdcard/DCIM/Camera/critical_memory.jpg"
        adb.put_file("FAULT1", remote_path, orig_bytes, mtime=orig_mtime)

        dev = adb.list_devices()[0]
        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True

        def _injector(stage: str, _path: str) -> None:
            if stage == crash_stage:
                raise SimulatedCrashError(f"Injected crash at {stage}")

        files = discover_media_files(adb, "FAULT1", "/sdcard")
        pipe = CompressionPipeline(
            adb,
            db,
            dev,
            profile,
            archive_root=tmp_path / f"arch_{crash_stage}",
            staging_root=tmp_path / f"stg_{crash_stage}",
            fault_injector=_injector,
            lock_dir=tmp_path / f"locks_{crash_stage}",
        )
        with pytest.raises(SimulatedCrashError):
            pipe.run(files)

        # Inviolable rule check: before AFTER_MV, original on phone MUST be byte-for-byte untouched!
        phone_bytes_after_crash = adb.read_file("FAULT1", remote_path)
        if crash_stage != "AFTER_MV":
            assert hashlib.sha256(phone_bytes_after_crash).hexdigest() == orig_sha
        else:
            # At AFTER_MV, replacement succeeded and compressed file is verified on phone
            assert len(phone_bytes_after_crash) < len(orig_bytes)

        # Startup crash recovery must resolve state cleanly with zero data loss
        rec = recover_incomplete_work(adb, db, "FAULT1")
        if crash_stage == "AFTER_MV":
            assert remote_path in rec.resolved_done
            assert db.get_non_terminal_files("FAULT1") == []
        else:
            assert remote_path in rec.reset_to_retry
            # Follow-up run finishes cleanly
            pipe_resume = CompressionPipeline(
                adb,
                db,
                dev,
                profile,
                archive_root=tmp_path / f"arch_{crash_stage}",
                staging_root=tmp_path / f"stg_{crash_stage}",
                lock_dir=tmp_path / f"locks_{crash_stage}",
            )
            res = pipe_resume.run(discover_media_files(adb, "FAULT1", "/sdcard"))
            assert res.done_files == 1
            assert res.failed_files == 0
    finally:
        db.close()


def test_corrupted_push_caught_by_remote_hash_original_untouched(tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb_corrupt")
    dev_sim = adb.add_device("CORR01")
    dev_sim.corrupt_next_push = True
    # Also test hash fallback (no sha256sum -> falls back to sha1sum!)
    dev_sim.available_hash_tools = {"sha1sum"}

    db = Database(tmp_path / "db_corrupt.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=3)
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        remote_path = "/sdcard/DCIM/Camera/precious.jpg"
        adb.put_file("CORR01", remote_path, orig_bytes, mtime=_old_mtime())

        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True

        pipe = CompressionPipeline(
            adb,
            db,
            adb.list_devices()[0],
            profile,
            archive_root=tmp_path / "arch",
            staging_root=tmp_path / "stg",
            lock_dir=tmp_path / "locks",
        )
        res = pipe.run(discover_media_files(adb, "CORR01", "/sdcard"))
        assert res.failed_files == 1
        assert res.done_files == 0
        # Original MUST be untouched!
        assert hashlib.sha256(adb.read_file("CORR01", remote_path)).hexdigest() == orig_sha
    finally:
        db.close()


def test_source_changed_mid_run_aborts_replacement(tmp_path: Path) -> None:
    """Section 12: compare size/mtime before replacement, abort if changed."""
    adb = FakeAdbClient(tmp_path / "adb_chg")
    adb.add_device("CHG01")
    db = Database(tmp_path / "db_chg.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=4)
        remote_path = "/sdcard/DCIM/Camera/edited.jpg"
        adb.put_file("CHG01", remote_path, orig_bytes, mtime=_old_mtime())

        new_user_bytes = b"USER_EDITED_FILE_CONTENT" * 100

        def _modify_before_mv(stage: str, path: str) -> None:
            if stage == "AFTER_VERIFIED_REMOTE":
                adb.put_file("CHG01", path, new_user_bytes, mtime=int(time.time()))

        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True

        pipe = CompressionPipeline(
            adb,
            db,
            adb.list_devices()[0],
            profile,
            archive_root=tmp_path / "arch",
            staging_root=tmp_path / "stg",
            fault_injector=_modify_before_mv,
            lock_dir=tmp_path / "locks",
        )
        res = pipe.run(discover_media_files(adb, "CHG01", "/sdcard"))
        assert res.skipped_files == 1 and res.done_files == 0
        # User's newly edited content MUST NOT be overwritten
        assert adb.read_file("CHG01", remote_path) == new_user_bytes
        rows = db.get_run_files(res.run_id)
        assert rows[0].state == FileState.SKIPPED
        assert rows[0].skip_reason == SkipReason.SOURCE_CHANGED.value
    finally:
        db.close()


def test_phone_full_disk_fails_safely_original_untouched(tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb_full")
    dev_sim = adb.add_device("FULL01")
    dev_sim.free_bytes = 1024  # Almost full phone!
    db = Database(tmp_path / "db_full.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=5)
        remote_path = "/sdcard/DCIM/Camera/big.jpg"
        adb.put_file("FULL01", remote_path, orig_bytes, mtime=_old_mtime())

        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True

        pipe = CompressionPipeline(
            adb,
            db,
            adb.list_devices()[0],
            profile,
            archive_root=tmp_path / "arch",
            staging_root=tmp_path / "stg",
            lock_dir=tmp_path / "locks",
        )
        res = pipe.run(discover_media_files(adb, "FULL01", "/sdcard"))
        assert res.failed_files == 1 and res.done_files == 0
        assert adb.read_file("FULL01", remote_path) == orig_bytes
    finally:
        db.close()


def test_disconnect_mid_run_pauses_and_auto_resumes_on_reconnect(tmp_path: Path) -> None:
    """FR-4: Detect disconnect mid-run, pause, auto-resume when same serial reappears."""
    adb = FakeAdbClient(tmp_path / "adb_disc")
    dev_sim = adb.add_device("DISC01")
    db = Database(tmp_path / "db_disc.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=6)
        remote_path = "/sdcard/DCIM/Camera/cable_pull.jpg"
        adb.put_file("DISC01", remote_path, orig_bytes, mtime=_old_mtime())

        triggered = {"done": False}

        def _pull_cable(op: str, _serial: str, _arg: str) -> None:
            if op == "push" and not triggered["done"]:
                triggered["done"] = True
                dev_sim.state = DeviceConnectionState.OFFLINE

                def _reconnect() -> None:
                    time.sleep(0.35)
                    dev_sim.state = DeviceConnectionState.DEVICE

                threading.Thread(target=_reconnect, daemon=True).start()
                raise AdbDisconnectedError("USB cable unplugged")

        adb.fault_hook = _pull_cable
        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True

        pipe = CompressionPipeline(
            adb,
            db,
            adb.list_devices()[0],
            profile,
            archive_root=tmp_path / "arch",
            staging_root=tmp_path / "stg",
            reconnect_timeout_sec=5.0,
            lock_dir=tmp_path / "locks",
        )
        res = pipe.run(discover_media_files(adb, "DISC01", "/sdcard"))
        assert res.status == "completed"
        assert res.done_files == 1
        assert len(adb.read_file("DISC01", remote_path)) < len(orig_bytes)
    finally:
        db.close()


def test_device_state_recorded_and_restored_after_crash(tmp_path: Path) -> None:
    """FR-5 & C6: stay-awake and network pause settings restored on completion AND after crash."""
    adb = FakeAdbClient(tmp_path / "adb_state")
    dev_sim = adb.add_device("STATE01")
    assert dev_sim.settings["stay_on_while_plugged_in"] == "0"
    assert dev_sim.settings["wifi_on"] == "1"
    assert dev_sim.settings["mobile_data"] == "1"

    db = Database(tmp_path / "db_state.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=7)
        adb.put_file("STATE01", "/sdcard/DCIM/Camera/a.jpg", orig_bytes, mtime=_old_mtime())

        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True
        profile.keep_device_awake = True
        profile.pause_network_during_run = True

        pipe = CompressionPipeline(
            adb,
            db,
            adb.list_devices()[0],
            profile,
            archive_root=tmp_path / "arch",
            staging_root=tmp_path / "stg",
            lock_dir=tmp_path / "locks",
        )
        res = pipe.run(discover_media_files(adb, "STATE01", "/sdcard"))
        assert res.done_files == 1
        # Automatically restored on completion
        assert dev_sim.settings["stay_on_while_plugged_in"] == "0"
        assert dev_sim.settings["wifi_on"] == "1"
        assert dev_sim.settings["mobile_data"] == "1"

        # Simulate crash leaving unrestored DB rows -> restore_device_state restores them
        dev_sim.settings["stay_on_while_plugged_in"] = "2"
        dev_sim.settings["wifi_on"] = "0"
        db.record_device_state("STATE01", "stay_on_while_plugged_in", "0", "usb")
        db.record_device_state("STATE01", "wifi_on", "1", "0")
        restored = restore_device_state(adb, db, "STATE01")
        assert len(restored) == 2
        assert dev_sim.settings["stay_on_while_plugged_in"] == "0"
        assert dev_sim.settings["wifi_on"] == "1"
    finally:
        db.close()


def test_single_file_preview_never_touches_phone(tmp_path: Path) -> None:
    """FR-16: Test on one file compresses locally without modifying phone."""
    adb = FakeAdbClient(tmp_path / "adb_one")
    adb.add_device("ONE01")
    orig_bytes = _create_compressible_jpeg_bytes(seed=8)
    remote_path = "/sdcard/DCIM/Camera/test_one.jpg"
    adb.put_file("ONE01", remote_path, orig_bytes, mtime=_old_mtime())

    files = discover_media_files(adb, "ONE01", "/sdcard")
    profile = profile_from_preset("balanced")
    profile.min_photo_size_bytes = 10_000
    preview = preview_single_file(adb, "ONE01", files[0], profile, tmp_path / "preview")
    assert preview.success, preview.error
    assert preview.bytes_after < preview.bytes_before
    assert preview.ssim is not None and preview.ssim >= 0.95
    # Phone file MUST still be identical
    assert adb.read_file("ONE01", remote_path) == orig_bytes


def test_pause_halts_pulling_new_files_until_resumed(tmp_path: Path) -> None:
    """Verify Pause immediately stops pulling new files and Resume completes cleanly."""
    adb = FakeAdbClient(tmp_path / "adb_pause")
    adb.add_device("PAUSE01")
    db = Database(tmp_path / "db_pause.db")
    try:
        orig_bytes = _create_compressible_jpeg_bytes(seed=9, width=800, height=600)
        for i in range(6):
            adb.put_file("PAUSE01", f"/sdcard/DCIM/Camera/p{i}.jpg", orig_bytes, mtime=_old_mtime())

        profile = profile_from_preset("balanced")
        profile.min_photo_size_bytes = 10_000
        profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
        profile.accept_duplicates_confirmed = True
        profile.resources.max_photo_workers = 2

        pipe = CompressionPipeline(
            adb,
            db,
            adb.list_devices()[0],
            profile,
            archive_root=tmp_path / "arch",
            staging_root=tmp_path / "stg",
            lock_dir=tmp_path / "locks",
        )

        # Pause before starting -> workers must block without pulling/completing any file
        pipe.pause()
        res_holder: list[object] = []

        def _run() -> None:
            res_holder.append(pipe.run(discover_media_files(adb, "PAUSE01", "/sdcard")))

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        time.sleep(0.35)
        assert pipe._done_files == 0 and pipe._processed_bytes == 0

        # Resume -> all 6 files complete cleanly
        pipe.resume()
        t.join(timeout=20.0)
        assert not t.is_alive()
        assert len(res_holder) == 1
        assert res_holder[0].done_files == 6  # type: ignore[attr-defined]
    finally:
        db.close()
