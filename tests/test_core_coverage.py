"""Additional unit tests covering mocked FFmpeg/ffprobe paths, duty-cycle limiter, and archive pruning."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from reclaim.core.adb import SubprocessAdbClient
from reclaim.core.archive import prune_expired_archives
from reclaim.core.encoders import (
    AmfAv1Backend,
    AmfH264Backend,
    CpuSvtAv1Backend,
    CpuX264Backend,
    EncodeRequest,
    NvencAv1Backend,
    NvencH264Backend,
    QsvAv1Backend,
    QsvH264Backend,
    VaapiAv1Backend,
    VaapiH264Backend,
)
from reclaim.core.hw_detect import (
    EncoderProbeResult,
    HardwareProbeReport,
    list_ffmpeg_encoders,
    probe_encoders,
    select_video_backend,
)
from reclaim.core.media_probe import extract_gps_match, probe_video
from reclaim.core.profiles import profile_from_preset
from reclaim.core.resource_limiter import GpuMonitor, ProcessDutyCycleLimiter, set_host_keep_awake
from reclaim.core.types import MediaProbeInfo, MediaType, SkipReason
from reclaim.core.verify import verify_photo, verify_video
from reclaim.core.video_encode import encode_video


def test_remaining_encoder_builders(tmp_path: Path) -> None:
    probe = MediaProbeInfo(
        media_type=MediaType.VIDEO,
        size_bytes=20_000_000,
        width=1920,
        height=1080,
        duration_sec=10.0,
        video_stream_count=1,
        audio_stream_count=1,
    )
    prof = profile_from_preset("balanced").model_copy(update={"allow_av1": True})
    req = EncodeRequest(tmp_path / "in.mp4", tmp_path / "out.mp4", probe, prof, threads=2)
    ff = Path("ffmpeg")

    for backend in (
        CpuX264Backend(),
        CpuSvtAv1Backend(),
        NvencH264Backend(),
        NvencAv1Backend(),
        QsvH264Backend(),
        QsvAv1Backend(),
        AmfH264Backend(),
        AmfAv1Backend(),
        VaapiH264Backend(),
        VaapiAv1Backend(),
    ):
        args = backend.build_full_args(ff, req)
        assert "-c:v" in args and backend.encoder_name in args
        pargs = backend.build_probe_args(ff)
        assert backend.encoder_name in pargs


def test_hw_detect_mocked_probe_and_cache(tmp_path: Path) -> None:
    fake_ff = tmp_path / "ffmpeg.exe"
    fake_ff.write_bytes(b"fake")

    enc_list_out = (
        "Encoders:\n"
        " V..... libx265              libx265 H.265\n"
        " V..... hevc_nvenc           NVIDIA NVENC hevc\n"
        " V..... hevc_qsv             Intel QSV hevc\n"
    )

    def _fake_run(cmd, **_kwargs):
        if "-encoders" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=enc_list_out, stderr="")
        if "hevc_nvenc" in cmd or "libx265" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No QSV device")

    with (
        patch("reclaim.core.hw_detect.subprocess.run", side_effect=_fake_run),
        patch("reclaim.core.hw_detect._cache_file_path", return_value=tmp_path / "cache.json"),
    ):
        listed = list_ffmpeg_encoders(fake_ff)
        assert "hevc_nvenc" in listed and "libx265" in listed

        rep = probe_encoders(fake_ff, use_cache=True, force_reprobe=True)
        assert not rep.from_cache
        assert rep.works("hevc_nvenc")
        assert rep.works("libx265")
        assert not rep.works("hevc_qsv")
        assert "NVENC" in rep.summary_reason("hevc")

        # Second call loads from cache
        rep2 = probe_encoders(fake_ff, use_cache=True, force_reprobe=False)
        assert rep2.from_cache
        assert rep2.working_names() == rep.working_names()

        # Manual override selection
        prof_man = profile_from_preset("balanced").model_copy(update={"manual_encoder": "libx265"})
        chosen, fb, _ = select_video_backend(rep2, prof_man)
        assert chosen.encoder_name == "libx265" and fb is None


def test_video_encode_mocked_gpu_failure_falls_back_to_cpu(tmp_path: Path) -> None:
    in_vid = tmp_path / "in.mp4"
    out_vid = tmp_path / "out.mp4"
    in_vid.write_bytes(b"0" * 500_000)

    probe = MediaProbeInfo(
        media_type=MediaType.VIDEO,
        size_bytes=500_000,
        width=1920,
        height=1080,
        duration_sec=10.0,
        video_stream_count=1,
        audio_stream_count=1,
    )
    hw = HardwareProbeReport(
        ffmpeg_path="ffmpeg",
        probed_at=time.time(),
        results=[
            EncoderProbeResult("hevc_nvenc", "nvenc", "hevc", "NVIDIA NVENC H.265", True, True, True),
            EncoderProbeResult("libx265", "cpu", "hevc", "CPU H.265 (libx265)", False, True, True),
        ],
    )
    prof = profile_from_preset("balanced")

    class _FakePopen:
        def __init__(self, cmd, **_kwargs):
            self.pid = os.getpid()
            self._cmd = cmd
            self._is_gpu = "hevc_nvenc" in cmd
            if not self._is_gpu:
                Path(cmd[-1]).write_bytes(b"1" * 150_000)
                self.stdout = iter(["out_time_us=5000000\n", "progress=continue\n", "progress=end\n"])
                self.stderr = iter([])
                self.returncode = 0
            else:
                self.stdout = iter([])
                self.stderr = iter(["NVENC session limit exceeded\n"])
                self.returncode = 1

        def wait(self, timeout=None):
            return self.returncode

        def terminate(self):
            pass

        def kill(self):
            pass

    prog_events = []
    with (
        patch("reclaim.core.video_encode.subprocess.Popen", side_effect=_FakePopen),
        patch("reclaim.core.video_encode.apply_below_normal_priority"),
    ):
        res = encode_video(
            in_vid,
            out_vid,
            probe,
            prof,
            hw,
            ffmpeg_path=Path("ffmpeg"),
            progress_cb=lambda p: prog_events.append(p.percent),
        )
    assert res.success
    assert res.encoder_name == "libx265"
    assert res.used_cpu_fallback is True
    assert "NVENC session limit" in res.fallback_reason
    assert prog_events

    # Also verify forced GPU backend falls back to CPU on CPU-only hosts (e.g. Linux CI runners)
    hw_cpu_only = HardwareProbeReport(
        ffmpeg_path="ffmpeg",
        probed_at=time.time(),
        results=[
            EncoderProbeResult("libx265", "cpu", "hevc", "CPU H.265 (libx265)", False, True, True),
        ],
    )
    from reclaim.core.encoders import NvencHevcBackend

    out_vid2 = tmp_path / "out2.mp4"
    with (
        patch("reclaim.core.video_encode.subprocess.Popen", side_effect=_FakePopen),
        patch("reclaim.core.video_encode.apply_below_normal_priority"),
    ):
        res_cpu = encode_video(
            in_vid,
            out_vid2,
            probe,
            prof,
            hw_cpu_only,
            ffmpeg_path=Path("ffmpeg"),
            force_backend=NvencHevcBackend(),
        )
    assert res_cpu.success
    assert res_cpu.encoder_name == "libx265"
    assert res_cpu.used_cpu_fallback is True


def test_verify_video_mocked_pass_and_failure_checks(tmp_path: Path) -> None:
    orig = tmp_path / "orig.mp4"
    comp = tmp_path / "comp.mp4"
    orig.write_bytes(b"a" * 1_000_000)
    comp.write_bytes(b"b" * 300_000)

    orig_probe = MediaProbeInfo(
        media_type=MediaType.VIDEO,
        size_bytes=1_000_000,
        width=1920,
        height=1080,
        duration_sec=20.0,
        fps=30.0,
        video_stream_count=1,
        audio_stream_count=1,
        rotation=0,
        creation_time="2024-06-01T10:00:00Z",
        location_tag="+37.42-122.08/",
    )
    good_ffprobe = {
        "format": {
            "duration": "20.05",
            "bit_rate": "1200000",
            "tags": {"creation_time": "2024-06-01T10:00:00Z", "location": "+37.42-122.08/"},
        },
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "width": 1920,
                "height": 1080,
                "r_frame_rate": "30/1",
                "avg_frame_rate": "30/1",
                "pix_fmt": "yuv420p",
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }

    def _fake_run(cmd, **_kwargs):
        if "ffprobe" in cmd[0]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(good_ffprobe), stderr="")
        if "ssim" in " ".join(cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="SSIM Y:0.985 All:0.982 (17.5)")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    prof = profile_from_preset("balanced")
    with (
        patch("reclaim.core.verify.subprocess.run", side_effect=_fake_run),
        patch("reclaim.core.media_probe.subprocess.run", side_effect=_fake_run),
    ):
        ver = verify_video(
            orig, comp, orig_probe, prof, ffmpeg_path=Path("ffmpeg"), ffprobe_path=Path("ffprobe")
        )
        assert ver.passed, ver.errors
        assert ver.ssim == 0.982

        # Quick mode check
        prof_q = prof.model_copy(update={"verify_mode": "quick"})
        ver_q = verify_video(
            orig, comp, orig_probe, prof_q, ffmpeg_path=Path("ffmpeg"), ffprobe_path=Path("ffprobe")
        )
        assert ver_q.passed

        # probe_video direct path
        vp = probe_video(comp, ffprobe_path=Path("ffprobe"))
        assert vp.width == 1920 and not vp.corrupt

    # No-gain photo check
    assert verify_photo(orig, orig, orig_probe, prof).skip_reason == SkipReason.NO_GAIN
    assert extract_gps_match("+37.42 -122.08/", "+37.42-122.08")


def test_duty_cycle_limiter_suspends_and_guarantees_resume() -> None:
    limits = profile_from_preset("balanced").resources.model_copy(
        update={"gpu_usage_limit_percent": 50, "pause_when_gpu_busy_percent": 90}
    )
    fake_mon = MagicMock(spec=GpuMonitor)
    fake_mon.available = True
    fake_mon.sample.return_value = (85.0, 85.0)

    fake_proc = MagicMock()
    fake_proc.is_running.return_value = True

    pause_ev = threading.Event()
    cancel_ev = threading.Event()
    with patch("reclaim.core.resource_limiter.psutil.Process", return_value=fake_proc):
        lim = ProcessDutyCycleLimiter(
            pid=99999,
            limits=limits,
            gpu_monitor=fake_mon,
            is_gpu_encode=True,
            pause_event=pause_ev,
            cancel_event=cancel_ev,
            slice_sec=0.20,
        )
        lim.start()
        time.sleep(0.35)
        lim.stop()

    # Suspended due to 85% > 50% cap, then guaranteed resumed in finally!
    assert fake_proc.suspend.called
    assert fake_proc.resume.called
    set_host_keep_awake(True)
    set_host_keep_awake(False)

    # Headless Windows (windows_perf returning no counters) must auto-disable after first probe
    mon = GpuMonitor.__new__(GpuMonitor)
    mon._nvml_ready = False
    mon._nvml_handle = None
    mon._backend = "windows_perf"
    mon._supports_encode_engine = True
    mon._cache_lock = threading.Lock()
    mon._last_sample_ts = 0.0
    mon._cached_sample = (None, None)
    with patch.object(GpuMonitor, "_sample_windows_gpu_engine", return_value=(None, None)) as m_win:
        assert mon.sample() == (None, None)
        assert not mon.available
        assert mon.sample() == (None, None)
        assert m_win.call_count == 1


def test_archive_retention_pruning(tmp_path: Path) -> None:
    old_run = tmp_path / "Pixel_8-S1" / "20240101_000000_aaaaaa"
    new_run = tmp_path / "Pixel_8-S1" / "20261215_000000_bbbbbb"
    old_run.mkdir(parents=True)
    new_run.mkdir(parents=True)
    now = time.time()
    os.utime(old_run, (now - 40 * 86400, now - 40 * 86400))
    os.utime(new_run, (now - 2 * 86400, now - 2 * 86400))

    removed = prune_expired_archives(tmp_path, retention_days=30, now=now)
    assert removed == [old_run]
    assert not old_run.exists()
    assert new_run.exists()


def test_subprocess_adb_client_mocked_commands(tmp_path: Path) -> None:
    fake_adb = tmp_path / "adb.exe"
    fake_adb.write_bytes(b"")
    client = SubprocessAdbClient(adb_path=fake_adb)

    def _fake_run(cmd, **_kwargs):
        if "version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="Android Debug Bridge version 1.0.41\n", stderr="")
        if "devices" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="List of devices attached\nSER99 device model:Pixel_8\n", stderr=""
            )
        if "getprop" in cmd[-1]:
            return subprocess.CompletedProcess(cmd, 0, stdout="14\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    with patch("reclaim.core.adb.subprocess.run", side_effect=_fake_run):
        assert "1.0.41" in client.version()
        devs = client.list_devices(enrich=True)
        assert len(devs) == 1 and devs[0].serial == "SER99"
        assert client.is_device_connected("SER99")
        assert client.shell("SER99", "echo ok").stdout.strip() == "ok"
        local_f = tmp_path / "sample.jpg"
        local_f.write_bytes(b"hello")
        client.pull("SER99", "/sdcard/a.jpg", tmp_path / "pulled.jpg")
        client.push("SER99", local_f, "/sdcard/b.jpg")
