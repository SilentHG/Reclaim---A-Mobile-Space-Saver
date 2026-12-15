# Reclaim User Guide

Reclaim is a local, offline desktop app that connects to your Android phone over USB, compresses selected photos and videos on your computer (using your GPU when available, or CPU otherwise), verifies every compressed file, and safely replaces the originals in place while keeping archived backups on your PC.

## Safety Guarantee
An original file on your phone is **never** modified or deleted until:
1. The compressed file is fully decoded and verified locally (dimensions, duration, streams, metadata, and SSIM visual quality).
2. The original file has been copied to your PC's Archive folder and its SHA-256 hash verified.
3. The compressed file is pushed to a hidden `.reclaim_tmp/` staging folder (containing `.nomedia`) on the same storage volume on your phone.
4. The staged file's size and cryptographic hash (`sha256sum`) are verified on the phone itself, and the original is confirmed unchanged.

## Quick Start (GUI)
1. Launch Reclaim (`reclaim-gui` or `python -m reclaim.gui.app`).
2. **Connect**: Plug in your phone via a data-capable USB cable, switch USB mode to **File transfer**, enable **USB debugging**, and tap **Allow** on the phone's RSA prompt. Click **Having trouble?** for step-by-step instructions.
3. **Choose media**: Pick shortcuts (Camera, Pictures, Movies, WhatsApp, Screenshots) or browse the folder tree. Untick individual files if you want to keep specific items untouched.
4. **Quality**: Pick **Light (Near-original)**, **Balanced (Recommended default)**, or **Aggressive (Max space)**, and optionally adjust **Skip photos smaller than** (default `500 KB`) or **Min space saving to keep** (default `15%`).
   - Flip **Advanced options** in the top header to unlock encoder choice (Auto/GPU/CPU), speed cap, custom quality, HDR/AV1 opt-in toggles, and **Test on one file**.
5. **Cloud & backup options**: Choose how Reclaim saves compressed files:
   - **Replace directly on phone (Default)**: Replaces selected files with smaller versions right away.
   - **Skip recent files (last 3 days) and replace older ones**: Leaves files from the last 3 days untouched so cloud backup can finish uploading them first.
   - **Save smaller copies to PC only (don't change phone)**: Leaves your phone untouched and saves compressed copies to a folder on your PC.
   - Optionally check **Save a backup copy of original files on this PC** (off by default; backups are saved only on your PC, never on your phone).
6. **Review & Start**: Confirm space requirements and archive location, then click **Start Compression** (or **Dry run** in Advanced view).
7. **Results**: Inspect total space saved, skipped reasons, export CSV/JSON/Cloud Duplicate CSV reports, open the Archive folder, or click **Restore originals** at any time.

## CLI Reference
```bash
reclaim doctor                                    # Check ADB, FFmpeg, GPU encoders, ExifTool, disk space, phone
reclaim scan                                      # List connected phone, storage roots, cloud apps, media files
reclaim plan --preset balanced                    # Preview skip rules & estimated savings
reclaim run --preset balanced --dry-run           # Simulate a run without writing to the phone
reclaim run --preset balanced --confirm-cloud-backup --report-csv run.csv --cloud-csv dupes.csv
reclaim run --cloud-policy export_only --export-dir ./Export
reclaim report <run_id> --csv out.csv --json-out out.json
reclaim restore <run_id>                          # Push archived originals back onto the phone
reclaim restore-device-state                      # Restore stay-awake / Wi-Fi / mobile data after a crash
```
