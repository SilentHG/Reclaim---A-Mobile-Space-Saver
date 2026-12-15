"""NVIDIA NVENC GPU encoder backends (FR-51, FR-52, FR-27, FR-28)."""

from __future__ import annotations

from reclaim.core.encoders.base import EncodeRequest, VideoEncoderBackend
from reclaim.core.types import EffortLevel

_NVENC_EFFORT_MAP = {
    EffortLevel.FAST: "p3",
    EffortLevel.BALANCED: "p5",
    EffortLevel.THOROUGH: "p7",
}


class NvencHevcBackend(VideoEncoderBackend):
    encoder_name = "hevc_nvenc"
    family = "nvenc"
    codec = "hevc"
    display_name = "NVIDIA NVENC H.265"
    is_gpu = True
    # HDR10 mastering-display side-data passthrough requires validation (FR-27);
    # HLG uses standard BT.2020/arib-std-b67 flags + p010le Main10.
    supports_hdr10_passthrough = False
    supports_hlg_passthrough = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = _NVENC_EFFORT_MAP.get(req.profile.video_effort, "p5")
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        args = [
            "-c:v",
            self.encoder_name,
            "-preset",
            preset,
            "-rc",
            "vbr",
            "-cq",
            str(req.profile.video_gpu_cq),
            "-b:v",
            "0",
        ]
        if is_hdr:
            args.extend(["-profile:v", "main10", "-pix_fmt", "p010le"])
        else:
            args.extend(["-pix_fmt", "yuv420p"])
        return args


class NvencH264Backend(VideoEncoderBackend):
    encoder_name = "h264_nvenc"
    family = "nvenc"
    codec = "h264"
    display_name = "NVIDIA NVENC H.264"
    is_gpu = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = _NVENC_EFFORT_MAP.get(req.profile.video_effort, "p5")
        return [
            "-c:v",
            "h264_nvenc",
            "-preset",
            preset,
            "-rc",
            "vbr",
            "-cq",
            str(req.profile.video_gpu_cq),
            "-b:v",
            "0",
            "-pix_fmt",
            "yuv420p",
        ]


class NvencAv1Backend(VideoEncoderBackend):
    encoder_name = "av1_nvenc"
    family = "nvenc"
    codec = "av1"
    display_name = "NVIDIA NVENC AV1"
    is_gpu = True
    supports_hlg_passthrough = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        preset = _NVENC_EFFORT_MAP.get(req.profile.video_effort, "p5")
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        return [
            "-c:v",
            "av1_nvenc",
            "-preset",
            preset,
            "-rc",
            "vbr",
            "-cq",
            str(req.profile.video_gpu_cq),
            "-b:v",
            "0",
            "-pix_fmt",
            "p010le" if is_hdr else "yuv420p",
        ]
