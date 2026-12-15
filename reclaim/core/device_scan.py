"""Android storage discovery, lazy folder tree listing, stat parsing, and selection model."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field

from reclaim import __staging_dirname__
from reclaim.core.adb import AdbClient, AdbError, quote_remote_path
from reclaim.core.types import (
    ALL_MEDIA_EXTENSIONS,
    CheckState,
    FolderEntry,
    MediaType,
    RemoteFile,
    classify_extension,
)

logger = logging.getLogger(__name__)

EXCLUDED_DIR_NAMES = frozenset(
    {__staging_dirname__, ".mediashrink_tmp", ".thumbnails", ".trashed", "LOST.DIR"}
)

QUICK_PICK_CANDIDATES: list[tuple[str, str]] = [
    ("DCIM/Camera", "Camera"),
    ("Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images", "WhatsApp Images"),
    ("Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Video", "WhatsApp Videos"),
    ("Android/media/com.whatsapp/WhatsApp/Media", "WhatsApp Media (All)"),
    ("Android/media/com.whatsapp.w4b/WhatsApp Business/Media/WhatsApp Business Images", "WA Business Images"),
    ("Android/media/com.whatsapp.w4b/WhatsApp Business/Media/WhatsApp Business Video", "WA Business Videos"),
    ("WhatsApp/Media/WhatsApp Images", "WhatsApp Images"),
    ("WhatsApp/Media/WhatsApp Video", "WhatsApp Videos"),
    ("WhatsApp/Media", "WhatsApp Media (All)"),
    ("Android/media/org.telegram.messenger/Telegram/Telegram Images", "Telegram Images"),
    ("Android/media/org.telegram.messenger/Telegram/Telegram Video", "Telegram Videos"),
    ("Pictures/Screenshots", "Screenshots"),
    ("DCIM/Screenshots", "Screenshots"),
    ("Pictures", "Pictures"),
    ("Movies", "Movies"),
    ("Download", "Downloads"),
]


def parse_stat_lines(output: str, include_raw: bool = True) -> list[RemoteFile]:
    """Parse `stat -c '%s %Y %n'` lines into RemoteFile objects (Section 7.2).

    Splits strictly on the FIRST TWO SPACES so filenames with spaces, unicode,
    apostrophes, `$`, and leading dashes survive intact.
    """
    results: list[RemoteFile] = []
    for raw_line in output.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        parts = line.split(" ", 2)
        if len(parts) != 3:
            continue
        size_str, mtime_str, path = parts
        try:
            size = int(size_str)
            mtime = int(mtime_str)
        except ValueError:
            continue

        # Skip any path inside staging/thumbnail directories or Android trash/pending/hidden files
        segments = path.split("/")
        if any(seg in EXCLUDED_DIR_NAMES for seg in segments):
            continue
        basename = segments[-1]
        if basename.startswith("."):
            continue

        mtype = classify_extension(path)
        if mtype == MediaType.UNKNOWN:
            continue
        if mtype == MediaType.RAW and not include_raw:
            continue

        results.append(
            RemoteFile(
                path=path,
                size=size,
                mtime=mtime,
                media_type=mtype,
            )
        )
    return results


def parse_df_output(output: str) -> tuple[int, int] | None:
    """Parse `df -k <path>` output into (total_bytes, free_bytes)."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    # Toybox/busybox df -k columns: Filesystem 1K-blocks Used Available Use% Mounted on
    # Sometimes filesystem wraps onto its own line; merge lines after header if needed.
    data_tokens: list[str] = []
    for ln in lines[1:]:
        data_tokens.extend(ln.split())
    # Find consecutive integer triples (total_kb, used_kb, avail_kb)
    for i in range(len(data_tokens) - 2):
        a, b, c = data_tokens[i], data_tokens[i + 1], data_tokens[i + 2]
        if a.isdigit() and b.isdigit() and c.isdigit():
            total_bytes = int(a) * 1024
            free_bytes = int(c) * 1024
            return total_bytes, free_bytes
    return None


def get_remote_storage_space(adb: AdbClient, serial: str, path: str = "/sdcard") -> tuple[int, int] | None:
    """Query (total_bytes, free_bytes) for a path on the Android device."""
    res = adb.shell(serial, f"df -k {quote_remote_path(path)}", timeout=15.0, check=False)
    if res.returncode != 0:
        return None
    return parse_df_output(res.stdout)


def detect_storage_roots(adb: AdbClient, serial: str) -> list[str]:
    """Detect internal storage and mounted SD cards at /storage/<id> (FR-10)."""
    roots: list[str] = []
    # Check internal storage
    check_internal = adb.shell(serial, "test -d /sdcard && echo OK", timeout=10.0, check=False)
    if "OK" in check_internal.stdout:
        roots.append("/sdcard")
    else:
        check_emulated = adb.shell(
            serial, "test -d /storage/emulated/0 && echo OK", timeout=10.0, check=False
        )
        if "OK" in check_emulated.stdout:
            roots.append("/storage/emulated/0")

    # Check SD cards / removable volumes under /storage/<id>
    res = adb.shell(serial, "ls -1 /storage 2>/dev/null", timeout=10.0, check=False)
    if res.returncode == 0:
        for entry in res.stdout.splitlines():
            name = entry.strip()
            if not name or name in ("emulated", "self", "enc_emulated", "knox-emulated"):
                continue
            cand = f"/storage/{name}"
            readable = adb.shell(
                serial, f"test -r {quote_remote_path(cand)} && test -d {quote_remote_path(cand)} && echo OK",
                timeout=10.0,
                check=False,
            )
            if "OK" in readable.stdout:
                roots.append(cand)
    return roots


def find_quick_pick_shortcuts(
    adb: AdbClient,
    serial: str,
    storage_roots: list[str] | None = None,
) -> list[FolderEntry]:
    """Return common media shortcuts that exist on the device (FR-10)."""
    roots = storage_roots or detect_storage_roots(adb, serial)
    if not roots:
        return []
    primary = roots[0]
    shortcuts: list[FolderEntry] = []
    seen_labels: set[str] = set()
    # Batch existence checks in one adb shell call for speed
    checks = []
    candidates: list[tuple[str, str]] = []
    for rel, label in QUICK_PICK_CANDIDATES:
        full = f"{primary.rstrip('/')}/{rel}"
        candidates.append((full, label))
        checks.append(f"test -d {quote_remote_path(full)} && printf '%s\\n' {quote_remote_path(full)}")
    res = adb.shell(serial, "; ".join(checks), timeout=15.0, check=False)
    existing = {line.strip() for line in res.stdout.splitlines() if line.strip()}
    for full, label in candidates:
        if full in existing and label not in seen_labels:
            seen_labels.add(label)
            shortcuts.append(
                FolderEntry(
                    path=full,
                    name=full.rsplit("/", 1)[-1],
                    has_subdirs=True,
                    is_shortcut=True,
                    shortcut_label=label,
                )
            )
    # Also dynamically discover WhatsApp multi-account folders (WhatsApp/accounts/<id>/Media)
    wa_accounts_root = f"{primary.rstrip('/')}/Android/media/com.whatsapp/WhatsApp/accounts"
    wa_res = adb.shell(
        serial,
        f"find {quote_remote_path(wa_accounts_root + '/')} -maxdepth 3 -type d 2>/dev/null",
        timeout=10.0,
        check=False,
    )
    for raw in wa_res.stdout.splitlines():
        p = raw.rstrip("\r\n").replace("//", "/").rstrip("/")
        if p.endswith("/WhatsApp Images") and "WhatsApp Images" not in seen_labels:
            seen_labels.add("WhatsApp Images")
            shortcuts.append(
                FolderEntry(path=p, name="WhatsApp Images", has_subdirs=True, is_shortcut=True, shortcut_label="WhatsApp Images")
            )
        elif p.endswith("/WhatsApp Video") and "WhatsApp Videos" not in seen_labels:
            seen_labels.add("WhatsApp Videos")
            shortcuts.append(
                FolderEntry(path=p, name="WhatsApp Video", has_subdirs=True, is_shortcut=True, shortcut_label="WhatsApp Videos")
            )
    return shortcuts


def list_subfolders(adb: AdbClient, serial: str, folder_path: str) -> list[FolderEntry]:
    """Lazy-list immediate subdirectories of a folder on the phone (FR-10).

    Appends a trailing slash so symlink roots like `/sdcard -> /storage/self/primary`
    are traversed reliably by Android toybox `find`.
    """
    norm_parent = folder_path.rstrip("/")
    q = quote_remote_path(norm_parent + "/")
    cmd = f"find {q} -mindepth 1 -maxdepth 1 -type d 2>/dev/null"
    res = adb.shell(serial, cmd, timeout=30.0, check=False)
    entries: list[FolderEntry] = []
    for raw in res.stdout.splitlines():
        sub = raw.rstrip("\r\n").replace("//", "/").rstrip("/")
        if not sub or sub == norm_parent:
            continue
        name = sub.rsplit("/", 1)[-1]
        if name in EXCLUDED_DIR_NAMES or name.startswith("."):
            continue
        entries.append(FolderEntry(path=sub, name=name, has_subdirs=True))
    entries.sort(key=lambda e: e.name.lower())
    return entries


def _build_extension_find_expr(extensions: Iterable[str]) -> str:
    clauses = [f"-iname {quote_remote_path('*' + ext)}" for ext in sorted(extensions)]
    return "\\( " + " -o ".join(clauses) + " \\)"


def discover_media_files(
    adb: AdbClient,
    serial: str,
    root_path: str,
    *,
    recursive: bool = True,
    include_raw: bool = True,
    timeout: float = 120.0,
) -> list[RemoteFile]:
    """Discover media files under `root_path` using find + stat (Section 7.2).

    Handles spaces, unicode, apostrophes, `$`, and leading dashes safely.
    """
    # Append trailing slash so symlink roots like `/sdcard` are traversed by toybox `find`
    norm_root = root_path.rstrip("/") + "/"
    q_root = quote_remote_path(norm_root)
    depth_flag = "" if recursive else "-maxdepth 1 "
    ext_expr = _build_extension_find_expr(ALL_MEDIA_EXTENSIONS)

    # Primary: single-pass find -exec stat -c '%s %Y %n' {} +
    cmd = (
        f"find {q_root} {depth_flag}-type f {ext_expr} "
        f"-exec stat -c '%s %Y %n' {{}} + 2>/dev/null"
    )
    res = adb.shell(serial, cmd, timeout=timeout, check=False)
    files = parse_stat_lines(res.stdout.replace("//", "/"), include_raw=include_raw)

    # Fallback: if find returned non-zero and empty output (older shell without `-iname` or `+`),
    # try `-type f` + stat one-by-one or xargs-free while loop.
    if not files and res.returncode != 0:
        fallback_cmd = (
            f"find {q_root} {depth_flag}-type f 2>/dev/null | "
            f"while IFS= read -r f; do stat -c '%s %Y %n' \"$f\" 2>/dev/null; done"
        )
        res2 = adb.shell(serial, fallback_cmd, timeout=timeout, check=False)
        files = parse_stat_lines(res2.stdout.replace("//", "/"), include_raw=include_raw)

    files.sort(key=lambda f: f.path)
    return files


def stat_remote_file(adb: AdbClient, serial: str, remote_path: str) -> tuple[int, int] | None:
    """Return (size, mtime) for a single remote file, or None if missing."""
    q = quote_remote_path(remote_path)
    try:
        res = adb.shell(serial, f"stat -c '%s %Y' {q} 2>/dev/null", timeout=15.0, check=False)
    except AdbError:
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    parts = res.stdout.strip().split()
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def get_volume_root_for_path(remote_path: str, storage_roots: list[str] | None = None) -> str:
    """Determine which storage volume (/sdcard or /storage/<id>) holds `remote_path`.

    Crucial for Section 7.2 stage 7/9: staging MUST be on the same volume so `mv -f`
    is an atomic rename rather than a cross-filesystem copy!
    """
    norm = remote_path.rstrip("/")
    if storage_roots:
        # Match longest root prefix first
        for root in sorted(storage_roots, key=len, reverse=True):
            r = root.rstrip("/")
            if norm == r or norm.startswith(r + "/"):
                return r
    if norm.startswith("/sdcard/") or norm == "/sdcard":
        return "/sdcard"
    if norm.startswith("/storage/emulated/0/") or norm == "/storage/emulated/0":
        return "/storage/emulated/0"
    if norm.startswith("/storage/"):
        parts = norm.split("/")
        if len(parts) >= 3:
            return f"/storage/{parts[2]}"
    return "/sdcard"


# ---- Selection Rules + Exceptions & Filtering (FR-11, FR-13) ----


@dataclass
class MediaFilter:
    media_type: MediaType | None = None  # None = all
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    min_mtime: int | None = None
    max_mtime: int | None = None
    name_query: str = ""
    only_unprocessed: bool = False
    sort_by: str = "largest"  # "largest", "newest", "oldest", "name"

    def matches(self, f: RemoteFile) -> bool:
        if self.media_type is not None and f.media_type != self.media_type:
            return False
        if self.min_size_bytes is not None and f.size < self.min_size_bytes:
            return False
        if self.max_size_bytes is not None and f.size > self.max_size_bytes:
            return False
        if self.min_mtime is not None and f.mtime < self.min_mtime:
            return False
        if self.max_mtime is not None and f.mtime > self.max_mtime:
            return False
        if self.only_unprocessed and f.already_processed:
            return False
        if self.name_query:
            q = self.name_query.lower()
            if q not in f.name.lower() and q not in f.path.lower():
                return False
        return True

    def apply(self, files: list[RemoteFile]) -> list[RemoteFile]:
        filtered = [f for f in files if self.matches(f)]
        if self.sort_by == "largest":
            filtered.sort(key=lambda f: (-f.size, f.name.lower()))
        elif self.sort_by == "newest":
            filtered.sort(key=lambda f: (-f.mtime, f.name.lower()))
        elif self.sort_by == "oldest":
            filtered.sort(key=lambda f: (f.mtime, f.name.lower()))
        else:
            filtered.sort(key=lambda f: f.name.lower())
        return filtered


def _is_under_folder(path: str, folder: str) -> bool:
    f = folder.rstrip("/")
    return path == f or path.startswith(f + "/")


@dataclass
class SelectionModel:
    """Stores folder selection as rule + exceptions (FR-11) with tri-state support."""

    included_folders: set[str] = field(default_factory=set)
    excluded_folders: set[str] = field(default_factory=set)
    included_files: set[str] = field(default_factory=set)
    excluded_files: set[str] = field(default_factory=set)

    def select_folder(self, folder: str) -> None:
        f = folder.rstrip("/")
        # Remove descendant overrides
        self.excluded_folders = {x for x in self.excluded_folders if not _is_under_folder(x, f)}
        self.excluded_files = {x for x in self.excluded_files if not _is_under_folder(x, f)}
        self.included_files = {x for x in self.included_files if not _is_under_folder(x, f)}
        self.included_folders.add(f)

    def deselect_folder(self, folder: str) -> None:
        f = folder.rstrip("/")
        self.included_folders = {x for x in self.included_folders if not _is_under_folder(x, f)}
        self.included_files = {x for x in self.included_files if not _is_under_folder(x, f)}
        self.excluded_files = {x for x in self.excluded_files if not _is_under_folder(x, f)}
        # If an ancestor folder is still included, record an explicit exclusion for this subfolder
        if any(_is_under_folder(f, anc) and anc != f for anc in self.included_folders):
            self.excluded_folders.add(f)

    def select_file(self, path: str) -> None:
        self.excluded_files.discard(path)
        if not self._folder_rule_includes(path):
            self.included_files.add(path)

    def deselect_file(self, path: str) -> None:
        self.included_files.discard(path)
        if self._folder_rule_includes(path):
            self.excluded_files.add(path)

    def _folder_rule_includes(self, path: str) -> bool:
        """Most-specific matching folder rule wins."""
        best_inc = -1
        best_exc = -1
        for f in self.included_folders:
            if _is_under_folder(path, f):
                best_inc = max(best_inc, len(f))
        for f in self.excluded_folders:
            if _is_under_folder(path, f):
                best_exc = max(best_exc, len(f))
        return best_inc > best_exc

    def is_file_selected(self, path: str) -> bool:
        if path in self.excluded_files:
            return False
        if path in self.included_files:
            return True
        return self._folder_rule_includes(path)

    def folder_check_state(self, folder: str, known_files: Iterable[RemoteFile] | None = None) -> CheckState:
        """Compute tri-state (NONE / PARTIAL / ALL) for a folder."""
        f = folder.rstrip("/")
        if known_files is not None:
            in_folder = [item for item in known_files if _is_under_folder(item.path, f)]
            if in_folder:
                selected_count = sum(1 for item in in_folder if self.is_file_selected(item.path))
                if selected_count == 0:
                    return CheckState.NONE
                if selected_count == len(in_folder):
                    return CheckState.ALL
                return CheckState.PARTIAL

        # Pure rule-based calculation when folder contents are not yet loaded
        rule_on = self._folder_rule_includes(f)
        if rule_on:
            has_exc = any(_is_under_folder(x, f) and x != f for x in self.excluded_folders) or any(
                _is_under_folder(x, f) for x in self.excluded_files
            )
            return CheckState.PARTIAL if has_exc else CheckState.ALL
        has_inc = any(_is_under_folder(x, f) and x != f for x in self.included_folders) or any(
            _is_under_folder(x, f) for x in self.included_files
        )
        return CheckState.PARTIAL if has_inc else CheckState.NONE

    # Bulk actions (FR-13)
    def select_all_videos(self, files: Iterable[RemoteFile]) -> None:
        for f in files:
            if f.media_type == MediaType.VIDEO:
                self.select_file(f.path)

    def select_larger_than(self, files: Iterable[RemoteFile], min_bytes: int) -> None:
        for f in files:
            if f.size > min_bytes:
                self.select_file(f.path)

    def invert_selection(self, files: Iterable[RemoteFile]) -> None:
        for f in files:
            if self.is_file_selected(f.path):
                self.deselect_file(f.path)
            else:
                self.select_file(f.path)

    def selected_files(self, files: Iterable[RemoteFile]) -> list[RemoteFile]:
        return [f for f in files if self.is_file_selected(f.path)]

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "included_folders": sorted(self.included_folders),
            "excluded_folders": sorted(self.excluded_folders),
            "included_files": sorted(self.included_files),
            "excluded_files": sorted(self.excluded_files),
        }

    @classmethod
    def from_dict(cls, data: dict[str, list[str]]) -> SelectionModel:
        return cls(
            included_folders=set(data.get("included_folders", [])),
            excluded_folders=set(data.get("excluded_folders", [])),
            included_files=set(data.get("included_files", [])),
            excluded_files=set(data.get("excluded_files", [])),
        )
