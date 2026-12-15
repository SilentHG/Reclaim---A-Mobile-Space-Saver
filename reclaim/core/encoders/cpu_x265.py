"""CPU video encoder backends: libx265, libx264, libsvtav1 (FR-27, FR-28, FR-52)."""

from __future__ import annotations

from reclaim.core.encoders.base import EncodeRequest, VideoEncoderBackend
from reclaim.core.types import EffortLevel


class CpuX265Backend(VideoEncoderBackend):
    encoder_name = "libx265"
    family = "cpu"
    codec = "hevc"
    display_name = "CPU H.265 (libx265)"
    is_gpu = False
    supports_hdr10_passthrough = True
    supports_hlg_passthrough = True

    _EFFORT_MAP = {
        EffortLevel.FAST: "veryfast",
        EffortLevel.BALANCED: "medium",
        EffortLevel.THOROUGH: "slow",
    }

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = self._EFFORT_MAP.get(req.profile.video_effort, "medium")
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        pix_fmt = "yuv420p10le" if is_hdr else "yuv420p"
        threads = max(1, req.threads)
        # x265 hard-caps frame-threads at X265_MAX_FRAME_THREADS (16) and FFmpeg maps
        # `-threads` to frameNumThreads, which fails on 16+ core CPUs. Control worker
        # budget via `pools=` and cap `frame-threads=` safely instead.
        frame_threads = min(4, threads)
        x265_params = [f"pools={threads}", f"frame-threads={frame_threads}", "log-level=error"]

        if is_hdr:
            x265_params.extend(["hdr-opt=1", "repeat-headers=1", "colorprim=bt2020", "colormatrix=bt2020nc"])
            if req.probe.hdr_format == "HLG" or req.probe.color_transfer == "arib-std-b67":
                x265_params.append("transfer=arib-std-b67")
            else:
                x265_params.append("transfer=smpte2084")
                if req.probe.master_display:
                    x265_params.append(f"master-display={req.probe.master_display}")
                if req.probe.max_cll:
                    x265_params.append(f"max-cll={req.probe.max_cll}")

        return [
            "-c:v",
            "libx265",
            "-preset",
            preset,
            "-crf",
            str(req.profile.video_cpu_crf),
            "-pix_fmt",
            pix_fmt,
            "-x265-params",
            ":".join(x265_params),
        ]


class CpuX264Backend(VideoEncoderBackend):
    encoder_name = "libx264"
    family = "cpu"
    codec = "h264"
    display_name = "CPU H.264 (libx264)"
    is_gpu = False
    supports_hdr10_passthrough = False
    supports_hlg_passthrough = False

    _EFFORT_MAP = {
        EffortLevel.FAST: "veryfast",
        EffortLevel.BALANCED: "medium",
        EffortLevel.THOROUGH: "slow",
    }

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = self._EFFORT_MAP.get(req.profile.video_effort, "medium")
        return [
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(req.profile.video_cpu_crf),
            "-pix_fmt",
            "yuv420p",
            "-threads",
            str(max(1, req.threads)),
        ]


class CpuSvtAv1Backend(VideoEncoderBackend):
    encoder_name = "libsvtav1"
    family = "cpu"
    codec = "av1"
    display_name = "CPU AV1 (SVT-AV1)"
    is_gpu = False
    supports_hdr10_passthrough = True
    supports_hlg_passthrough = True

    _EFFORT_MAP = {
        EffortLevel.FAST: "8",
        EffortLevel.BALANCED: "6",
        EffortLevel.THOROUGH: "4",
    }

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = self._EFFORT_MAP.get(req.profile.video_effort, "6")
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        pix_fmt = "yuv420p10le" if is_hdr else "yuv420p"
        return [
            "-c:v",
            "libsvtav1",
            "-preset",
            preset,
            "-crf",
            str(min(45, req.profile.video_cpu_crf + 4)),
            "-pix_fmt",
            pix_fmt,
            "-threads",
            str(max(1, req.threads)),
        ]
