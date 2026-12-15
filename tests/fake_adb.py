"""Fake ADB client simulating Android devices, filesystems, toybox commands, and fault injection."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import shlex
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from reclaim.core.adb import (
    AdbDisconnectedError,
    AdbError,
    AdbUnauthorizedError,
    CommandResult,
)
from reclaim.core.types import DeviceConnectionState, DeviceInfo


@dataclass
class FakeDevice:
    serial: str
    root_dir: Path
    state: DeviceConnectionState = DeviceConnectionState.DEVICE
    model: str = "Pixel_8"
    android_version: str = "14"
    sdk_int: int = 34
    installed_packages: list[str] = field(default_factory=list)
    free_bytes: int = 20 * 1024**3
    total_bytes: int = 128 * 1024**3
    available_hash_tools: set[str] = field(default_factory=lambda: {"sha256sum", "sha1sum", "md5sum"})
    settings: dict[str, str] = field(
        default_factory=lambda: {
            "stay_on_while_plugged_in": "0",
            "wifi_on": "1",
            "mobile_data": "1",
        }
    )
    mediastore_dates: dict[str, int] = field(default_factory=dict)
    rescanned_paths: list[str] = field(default_factory=list)
    corrupt_next_push: bool = False
    sd_card_id: str | None = None


class FakeAdbClient:
    """In-process mock ADB client backed by host temp directories for deterministic tests."""

    def __init__(self, tmp_root: Path) -> None:
        self.tmp_root = tmp_root
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.devices: dict[str, FakeDevice] = {}
        self.shell_history: list[tuple[str, str]] = []
        self.fault_hook: Callable[[str, str, str], None] | None = None

    def add_device(
        self,
        serial: str = "FAKE123456",
        *,
        model: str = "Pixel_8",
        android_version: str = "14",
        sdk_int: int = 34,
        state: DeviceConnectionState = DeviceConnectionState.DEVICE,
        installed_packages: list[str] | None = None,
        sd_card_id: str | None = None,
    ) -> FakeDevice:
        dev_root = self.tmp_root / serial
        (dev_root / "sdcard").mkdir(parents=True, exist_ok=True)
        if sd_card_id:
            (dev_root / "storage" / sd_card_id).mkdir(parents=True, exist_ok=True)
        dev = FakeDevice(
            serial=serial,
            root_dir=dev_root,
            state=state,
            model=model,
            android_version=android_version,
            sdk_int=sdk_int,
            installed_packages=list(installed_packages or []),
            sd_card_id=sd_card_id,
        )
        self.devices[serial] = dev
        return dev

    def put_file(
        self,
        serial: str,
        remote_path: str,
        data: bytes,
        mtime: int | None = None,
    ) -> Path:
        dev = self.devices[serial]
        host_path = self._resolve_path(dev, remote_path)
        host_path.parent.mkdir(parents=True, exist_ok=True)
        host_path.write_bytes(data)
        if mtime is not None:
            os.utime(host_path, (mtime, mtime))
            dev.mediastore_dates[remote_path] = mtime * 1000
        return host_path

    def read_file(self, serial: str, remote_path: str) -> bytes:
        dev = self.devices[serial]
        return self._resolve_path(dev, remote_path).read_bytes()

    def exists(self, serial: str, remote_path: str) -> bool:
        dev = self.devices[serial]
        return self._resolve_path(dev, remote_path).exists()

    def get_mtime(self, serial: str, remote_path: str) -> int:
        dev = self.devices[serial]
        return int(self._resolve_path(dev, remote_path).stat().st_mtime)

    def _resolve_path(self, dev: FakeDevice, remote_path: str) -> Path:
        norm = remote_path.strip()
        if norm.startswith("/storage/emulated/0"):
            norm = "/sdcard" + norm[len("/storage/emulated/0") :]
        rel = norm.lstrip("/")
        return dev.root_dir / Path(rel)

    def _check_connected(self, serial: str) -> FakeDevice:
        dev = self.devices.get(serial)
        if dev is None:
            raise AdbDisconnectedError(f"device '{serial}' not found")
        if dev.state == DeviceConnectionState.UNAUTHORIZED:
            raise AdbUnauthorizedError("device unauthorized")
        if dev.state != DeviceConnectionState.DEVICE:
            raise AdbDisconnectedError(f"device '{serial}' is {dev.state.value}")
        return dev

    def version(self) -> str:
        return "Android Debug Bridge version 1.0.41 (FakeADB)"

    def list_devices(self, enrich: bool = True) -> list[DeviceInfo]:
        out: list[DeviceInfo] = []
        for dev in self.devices.values():
            info = DeviceInfo(
                serial=dev.serial,
                state=dev.state,
                model=dev.model,
                android_version=dev.android_version if enrich and dev.state == DeviceConnectionState.DEVICE else "",
                sdk_int=dev.sdk_int if enrich and dev.state == DeviceConnectionState.DEVICE else 0,
            )
            out.append(info)
        return out

    def get_prop(self, serial: str, prop: str) -> str:
        dev = self._check_connected(serial)
        mapping = {
            "ro.build.version.release": dev.android_version,
            "ro.build.version.sdk": str(dev.sdk_int),
            "ro.product.model": dev.model,
        }
        return mapping.get(prop, "")

    def is_device_connected(self, serial: str) -> bool:
        dev = self.devices.get(serial)
        return dev is not None and dev.state == DeviceConnectionState.DEVICE

    def pull(
        self,
        serial: str,
        remote_path: str,
        local_path: Path,
        timeout: float = 600.0,
    ) -> None:
        if self.fault_hook:
            self.fault_hook("pull", serial, remote_path)
        dev = self._check_connected(serial)
        src = self._resolve_path(dev, remote_path)
        if not src.is_file():
            raise AdbError(f"remote object '{remote_path}' does not exist")
        local_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, local_path)

    def push(
        self,
        serial: str,
        local_path: Path,
        remote_path: str,
        timeout: float = 600.0,
    ) -> None:
        if self.fault_hook:
            self.fault_hook("push", serial, remote_path)
        dev = self._check_connected(serial)
        if not local_path.is_file():
            raise FileNotFoundError(local_path)
        size = local_path.stat().st_size
        if size > dev.free_bytes:
            raise AdbError("No space left on device")
        dst = self._resolve_path(dev, remote_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = local_path.read_bytes()
        if dev.corrupt_next_push and len(data) > 0:
            dev.corrupt_next_push = False
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        dst.write_bytes(data)

    def shell(
        self,
        serial: str,
        command: str,
        timeout: float = 30.0,
        check: bool = True,
    ) -> CommandResult:
        self.shell_history.append((serial, command))
        if self.fault_hook:
            self.fault_hook("shell", serial, command)
        dev = self._check_connected(serial)

        # Strip benign `2>/dev/null`
        cleaned = re.sub(r"\s*2>/dev/null", "", command).strip()
        res = self._exec_shell(dev, cleaned)
        if check and res.returncode != 0:
            raise AdbError(f"FakeADB shell failed ({res.returncode}): {res.stderr or res.stdout}")
        return res

    def _exec_shell(self, dev: FakeDevice, cmd: str) -> CommandResult:
        # Handle `;`-separated batch commands used by quick-pick shortcut probes
        if "; " in cmd and cmd.startswith("test -d "):
            outputs = []
            for part in cmd.split("; "):
                sub = self._exec_shell(dev, part.strip())
                if sub.stdout:
                    outputs.append(sub.stdout.rstrip("\n"))
            return CommandResult(0, "\n".join(outputs) + ("\n" if outputs else ""), "")

        # Handle `&&` chained POSIX commands (used by batched verify/replace/mkdir+touch)
        if " && " in cmd and not cmd.startswith("test "):
            outputs = []
            for seg in cmd.split(" && "):
                s = seg.strip()
                ignore_fail = False
                if s.startswith("(") and s.endswith(")"):
                    s = s[1:-1].strip()
                if s.endswith("|| true"):
                    s = s[: -len("|| true")].strip()
                    ignore_fail = True
                sub = self._exec_shell(dev, s)
                if sub.stdout:
                    outputs.append(sub.stdout.rstrip("\n"))
                if sub.returncode != 0 and not ignore_fail:
                    return CommandResult(sub.returncode, "\n".join(outputs), sub.stderr)
            return CommandResult(0, "\n".join(outputs) + ("\n" if outputs else ""), "")

        # Handle `test -d X && echo OK` / `test -r X && test -d X && echo OK` / `test -d X && printf ...`
        if " && " in cmd and cmd.startswith("test "):
            segments = [s.strip() for s in cmd.split(" && ")]
            for seg in segments[:-1]:
                toks = shlex.split(seg)
                if len(toks) == 3 and toks[0] == "test":
                    p = self._resolve_path(dev, toks[2])
                    if toks[1] == "-d" and not p.is_dir():
                        return CommandResult(1, "", "")
                    if toks[1] == "-f" and not p.is_file():
                        return CommandResult(1, "", "")
                    if toks[1] == "-r" and not p.exists():
                        return CommandResult(1, "", "")
            last_toks = shlex.split(segments[-1])
            if last_toks and last_toks[0] == "echo":
                return CommandResult(0, " ".join(last_toks[1:]) + "\n", "")
            if len(last_toks) >= 3 and last_toks[0] == "printf":
                return CommandResult(0, last_toks[2] + "\n", "")
            return CommandResult(0, "", "")

        tokens = shlex.split(cmd)
        if not tokens:
            return CommandResult(0, "", "")
        op = tokens[0]

        if op == "getprop" and len(tokens) >= 2:
            return CommandResult(0, self.get_prop(dev.serial, tokens[1]) + "\n", "")

        if op == "ls" and "/storage" in tokens:
            entries = ["emulated", "self"]
            if dev.sd_card_id:
                entries.append(dev.sd_card_id)
            return CommandResult(0, "\n".join(entries) + "\n", "")

        if op == "df":
            total_kb = dev.total_bytes // 1024
            free_kb = dev.free_bytes // 1024
            used_kb = max(0, total_kb - free_kb)
            out = (
                "Filesystem       1K-blocks     Used Available Use% Mounted on\n"
                f"/dev/fuse        {total_kb}  {used_kb}  {free_kb}  50% /storage/emulated\n"
            )
            return CommandResult(0, out, "")

        if op == "mkdir":
            target = tokens[-1]
            self._resolve_path(dev, target).mkdir(parents=True, exist_ok=True)
            return CommandResult(0, "", "")

        if op == "touch":
            return self._exec_touch(dev, tokens[1:])

        if op == "mv":
            # Support `mv -f src dst` and `mv -f -- src dst`
            args = [t for t in tokens[1:] if t not in ("-f", "--")]
            src = self._resolve_path(dev, args[0])
            dst = self._resolve_path(dev, args[1])
            if not src.exists():
                return CommandResult(1, "", f"mv: {args[0]}: No such file")
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
            return CommandResult(0, "", "")

        if op == "rm":
            recursive = any(t in ("-rf", "-r", "-fr") for t in tokens[1:])
            args = [t for t in tokens[1:] if not t.startswith("-")]
            for target in args:
                p = self._resolve_path(dev, target)
                if p.is_dir() and recursive:
                    shutil.rmtree(p, ignore_errors=True)
                elif p.is_file():
                    p.unlink(missing_ok=True)
            return CommandResult(0, "", "")

        if op == "stat":
            return self._exec_stat(dev, tokens[1:])

        if op == "find":
            return self._exec_find(dev, tokens[1:])

        if op in ("sha256sum", "sha1sum", "md5sum"):
            if op not in dev.available_hash_tools:
                return CommandResult(127, "", f"/system/bin/sh: {op}: inaccessible or not found")
            target = [t for t in tokens[1:] if t != "--"][-1]
            p = self._resolve_path(dev, target)
            if not p.is_file():
                return CommandResult(1, "", f"{op}: {target}: No such file")
            algo = {"sha256sum": hashlib.sha256, "sha1sum": hashlib.sha1, "md5sum": hashlib.md5}[op]
            digest = algo(p.read_bytes()).hexdigest()
            return CommandResult(0, f"{digest}  {target}\n", "")

        if op == "which":
            tool = tokens[1]
            if tool in dev.available_hash_tools:
                return CommandResult(0, f"/system/bin/{tool}\n", "")
            return CommandResult(1, "", "")

        if op == "pm" and len(tokens) >= 3 and tokens[1] == "list" and tokens[2] == "packages":
            out = "\n".join(f"package:{pkg}" for pkg in dev.installed_packages)
            return CommandResult(0, out + ("\n" if out else ""), "")

        if op == "settings" and len(tokens) >= 4:
            action, _ns, key = tokens[1], tokens[2], tokens[3]
            if action == "get":
                return CommandResult(0, dev.settings.get(key, "null") + "\n", "")
            if action == "put" and len(tokens) >= 5:
                dev.settings[key] = tokens[4]
                return CommandResult(0, "", "")

        if op == "svc" and len(tokens) >= 3:
            if tokens[1] == "power" and tokens[2] == "stayon" and len(tokens) >= 4:
                val = tokens[3]
                dev.settings["stay_on_while_plugged_in"] = {"usb": "2", "true": "7", "false": "0"}.get(val, val)
                return CommandResult(0, "", "")
            if tokens[1] == "wifi":
                dev.settings["wifi_on"] = "1" if tokens[2] == "enable" else "0"
                return CommandResult(0, "", "")
            if tokens[1] == "data":
                dev.settings["mobile_data"] = "1" if tokens[2] == "enable" else "0"
                return CommandResult(0, "", "")

        if op == "content" and len(tokens) >= 2:
            if tokens[1] == "call" and "--arg" in tokens:
                idx = tokens.index("--arg")
                arg_path = tokens[idx + 1]
                dev.rescanned_paths.append(arg_path)
                p = self._resolve_path(dev, arg_path)
                if p.is_file():
                    dev.mediastore_dates[arg_path] = int(p.stat().st_mtime) * 1000
                return CommandResult(0, "Result: Bundle[{uri=content://media/external/file/42}]\n", "")
            if tokens[1] == "query":
                # Return matching datetaken for queried path
                for remote_p, dt_ms in dev.mediastore_dates.items():
                    if remote_p in cmd or remote_p.rsplit("/", 1)[-1] in cmd:
                        return CommandResult(0, f"Row: 0 datetaken={dt_ms}\n", "")
                return CommandResult(0, "No result found.\n", "")

        if op == "am" and len(tokens) >= 2 and tokens[1] == "broadcast":
            if "-d" in tokens:
                uri = tokens[tokens.index("-d") + 1]
                dev.rescanned_paths.append(uri.replace("file://", ""))
            return CommandResult(0, "Broadcast completed: result=0\n", "")

        return CommandResult(0, "", "")

    def _exec_touch(self, dev: FakeDevice, args: list[str]) -> CommandResult:
        epoch: float | None = None
        i = 0
        targets: list[str] = []
        while i < len(args):
            if args[i] == "-d" and i + 1 < len(args):
                spec = args[i + 1]
                if spec.startswith("@"):
                    epoch = float(spec[1:])
                else:
                    dt = datetime.fromisoformat(spec.replace("Z", "+00:00"))
                    epoch = dt.timestamp()
                i += 2
            elif args[i] == "-t" and i + 1 < len(args):
                spec = args[i + 1]
                # YYYYMMDDhhmm.ss
                dt = datetime.strptime(spec, "%Y%m%d%H%M.%S").replace(tzinfo=UTC)
                epoch = dt.timestamp()
                i += 2
            elif args[i] == "--":
                i += 1
            else:
                targets.append(args[i])
                i += 1
        for t in targets:
            p = self._resolve_path(dev, t)
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists():
                p.write_bytes(b"")
            if epoch is not None:
                os.utime(p, (epoch, epoch))
        return CommandResult(0, "", "")

    def _exec_stat(self, dev: FakeDevice, args: list[str]) -> CommandResult:
        fmt = "%s %Y %n"
        paths: list[str] = []
        i = 0
        while i < len(args):
            if args[i] == "-c" and i + 1 < len(args):
                fmt = args[i + 1]
                i += 2
            elif args[i] == "--":
                i += 1
            else:
                paths.append(args[i])
                i += 1
        lines: list[str] = []
        for remote in paths:
            p = self._resolve_path(dev, remote)
            if not p.exists():
                return CommandResult(1, "", f"stat: {remote}: No such file")
            st = p.stat()
            out = (
                fmt.replace("%s", str(st.st_size))
                .replace("%Y", str(int(st.st_mtime)))
                .replace("%n", remote)
            )
            lines.append(out)
        return CommandResult(0, "\n".join(lines) + ("\n" if lines else ""), "")

    def _exec_find(self, dev: FakeDevice, args: list[str]) -> CommandResult:
        root_remote = args[0]
        root_host = self._resolve_path(dev, root_remote)
        if not root_host.exists():
            return CommandResult(1, "", f"find: {root_remote}: No such file or directory")

        type_filter: str | None = None
        maxdepth: int | None = None
        mindepth: int = 0
        inames: list[str] = []
        exec_stat = "-exec" in args and "stat" in args

        i = 1
        while i < len(args):
            tok = args[i]
            if tok == "-type" and i + 1 < len(args):
                type_filter = args[i + 1]
                i += 2
            elif tok == "-maxdepth" and i + 1 < len(args):
                maxdepth = int(args[i + 1])
                i += 2
            elif tok == "-mindepth" and i + 1 < len(args):
                mindepth = int(args[i + 1])
                i += 2
            elif tok == "-iname" and i + 1 < len(args):
                inames.append(args[i + 1].lower())
                i += 2
            else:
                i += 1

        matched_lines: list[str] = []
        base_prefix = root_remote.rstrip("/")

        for dirpath, dirnames, filenames in os.walk(root_host):
            rel_dir = Path(dirpath).relative_to(root_host)
            depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
            if maxdepth is not None and depth > maxdepth:
                dirnames[:] = []
                continue

            if type_filter == "d":
                for d in sorted(dirnames):
                    sub_depth = depth + 1
                    if sub_depth < mindepth or (maxdepth is not None and sub_depth > maxdepth):
                        continue
                    rel_parts = (*rel_dir.parts, d) if str(rel_dir) != "." else (d,)
                    remote = base_prefix + "/" + "/".join(rel_parts)
                    matched_lines.append(remote)
            elif type_filter in (None, "f"):
                for fname in sorted(filenames):
                    file_depth = depth + 1
                    if file_depth < mindepth or (maxdepth is not None and file_depth > maxdepth):
                        continue
                    if inames and not any(fnmatch.fnmatch(fname.lower(), pat) for pat in inames):
                        continue
                    host_f = Path(dirpath) / fname
                    rel_parts = (*rel_dir.parts, fname) if str(rel_dir) != "." else (fname,)
                    remote = base_prefix + "/" + "/".join(rel_parts)
                    if exec_stat:
                        st = host_f.stat()
                        matched_lines.append(f"{st.st_size} {int(st.st_mtime)} {remote}")
                    else:
                        matched_lines.append(remote)

        return CommandResult(0, "\n".join(matched_lines) + ("\n" if matched_lines else ""), "")
