"""Phone device-state management (stay-awake FR-5, optional network pause C6) with crash-safe restore."""

from __future__ import annotations

import logging

from reclaim.core.adb import AdbClient, AdbError
from reclaim.core.db import Database

logger = logging.getLogger(__name__)


def apply_keep_awake(adb: AdbClient, db: Database, serial: str, run_id: str | None = None) -> None:
    """FR-5: Record previous stay_on_while_plugged_in value and enable `svc power stayon usb`."""
    prev_res = adb.shell(serial, "settings get global stay_on_while_plugged_in", timeout=10.0, check=False)
    prev_val = prev_res.stdout.strip() or "0"
    if prev_val == "null":
        prev_val = "0"
    db.record_device_state(serial, "stay_on_while_plugged_in", prev_val, "usb", run_id=run_id)
    adb.shell(serial, "svc power stayon usb", timeout=10.0, check=False)


def apply_network_pause(adb: AdbClient, db: Database, serial: str, run_id: str | None = None) -> None:
    """Section 9.2 C6: Record previous Wi-Fi/mobile-data states and disable during run."""
    wifi_prev = adb.shell(serial, "settings get global wifi_on", timeout=10.0, check=False).stdout.strip() or "1"
    data_prev = adb.shell(serial, "settings get global mobile_data", timeout=10.0, check=False).stdout.strip() or "1"
    db.record_device_state(serial, "wifi_on", wifi_prev, "0", run_id=run_id)
    db.record_device_state(serial, "mobile_data", data_prev, "0", run_id=run_id)
    adb.shell(serial, "svc wifi disable", timeout=10.0, check=False)
    adb.shell(serial, "svc data disable", timeout=10.0, check=False)


def restore_device_state(adb: AdbClient, db: Database, serial: str) -> list[str]:
    """Restore all unrestored device settings recorded in SQLite (FR-5, C6)."""
    restored_keys: list[str] = []
    entries = db.get_unrestored_device_states(serial)
    for entry in entries:
        key = entry["setting_key"]
        prev = entry["previous_value"]
        try:
            if key == "stay_on_while_plugged_in":
                if prev in ("0", "false", "null", ""):
                    adb.shell(serial, "svc power stayon false", timeout=10.0, check=False)
                else:
                    adb.shell(serial, f"settings put global stay_on_while_plugged_in {prev}", timeout=10.0, check=False)
            elif key == "wifi_on":
                if prev != "0":
                    adb.shell(serial, "svc wifi enable", timeout=10.0, check=False)
            elif key == "mobile_data":
                if prev != "0":
                    adb.shell(serial, "svc data enable", timeout=10.0, check=False)
            db.mark_device_state_restored(int(entry["id"]))
            restored_keys.append(f"{key}={prev}")
        except AdbError as exc:
            logger.warning("Could not restore device setting %s on %s: %s", key, serial, exc)
    return restored_keys
