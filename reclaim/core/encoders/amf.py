"""AMD AMF (Windows) encoder backends (FR-51, FR-52)."""

from __future__ import annotations

from reclaim.core.encoders.base import EncodeRequest, VideoEncoderBackend
from reclaim.core.types import EffortLevel

_AMF_EFFORT_MAP = {
    EffortLevel.FAST: "speed",
    EffortLevel.BALANCED: "balanced",
    EffortLevel.THOROUGH: "quality",
}


class AmfHevcBackend(VideoEncoderBackend):
    encoder_name = "hevc_amf"
    family = "amf"
    codec = "hevc"
    display_name = "AMD AMF H.265"
    is_gpu = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        quality = _AMF_EFFORT_MAP.get(req.profile.video_effort, "balanced")
        qp = str(req.profile.video_gpu_cq)
        return [
            "-c:v",
            "hevc_amf",
            "-quality",
            quality,
            "-rc",
            "cqp",
            "-qp_i",
            qp,
            "-qp_p",
            qp,
            "-pix_fmt",
            "yuv420p",
        ]


class AmfH264Backend(VideoEncoderBackend):
    encoder_name = "h264_amf"
    family = "amf"
    codec = "h264"
    display_name = "AMD AMF H.264"
    is_gpu = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        quality = _AMF_EFFORT_MAP.get(req.profile.video_effort, "balanced")
        qp = str(req.profile.video_gpu_cq)
        return [
            "-c:v",
            "h264_amf",
            "-quality",
            quality,
            "-rc",
            "cqp",
            "-qp_i",
            qp,
            "-qp_p",
            qp,
            "-pix_fmt",
            "yuv420p",
        ]


class AmfAv1Backend(VideoEncoderBackend):
    encoder_name = "av1_amf"
    family = "amf"
    codec = "av1"
    display_name = "AMD AMF AV1"
    is_gpu = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        quality = _AMF_EFFORT_MAP.get(req.profile.video_effort, "balanced")
        qp = str(req.profile.video_gpu_cq)
        return [
            "-c:v",
            "av1_amf",
            "-quality",
            quality,
            "-rc",
            "cqp",
            "-qp_i",
            qp,
            "-qp_p",
            qp,
            "-pix_fmt",
            "yuv420p",
        ]
