# Reclaim Troubleshooting Guide

## Phone Not Detected
1. **Use a data-capable USB cable**: Many charging-only cables lack data wires. Try the original cable or a different USB port directly on your computer.
2. **Switch USB mode to File transfer**: Swipe down the notification panel on your phone, tap *Charging this device via USB*, and pick **File transfer / Android Auto**.
3. **Device shows `unauthorized`**: Unlock your phone and tap **Allow** on the *Allow USB debugging?* popup. If no popup appears, unplug the cable, open *Developer options -> Revoke USB debugging authorizations*, and replug.
4. **Device shows `offline`**: Toggle USB debugging off and back on, or run `adb kill-server` followed by `adb devices -l`.

## Missing FFmpeg / ExifTool (Developer Installs)
- **Windows (winget)**:
  ```powershell
  winget install Gyan.FFmpeg
  winget install OliverBetz.ExifTool
  ```
  Restart your terminal after installation so `ffmpeg`, `ffprobe`, and `exiftool` appear on `PATH`.
- **Verify with Diagnostics**: Run `reclaim doctor` or open the **Diagnostics** tab in the GUI.

## GPU Encoder Not Used / Falls Back to CPU
- Reclaim tests every candidate GPU encoder with a real tiny encode (`reclaim doctor`). Listing an encoder in FFmpeg does not prove driver/hardware support.
- Update your NVIDIA/Intel/AMD graphics driver and click **Re-probe GPU encoders** in Diagnostics.
- If a GPU encode fails mid-run on a specific file, Reclaim automatically retries that file once on CPU and records the fallback in the log.

## Phone Stay-Awake or Wi-Fi Left Changed After a Crash
Run:
```bash
reclaim restore-device-state
```
Or click **Restore phone settings** in the GUI Diagnostics page. Reclaim stores previous setting values in SQLite before changing anything so they can always be restored.

## Restoring Original Files
Originals are archived by default under `<UserData>/Reclaim/Archive/<model-serial>/<run-id>/`.
Run `reclaim restore <run_id>` or click **Restore originals** on the Results screen to push verified originals back to the phone with their original modification times.
