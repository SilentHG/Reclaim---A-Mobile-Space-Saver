"""Persistent ExifTool `-stay_open` worker pool for 40-80x faster photo metadata copying."""

from __future__ import annotations

import atexit
import logging
import os
import queue
import subprocess
import threading
from pathlib import Path

from reclaim import __marker__

logger = logging.getLogger(__name__)


class _ExifToolWorker:
    """Single persistent `exiftool -stay_open True -@ -` process."""

    def __init__(self, exiftool_path: Path) -> None:
        self.exiftool_path = exiftool_path
        self._proc: subprocess.Popen[str] | None = None
        self._start()

    def _start(self) -> None:
        popen_kwargs: dict[str, object] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
            "shell": False,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            [str(self.exiftool_path), "-stay_open", "True", "-@", "-", "-common_args", "-charset", "filename=utf8"],
            **popen_kwargs,  # type: ignore[arg-type]
        )

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def execute(self, args: list[str]) -> bool:
        if not self.is_alive():
            self._start()
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        payload = "\n".join([*args, "-execute"]) + "\n"
        try:
            self._proc.stdin.write(payload)
            self._proc.stdin.flush()
            lines: list[str] = []
            while True:
                line = self._proc.stdout.readline()
                if not line:
                    self.close()
                    return False
                if line.strip() == "{ready}":
                    break
                lines.append(line.strip())
            combined = " ".join(lines).lower()
            return "1 image files updated" in combined or ("error" not in combined and "0 image files updated" not in combined)
        except OSError:
            self.close()
            return False

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.poll() is None and self._proc.stdin:
                self._proc.stdin.write("-stay_open\nFalse\n")
                self._proc.stdin.flush()
                self._proc.wait(timeout=3.0)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        finally:
            self._proc = None


class ExifToolPool:
    """Thread-safe pool of persistent ExifTool processes."""

    def __init__(self, exiftool_path: Path, max_workers: int = 4) -> None:
        self.exiftool_path = exiftool_path
        self.max_workers = max(1, min(8, max_workers))
        self._pool: queue.LifoQueue[_ExifToolWorker] = queue.LifoQueue()
        self._created = 0
        self._lock = threading.Lock()
        self._closed = False
        atexit.register(self.close_all)

    def copy_metadata(
        self,
        src: Path,
        dst: Path,
        resized: bool = False,
        strip_ultra_hdr: bool = False,
    ) -> bool:
        if self._closed:
            return False
        worker: _ExifToolWorker | None = None
        try:
            worker = self._pool.get_nowait()
        except queue.Empty:
            with self._lock:
                if self._created < self.max_workers:
                    self._created += 1
                    try:
                        worker = _ExifToolWorker(self.exiftool_path)
                    except OSError:
                        self._created -= 1
                        return False
            if worker is None:
                worker = self._pool.get()

        args = [
            "-overwrite_original",
            "-TagsFromFile",
            str(src),
            "-all:all",
            "-unsafe",
            f"-XMP:CreatorTool={__marker__}",
            f"-EXIF:UserComment={__marker__}",
        ]
        if resized:
            args.extend(["-ExifImageWidth=", "-ExifImageHeight="])
        if strip_ultra_hdr:
            args.extend(["-XMP-hdrgm:all=", "-XMP-Container:all=", "-MPF:all="])
        args.append(str(dst))

        try:
            return worker.execute(args)
        finally:
            if not self._closed and worker.is_alive():
                self._pool.put(worker)
            else:
                worker.close()
                with self._lock:
                    self._created = max(0, self._created - 1)

    def close_all(self) -> None:
        self._closed = True
        while True:
            try:
                w = self._pool.get_nowait()
                w.close()
            except queue.Empty:
                break


_GLOBAL_POOLS: dict[str, ExifToolPool] = {}
_GLOBAL_LOCK = threading.Lock()


def get_exiftool_pool(exiftool_path: Path, max_workers: int = 4) -> ExifToolPool:
    key = str(exiftool_path.resolve())
    with _GLOBAL_LOCK:
        pool = _GLOBAL_POOLS.get(key)
        if pool is None or pool._closed:
            pool = ExifToolPool(exiftool_path, max_workers=max_workers)
            _GLOBAL_POOLS[key] = pool
        return pool
