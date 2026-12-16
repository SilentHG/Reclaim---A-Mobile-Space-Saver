# Reclaim

**Free up gigabytes on your Android phone safely — without losing your memories, timestamps, or folder layout.**

Reclaim is a free, open-source, **100% offline** desktop application (GUI + CLI) that connects to your Android phone over USB (ADB), compresses selected photos and videos on your computer using hardware GPU acceleration (NVIDIA NVENC, Intel QSV, AMD AMF, VAAPI) or CPU (`libx265`/`libx264`/SVT-AV1), verifies every compressed file, and atomically replaces the originals in place with the exact same filenames, folders, metadata, and capture dates.

> **The Inviolable Safety Rule:** An original file on your phone is **never** modified or deleted until its compressed replacement has been fully decoded and verified locally (dimensions, duration, streams, EXIF/video metadata, and SSIM quality check), pushed to a hidden `.reclaim_tmp/` staging folder (with `.nomedia`) on the same storage volume, and verified by exact byte size and SHA-256 hash on the phone itself.

---

## Download & Install

Download the latest pre-built release for your OS from the **[Releases](https://github.com/SilentHG/Reclaim---A-Mobile-Space-Saver/releases)** page (or build locally — see [Building from Source](#building-from-source)):

| Platform | Release Archive | Bundled Tools & Extra Requirements |
|---|---|---|
| **Windows 10/11 (x64)** | `Reclaim-v0.1.0-windows-x64.zip` | **All-in-one — nothing else to install.** Bundles `Reclaim.exe`, Python, Qt, `adb`, `ffmpeg`, `ffprobe`, and `exiftool`. |
| **Linux (x64)** | `Reclaim-v0.1.0-linux-x64.tar.gz` | **All-in-one.** Bundles `Reclaim`, Python, Qt, `adb`, static `ffmpeg`/`ffprobe`, and `exiftool` *(uses system `perl`, preinstalled on most distros)*. |
| **macOS (Apple Silicon)** | `Reclaim-v0.1.0-macos.zip` | Bundles `Reclaim`, `adb`, and `exiftool`. **Requires FFmpeg** for video compression: run `brew install ffmpeg` once. |
| **Windows Installer** | `Reclaim-Setup.exe` *(via Inno Setup)* | Optional standard installer wrapping the Windows bundle (`packaging/reclaim.iss`). |

#### Quick Start — Windows (Portable ZIP)
1. Download and extract **`Reclaim-v0.1.0-windows-x64.zip`** to any folder (e.g. `C:\Tools\Reclaim`).
2. Double-click **`Reclaim.exe`** — no extra software required.
3. Plug in your Android phone with a data-capable USB cable:
   - Open **Settings → About phone → tap Build number 7 times** to enable Developer options.
   - Open **Settings → System → Developer options → turn on USB debugging**.
   - Swipe down the USB notification on your phone and pick **File transfer**.
   - Unlock your phone and tap **Allow** on the *"Allow USB debugging?"* popup.
4. Pick folders (Camera, WhatsApp Images/Videos, Screenshots, etc.), choose a quality preset (**Balanced** recommended), and click **Start Compression**.

#### Quick Start — Linux (x64)
1. Download and extract:
   ```bash
   tar -xzf Reclaim-v0.1.0-linux-x64.tar.gz
   ./Reclaim/Reclaim
   ```
2. `adb`, static `ffmpeg`/`ffprobe`, and `exiftool` are already bundled inside `./Reclaim/_internal/bin/`. If USB shows *no permissions*, install `android-sdk-platform-tools-common` (udev rules) or see [Troubleshooting](docs/troubleshooting.md).

#### Quick Start — macOS
1. Install FFmpeg once via Homebrew (needed for video compression; `adb` and `exiftool` are already bundled):
   ```bash
   brew install ffmpeg
   ```
2. Unzip **`Reclaim-v0.1.0-macos.zip`** and launch `Reclaim/Reclaim` *(if macOS Gatekeeper warns on an unsigned open-source binary, right-click → Open or run `xattr -dr com.apple.quarantine Reclaim`)*.

#### Developer / Cross-Platform Install (Windows, Linux, macOS)
Requires Python 3.11+ plus `adb`, `ffmpeg`/`ffprobe`, and optionally `exiftool`:
```bash
git clone https://github.com/SilentHG/Reclaim---A-Mobile-Space-Saver.git
cd Reclaim---A-Mobile-Space-Saver
python -m venv .venv
# Windows: .\.venv\Scripts\pip install -e ".[dev]"
# Linux/macOS: .venv/bin/pip install -e ".[dev]"
```
Install external tools:
- **Windows**: `winget install Google.PlatformTools Gyan.FFmpeg OliverBetz.ExifTool`
- **Ubuntu/Debian**: `sudo apt install adb ffmpeg libimage-exiftool-perl`
- **macOS (Homebrew)**: `brew install android-platform-tools ffmpeg exiftool`

Launch GUI or CLI:
```bash
reclaim-gui         # Desktop GUI
reclaim doctor      # Verify ADB, FFmpeg, GPU encoders, ExifTool, disk space & phone
```

---

## Screenshots

### 1. Connect your Android phone
Automatic USB device detection with model, Android version, storage free space, and a built-in step-by-step USB troubleshooting guide.

![Connect screen](docs/screenshots/01-connect.png)

### 2. Choose photos and videos (including WhatsApp & Telegram)
Browse internal storage and SD cards lazily, jump straight to **Camera**, **WhatsApp Images**, **WhatsApp Videos** (including multi-account WhatsApp), **Telegram**, or **Screenshots**, filter/sort 50,000+ files without UI lag, and toggle files with checkboxes, double-click, or Shift-select + Space.

![Choose media screen](docs/screenshots/02-choose-media.png)

### 3. Quality presets, 500 KB skip threshold & PC auto-tuning
Pick **Light**, **Balanced**, or **Aggressive** presets, tune the minimum photo size (`500 KB` default) and minimum space saving (`15%`), see detected GPU hardware, and flip **Advanced options** in the header for custom codecs, HDR10/HLG, AV1, speed cap, and *"Test on one file"* before/after preview.

![Quality screen](docs/screenshots/03-quality.png)

### 4. Cloud & optional PC backup options
Detects installed cloud sync apps (Google Photos, Google Drive, OneDrive, Dropbox, Samsung Cloud, etc.), explains options in plain English, and lets you optionally keep backup copies of originals on your PC (never stored on your phone).

![Cloud and backup screen](docs/screenshots/04-cloud-backup.png)

### 5. Live parallel progress with Pause & Clean Cancel
Real-time byte progress, space saved so far, ETA, active parallel workers, instant Pause/Resume, and clean Cancel.

![Progress screen](docs/screenshots/05-progress.png)

### 6. End-of-run report & one-click Restore
Review total space saved, inspect skipped reasons and any errors, export CSV/JSON/Cloud-duplicate lists, or restore backed-up originals back onto the phone.

![Results screen](docs/screenshots/06-results.png)

---

## Key Features & Safety Guarantees

- **Zero-Data-Loss Architecture**:
  - Every file transitions through a persisted SQLite WAL state machine (`DISCOVERED → SELECTED → PULLED → ANALYSED → ENCODED → VERIFIED_LOCAL → ARCHIVED → PUSHED_TEMP → VERIFIED_REMOTE → REPLACED → RESCANNED → DONE`).
  - Crash recovery on startup checks non-terminal records and resolves interrupted replacements by comparing the phone file's hash against original vs compressed hashes.
  - Strict path-guarded remote cleanup (`safe_remove_remote_staging_dir` / `safe_remove_remote_temp_file`) refuses any delete outside `/.reclaim_tmp/`.
  - Verifies the original file's size and mtime right before atomic `mv -f` — if a file was modified while processing, replacement is aborted safely.
  - Streams 1 file onto the phone at a time and orders tight-storage runs progressively so even nearly-full phones reclaim space safely.
- **Special-Media Protection (Zero False Negatives)**:
  - Automatically detects and skips **Motion Photos / Live photos**, **Ultra HDR / gain-map JPEGs**, **depth / MPF files**, **JPEGs with trailing vendor data**, **360° panoramas**, **RAW/DNG**, **Dolby Vision**, **slow-motion videos**, **Android `.trashed-*` / `.pending-*` files**, and already-compressed files (`reclaim:v1` marker + SQLite idempotency).
- **Hardware GPU + CPU Acceleration**:
  - Auto-probes candidate encoders with real test encodes (NVIDIA NVENC → Intel QSV → AMD AMF → Linux VAAPI → CPU `libx265`/`libx264`/SVT-AV1).
  - Automatic single-file CPU fallback if a GPU encode fails.
  - Persistent ExifTool `-stay_open` pool + C-accelerated Pillow SSIM + concurrent ADB pull/push + batched remote verify/replace.
- **100% Local & Private**: No accounts, no cloud API calls, no telemetry.

---

## Measured Benchmarks

Tested on **Windows 11 · 24-thread CPU · 32 GB RAM · NVIDIA GeForce RTX 4060 Laptop · FFmpeg 9.1 · ExifTool 13.68 · Realme RMX3363 (Android 13)**:

### Quality & Speed (Single-File Corpus)
| Media | Backend | Preset | Before → After | Space Saved | SSIM | Time |
|---|---|---|---:|---:|---:|---:|
| 2400×1800 JPEG | `pillow_jpeg` + persistent `exiftool` | Light (Q90) | 754 KB → 148 KB | 80.3% | 0.9996 | 0.06s* |
| 2400×1800 JPEG | `pillow_jpeg` + persistent `exiftool` | Balanced (Q82) | 754 KB → 92 KB | 87.7% | 0.9993 | 0.06s* |
| 2400×1800 JPEG | `pillow_jpeg` + persistent `exiftool` | Aggressive (Q72) | 754 KB → 59 KB | 92.1% | 0.9988 | 0.06s* |
| 1080p 4s MP4 | CPU `libx265` | Balanced (CRF 26) | 7,157 KB → 3,013 KB | 57.9% | 0.9944 | 1.99s |
| 1080p 4s MP4 | GPU `hevc_nvenc` | Balanced (CQ 27) | 7,157 KB → 3,586 KB | 49.9% | 0.9960 | 0.53s |
| 1080p 4s MP4 | GPU `hevc_nvenc` | Aggressive (CQ 31) | 7,157 KB → 2,345 KB | 67.2% | 0.9907 | 0.57s |

*\*Warm persistent ExifTool worker (~0.40s one-time cold start on first image).*

### Dynamic Concurrency Scaling
Reclaim auto-tunes worker counts to your computer's CPU cores and RAM (`default_photo_workers = min(12, cores // 2, ram_budget)`):
- **Photos (24 × 2400×1800 JPEGs)**: `1 worker = 6.1 photos/s (3.91s)` → `8 workers = 26.3 photos/s (0.91s)` → **`12 workers = 28.0 photos/s (0.86s, 48 MB RSS)`**.
- **GPU Videos (`hevc_nvenc`, 6 × 1080p 5s MP4s)**: `1 job = 6.65s` → **`2 jobs = 4.74s (+41% faster, 0 CPU fallbacks)`** (safe default remains 1; UI recommends up to 2 on 8+ core / 16 GB+ GPU PCs).
- **CPU Videos (`libx265`, 4 × 1080p 5s MP4s)**: `1 job = 12.61s` → **`2 jobs = 8.31s (+51% faster)`**.
- **Live USB Phone Test (10 × 2000×1600 JPEGs on Realme RMX3363)**: **10/10 replaced & verified in 7.46s** (`6,361 KB → 620 KB`, `peak_parallel_files = 10`, zero errors).

---

## CLI Usage

Both the GUI and CLI drive the exact same headless `reclaim.core` library:

```bash
reclaim doctor                                              # Check tools, GPU encoders, disk space, phone
reclaim scan                                                # List storage roots, cloud apps & media files
reclaim plan --preset balanced                              # Preview skip rules & estimated savings
reclaim run --preset balanced --dry-run                     # Simulate without touching the phone
reclaim run --preset balanced --cloud-policy accept_duplicates --accept-cloud-duplicates
reclaim run --cloud-policy export_only --export-dir ./Export
reclaim report <run_id> --csv report.csv --json-out report.json --cloud-csv dupes.csv
reclaim restore <run_id>                                    # Restore archived originals to phone
reclaim restore-device-state                                # Restore stay-awake/network settings after crash
```

---

## Architecture

```text
reclaim/
├── core/                 # 100% headless (zero Qt imports)
│   ├── adb.py            # Subprocess ADB wrapper, quoting, retries, per-device lock, strict delete guards
│   ├── device_scan.py    # Storage roots, WhatsApp/Telegram shortcuts, lazy tree, stat parser, selection model
│   ├── media_probe.py    # ffprobe, EXIF/XMP/ICC, Motion Photo, Ultra HDR, MPF, 360°, HDR/Dolby Vision
│   ├── encoders/         # Per-backend builders: NVENC, QSV, AMF, VAAPI, CPU x265/x264/SVT-AV1, Photo
│   ├── exiftool_pool.py  # Persistent `exiftool -stay_open` worker pool
│   ├── hw_detect.py      # Live test-encode hardware probe + cache
│   ├── profiles.py       # TOML preset loader + dynamic PC-spec tuning + SavingsEstimator
│   ├── skip_rules.py     # All pre-pull, post-probe, and post-encode skip rules
│   ├── verify.py         # Full/quick decode, structural/metadata fidelity, C-speed Pillow & FFmpeg SSIM
│   ├── archive.py        # Stream-hashed PC backup & verified restore
│   ├── cloud_safety.py   # Installed sync-app detection, policies, pre-flight gate
│   ├── pipeline.py       # Staged bounded-queue state machine, crash recovery, disconnect auto-resume
│   ├── db.py             # SQLite WAL persistence + schema migrations
│   └── reporting.py      # CSV, JSON, C7 cloud duplicate CSV, rotating logs
├── cli/                  # `reclaim` CLI entrypoint
├── gui/                  # PySide6 wizard, adaptive light/dark theme, 50k+ virtualized table, QThread workers
└── resources/            # presets.toml, cloud_apps.toml, tools.toml
```

---

## Testing & Validation

```bash
# Run full automated suite (57 tests: unit, FakeADB, 12-stage fault injection, cloud safety, PySide6 GUI + 50k rows)
pytest -v

# Check core test coverage (≥ 80% on reclaim/core)
pytest --cov=reclaim/core --cov-report=term-missing

# Lint
ruff check reclaim tests scripts packaging

# Safe isolated real-phone validation (tests V-1, V-2, V-3, V-6 + isolated E2E replace & restore)
python scripts/validate_device.py

# Offline CPU vs GPU preset & SSIM benchmark
python scripts/tune_presets.py
```

---

## Building from Source

### Windows Self-Contained Bundle & Installer
1. Copy pinned binaries into `./bin/`:
   - `bin/platform-tools/` (`adb.exe`, `AdbWinApi.dll`, `AdbWinUsbApi.dll`)
   - `bin/ffmpeg/` (`ffmpeg.exe`, `ffprobe.exe`)
   - `bin/exiftool/` (`exiftool.exe` + `exiftool_files/`)
2. Pin SHA-256 hashes and build:
   ```powershell
   pip install -e ".[packaging]"
   python packaging/pin_tools.py
   pyinstaller --noconfirm --clean packaging/reclaim.spec
   ```
3. Result: `dist/Reclaim/Reclaim.exe` (self-contained folder). Zip it for portable distribution or compile `packaging/reclaim.iss` with Inno Setup (`iscc packaging\reclaim.iss`) to generate `Reclaim-Setup.exe`.

### Linux & macOS Builds
Cross-compiling PySide6/PyInstaller executables from Windows to Linux/macOS is not supported natively. Instead, [.github/workflows/release.yml](.github/workflows/release.yml) automatically builds native **Windows**, **Linux**, and **macOS** bundles on GitHub Actions whenever you push a release tag (e.g. `git tag v0.1.0 && git push origin v0.1.0`).

---

## Documentation & Licences
- [User Guide](docs/user-guide.md) · [Troubleshooting](docs/troubleshooting.md) · [Validated Behaviours](docs/validated-behaviour.md) · [Decisions](docs/decisions.md) · [Changelog](CHANGELOG.md)
- **Reclaim source code**: MIT License.
- **Bundled third-party binaries**: Reclaim invokes `ffmpeg`/`ffprobe` (GPL-3.0 when built with `libx265`), `adb` (Apache-2.0), and `exiftool` (Artistic/GPL) strictly as separate external executables. See [packaging/THIRD_PARTY_NOTICES.md](packaging/THIRD_PARTY_NOTICES.md) for full licence details and GPL source compliance.
