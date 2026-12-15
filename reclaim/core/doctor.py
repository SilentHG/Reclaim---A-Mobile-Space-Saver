"""Diagnostics (`reclaim doctor` and GUI Diagnostics page, FR-6)."""

from __future__ import annotations

import platform
import subprocess
import sys
from pathlib import Path

from reclaim.core.adb import AdbClient, AdbError, SubprocessAdbClient
from reclaim.core.tools import default_archive_dir, disk_free_bytes, resolve_tool
from reclaim.core.types import DeviceConnectionState, DoctorCheck, DoctorReport


def _run_version_probe(exe: Path, args: list[str]) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [str(exe), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (proc.stdout or proc.stderr).strip()
        first_line = out.splitlines()[0] if out else ""
        return proc.returncode == 0, first_line
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def run_doctor(
    adb_client: AdbClient | None = None,
    archive_dir: Path | None = None,
    probe_encoders: bool = True,
) -> DoctorReport:
    """Check adb, ffmpeg/ffprobe, encoder availability, exiftool, disk space, and device access."""
    report = DoctorReport(
        platform_info=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python_version=sys.version.split()[0],
    )

    # 1. ADB check
    adb_res = resolve_tool("adb")
    if adb_client is not None:
        try:
            ver = adb_client.version()
            report.checks.append(
                DoctorCheck(name="ADB", ok=True, status="ok", detail=f"{ver} (injected client)")
            )
        except AdbError as exc:
            report.checks.append(
                DoctorCheck(name="ADB", ok=False, status="error", detail=str(exc))
            )
    elif adb_res.path and adb_res.checksum_ok is not False:
        ok, line = _run_version_probe(adb_res.path, ["version"])
        report.checks.append(
            DoctorCheck(
                name="ADB",
                ok=ok,
                status="ok" if ok else "error",
                detail=f"{line} ({adb_res.source}: {adb_res.path})",
                suggestion="" if ok else "Reinstall Android platform-tools.",
            )
        )
    else:
        report.checks.append(
            DoctorCheck(
                name="ADB",
                ok=False,
                status="error",
                detail=adb_res.error or "adb not found",
                suggestion="Install Android platform-tools or allow Reclaim to download them.",
            )
        )

    # 2. FFmpeg & FFprobe
    for tool_name, display in (("ffmpeg", "FFmpeg"), ("ffprobe", "FFprobe")):
        res = resolve_tool(tool_name)
        if res.path and res.checksum_ok is not False:
            ok, line = _run_version_probe(res.path, ["-version"])
            report.checks.append(
                DoctorCheck(
                    name=display,
                    ok=ok,
                    status="ok" if ok else "error",
                    detail=f"{line} ({res.source}: {res.path})",
                    suggestion="" if ok else f"Install a working {display} build.",
                )
            )
        else:
            report.checks.append(
                DoctorCheck(
                    name=display,
                    ok=False,
                    status="error",
                    detail=res.error or f"{tool_name} not found",
                    suggestion="Install FFmpeg (e.g. `winget install Gyan.FFmpeg` on Windows) so video compression works.",
                )
            )

    # 3. Hardware & CPU Encoder availability (if hw_detect is available)
    if probe_encoders:
        ffmpeg_res = resolve_tool("ffmpeg")
        if ffmpeg_res.path:
            try:
                from reclaim.core.hw_detect import probe_encoders as run_hw_probe

                hw = run_hw_probe(ffmpeg_res.path, use_cache=True)
                working_gpu = [e.encoder_name for e in hw.working_gpu_encoders]
                working_cpu = [e.encoder_name for e in hw.working_cpu_encoders]
                detail_parts = []
                if working_gpu:
                    detail_parts.append(f"GPU: {', '.join(working_gpu)}")
                else:
                    detail_parts.append("GPU: none available (will use CPU)")
                if working_cpu:
                    detail_parts.append(f"CPU: {', '.join(working_cpu)}")
                else:
                    detail_parts.append("CPU: none available!")
                ok = bool(working_cpu or working_gpu)
                report.checks.append(
                    DoctorCheck(
                        name="Video Encoders",
                        ok=ok,
                        status="ok" if ok else "error",
                        detail=" | ".join(detail_parts),
                        suggestion="" if ok else "Install an FFmpeg build that includes libx265/libx264.",
                    )
                )
            except ImportError:
                report.checks.append(
                    DoctorCheck(
                        name="Video Encoders",
                        ok=True,
                        status="warn",
                        detail="Hardware encoder probe module not yet initialized.",
                    )
                )
        else:
            report.checks.append(
                DoctorCheck(
                    name="Video Encoders",
                    ok=False,
                    status="warn",
                    detail="Skipped because FFmpeg is not installed.",
                )
            )

    # 4. ExifTool (recommended, falls back to Pillow/piexif)
    exif_res = resolve_tool("exiftool")
    if exif_res.path and exif_res.checksum_ok is not False:
        ok, line = _run_version_probe(exif_res.path, ["-ver"])
        report.checks.append(
            DoctorCheck(
                name="ExifTool",
                ok=ok,
                status="ok" if ok else "warn",
                detail=f"ExifTool {line} ({exif_res.source}: {exif_res.path})",
            )
        )
    else:
        report.checks.append(
            DoctorCheck(
                name="ExifTool",
                ok=False,
                status="warn",
                detail="exiftool not found (will fall back to Pillow/piexif for photo metadata).",
                suggestion="Install ExifTool (e.g. `winget install OliverBetz.ExifTool`) for richest XMP/EXIF preservation.",
            )
        )

    # 5. Host free disk space
    target_dir = archive_dir or default_archive_dir()
    try:
        free_b = disk_free_bytes(target_dir)
        free_gb = free_b / (1024**3)
        if free_gb < 1.0:
            status = "error"
            ok = False
            suggestion = "Free up at least several GB on the host drive or choose another archive drive."
        elif free_gb < 5.0:
            status = "warn"
            ok = True
            suggestion = "Host disk space is low; ensure enough room for archiving originals."
        else:
            status = "ok"
            ok = True
            suggestion = ""
        report.checks.append(
            DoctorCheck(
                name="Host Free Space",
                ok=ok,
                status=status,
                detail=f"{free_gb:.1f} GB free at {target_dir}",
                suggestion=suggestion,
            )
        )
    except OSError as exc:
        report.checks.append(
            DoctorCheck(
                name="Host Free Space",
                ok=False,
                status="error",
                detail=f"Cannot inspect disk space: {exc}",
            )
        )

    # 6. Connected devices
    client = adb_client
    if client is None and adb_res.path:
        try:
            client = SubprocessAdbClient(adb_res.path)
        except AdbError:
            client = None

    if client is not None:
        try:
            devs = client.list_devices(enrich=True)
            if not devs:
                report.checks.append(
                    DoctorCheck(
                        name="Device Access",
                        ok=True,
                        status="warn",
                        detail="No Android devices currently connected.",
                        suggestion="Connect your phone via USB with USB debugging enabled.",
                    )
                )
            else:
                ready = [d for d in devs if d.state == DeviceConnectionState.DEVICE]
                summary = "; ".join(f"{d.display_name} [{d.serial}] ({d.state.value})" for d in devs)
                report.checks.append(
                    DoctorCheck(
                        name="Device Access",
                        ok=bool(ready),
                        status="ok" if ready else "warn",
                        detail=summary,
                        suggestion="" if ready else "Unlock phone and tap 'Allow' on the USB debugging prompt.",
                    )
                )
        except AdbError as exc:
            report.checks.append(
                DoctorCheck(
                    name="Device Access",
                    ok=False,
                    status="warn",
                    detail=f"Could not query devices: {exc}",
                )
            )
    return report


def format_doctor_report(report: DoctorReport) -> str:
    """Format a DoctorReport for CLI output or 'Copy diagnostics'."""
    lines = [
        f"Reclaim Diagnostics — {report.platform_info} | Python {report.python_version}",
        "-" * 72,
    ]
    badge_map = {"ok": "[OK]  ", "warn": "[WARN]", "error": "[FAIL]"}
    for c in report.checks:
        lines.append(f"{badge_map.get(c.status, '[INFO]')} {c.name}: {c.detail}")
        if c.suggestion:
            lines.append(f"         -> {c.suggestion}")
    return "\n".join(lines)
