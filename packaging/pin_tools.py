"""Compute SHA-256 checksums for bundled binaries in ./bin/ and pin them in tools.toml (Section 14)."""

from __future__ import annotations

import platform
import re
from pathlib import Path

from reclaim.core.tools import load_tools_manifest, resources_dir, sha256_file


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    bin_dir = root / "bin"
    if not bin_dir.is_dir():
        print(f"No bundled bin/ directory found at {bin_dir}. Nothing to pin.")
        return 1

    plat = "windows" if platform.system().lower().startswith("win") else (
        "macos" if platform.system().lower() == "darwin" else "linux"
    )
    manifest_path = resources_dir() / "tools.toml"
    text = manifest_path.read_text(encoding="utf-8")
    manifest = load_tools_manifest()

    for tool_id, meta in manifest.get("tools", {}).items():
        rel = meta.get(f"{plat}_relpath", "")
        if not rel:
            continue
        candidate = bin_dir / rel
        if not candidate.is_file():
            print(f"[SKIP] {tool_id}: {candidate} not found")
            continue
        digest = sha256_file(candidate)
        key = f"{plat}_sha256"
        # Update only within this tool's section
        pattern = rf'(\[tools\.{re.escape(tool_id)}\][^\[]*{key}\s*=\s*)"[^"]*"'
        text, count = re.subn(pattern, rf'\1"{digest}"', text, count=1)
        print(f"[PIN]  {tool_id} ({plat}): {digest} (updated={count})")

    manifest_path.write_text(text, encoding="utf-8")
    print(f"Updated {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
