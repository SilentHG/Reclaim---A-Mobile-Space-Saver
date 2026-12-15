# Changelog

All notable changes to **Reclaim** are documented in this file.

## [0.1.0] — 2026-12-16

### Phase 1 — Device Layer & CLI Scan
- Implemented subprocess ADB wrapper (`reclaim/core/adb.py`) with strict `-s <serial>`, `shlex.quote` path quoting, disconnect/unauthorized detection, retries, timeouts, and per-serial `DeviceLock`.
- Implemented storage discovery & lazy folder tree (`reclaim/core/device_scan.py`) supporting internal storage, SD cards (`/storage/<id>`), quick-pick shortcuts, safe `stat -c '%s %Y %n'` parsing for tricky filenames, tri-state rule+exception selection, filters, and bulk actions.
- Implemented SQLite persistence (`reclaim/core/db.py`) in WAL mode with schema migrations (`devices`, `runs`, `files`, `events`, `device_state`).
- Implemented `reclaim doctor` and `reclaim scan` plus in-process `FakeAdbClient` and Phase 1 tests.

### Phase 2 — Compression Engine
- Loaded presets (`Light`, `Balanced`, `Aggressive`) from `reclaim/resources/presets.toml` with safe defaults (HDR & AV1 off) and dynamic `SavingsEstimator`.
- Implemented comprehensive media probing (`reclaim/core/media_probe.py`) for video (`ffprobe`) and photos (EXIF/XMP/ICC, Motion Photo, Ultra HDR/gain-map, MPF/depth, trailing JPEG data, 360° panorama, processed marker detection).
- Implemented all FR-23 skip rules (`reclaim/core/skip_rules.py`).
- Implemented per-encoder argument builders (`reclaim/core/encoders/`) for NVIDIA NVENC, Intel QSV, AMD AMF, Linux VAAPI, CPU `libx265`/`libx264`/`libsvtav1`, and photo encoders (JPEG/HEIC/PNG/WebP with `exiftool` + Pillow/piexif fallback).
- Implemented live hardware probing with caching (`reclaim/core/hw_detect.py`), automatic GPU->CPU single-file fallback (`reclaim/core/video_encode.py`), resource limits & NVML/Windows/Linux GPU duty-cycle cap + job objects (`reclaim/core/resource_limiter.py`), and local verification chain including SSIM (`reclaim/core/verify.py`).

### Phase 3 — Safe Replacement Pipeline
- Implemented original archiving with SHA-256 verification, retention pruning, and verified restore (`reclaim/core/archive.py`).
- Implemented crash-safe phone device-state recording and restore (`reclaim/core/device_state.py`).
- Implemented staged overlapping pipeline (`reclaim/core/pipeline.py`) with hidden `.reclaim_tmp/` + `.nomedia`, remote hash verification (`sha256sum`/`sha1sum`/`md5sum`), mid-run file-change guard, mtime preservation, MediaStore rescan, disconnect auto-resume, crash recovery, and full 12-stage fault-injection test suite.

### Phase 4 — Cloud Safety & Reporting
- Implemented Section 9 cloud app detection (`pm list packages` against `cloud_apps.toml`), Google Photos "Free up space" advice panel, non-bypassable pre-flight enforcement, Export-only mode, and CSV/JSON/C7 cloud duplicate reports (`reclaim/core/cloud_safety.py`, `reclaim/core/reporting.py`).
- Completed full CLI: `doctor`, `scan`, `plan`, `run`, `restore`, `report`, `restore-device-state`.

### Phase 5 — PySide6 Desktop GUI
- Implemented full 7-step wizard + Diagnostics page with persistent sidebar and Basic/Advanced header switch (`reclaim/gui/`).
- Implemented virtualized `MediaFileTableModel` validated at 50,000+ rows, lazy thumbnail caching, live CPU/GPU load sparkline, live GPU/speed cap controls, "Test on one file" before/after dialog, illustrated USB help dialog, and About/Licences dialog.

### Phase 6 — Hardening, Packaging & Validation
- Added PyInstaller spec, Inno Setup script (`Reclaim-Setup.exe`), tool checksum pinning script, third-party notices, user & troubleshooting guides, real-device validation script (`scripts/validate_device.py`), and offline corpus preset tuning script (`scripts/tune_presets.py`).
- **Live hardware & Android 13 validation fixes** (Realme RMX3363 + NVIDIA RTX 4060 + FFmpeg 9.1 + ExifTool 13.68):
  - Added ADB `authorizing` connection state handling (`types.py`, `strings.py`).
  - Excluded Android 11+ MediaStore trash/pending hidden files (`.trashed-*`, `.pending-*`, dotfiles) during discovery (`device_scan.py`).
  - Fixed `libx265` failure on 16+ thread CPUs (`X265_MAX_FRAME_THREADS` limit) by controlling thread budget via `pools=` and capping `frame-threads=` (`cpu_x265.py`).
  - Fixed `-vf scale` aspect-ratio squashing on 90°/270° Display Matrix portrait videos by computing target dimensions from post-rotation display dimensions (`encoders/base.py`).
- **UX, WhatsApp discovery, Pause & Performance overhaul**:
  - Added modern adaptive light/dark UI stylesheet (`gui/theme.py`), clear PC vs phone storage explanations, and auto-detected PC spec display.
  - Fixed weird file selection: clicking shortcuts/folders browses without auto-selecting all files; removed conflicting `ItemIsAutoTristate`; added explicit `Select all shown` / `Unselect shown` / `Clear all` controls; fixed Android `/sdcard` symlink folder expansion.
  - Added automatic WhatsApp Images, WhatsApp Videos (including WhatsApp multi-account `accounts/<id>/Media`), WhatsApp Business, and Telegram quick-pick shortcuts.
  - Simplified Cloud Safety page English and set **Replace directly on phone** as default.
  - Fixed Pause to halt pulling, encoding, and pushing immediately across all worker threads.
  - Optimized photo throughput ~6× per photo via persistent `exiftool -stay_open` pool (`exiftool_pool.py`), C-accelerated Pillow SSIM (`verify.py`), cached phone staging/free-space checks, dynamic PC-spec-scaled photo workers, batched remote verify/replace/rescan `adb shell` calls, concurrent pull/push workers, and tight-storage-first ordering (`pipeline.py`).
  - Simplified PC backup on Step 4 (checkbox first, disabled by default, enables PC folder picker when checked; removed unused N-day retention setting).
  - Raised default photo minimum skip size to 500 KB and exposed it directly on Step 3 Quality page; removed Live GPU cap controls from UI.
  - Locked wizard sidebar navigation while a compression run is active; added double-click and multi-row Space-bar selection toggling and active shortcut highlighting.
