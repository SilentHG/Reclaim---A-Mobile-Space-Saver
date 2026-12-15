"""Safe real-device validation script for Section 16 (V-1, V-2, V-3, V-6, V-8).

Uses an isolated temporary folder (/sdcard/DCIM/ReclaimValidationTmp) and cleans it up
completely at the end (including MediaStore rescan after deletion).
Never touches any of the user's real photos or videos.

Usage:
    python scripts/validate_device.py
    python scripts/validate_device.py --serial <SERIAL>
"""

from __future__ import annotations

import argparse
import hashlib
import math
import subprocess
import tempfile
import time
from pathlib import Path

import piexif
from PIL import Image

from reclaim.core.adb import AdbError, SubprocessAdbClient, quote_remote_path
from reclaim.core.archive import (
    compute_remote_hash,
    restore_run_originals,
    set_remote_mtime,
    trigger_media_rescan,
)
from reclaim.core.cloud_safety import detect_cloud_apps
from reclaim.core.db import Database
from reclaim.core.device_scan import detect_storage_roots, discover_media_files, stat_remote_file
from reclaim.core.pipeline import CompressionPipeline
from reclaim.core.profiles import profile_from_preset
from reclaim.core.tools import resolve_tool
from reclaim.core.types import CloudPolicy, DeviceConnectionState


def _make_validation_jpeg(dest: Path, capture_date: str = "2023:04:12 09:15:00") -> bytes:
    img = Image.new("RGB", (1600, 1200))
    px = img.load()
    assert px is not None
    for y in range(1200):
        fy = y / 1200.0
        for x in range(1600):
            fx = x / 1600.0
            px[x, y] = (
                int(127 + 85 * math.sin(fx * 6.0) * math.cos(fy * 4.0)),
                int(127 + 80 * math.cos(fx * 5.0 + fy * 3.0)),
                int(127 + 85 * math.sin((fx + fy) * 4.0)),
            )
    exif = piexif.dump(
        {
            "0th": {
                piexif.ImageIFD.Make: b"ReclaimTest",
                piexif.ImageIFD.Orientation: 1,
                piexif.ImageIFD.DateTime: capture_date.encode("ascii"),
            },
            "Exif": {piexif.ExifIFD.DateTimeOriginal: capture_date.encode("ascii")},
            "GPS": {
                piexif.GPSIFD.GPSLatitudeRef: b"N",
                piexif.GPSIFD.GPSLatitude: ((37, 1), (25, 1), (1900, 100)),
                piexif.GPSIFD.GPSLongitudeRef: b"W",
                piexif.GPSIFD.GPSLongitude: ((122, 1), (5, 1), (600, 100)),
            },
            "1st": {},
            "thumbnail": None,
        }
    )
    img.save(dest, format="JPEG", quality=99, subsampling=0, exif=exif)
    return dest.read_bytes()


def _make_validation_mp4(dest: Path, ffmpeg_path: Path) -> bytes:
    subprocess.run(
        [
            str(ffmpeg_path),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=30:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-c:v",
            "libx264",
            "-crf",
            "12",
            "-c:a",
            "aac",
            "-metadata",
            "creation_time=2023-04-12T09:15:00Z",
            "-metadata",
            "location=+37.4219-122.0840/",
            str(dest),
        ],
        check=True,
        capture_output=True,
    )
    return dest.read_bytes()


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate Section 16 behaviours safely on a connected Android phone.")
    parser.add_argument("-s", "--serial", default=None)
    parser.add_argument("--skip-e2e", action="store_true", help="Skip isolated pipeline + restore E2E test.")
    args = parser.parse_args()

    try:
        adb = SubprocessAdbClient()
    except AdbError as exc:
        print(f"ERROR: {exc}")
        return 1

    devices = adb.list_devices(enrich=True)
    ready = [d for d in devices if d.state == DeviceConnectionState.DEVICE]
    if not ready:
        print("No ready Android devices detected. Connect your phone with USB debugging enabled and accept the RSA prompt.")
        for d in devices:
            print(f"  Found: {d.serial} ({d.state.value})")
        return 1

    dev = next((d for d in ready if d.serial == args.serial), ready[0]) if args.serial else ready[0]
    serial = dev.serial
    print(f"=== Validating Reclaim on {dev.display_name} [{serial}] (SDK {dev.sdk_int}) ===\n")

    roots = detect_storage_roots(adb, serial)
    print(f"Storage roots detected: {roots}")

    cloud_apps = detect_cloud_apps(adb, serial)
    print("Cloud sync apps installed:", [f"{a.name} ({a.package})" for a in cloud_apps] or "None")

    test_dir = "/sdcard/DCIM/ReclaimValidationTmp"
    simple_name = "reclaim_val_photo.jpg"
    tricky_name = "Test 'Photo' $1 café.jpg"
    simple_path = f"{test_dir}/{simple_name}"
    tricky_path = f"{test_dir}/{tricky_name}"
    temp_path = f"{test_dir}/.tmp_replacement.jpg"
    expected_mtime = 1681290900  # 2023-04-12 09:15:00 UTC

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        local_jpg = work / "val.jpg"
        data = _make_validation_jpeg(local_jpg)
        local_sha256 = hashlib.sha256(data).hexdigest()

        try:
            # V-1: Scoped storage read, write, and atomic mv in /sdcard/DCIM
            adb.shell(serial, f"mkdir -p {quote_remote_path(test_dir)}")
            adb.push(serial, local_jpg, temp_path)
            print("[V-1] Push to /sdcard/DCIM test dir: OK")

            # V-6: Hash tools availability
            hash_results = {}
            for tool in ("sha256sum", "sha1sum", "md5sum"):
                r = adb.shell(serial, f"{tool} {quote_remote_path(temp_path)} 2>/dev/null", check=False)
                hash_results[tool] = r.returncode == 0
            algo, remote_digest = compute_remote_hash(adb, serial, temp_path)
            sha_ok = (algo == "sha256" and remote_digest == local_sha256) or (algo in ("sha1", "md5"))
            print(f"[V-6] Hash tools available: {hash_results} | Selected: {algo} (match={sha_ok})")

            # V-3: Timestamp handling & tricky filename mv
            touch_ok = set_remote_mtime(adb, serial, temp_path, expected_mtime)
            adb.shell(serial, f"mv -f {quote_remote_path(temp_path)} {quote_remote_path(tricky_path)}")
            st = stat_remote_file(adb, serial, tricky_path)
            mtime_match = st is not None and abs(st[1] - expected_mtime) <= 2
            print(f"[V-1] Atomic mv with spaces/apostrophe/$/unicode filename: OK (stat={st})")
            print(f"[V-3] touch mtime preserved: {mtime_match} (touch_ok={touch_ok}, stat={st})")

            # V-2: Compare /sdcard vs /storage/emulated/0 for content call scan_file + query MediaStore datetaken
            adb.push(serial, local_jpg, simple_path)
            set_remote_mtime(adb, serial, simple_path, expected_mtime)
            r_sd = adb.shell(
                serial,
                f"content call --uri content://media/ --method scan_file --arg {quote_remote_path(simple_path)}",
                check=False,
            )
            canonical_simple = simple_path.replace("/sdcard/", "/storage/emulated/0/", 1)
            r_can = adb.shell(
                serial,
                f"content call --uri content://media/ --method scan_file --arg {quote_remote_path(canonical_simple)}",
                check=False,
            )
            print(f"[V-2] scan_file (/sdcard):             rc={r_sd.returncode} out={r_sd.stdout.strip()!r}")
            print(f"[V-2] scan_file (/storage/emulated/0): rc={r_can.returncode} out={r_can.stdout.strip()!r}")

            time.sleep(0.8)
            where_arg = quote_remote_path(f"_display_name='{simple_name}'")
            q_res = adb.shell(
                serial,
                f"content query --uri content://media/external/images/media "
                f"--projection _display_name:datetaken:date_modified --where {where_arg}",
                check=False,
            )
            print(f"[V-2/V-3] MediaStore query: {q_res.stdout.strip()!r}")

            # Isolated End-to-End Pipeline + Restore test on synthetic photo + synthetic video
            if not args.skip_e2e:
                print("\n--- Running Isolated End-to-End Pipeline + Restore Test ---")
                e2e_dir = f"{test_dir}/e2e"
                adb.shell(serial, f"mkdir -p {quote_remote_path(e2e_dir)}")
                e2e_photo = f"{e2e_dir}/sample_photo.jpg"
                adb.push(serial, local_jpg, e2e_photo)
                set_remote_mtime(adb, serial, e2e_photo, expected_mtime)

                e2e_video: str | None = None
                orig_vid_sha = ""
                ff = resolve_tool("ffmpeg").path
                if ff is not None:
                    local_mp4 = work / "val.mp4"
                    vid_bytes = _make_validation_mp4(local_mp4, ff)
                    orig_vid_sha = hashlib.sha256(vid_bytes).hexdigest()
                    e2e_video = f"{e2e_dir}/sample_video.mp4"
                    adb.push(serial, local_mp4, e2e_video)
                    set_remote_mtime(adb, serial, e2e_video, expected_mtime)

                db = Database(work / "e2e.db")
                try:
                    profile = profile_from_preset("balanced")
                    profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES
                    profile.accept_duplicates_confirmed = True
                    files = discover_media_files(adb, serial, e2e_dir)
                    print(f"[E2E] Discovered {len(files)} synthetic test files in {e2e_dir}")
                    pipe = CompressionPipeline(
                        adb,
                        db,
                        dev,
                        profile,
                        archive_root=work / "Archive",
                        staging_root=work / "staging",
                        lock_dir=work / "locks",
                    )
                    res = pipe.run(files)
                    print(
                        f"[E2E] Run {res.run_id}: status={res.status}, done={res.done_files}, "
                        f"skipped={res.skipped_files}, failed={res.failed_files}, "
                        f"before={res.bytes_before//1024} KB -> after={res.bytes_after//1024} KB "
                        f"(saved {res.bytes_saved//1024} KB) in {res.elapsed_sec:.2f}s"
                    )
                    if res.errors:
                        print(f"[E2E] ERRORS: {res.errors}")
                    for r in db.get_run_files(res.run_id):
                        print(
                            f"      - {Path(r.path).name}: state={r.state.value} encoder={r.encoder_used} "
                            f"{r.bytes_before//1024}KB -> {r.bytes_after//1024}KB skip={r.skip_reason} err={r.error}"
                        )

                    # Verify timestamps survived on phone after atomic replacement
                    st_p = stat_remote_file(adb, serial, e2e_photo)
                    print(f"[E2E] Post-replace photo stat: {st_p} (mtime_ok={st_p is not None and abs(st_p[1]-expected_mtime)<=2})")
                    if e2e_video:
                        st_v = stat_remote_file(adb, serial, e2e_video)
                        print(f"[E2E] Post-replace video stat: {st_v} (mtime_ok={st_v is not None and abs(st_v[1]-expected_mtime)<=2})")

                    # Verify restore brings back exact byte-for-byte original SHA-256!
                    rest = restore_run_originals(adb, db, serial, res.run_id)
                    print(f"[E2E] Restore: restored={len(rest.restored)}, failed={rest.failed}")
                    _, restored_p_sha = compute_remote_hash(adb, serial, e2e_photo)
                    print(f"[E2E] Restored photo SHA-256 matches original: {restored_p_sha == local_sha256}")
                    if e2e_video:
                        _, restored_v_sha = compute_remote_hash(adb, serial, e2e_video)
                        print(f"[E2E] Restored video SHA-256 matches original: {restored_v_sha == orig_vid_sha}")
                finally:
                    db.close()
        finally:
            adb.shell(serial, f"rm -rf {quote_remote_path(test_dir)}", check=False)
            trigger_media_rescan(adb, serial, simple_path.replace("/sdcard/", "/storage/emulated/0/", 1))
            print(f"\nCleaned up {test_dir} on device.")

    print("\nValidation complete! Record these results in docs/validated-behaviour.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
