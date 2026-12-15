# Architectural & Requirement Decisions

## 1. Product Name: Reclaim
- **Decision**: Product renamed from working name `MediaShrink` to **Reclaim**.
- **Impact**:
  - Python package and CLI command: `reclaim` (GUI entrypoint: `reclaim-gui`).
  - Device hidden staging folder: `/sdcard/.reclaim_tmp/` (and `<sd-root>/.reclaim_tmp/`), always containing `.nomedia`. Discovery also ignores legacy `.mediashrink_tmp/` if present.
  - Embedded processed marker (FR-26): `reclaim:v1`. Media probing also detects legacy `mediashrink:v1` markers to avoid reprocessing.
  - Windows installer filename: `Reclaim-Setup.exe`.

## 2. Headless Core Architecture
- **Decision**: `reclaim/core/` has zero Qt (`PySide6`) imports, enforced by an automated unit test (`test_core_has_zero_qt_imports`). Both CLI (`reclaim/cli/`) and GUI (`reclaim/gui/`) drive identical core pipelines.

## 3. HDR10 Static Metadata Passthrough (FR-27)
- **Decision**: Until GPU HDR10 mastering-display/MaxCLL side-data passthrough is explicitly validated on target GPU hardware (`V-9`), HDR10 videos carrying mastering-display or MaxCLL metadata automatically route to CPU `libx265` 10-bit (`yuv420p10le`) with explicit `master-display` and `max-cll` parameters. HLG videos may use NVENC/QSV 10-bit (`p010le`) with BT.2020/ARIB-STD-B67 signalling. Dolby Vision is always skipped.

## 4. External Binaries & Licensing (Section 14)
- **Decision**: `adb`, `ffmpeg`, `ffprobe`, and `exiftool` are always invoked via `subprocess` argument lists (`shell=False`) as separate executables rather than linked libraries. Bundled installer builds pin exact SHA-256 hashes in `reclaim/resources/tools.toml` and ship `packaging/THIRD_PARTY_NOTICES.md`.

## 5. Cloud Safety GUI Default Policy (User-Directed Deviation from Section 9.3)
- **Decision**: Per explicit user request after hands-on testing, the GUI Cloud Safety page defaults to **Replace directly on phone** (`CloudPolicy.ACCEPT_DUPLICATES`) with simplified plain-English descriptions for all three options, while preserving the mandatory confirmation checkbox when cloud sync apps are detected and keeping CLI defaults intact.

## 6. User-Directed UX Simplifications (PC Backup, 500 KB Photo Threshold, GPU Cap Removal)
- **Decision**: Per explicit user feedback after testing on a real device:
  - Default `min_photo_size_bytes` increased from 300 KB to **500 KB** (`512000` bytes) and exposed directly on the Quality page.
  - PC backup archive defaults to **Off** in the GUI (toggling it On reveals the PC backup folder picker) and the unused "auto-delete after N days" retention control was removed (keep a backup copy or don't).
  - Removed the Live GPU cap slider from the GUI Progress and Quality pages for simplicity (speed cap remains available in Advanced).
