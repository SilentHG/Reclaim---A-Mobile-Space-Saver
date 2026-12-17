"""Reclaim CLI: doctor | scan | plan | run | restore | report | restore-device-state."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from reclaim import __version__
from reclaim.core.adb import AdbClient, AdbError, SubprocessAdbClient
from reclaim.core.archive import restore_run_originals
from reclaim.core.cloud_safety import (
    CloudPreflightError,
    detect_cloud_apps,
    get_google_photos_advice,
)
from reclaim.core.db import Database
from reclaim.core.device_scan import (
    detect_storage_roots,
    discover_media_files,
    find_quick_pick_shortcuts,
    get_remote_storage_space,
)
from reclaim.core.device_state import restore_device_state
from reclaim.core.doctor import format_doctor_report, run_doctor
from reclaim.core.pipeline import CompressionPipeline, ProgressSnapshot, recover_incomplete_work
from reclaim.core.profiles import SavingsEstimator, profile_from_preset
from reclaim.core.reporting import (
    build_run_report,
    configure_logging,
    export_cloud_duplicate_csv,
    export_report_csv,
    export_report_json,
    report_to_dict,
)
from reclaim.core.skip_rules import evaluate_pre_pull_skip
from reclaim.core.strings import format_skip_reason
from reclaim.core.types import CloudPolicy, DeviceConnectionState, DeviceInfo, EncoderMode


def _format_bytes(num: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(num)
    for unit in units:
        if abs(val) < 1024.0 or unit == units[-1]:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num} B"


def _select_device(adb: AdbClient, serial: str | None) -> DeviceInfo:
    devices = adb.list_devices(enrich=True)
    ready = [d for d in devices if d.state == DeviceConnectionState.DEVICE]
    if serial:
        for d in ready:
            if d.serial == serial:
                return d
        raise AdbError(f"Device '{serial}' not found or not authorized.")
    if not ready:
        if devices:
            states = ", ".join(f"{d.serial} ({d.state.value})" for d in devices)
            raise AdbError(f"No ready devices. Connected: {states}")
        raise AdbError("No Android devices connected.")
    if len(ready) > 1:
        serials = ", ".join(d.serial for d in ready)
        raise AdbError(f"Multiple devices connected ({serials}). Pass --serial <serial>.")
    return ready[0]


def _profile_from_args(args: argparse.Namespace):
    profile = profile_from_preset(getattr(args, "preset", "balanced"))
    if getattr(args, "encoder", None):
        profile.encoder_mode = EncoderMode(args.encoder)
    if getattr(args, "cloud_policy", None):
        profile.cloud_policy = CloudPolicy(args.cloud_policy)
    if getattr(args, "confirm_cloud_backup", False):
        profile.cloud_attestation_confirmed = True
    if getattr(args, "accept_cloud_duplicates", False):
        profile.accept_duplicates_confirmed = True
    if getattr(args, "settle_days", None) is not None:
        profile.settle_window_days = args.settle_days
    if getattr(args, "include_hdr", False):
        profile.include_hdr = True
    if getattr(args, "include_ultra_hdr", False):
        profile.include_ultra_hdr_photos = True
    if getattr(args, "allow_av1", False):
        profile.allow_av1 = True
        profile.video_codec = "av1"
    if getattr(args, "no_archive", False):
        profile.archive_originals = False
    if getattr(args, "export_dir", None):
        profile.export_dir = args.export_dir
    if getattr(args, "keep_awake", False):
        profile.keep_device_awake = True
    if getattr(args, "pause_network", False):
        profile.pause_network_during_run = True
    if getattr(args, "reprocess", False):
        profile.allow_reprocess = True
    return profile


def cmd_doctor(args: argparse.Namespace, adb: AdbClient | None = None) -> int:
    report = run_doctor(
        adb_client=adb,
        archive_dir=Path(args.archive_dir) if args.archive_dir else None,
        probe_encoders=not args.no_hw_probe,
    )
    if args.json:
        payload = {
            "platform": report.platform_info,
            "python": report.python_version,
            "ok": report.all_critical_ok,
            "checks": [
                {
                    "name": c.name,
                    "ok": c.ok,
                    "status": c.status,
                    "detail": c.detail,
                    "suggestion": c.suggestion,
                }
                for c in report.checks
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(format_doctor_report(report))
    return 0 if report.all_critical_ok else 1


def cmd_scan(args: argparse.Namespace, adb: AdbClient | None = None) -> int:
    client = adb or SubprocessAdbClient()
    dev = _select_device(client, args.serial)
    db = Database(args.db) if args.db else Database()
    try:
        db.upsert_device(dev)
        roots = [args.path] if args.path else detect_storage_roots(client, dev.serial)
        shortcuts = find_quick_pick_shortcuts(client, dev.serial, roots) if not args.path else []
        space = get_remote_storage_space(client, dev.serial, roots[0]) if roots else None
        cloud_apps = detect_cloud_apps(client, dev.serial)
        processed_paths = db.get_processed_paths(dev.serial)

        all_files = []
        for r in roots:
            all_files.extend(
                discover_media_files(client, dev.serial, r, recursive=not args.no_recursive)
            )
        for f in all_files:
            if f.path in processed_paths:
                f.already_processed = True

        total_bytes = sum(f.size for f in all_files)
        if args.json:
            print(
                json.dumps(
                    {
                        "serial": dev.serial,
                        "model": dev.model,
                        "android_version": dev.android_version,
                        "roots": roots,
                        "shortcuts": [{"label": s.shortcut_label, "path": s.path} for s in shortcuts],
                        "cloud_apps": [
                            {"name": a.name, "package": a.package, "behaviour": a.display_behaviour}
                            for a in cloud_apps
                        ],
                        "free_bytes": space[1] if space else None,
                        "total_files": len(all_files),
                        "total_bytes": total_bytes,
                        "files": [
                            {
                                "path": f.path,
                                "size": f.size,
                                "mtime": f.mtime,
                                "media_type": f.media_type.value,
                                "already_processed": f.already_processed,
                            }
                            for f in all_files
                        ],
                    },
                    indent=2,
                )
            )
        else:
            print(f"Device: {dev.display_name} [{dev.serial}]")
            if space:
                print(f"Storage: {_format_bytes(space[1])} free / {_format_bytes(space[0])} total")
            if cloud_apps:
                print("Detected cloud sync apps: " + ", ".join(a.name for a in cloud_apps))
                advice = get_google_photos_advice(cloud_apps)
                if advice:
                    print(f"Note: {advice}")
            if shortcuts:
                print("Quick picks: " + ", ".join(f"{s.shortcut_label} ({s.path})" for s in shortcuts))
            print(f"Found {len(all_files)} media files ({_format_bytes(total_bytes)}):")
            for f in all_files[: args.limit]:
                badge = " [already processed]" if f.already_processed else ""
                print(f"  [{f.media_type.value:5}] {_format_bytes(f.size):>10}  {f.path}{badge}")
            if len(all_files) > args.limit:
                print(f"  ... and {len(all_files) - args.limit} more files (pass --limit or --json).")
        return 0
    finally:
        db.close()


def cmd_plan(args: argparse.Namespace, adb: AdbClient | None = None) -> int:
    """Preview skip rules, cloud checks, and estimated savings without modifying the phone."""
    client = adb or SubprocessAdbClient()
    dev = _select_device(client, args.serial)
    profile = _profile_from_args(args)
    db = Database(args.db) if args.db else Database()
    try:
        roots = args.folders or detect_storage_roots(client, dev.serial)
        files = []
        for r in roots:
            files.extend(discover_media_files(client, dev.serial, r))
        cloud_apps = detect_cloud_apps(client, dev.serial)

        will_process = []
        will_skip = []
        for f in files:
            already = db.is_already_processed(dev.serial, f.path, f.size, f.mtime)
            reason = evaluate_pre_pull_skip(f, profile, already_in_db=already)
            if reason:
                will_skip.append((f, reason.value))
            else:
                will_process.append(f)

        est = SavingsEstimator.from_profile(profile).estimate_files(will_process)
        if args.json:
            print(
                json.dumps(
                    {
                        "serial": dev.serial,
                        "preset": profile.preset_id,
                        "cloud_policy": profile.cloud_policy.value,
                        "cloud_apps_detected": [a.name for a in cloud_apps],
                        "selected_count": len(will_process),
                        "skipped_count": len(will_skip),
                        "input_bytes": est.total_input_bytes,
                        "estimated_saved_bytes": est.estimated_saved_bytes,
                        "estimated_saved_low_bytes": est.estimated_saved_low_bytes,
                        "estimated_saved_high_bytes": est.estimated_saved_high_bytes,
                        "estimated_seconds": round(est.estimated_seconds, 1),
                    },
                    indent=2,
                )
            )
        else:
            print(f"Reclaim Plan — {dev.display_name} | Preset: {profile.preset_id}")
            if cloud_apps:
                print("Cloud apps detected: " + ", ".join(f"{a.name} ({a.display_behaviour})" for a in cloud_apps))
            print(f"Will process: {len(will_process)} files ({_format_bytes(est.total_input_bytes)})")
            print(f"Pre-skipped:  {len(will_skip)} files")
            print(
                f"Estimated savings (estimate): {_format_bytes(est.estimated_saved_low_bytes)} – "
                f"{_format_bytes(est.estimated_saved_high_bytes)}"
            )
            for f, r in will_skip[:10]:
                print(f"  skip: {f.path} ({format_skip_reason(r)})")
        return 0
    finally:
        db.close()


def cmd_run(args: argparse.Namespace, adb: AdbClient | None = None) -> int:
    configure_logging()
    client = adb or SubprocessAdbClient()
    dev = _select_device(client, args.serial)
    profile = _profile_from_args(args)
    db = Database(args.db) if args.db else Database()
    try:
        # Recover any incomplete previous run before starting (Section 7.4)
        rec = recover_incomplete_work(client, db, dev.serial)
        if rec.resolved_done or rec.reset_to_retry or rec.orphans_cleaned:
            print(
                f"Recovered previous state: {len(rec.resolved_done)} resolved done, "
                f"{len(rec.reset_to_retry)} reset, {len(rec.orphans_cleaned)} staging dirs cleaned."
            )

        roots = args.folders or detect_storage_roots(client, dev.serial)
        files = []
        for r in roots:
            files.extend(discover_media_files(client, dev.serial, r))

        def _on_prog(snap: ProgressSnapshot) -> None:
            if not args.quiet:
                print(
                    f"\r[{snap.overall_percent:5.1f}%] {snap.done_files}/{snap.total_files} done "
                    f"(skip:{snap.skipped_files} fail:{snap.failed_files}) | "
                    f"{snap.current_stage}: {snap.current_file_name[:32]}",
                    end="",
                    flush=True,
                )

        pipe = CompressionPipeline(
            client,
            db,
            dev,
            profile,
            archive_root=Path(args.archive_dir) if args.archive_dir else None,
            progress_cb=_on_prog,
        )
        result = pipe.run(files, dry_run=args.dry_run)
        if not args.quiet:
            print()

        print(
            f"Run {result.run_id} ({result.status}): "
            f"{result.done_files} processed, {result.skipped_files} skipped, {result.failed_files} failed | "
            f"Saved {_format_bytes(result.bytes_saved)}"
        )
        if result.archive_root:
            print(f"Archive: {result.archive_root}")

        if args.report_csv or args.report_json or args.cloud_csv:
            rep = build_run_report(db, result.run_id)
            if args.report_csv:
                export_report_csv(rep, Path(args.report_csv))
            if args.report_json:
                export_report_json(rep, Path(args.report_json))
            if args.cloud_csv:
                export_cloud_duplicate_csv(rep, Path(args.cloud_csv))

        return 0 if result.failed_files == 0 else 1
    finally:
        db.close()


def cmd_restore(args: argparse.Namespace, adb: AdbClient | None = None) -> int:
    client = adb or SubprocessAdbClient()
    dev = _select_device(client, args.serial)
    db = Database(args.db) if args.db else Database()
    try:
        selected = set(args.files) if args.files else None
        rep = restore_run_originals(client, db, dev.serial, args.run_id, selected_paths=selected)
        print(f"Restored {len(rep.restored)} files, failed {len(rep.failed)}.")
        for path, err in rep.failed:
            print(f"  FAILED {path}: {err}", file=sys.stderr)
        return 0 if not rep.failed else 1
    finally:
        db.close()


def cmd_report(args: argparse.Namespace, adb: AdbClient | None = None) -> int:
    db = Database(args.db) if args.db else Database()
    try:
        run_id = args.run_id
        if not run_id:
            runs = db.list_runs(limit=1)
            if not runs:
                print("No runs recorded yet.")
                return 1
            run_id = runs[0]["run_id"]
        rep = build_run_report(db, run_id)
        if args.csv:
            export_report_csv(rep, Path(args.csv))
            print(f"Wrote CSV report to {args.csv}")
        if args.cloud_csv:
            export_cloud_duplicate_csv(rep, Path(args.cloud_csv))
            print(f"Wrote cloud duplicate CSV to {args.cloud_csv}")
        if args.json_out:
            export_report_json(rep, Path(args.json_out))
            print(f"Wrote JSON report to {args.json_out}")
        if args.json:
            print(json.dumps(report_to_dict(rep), indent=2))
        elif not (args.csv or args.cloud_csv or args.json_out):
            print(
                f"Run {rep.run_id} ({rep.status}) on {rep.device_serial} | mode={rep.mode} | "
                f"processed={len(rep.done_files)}, skipped={len(rep.skipped_files)}, failed={len(rep.failed_files)} | "
                f"saved={_format_bytes(rep.bytes_saved_total)}"
            )
            if rep.archive_root:
                print(f"Archive: {rep.archive_root}")
        return 0
    finally:
        db.close()


def cmd_restore_device_state(args: argparse.Namespace, adb: AdbClient | None = None) -> int:
    client = adb or SubprocessAdbClient()
    dev = _select_device(client, args.serial)
    db = Database(args.db) if args.db else Database()
    try:
        restored = restore_device_state(client, db, dev.serial)
        if restored:
            print(f"Restored device settings on {dev.serial}: {', '.join(restored)}")
        else:
            print(f"No unrestored device settings pending for {dev.serial}.")
        return 0
    finally:
        db.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reclaim",
        description="Reclaim: Safe, resumable Android photo & video compression tool.",
    )
    parser.add_argument("--version", action="version", version=f"Reclaim {__version__}")
    parser.add_argument("--db", default=None, help="Path to SQLite database.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check ADB, FFmpeg, GPU encoders, ExifTool, disk space, and device.")
    p_doc.add_argument("--archive-dir", default=None)
    p_doc.add_argument("--no-hw-probe", action="store_true")
    p_doc.add_argument("--json", action="store_true")

    p_scan = sub.add_parser("scan", help="List storage roots, cloud apps, and media files on a phone.")
    p_scan.add_argument("-s", "--serial", default=None)
    p_scan.add_argument("--path", default=None)
    p_scan.add_argument("--no-recursive", action="store_true")
    p_scan.add_argument("--limit", type=int, default=50)
    p_scan.add_argument("--json", action="store_true")

    for name, help_text in (
        ("plan", "Estimate savings and preview skip rules without modifying the phone."),
        ("run", "Compress selected folders on the phone with full verification and archive."),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("-s", "--serial", default=None)
        p.add_argument("--folders", nargs="*", default=None, help="Remote folders to include.")
        p.add_argument("--preset", choices=["light", "balanced", "aggressive"], default="balanced")
        p.add_argument("--encoder", choices=["auto", "gpu", "cpu"], default="auto")
        p.add_argument(
            "--cloud-policy",
            choices=["backup_first", "export_only", "accept_duplicates"],
            default="backup_first",
        )
        p.add_argument("--confirm-cloud-backup", action="store_true")
        p.add_argument("--accept-cloud-duplicates", action="store_true")
        p.add_argument("--settle-days", type=int, default=None)
        p.add_argument("--include-hdr", action="store_true")
        p.add_argument(
            "--include-ultra-hdr",
            action="store_true",
            help="Include Ultra HDR / gain-map photos (converts to standard SDR; gain map removed).",
        )
        p.add_argument("--allow-av1", action="store_true")
        p.add_argument("--reprocess", action="store_true", help="Allow re-compressing files already processed by Reclaim.")
        if name == "plan":
            p.add_argument("--json", action="store_true")
        else:
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--archive-dir", default=None)
            p.add_argument("--no-archive", action="store_true")
            p.add_argument("--export-dir", default=None)
            p.add_argument("--keep-awake", action="store_true")
            p.add_argument("--pause-network", action="store_true")
            p.add_argument("--report-csv", default=None)
            p.add_argument("--report-json", default=None)
            p.add_argument("--cloud-csv", default=None)
            p.add_argument("--quiet", action="store_true")

    p_res = sub.add_parser("restore", help="Push archived originals back to the phone.")
    p_res.add_argument("run_id", help="Run ID to restore.")
    p_res.add_argument("-s", "--serial", default=None)
    p_res.add_argument("--files", nargs="*", default=None, help="Optional subset of remote paths.")

    p_rep = sub.add_parser("report", help="Show or export the end-of-run report.")
    p_rep.add_argument("run_id", nargs="?", default=None)
    p_rep.add_argument("--json", action="store_true")
    p_rep.add_argument("--json-out", default=None)
    p_rep.add_argument("--csv", default=None)
    p_rep.add_argument("--cloud-csv", default=None)

    p_rds = sub.add_parser("restore-device-state", help="Restore phone stay-awake / network settings after a crash.")
    p_rds.add_argument("-s", "--serial", default=None)

    return parser


def main(argv: list[str] | None = None, adb: AdbClient | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            return cmd_doctor(args, adb=adb)
        if args.command == "scan":
            return cmd_scan(args, adb=adb)
        if args.command == "plan":
            return cmd_plan(args, adb=adb)
        if args.command == "run":
            return cmd_run(args, adb=adb)
        if args.command == "restore":
            return cmd_restore(args, adb=adb)
        if args.command == "report":
            return cmd_report(args, adb=adb)
        if args.command == "restore-device-state":
            return cmd_restore_device_state(args, adb=adb)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except (AdbError, CloudPreflightError, KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
