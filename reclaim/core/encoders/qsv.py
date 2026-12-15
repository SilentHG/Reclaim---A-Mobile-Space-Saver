"""Intel Quick Sync Video (QSV) encoder backends (FR-51, FR-52)."""

from __future__ import annotations

from reclaim.core.encoders.base import EncodeRequest, VideoEncoderBackend
from reclaim.core.types import EffortLevel

_QSV_EFFORT_MAP = {
    EffortLevel.FAST: "veryfast",
    EffortLevel.BALANCED: "medium",
    EffortLevel.THOROUGH: "veryslow",
}


class QsvHevcBackend(VideoEncoderBackend):
    encoder_name = "hevc_qsv"
    family = "qsv"
    codec = "hevc"
    display_name = "Intel QSV H.265"
    is_gpu = True
    supports_hlg_passthrough = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = _QSV_EFFORT_MAP.get(req.profile.video_effort, "medium")
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        args = [
            "-c:v",
            "hevc_qsv",
            "-preset",
            preset,
            "-global_quality",
            str(req.profile.video_gpu_cq),
        ]
        if is_hdr:
            args.extend(["-profile:v", "main10", "-pix_fmt", "p010le"])
        else:
            args.extend(["-pix_fmt", "nv12"])
        return args


class QsvH264Backend(VideoEncoderBackend):
    encoder_name = "h264_qsv"
    family = "qsv"
    codec = "h264"
    display_name = "Intel QSV H.264"
    is_gpu = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = _QSV_EFFORT_MAP.get(req.profile.video_effort, "medium")
        return [
            "-c:v",
            "h264_qsv",
            "-preset",
            preset,
            "-global_quality",
            str(req.profile.video_gpu_cq),
            "-pix_fmt",
            "nv12",
        ]


class QsvAv1Backend(VideoEncoderBackend):
    encoder_name = "av1_qsv"
    family = "qsv"
    codec = "av1"
    display_name = "Intel QSV AV1"
    is_gpu = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = _QSV_EFFORT_MAP.get(req.profile.video_effort, "medium")
        return [
            "-c:v",
            "av1_qsv",
            "-preset",
            preset,
            "-global_quality",
            str(req.profile.video_gpu_cq),
            "-pix_fmt",
            "nv12",
        ]
