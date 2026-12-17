"""Centralized user-visible strings for Reclaim (Section 10 UX requirement)."""

from __future__ import annotations

APP_NAME = "Reclaim"
APP_TAGLINE = "Free up space on your Android phone safely"

# Honest UI copy (Section 5.3)
HONEST_LOSSY_NOTICE = (
    "Every compression re-encodes your media and is lossy. "
    "Reclaim verifies every compressed file before replacing it and can optionally save a backup copy of originals on this PC."
)
HONEST_GPU_CPU_NOTICE = (
    "GPU encoding is much faster, but typically produces somewhat larger files than CPU encoding "
    "at the same visual quality. CPU encoding is slower, but gives the smallest file size."
)
AV1_COMPATIBILITY_WARNING = (
    "Warning: AV1 produces the smallest files, but encoding is slow and older Android phones "
    "or some gallery apps may not play AV1 videos smoothly."
)
HDR10_PLUS_WARNING = (
    "Warning: HDR10+ dynamic metadata will be lost during re-encoding; static HDR10 metadata "
    "will be preserved instead."
)
ULTRA_HDR_PHOTO_WARNING = (
    "Warning: Compressing Ultra HDR / gain-map photos converts them to standard SDR photos. "
    "All EXIF, GPS, and capture dates are preserved, but the HDR brightness boost (gain map) "
    "will be removed."
)
HEIC_CONVERSION_WARNING = (
    "Warning: Converting HEIC to JPEG changes the filename and path. "
    "Cloud backup apps may treat the converted file as a brand-new photo and upload a duplicate."
)
DISABLE_ARCHIVE_CONFIRM = (
    "Disabling the original archive means Reclaim will not keep a backup copy on this PC "
    "before replacing files on your phone. If you later dislike the compressed quality, "
    "you will not be able to restore originals from Reclaim. Are you sure?"
)
DELETE_ARCHIVE_CONFIRM = (
    "This will permanently delete the archived original files from this PC. "
    "This action cannot be undone. Continue?"
)
NETWORK_PAUSE_WARNING = (
    "Pausing Wi-Fi and mobile data prevents cloud apps from uploading mid-run, "
    "but sync apps will still scan your phone once reconnected."
)
CONCURRENT_JOBS_WARNING = (
    "Running multiple video encodes or high photo worker counts can slow down other apps "
    "and may exceed your GPU's concurrent encode session limit."
)

# Device connection troubleshooting steps (FR-2)
USB_HELP_STEPS = [
    (
        "1. Enable Developer options",
        "On your phone, open Settings -> About phone -> tap 'Build number' 7 times until it says "
        "'You are now a developer!'. (On Xiaomi/MIUI, tap 'MIUI / HyperOS version' 7 times.)",
    ),
    (
        "2. Turn on USB debugging",
        "Go to Settings -> System -> Developer options -> switch on 'USB debugging'.",
    ),
    (
        "3. Choose File transfer mode",
        "Connect the USB cable, swipe down the notification shade, tap 'Charging this device via USB', "
        "and choose 'File transfer / Android Auto' (MTP).",
    ),
    (
        "4. Accept the RSA prompt on your phone",
        "Unlock your phone screen and tap 'Allow' on the 'Allow USB debugging?' popup. "
        "Tick 'Always allow from this computer' so it won't ask again.",
    ),
    (
        "5. Still not showing up?",
        "Try another USB cable (many charging cables have no data wires) or plug directly into a "
        "different USB port on your computer.",
    ),
]

DEVICE_STATE_HELP: dict[str, tuple[str, str]] = {
    "no_device": (
        "No Android phone detected.",
        "Connect your phone with a data-capable USB cable, switch USB mode to File transfer, "
        "and ensure USB debugging is enabled in Developer options.",
    ),
    "unauthorized": (
        "Phone connected, waiting for permission.",
        "Unlock your phone screen and tap 'Allow' on the 'Allow USB debugging?' dialog. "
        "If no prompt appears, unplug and replug the USB cable or revoke USB debugging authorizations.",
    ),
    "authorizing": (
        "Phone is completing USB debugging authorization...",
        "Tap 'Allow' on your phone if prompted, then wait a moment and click Refresh.",
    ),
    "offline": (
        "Phone appears offline.",
        "Unplug and reconnect the USB cable, try a different USB port, or toggle USB debugging off and back on.",
    ),
    "device": (
        "Phone connected and ready.",
        "You can proceed to choose folders and files.",
    ),
}

SKIP_REASON_LABELS: dict[str, str] = {
    "no_gain": "Skipped: savings below minimum threshold",
    "already_efficient": "Skipped: already efficiently compressed",
    "below_min_size": "Skipped: photo smaller than minimum size",
    "recently_modified": "Skipped: recently modified or still being written",
    "already_processed": "Already compressed by Reclaim",
    "motion_photo": "Skipped: Motion Photo / Live photo (contains embedded video)",
    "ultra_hdr_gain_map": "Ultra HDR / gain-map photo: enable in Advanced to convert to SDR",
    "depth_or_mpf": "Skipped: depth or multi-picture (MPF) photo",
    "trailing_data_jpeg": "Skipped: JPEG contains extra trailing vendor data",
    "panorama_360": "Skipped: 360° / panorama photo sphere",
    "hdr_video_disabled": "HDR video: enable in Advanced to include",
    "dolby_vision": "Skipped: Dolby Vision cannot be preserved when re-encoding",
    "hdr10_plus_unconfirmed": "Skipped: HDR10+ requires confirming dynamic metadata loss in Advanced",
    "extra_data_streams": "Skipped: video has extra metadata/vendor tracks (allow dropping in Advanced)",
    "slow_motion_video": "Skipped: slow-motion video with speed-ramp metadata",
    "raw_format": "Skipped: RAW/DNG format is never modified",
    "zero_byte": "Skipped: empty (0-byte) file",
    "unreadable_or_corrupt": "Skipped: unreadable or corrupt file",
    "settle_window": "Skipped: modified within cloud settle window",
    "source_changed": "Skipped: file changed on the phone during processing",
    "unsupported_format": "Skipped: unsupported file format",
}

CLOUD_POLICY_INFO: dict[str, tuple[str, str]] = {
    "accept_duplicates": (
        "Replace directly on phone (Default)",
        "Replaces the selected photos and videos on your phone with smaller versions right away. "
        "Best if you don't use cloud backup, or don't mind if a cloud app uploads the smaller version alongside your original.",
    ),
    "backup_first": (
        "Skip recent files (last 3 days) and replace older ones",
        "Leaves photos and videos from the last 3 days untouched so your cloud app has time to finish backing them up first. "
        "Older files are replaced on your phone, and you get a CSV list of replaced files at the end.",
    ),
    "export_only": (
        "Save smaller copies to PC only (don't change phone)",
        "Leaves your phone completely untouched. Saves the smaller compressed copies into a folder on this computer instead.",
    ),
}

STAGE_LABELS: dict[str, str] = {
    "DISCOVERED": "Discovered",
    "SELECTED": "Queued",
    "SKIPPED": "Skipped",
    "PULLED": "Pulling from phone",
    "ANALYSED": "Analysing media",
    "ENCODED": "Compressing",
    "VERIFIED_LOCAL": "Verifying compressed file",
    "ARCHIVED": "Archiving original",
    "PUSHED_TEMP": "Pushing to phone staging",
    "VERIFIED_REMOTE": "Verifying on phone",
    "REPLACED": "Replacing original",
    "RESCANNED": "Updating phone gallery",
    "DONE": "Completed",
    "FAILED": "Failed",
}


def format_skip_reason(reason: str | None) -> str:
    if not reason:
        return ""
    return SKIP_REASON_LABELS.get(reason, f"Skipped: {reason}")
