# Validated Device & Hardware Behaviours (Section 16)

> Results recorded from live device validation (`scripts/validate_device.py`) and offline GPU/CPU corpus tuning (`scripts/tune_presets.py`).

| ID | Behaviour | Status | Tested Environment | Observed Result |
|---|---|---|---|---|
| **V-1** | Android 11+ scoped storage (`adb shell` read, write, atomic `mv` in `/sdcard/DCIM` & SD card, app-visible ownership) | **Validated** (internal storage) | Realme RMX3363 (Android 13, SDK 33), `adb 1.0.41` | `adb push`, `mkdir -p`, `touch`, `stat`, and atomic `mv -f` inside `/sdcard/DCIM` succeeded cleanly, including filenames with spaces, apostrophes, `$`, and Unicode (`Test 'Photo' $1 café.jpg`). SD card pending a device with removable storage. |
| **V-2** | Media rescan (`content call scan_file` → `MEDIA_SCANNER_SCAN_FILE` → `scan_volume`) & Gallery date/no-duplicate check | **Validated** | Realme RMX3363 (Android 13, SDK 33) | `content call --uri content://media/ --method scan_file --arg <path>` succeeded (`rc=0`, valid `android.intent.extra.STREAM` Bundle) for both `/sdcard/...` and `/storage/emulated/0/...`. MediaStore indexed non-dot paths immediately; dot-prefixed folders (`.reclaim_tmp`, `.trashed-*`) are ignored by MediaStore as expected. |
| **V-3** | Timestamp handling (`touch -d @<epoch>` / `touch -t`) & MediaStore `date_taken` survival | **Validated** | Realme RMX3363 (Android 13, SDK 33) | `touch -d @1681290900` preserved exact mtime (`1681290900`). MediaStore query confirmed `datetaken=1681290900000` and `date_modified=1681290900` survived replacement intact. |
| **V-4** | Cloud sync app duplicate behaviour (Google Photos, OneDrive, Samsung Cloud, etc.) | Pending real test accounts | RMX3363 detected `com.google.android.apps.photos` & `com.google.android.apps.docs` | Package detection (C1) validated on RMX3363. Per-app duplicate upload testing with live cloud test accounts remains pending; wizard accurately displays `"behaviour not verified for this app"` until recorded in `reclaim/resources/cloud_apps.toml`. |
| **V-5** | FFmpeg metadata fidelity (creation_time, GPS, rotation, vendor data tracks) | **Validated** (synthetic + portrait Display Matrix) | FFmpeg 9.1-full_build + ExifTool 13.68 | `creation_time`, ISO6709 `location`, and 90° Display Matrix portrait rotation (`2560x1440 rot=90 -> 1080x1920 rot=0`, SSIM `0.9926`) verified end-to-end. Additional multi-vendor camera clip testing (Samsung, Pixel, Xiaomi) recommended before public release. |
| **V-6** | Device hash tools (`sha256sum`, `sha1sum`, `md5sum`) across Android versions | **Validated** | Realme RMX3363 (Android 13, SDK 33) | All three (`sha256sum`, `sha1sum`, `md5sum`) present; `sha256sum` selected and matched host SHA-256 identically. Fallback chain to `sha1sum`/`md5sum` verified in FakeADB tests. |
| **V-7** | Motion Photo, Ultra HDR / gain-map, MPF/depth, trailing-data JPEG & 360° panorama detection (zero false negatives) | Partially validated (synthetic corpus) | Local test suite | 0 false negatives across all 6 formats in synthetic corpus. Also discovered and excluded Android 11+ MediaStore trash/pending files (`.trashed-*`, `.pending-*`) during live RMX3363 Camera scan. |
| **V-8** | GPU utilisation readings (NVML / Windows GPU Engine) & suspend/resume duty cycle stability | **Validated** (NVIDIA) | NVIDIA GeForce RTX 4060 Laptop GPU (driver `610.91`), FFmpeg 9.1 | NVML total + encode-engine utilisation sampling verified. Live `hevc_nvenc` encode capped at 30% encode-engine usage with `psutil` suspend/resume completed cleanly (`1.25s`, full decode verify passed, SSIM `0.9962`, zero stream errors). Intel QSV / AMD AMF pending hardware. |
| **V-9** | HDR10 & HLG encoding and AV1 compatibility | Partially validated (encode & verify) | RTX 4060 (`hevc_nvenc`, `av1_nvenc`), CPU `libx265`, FFmpeg 9.1 | 10-bit HDR10 (`p010le` / BT.2020 / PQ `smpte2084`) and `av1_nvenc` (SSIM `0.9982`) encoded and passed verification. Visual playback confirmation on 2+ physical phones pending. |

## Measured Corpus Benchmark (2026-12-16, FFmpeg 9.1 + RTX 4060 + ExifTool 13.68)

| Media | Backend | Preset | Size Before → After | Saved | SSIM | Elapsed |
|---|---|---|---:|---:|---:|---:|
| 2400×1800 JPEG | `pillow_jpeg` + `exiftool` | Light | 754 KB → 148 KB | 80.3% | 0.9995 | 0.40s |
| 2400×1800 JPEG | `pillow_jpeg` + `exiftool` | Balanced | 754 KB → 92 KB | 87.7% | 0.9990 | 0.37s |
| 2400×1800 JPEG | `pillow_jpeg` + `exiftool` | Aggressive | 754 KB → 59 KB | 92.1% | 0.9983 | 0.37s |
| 1080p 4s MP4 | CPU `libx265` | Light | 7,157 KB → 4,060 KB | 43.3% | 0.9967 | 2.13s |
| 1080p 4s MP4 | CPU `libx265` | Balanced | 7,157 KB → 3,013 KB | 57.9% | 0.9944 | 1.97s |
| 1080p 4s MP4 | CPU `libx265` | Aggressive | 7,157 KB → 2,067 KB | 71.1% | 0.9911 | 1.76s |
| 1080p 4s MP4 | GPU `hevc_nvenc` | Light | 7,157 KB → 4,849 KB | 32.2% | 0.9979 | 0.59s |
| 1080p 4s MP4 | GPU `hevc_nvenc` | Balanced | 7,157 KB → 3,586 KB | 49.9% | 0.9960 | 0.55s |
| 1080p 4s MP4 | GPU `hevc_nvenc` | Aggressive | 7,157 KB → 2,345 KB | 67.2% | 0.9907 | 0.53s |

## Concurrency & Load Scaling Benchmark (24-Thread CPU, 31.7 GB RAM, RTX 4060)

| Workload | Concurrency | Completed | Elapsed | Throughput | Peak CPU / Notes |
|---|---:|---:|---:|---:|---|
| 24 × 2400×1800 JPEGs (encode + ExifTool + SSIM) | 1 worker | 24/24 | 3.91s | 6.14 photos/s | 14.5% CPU, 46 MB RSS |
| 24 × 2400×1800 JPEGs | 4 workers | 24/24 | 1.53s | 15.66 photos/s | 33.5% CPU, 47 MB RSS |
| 24 × 2400×1800 JPEGs | 8 workers | 24/24 | 0.91s | 26.31 photos/s | 31.9% CPU, 48 MB RSS |
| 24 × 2400×1800 JPEGs | **12 workers (sweet spot)** | 24/24 | **0.86s** | **28.03 photos/s** | **49.1% CPU, 48 MB RSS** |
| 24 × 2400×1800 JPEGs | 16 workers | 24/24 | 0.84s | 28.44 photos/s | Diminishing returns (<1.5% gain) |
| 6 × 1080p 5s MP4 (`hevc_nvenc` + full verify) | 1 GPU job | 6/6 | 6.65s | 0.90 videos/s | Safe universal default |
| 6 × 1080p 5s MP4 (`hevc_nvenc` + full verify) | **2 GPU jobs** | 6/6 | **4.74s** | **1.27 videos/s** | **+41% faster**, 0 CPU fallbacks |
| 6 × 1080p 5s MP4 (`hevc_nvenc` + full verify) | 3 GPU jobs | 6/6 | 4.40s | 1.36 videos/s | +7% over 2 jobs; higher VRAM |
| 4 × 1080p 5s MP4 (CPU `libx265` + full verify) | 1 CPU job (22t) | 4/4 | 12.61s | 0.32 videos/s | Safe default |
| 4 × 1080p 5s MP4 (CPU `libx265` + full verify) | **2 CPU jobs (11t/job)** | 4/4 | **8.31s** | **0.48 videos/s** | **+51% faster** on 16+ thread CPUs |
| Mixed (16 photos + 4 GPU videos) | Sequential vs Parallel | 20/20 | 2.26s → 2.14s | +5.3% faster | Photos overlap cleanly with NVENC |

## Real-World Android Phone Video Benchmark (Realme RMX3363, RTX 4060 `hevc_nvenc`)

Tested on 5 real phone `.mp4` videos (`136.46 MB` total) that previously produced `no_gain` or false `VERIFIED_LOCAL` SSIM failures with bare NVENC CQ 27:

| File | Original | Balanced (CQ 32) | Saved | True SSIM | Aggressive (CQ 35) | Saved | True SSIM |
|---|---|---|---:|---:|---|---:|---:|
| `VID20240709121814.mp4` (1080p60 HEVC 12.4 Mbps) | 26.93 MB | 13.48 MB | +50.0% | 0.9756 | 8.86 MB | +67.1% | 0.9689 |
| `VID20240927212144.mp4` (1080p60 HEVC 12.2 Mbps) | 27.15 MB | 15.23 MB | +43.9% | 0.9737 | 10.14 MB | +62.6% | 0.9696 |
| `VID20240709113245.mp4` (1080p60 HEVC 11.1 Mbps) | 26.74 MB | 8.78 MB | +67.2% | 0.9792 | 5.58 MB | +79.1% | 0.9743 |
| `VID20240711152910.mp4` (1080p30 HEVC 19.9 Mbps noisy) | 28.10 MB | 10.87 MB | +61.3% | 0.9339 | 7.24 MB | +74.2% | 0.9120 |
| `VID-20260606-WA0004.mp4` (1080p30 H.264 3.6 Mbps WhatsApp) | 27.52 MB | 19.53 MB | +29.1% | 0.9898 | 13.27 MB | +51.8% | 0.9869 |
| **Total (5/5 passed)** | **136.46 MB** | **67.88 MB** | **+50.3%** | **0.934–0.990** | **45.10 MB** | **+67.0%** | **0.912–0.987** |
