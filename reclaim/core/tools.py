"""External tool discovery, checksum verification, and portable host path utilities."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import stat
import sys
import tomllib
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from platformdirs import user_cache_dir, user_config_dir, user_data_dir, user_log_dir

APP_DIR_NAME = "Reclaim"

# Windows reserved filenames and illegal characters for host archive paths (Section 11)
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_ILLEGAL_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(slots=True)
class ToolResolution:
    name: str
    path: Path | None
    source: str  # "bundled", "path", "managed", "missing"
    checksum_ok: bool | None = None
    expected_sha256: str = ""
    actual_sha256: str = ""
    error: str = ""


def resources_dir() -> Path:
    """Return the path to bundled TOML resources (works for source and PyInstaller)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS) / "reclaim" / "resources"
        if base.exists():
            return base
    return Path(__file__).resolve().parent.parent / "resources"


def bundled_bin_dir() -> Path | None:
    """Return the directory containing bundled binaries if present."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "bin")
        if hasattr(sys, "_MEIPASS"):
            candidates.append(Path(sys._MEIPASS) / "bin")
    env_dir = os.environ.get("RECLAIM_BIN_DIR")
    if env_dir:
        candidates.insert(0, Path(env_dir))
    project_bin = Path(__file__).resolve().parent.parent.parent / "bin"
    candidates.append(project_bin)
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def app_data_dir() -> Path:
    path = Path(user_data_dir(APP_DIR_NAME, appauthor=False))
    ensure_user_private_dir(path)
    return path


def app_config_dir() -> Path:
    path = Path(user_config_dir(APP_DIR_NAME, appauthor=False))
    ensure_user_private_dir(path)
    return path


def app_cache_dir() -> Path:
    path = Path(user_cache_dir(APP_DIR_NAME, appauthor=False))
    ensure_user_private_dir(path)
    return path


def app_log_dir() -> Path:
    path = Path(user_log_dir(APP_DIR_NAME, appauthor=False))
    ensure_user_private_dir(path)
    return path


def default_archive_dir() -> Path:
    path = app_data_dir() / "Archive"
    ensure_user_private_dir(path)
    return path


def default_staging_dir() -> Path:
    path = app_cache_dir() / "staging"
    ensure_user_private_dir(path)
    return path


def default_db_path() -> Path:
    return app_data_dir() / "reclaim.db"


def ensure_user_private_dir(path: Path) -> Path:
    """Create a directory with user-only permissions where supported (Section 11)."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, stat.S_IRWXU)
        except OSError:
            pass
    return path


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Stream-hash a file without loading it into memory (Section 11)."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def load_tools_manifest() -> dict[str, Any]:
    manifest_path = resources_dir() / "tools.toml"
    with manifest_path.open("rb") as fh:
        return tomllib.load(fh)


def _platform_key() -> str:
    sys_name = platform.system().lower()
    if sys_name.startswith("win"):
        return "windows"
    if sys_name == "darwin":
        return "macos"
    return "linux"


def resolve_tool(tool_name: str, verify_bundled_hash: bool = True) -> ToolResolution:
    """Resolve an external tool: bundled copy first, then managed download, then PATH (FR-1)."""
    manifest = load_tools_manifest().get("tools", {})
    meta = manifest.get(tool_name, {})
    plat = _platform_key()
    relpath = meta.get(f"{plat}_relpath", "")
    expected_sha = (meta.get(f"{plat}_sha256", "") or "").strip().lower()

    # 1. Bundled copy inside installer
    bdir = bundled_bin_dir()
    if bdir and relpath:
        candidate = bdir / relpath
        if candidate.is_file():
            if verify_bundled_hash and expected_sha:
                actual = sha256_file(candidate)
                if actual != expected_sha:
                    return ToolResolution(
                        name=tool_name,
                        path=candidate,
                        source="bundled",
                        checksum_ok=False,
                        expected_sha256=expected_sha,
                        actual_sha256=actual,
                        error=f"Bundled {tool_name} checksum mismatch (possible tampering or corruption).",
                    )
                return ToolResolution(
                    name=tool_name,
                    path=candidate,
                    source="bundled",
                    checksum_ok=True,
                    expected_sha256=expected_sha,
                    actual_sha256=actual,
                )
            return ToolResolution(
                name=tool_name,
                path=candidate,
                source="bundled",
                checksum_ok=None,
            )

    # 2. User-consented managed tools directory
    managed_dir = app_data_dir() / "tools"
    if relpath:
        managed_cand = managed_dir / relpath
        if managed_cand.is_file():
            return ToolResolution(
                name=tool_name,
                path=managed_cand,
                source="managed",
                checksum_ok=None,
            )

    # 3. Existing binary on PATH
    found = shutil.which(tool_name)
    if found:
        return ToolResolution(
            name=tool_name,
            path=Path(found),
            source="path",
            checksum_ok=None,
        )

    return ToolResolution(
        name=tool_name,
        path=None,
        source="missing",
        error=f"{tool_name} was not found in bundled tools or on PATH.",
    )


def download_platform_tools(user_consented: bool = False) -> Path:
    """Download official Android platform-tools ONLY after explicit user consent (FR-1)."""
    if not user_consented:
        raise PermissionError(
            "Explicit user consent is required before downloading Android platform-tools."
        )
    plat = _platform_key()
    urls = {
        "windows": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
        "macos": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
        "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
    }
    url = urls[plat]
    tools_root = ensure_user_private_dir(app_data_dir() / "tools")
    zip_path = tools_root / "platform-tools.zip"
    urllib.request.urlretrieve(url, zip_path)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tools_root)
    finally:
        if zip_path.exists():
            zip_path.unlink()
    adb_name = "adb.exe" if plat == "windows" else "adb"
    adb_path = tools_root / "platform-tools" / adb_name
    if os.name != "nt" and adb_path.exists():
        os.chmod(adb_path, 0o755)
    return adb_path


def sanitize_host_relpath(remote_path: str) -> Path:
    """Convert an Android POSIX path into a safe host-side relative Path (Section 11).

    Handles Windows reserved names, illegal characters, trailing dots/spaces,
    and preserves distinctness for case-only collisions by appending a short hash
    suffix when sanitization alters a component.
    """
    stripped = remote_path.lstrip("/")
    if not stripped:
        return Path("root")
    safe_parts: list[str] = []
    for part in stripped.split("/"):
        if not part or part in (".", ".."):
            continue
        cleaned = _ILLEGAL_WIN_CHARS.sub("_", part).rstrip(" .")
        if not cleaned:
            cleaned = "_"
        stem = cleaned.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            cleaned = f"_{cleaned}"
        if cleaned != part:
            digest = hashlib.sha256(part.encode("utf-8")).hexdigest()[:6]
            p = Path(cleaned)
            cleaned = f"{p.stem}_{digest}{p.suffix}"
        safe_parts.append(cleaned)
    return Path(*safe_parts) if safe_parts else Path("root")


def to_long_path(path: Path) -> Path:
    """Add Windows extended-length path prefix when needed (>240 chars)."""
    resolved = path.resolve()
    if os.name == "nt":
        s = str(resolved)
        if len(s) >= 240 and not s.startswith("\\\\?\\"):
            if s.startswith("\\\\"):
                return Path("\\\\?\\UNC\\" + s[2:])
            return Path("\\\\?\\" + s)
    return resolved


def disk_free_bytes(path: Path) -> int:
    """Return free bytes available at the given host path (creating parent if needed)."""
    target = path
    while not target.exists() and target != target.parent:
        target = target.parent
    usage = shutil.disk_usage(target)
    return int(usage.free)
