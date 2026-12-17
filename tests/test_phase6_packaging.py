"""Phase 6 hardening & packaging verification tests."""

from __future__ import annotations

import tomllib
from pathlib import Path

from reclaim import __app_name__, __version__
from reclaim.core.tools import load_tools_manifest


def test_packaging_artifacts_and_notices_present() -> None:
    root = Path(__file__).resolve().parent.parent
    assert (root / "packaging" / "reclaim.spec").is_file()
    assert (root / "packaging" / "reclaim.iss").is_file()
    assert (root / "packaging" / "pin_tools.py").is_file()
    notices = (root / "packaging" / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "GPL-3.0" in notices and "FFmpeg" in notices
    assert "Apache" in notices and "ExifTool" in notices

    assert (root / "README.md").is_file()
    assert (root / "CHANGELOG.md").is_file()
    assert (root / "docs" / "user-guide.md").is_file()
    assert (root / "docs" / "troubleshooting.md").is_file()
    assert (root / "docs" / "decisions.md").is_file()
    assert (root / "docs" / "validated-behaviour.md").is_file()
    assert (root / "scripts" / "validate_device.py").is_file()
    assert (root / "scripts" / "tune_presets.py").is_file()


def test_tools_manifest_has_all_required_binaries() -> None:
    manifest = load_tools_manifest()
    tools = manifest["tools"]
    assert set(tools.keys()) == {"adb", "ffmpeg", "ffprobe", "exiftool"}
    for _name, meta in tools.items():
        assert meta["windows_relpath"]
        assert meta["macos_relpath"]
        assert meta["linux_relpath"]
        assert meta["license"]
    assert __app_name__ == "Reclaim"
    pyproject = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == pyproject["project"]["version"]
