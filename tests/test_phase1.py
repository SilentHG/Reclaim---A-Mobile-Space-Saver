"""Phase 1 acceptance tests: ADB wrapper, quoting, stat parsing, discovery, DB, doctor, CLI."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from reclaim.cli.main import main as cli_main
from reclaim.core.adb import (
    AdbDisconnectedError,
    AdbUnauthorizedError,
    DeviceLock,
    DeviceLockedError,
    parse_adb_devices_output,
    quote_remote_path,
)
from reclaim.core.db import Database
from reclaim.core.device_scan import (
    MediaFilter,
    SelectionModel,
    detect_storage_roots,
    discover_media_files,
    find_quick_pick_shortcuts,
    get_remote_storage_space,
    get_volume_root_for_path,
    list_subfolders,
    parse_df_output,
    parse_stat_lines,
    stat_remote_file,
)
from reclaim.core.doctor import format_doctor_report, run_doctor
from reclaim.core.tools import download_platform_tools, sanitize_host_relpath
from reclaim.core.types import CheckState, DeviceConnectionState, DeviceInfo, FileState, MediaType
from tests.fake_adb import FakeAdbClient


def test_parse_adb_devices_all_states() -> None:
    sample = """List of devices attached
R5CR123456A            device product:o1s model:SM_G991B device:o1s transport_id:1
emulator-5554          offline transport_id:2
FA8291A00123           unauthorized usb:1-2 transport_id:3
ABC999                 no permissions (user in plugdev group) transport_id:4
"""
    devices = parse_adb_devices_output(sample)
    assert len(devices) == 4
    assert devices[0].serial == "R5CR123456A"
    assert devices[0].state == DeviceConnectionState.DEVICE
    assert devices[0].model == "SM_G991B"
    assert devices[1].state == DeviceConnectionState.OFFLINE
    assert devices[2].state == DeviceConnectionState.UNAUTHORIZED
    assert devices[3].state == DeviceConnectionState.NO_PERMISSIONS


def test_quote_remote_path_tricky_characters() -> None:
    paths = [
        "/sdcard/DCIM/Camera/My Photo 2025.jpg",
        "/sdcard/DCIM/O'Brien's Trip/img$100.jpg",
        "/sdcard/Pictures/café_日本語_📷.mp4",
        "/sdcard/Movies/-leading-dash.mov",
    ]
    for p in paths:
        q = quote_remote_path(p)
        assert isinstance(q, str)
        assert len(q) >= len(p)


def test_parse_stat_lines_handles_spaces_unicode_apostrophes_dollar_leading_dash() -> None:
    raw = "\n".join(
        [
            "2048576 1700000001 /sdcard/DCIM/Camera/IMG with spaces 01.jpg",
            "512000 1700000002 /sdcard/DCIM/O'Brien/photo$home.HEIC",
            "9999999 1700000003 /sdcard/Movies/日本語 動画 café.mp4",
            "1048576 1700000004 /sdcard/Pictures/-leading-dash.png",
            "4096 1700000005 /sdcard/.reclaim_tmp/partial.mp4",
            "4096 1700000006 /sdcard/DCIM/.thumbnails/thumb.jpg",
            "3200000 1700000008 /sdcard/DCIM/Camera/.trashed-1799999999-IMG_001.jpg",
            "3200000 1700000009 /sdcard/DCIM/Camera/.pending-1799999999-VID_001.mp4",
            "1234 1700000007 /sdcard/Documents/notes.txt",
        ]
    )
    files = parse_stat_lines(raw)
    assert len(files) == 4
    assert files[0].path == "/sdcard/DCIM/Camera/IMG with spaces 01.jpg"
    assert files[0].size == 2048576
    assert files[0].media_type == MediaType.PHOTO
    assert files[1].path == "/sdcard/DCIM/O'Brien/photo$home.HEIC"
    assert files[2].path == "/sdcard/Movies/日本語 動画 café.mp4"
    assert files[2].media_type == MediaType.VIDEO
    assert files[3].path == "/sdcard/Pictures/-leading-dash.png"


def test_parse_df_output() -> None:
    toybox_df = (
        "Filesystem       1K-blocks     Used Available Use% Mounted on\n"
        "/dev/fuse        115200000 65200000  50000000  57% /storage/emulated\n"
    )
    res = parse_df_output(toybox_df)
    assert res == (115200000 * 1024, 50000000 * 1024)


def test_fake_adb_discovery_with_tricky_filenames_and_sd_card(tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb_sim")
    adb.add_device("SER001", model="Pixel_8", android_version="14", sd_card_id="ABCD-1234")

    tricky_paths = [
        "/sdcard/DCIM/Camera/Vacation 2025 (1).jpg",
        "/sdcard/DCIM/Camera/O'Reilly's $party.mp4",
        "/sdcard/DCIM/Camera/東京_café.heic",
        "/sdcard/DCIM/Camera/-dash-start.mov",
        "/sdcard/Pictures/Screenshots/screen 1.png",
        "/sdcard/DCIM/Camera/raw_shot.dng",
        "/sdcard/.reclaim_tmp/should_be_ignored.jpg",
        "/storage/ABCD-1234/DCIM/sd_video.mp4",
    ]
    for idx, rp in enumerate(tricky_paths):
        adb.put_file("SER001", rp, b"x" * (1000 + idx), mtime=1700000000 + idx)

    roots = detect_storage_roots(adb, "SER001")
    assert roots == ["/sdcard", "/storage/ABCD-1234"]

    shortcuts = find_quick_pick_shortcuts(adb, "SER001", roots)
    labels = {s.shortcut_label for s in shortcuts}
    assert "Camera" in labels
    assert "Screenshots" in labels

    subdirs = list_subfolders(adb, "SER001", "/sdcard")
    assert [d.name for d in subdirs] == ["DCIM", "Pictures"]

    internal_files = discover_media_files(adb, "SER001", "/sdcard")
    discovered_paths = {f.path for f in internal_files}
    assert "/sdcard/DCIM/Camera/Vacation 2025 (1).jpg" in discovered_paths
    assert "/sdcard/DCIM/Camera/O'Reilly's $party.mp4" in discovered_paths
    assert "/sdcard/DCIM/Camera/東京_café.heic" in discovered_paths
    assert "/sdcard/DCIM/Camera/-dash-start.mov" in discovered_paths
    assert "/sdcard/DCIM/Camera/raw_shot.dng" in discovered_paths
    assert "/sdcard/.reclaim_tmp/should_be_ignored.jpg" not in discovered_paths

    sd_files = discover_media_files(adb, "SER001", "/storage/ABCD-1234")
    assert [f.path for f in sd_files] == ["/storage/ABCD-1234/DCIM/sd_video.mp4"]
    assert get_volume_root_for_path("/storage/ABCD-1234/DCIM/sd_video.mp4", roots) == "/storage/ABCD-1234"

    st = stat_remote_file(adb, "SER001", "/sdcard/DCIM/Camera/O'Reilly's $party.mp4")
    assert st == (1001, 1700000001)

    space = get_remote_storage_space(adb, "SER001", "/sdcard")
    assert space is not None and space[1] > 0


def test_selection_model_rules_exceptions_and_filters(tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb_sel")
    adb.add_device("S1")
    adb.put_file("S1", "/sdcard/DCIM/Camera/a.jpg", b"a" * 500_000, mtime=1700000100)
    adb.put_file("S1", "/sdcard/DCIM/Camera/b.mp4", b"b" * 5_000_000, mtime=1700000200)
    adb.put_file("S1", "/sdcard/Pictures/c.jpg", b"c" * 200_000, mtime=1700000300)
    files = discover_media_files(adb, "S1", "/sdcard")

    sel = SelectionModel()
    sel.select_folder("/sdcard/DCIM/Camera")
    assert sel.folder_check_state("/sdcard/DCIM/Camera", files) == CheckState.ALL
    assert sel.is_file_selected("/sdcard/DCIM/Camera/a.jpg")
    assert sel.is_file_selected("/sdcard/DCIM/Camera/new_discovered_later.jpg")

    # Untick one file -> PARTIAL
    sel.deselect_file("/sdcard/DCIM/Camera/a.jpg")
    assert sel.folder_check_state("/sdcard/DCIM/Camera", files) == CheckState.PARTIAL
    assert not sel.is_file_selected("/sdcard/DCIM/Camera/a.jpg")
    assert sel.is_file_selected("/sdcard/DCIM/Camera/b.mp4")

    # Bulk actions & filters
    mf = MediaFilter(media_type=MediaType.VIDEO, sort_by="largest")
    vids = mf.apply(files)
    assert len(vids) == 1 and vids[0].name == "b.mp4"

    sel2 = SelectionModel()
    sel2.select_larger_than(files, 1_000_000)
    assert [f.name for f in sel2.selected_files(files)] == ["b.mp4"]
    sel2.invert_selection(files)
    assert {f.name for f in sel2.selected_files(files)} == {"a.jpg", "c.jpg"}


def test_sqlite_database_wal_migrations_and_state_machine(tmp_path: Path) -> None:
    db_path = tmp_path / "reclaim_test.db"
    db = Database(db_path)
    try:
        assert db.schema_version() == 1
        dev = DeviceInfo(serial="D1", state=DeviceConnectionState.DEVICE, model="Pixel_8", android_version="14", sdk_int=34)
        db.upsert_device(dev)
        db.save_device_preferences("D1", last_folders=["/sdcard/DCIM/Camera"], last_profile="light")
        prefs = db.get_device_preferences("D1")
        assert prefs["last_folders"] == ["/sdcard/DCIM/Camera"]
        assert prefs["last_profile"] == "light"

        run_id = db.create_run("D1", mode="replace", settings_snapshot={"preset": "balanced"})
        fid = db.add_file(run_id, "D1", "/sdcard/DCIM/Camera/v.mp4", "video", 10_000, 1700000000)
        db.transition_file(fid, FileState.PULLED)
        db.transition_file(fid, FileState.ENCODED, encoder_used="hevc_nvenc", bytes_after=4_000)

        non_term = db.get_non_terminal_files("D1")
        assert len(non_term) == 1
        assert non_term[0].state == FileState.ENCODED
        assert "PULLED" in non_term[0].stage_timestamps

        db.transition_file(fid, FileState.DONE, sha256_original="aaa", sha256_output="bbb")
        assert db.get_non_terminal_files("D1") == []
        assert db.is_already_processed("D1", "/sdcard/DCIM/Camera/v.mp4", 4_000, 1700000000)

        sid = db.record_device_state("D1", "stay_on_while_plugged_in", "0", "2", run_id=run_id)
        assert len(db.get_unrestored_device_states("D1")) == 1
        db.mark_device_state_restored(sid)
        assert db.get_unrestored_device_states("D1") == []
    finally:
        db.close()


def test_device_lock_prevents_concurrent_runs(tmp_path: Path) -> None:
    lock1 = DeviceLock("SER123", lock_dir=tmp_path)
    lock2 = DeviceLock("SER123", lock_dir=tmp_path)
    with lock1:
        with pytest.raises(DeviceLockedError):
            lock2.acquire()
    # After release, second acquire succeeds
    with lock2:
        assert lock2.lock_path.exists()
    assert not lock2.lock_path.exists()


def test_sanitize_host_relpath_windows_reserved_and_special_chars() -> None:
    p = sanitize_host_relpath("/sdcard/DCIM/CON/photo:1?.jpg")
    parts = p.parts
    assert parts[0] == "sdcard"
    assert parts[2].startswith("_CON")
    assert ":" not in parts[3] and "?" not in parts[3]


def test_no_silent_platform_tools_download() -> None:
    with pytest.raises(PermissionError):
        download_platform_tools(user_consented=False)


def test_doctor_and_cli_scan_with_fake_adb(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    adb = FakeAdbClient(tmp_path / "adb_cli")
    adb.add_device("CLI001", model="Galaxy_S24", android_version="15")
    adb.put_file("CLI001", "/sdcard/DCIM/Camera/hello world.jpg", b"abc" * 500, mtime=int(time.time()) - 500000)

    rep = run_doctor(adb_client=adb, archive_dir=tmp_path, probe_encoders=False)
    text = format_doctor_report(rep)
    assert "ADB" in text
    assert "Galaxy S24" in text

    rc = cli_main(["--db", str(tmp_path / "cli.db"), "scan", "--json"], adb=adb)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["serial"] == "CLI001"
    assert data["total_files"] == 1
    assert data["files"][0]["path"] == "/sdcard/DCIM/Camera/hello world.jpg"


def test_fake_adb_disconnect_and_unauthorized(tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb_err")
    adb.add_device("UNAUTH", state=DeviceConnectionState.UNAUTHORIZED)
    with pytest.raises(AdbUnauthorizedError):
        adb.shell("UNAUTH", "echo hi")
    with pytest.raises(AdbDisconnectedError):
        adb.shell("MISSING", "echo hi")


def test_subprocess_adb_ignores_disconnect_words_in_stdout(monkeypatch, tmp_path: Path) -> None:
    """Filenames like 'Closed_Open.png' in stdout with rc=1 must NOT trigger AdbDisconnectedError."""
    import subprocess as _sp

    from reclaim.core.adb import SubprocessAdbClient

    fake_bin = tmp_path / "adb"
    fake_bin.write_text("", encoding="utf-8")
    client = SubprocessAdbClient(adb_path=fake_bin)

    def _fake_run_stdout_closed(*args, **kwargs):
        return _sp.CompletedProcess(
            args=args[0],
            returncode=1,
            stdout="15803 1780831904 /sdcard/Pictures/Closed_Open.png\n",
            stderr="",
        )

    monkeypatch.setattr(_sp, "run", _fake_run_stdout_closed)
    res = client.shell("DEV1", "find /sdcard/", check=False)
    assert res.returncode == 1
    assert "Closed_Open.png" in res.stdout

    def _fake_run_real_disconnect(*args, **kwargs):
        return _sp.CompletedProcess(
            args=args[0],
            returncode=1,
            stdout="",
            stderr="adb.exe: error: closed\n",
        )

    monkeypatch.setattr(_sp, "run", _fake_run_real_disconnect)
    with pytest.raises(AdbDisconnectedError):
        client.shell("DEV1", "echo hi", check=False)


def test_safe_remote_delete_guards_refuse_unsafe_paths(tmp_path: Path) -> None:
    from reclaim.core.adb import (
        safe_remove_remote_staging_dir,
        safe_remove_remote_temp_file,
    )

    adb = FakeAdbClient(tmp_path / "adb_rm_guard")
    adb.add_device("G1")
    for bad_dir in ("", "/", "/sdcard", "/sdcard/DCIM", "/sdcard/DCIM/Camera", "/sdcard/.reclaim_tmp/.."):
        with pytest.raises(ValueError):
            safe_remove_remote_staging_dir(adb, "G1", bad_dir)
    for bad_file in ("", "/sdcard/DCIM/Camera/photo.jpg", "/sdcard/.reclaim_tmp", "/sdcard/.reclaim_tmp/../photo.jpg"):
        with pytest.raises(ValueError):
            safe_remove_remote_temp_file(adb, "G1", bad_file)
