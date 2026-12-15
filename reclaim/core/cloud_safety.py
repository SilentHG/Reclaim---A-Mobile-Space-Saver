"""Cloud backup safety controls (Section 9: C1-C8, policies, pre-flight enforcement)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from reclaim.core.adb import AdbClient, AdbError
from reclaim.core.profiles import CompressionProfile
from reclaim.core.tools import resources_dir
from reclaim.core.types import CloudPolicy


class CloudPreflightError(RuntimeError):
    """Raised when cloud safety pre-flight requirements (C2) are not satisfied."""


@dataclass(slots=True)
class CloudAppInfo:
    id: str
    name: str
    package: str
    check_instructions: str
    has_free_up_space_feature: bool = False
    free_up_space_advice: str = ""
    verified: bool = False
    tested_version: str = ""
    replaced_file_uploaded_as_duplicate: str = "unknown"
    behaviour_note: str = "behaviour not verified for this app"

    @property
    def display_behaviour(self) -> str:
        """Section 9.4: Until validated (V-4), must state 'behaviour not verified for this app'."""
        if not self.verified:
            return "behaviour not verified for this app"
        return self.behaviour_note or f"Replaced file uploaded as duplicate: {self.replaced_file_uploaded_as_duplicate}"


def load_cloud_apps_catalog(path: Path | None = None) -> list[CloudAppInfo]:
    """Load cloud sync app definitions from resources/cloud_apps.toml (C1, 9.4)."""
    toml_path = path or (resources_dir() / "cloud_apps.toml")
    with toml_path.open("rb") as fh:
        raw = tomllib.load(fh)
    apps: list[CloudAppInfo] = []
    for item in raw.get("apps", []):
        apps.append(CloudAppInfo(**item))
    return apps


def parse_pm_list_packages(output: str) -> set[str]:
    """Parse `pm list packages` stdout into a set of Android package names."""
    pkgs: set[str] = set()
    for line in output.splitlines():
        s = line.strip()
        if s.startswith("package:"):
            s = s[len("package:") :].strip()
        if s:
            pkgs.add(s)
    return pkgs


def detect_cloud_apps(
    adb: AdbClient,
    serial: str,
    catalog: list[CloudAppInfo] | None = None,
) -> list[CloudAppInfo]:
    """Section 9.2 C1: Run `pm list packages` and match against resources/cloud_apps.toml."""
    apps = catalog if catalog is not None else load_cloud_apps_catalog()
    try:
        res = adb.shell(serial, "pm list packages", timeout=20.0, check=False)
    except AdbError:
        return []
    installed = parse_pm_list_packages(res.stdout)
    return [app for app in apps if app.package in installed]


def get_google_photos_advice(detected_apps: list[CloudAppInfo]) -> str | None:
    """Section 9.2 C8: Advice panel when Google Photos is detected."""
    for app in detected_apps:
        if app.has_free_up_space_feature and app.free_up_space_advice:
            return app.free_up_space_advice
    return None


def validate_cloud_preflight(
    adb: AdbClient,
    serial: str,
    profile: CompressionProfile,
    detected_apps: list[CloudAppInfo] | None = None,
) -> list[CloudAppInfo]:
    """Section 9.2 C2 & 9.3: Enforce cloud safety policy; cannot be bypassed when a sync app exists."""
    apps = detected_apps if detected_apps is not None else detect_cloud_apps(adb, serial)
    if not apps:
        return []

    if profile.cloud_policy == CloudPolicy.EXPORT_ONLY:
        # Safest policy: phone is never modified
        return apps

    names = ", ".join(a.name for a in apps)
    if profile.cloud_policy == CloudPolicy.BACKUP_FIRST:
        if not profile.cloud_attestation_confirmed:
            raise CloudPreflightError(
                f"Cloud sync app(s) detected ({names}). "
                "Before replacing files in place under Backup-first policy, you must confirm "
                "'My cloud backup is complete and up to date' (or pass --confirm-cloud-backup / switch to Export-only)."
            )
        return apps

    if profile.cloud_policy == CloudPolicy.ACCEPT_DUPLICATES:
        if not profile.accept_duplicates_confirmed:
            raise CloudPreflightError(
                f"Cloud sync app(s) detected ({names}). "
                "Choosing 'No cloud / accept duplicates' requires explicit confirmation "
                "(or pass --accept-cloud-duplicates)."
            )
        return apps

    return apps
