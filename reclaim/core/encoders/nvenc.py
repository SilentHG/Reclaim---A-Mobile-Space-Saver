"""NVIDIA NVENC GPU encoder backends (FR-51, FR-52, FR-27, FR-28)."""

from __future__ import annotations

from reclaim.core.encoders.base import EncodeRequest, VideoEncoderBackend
from reclaim.core.types import EffortLevel

_NVENC_EFFORT_ARGS: dict[EffortLevel, list[str]] = {
    EffortLevel.FAST: [
        "-preset",
        "p4",
        "-tune",
        "hq",
        "-rc-lookahead",
        "16",
        "-spatial-aq",
        "1",
        "-temporal-aq",
        "1",
    ],
    EffortLevel.BALANCED: [
        "-preset",
        "p5",
        "-tune",
        "hq",
        "-multipass",
        "qres",
        "-rc-lookahead",
        "24",
        "-spatial-aq",
        "1",
        "-temporal-aq",
        "1",
    ],
    EffortLevel.THOROUGH: [
        "-preset",
        "p7",
        "-tune",
        "hq",
        "-multipass",
        "fullres",
        "-rc-lookahead",
        "32",
        "-spatial-aq",
        "1",
        "-temporal-aq",
        "1",
    ],
}


def _nvenc_common_args(encoder_name: str, req: EncodeRequest) -> list[str]:
    effort_args = _NVENC_EFFORT_ARGS.get(
        req.profile.video_effort, _NVENC_EFFORT_ARGS[EffortLevel.BALANCED]
    )
    return [
        "-c:v",
        encoder_name,
        *effort_args,
        "-rc",
        "vbr",
        "-cq",
        str(req.profile.video_gpu_cq),
        "-b:v",
        "0",
    ]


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
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        args = _nvenc_common_args(self.encoder_name, req)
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
        args = _nvenc_common_args("h264_nvenc", req)
        args.extend(["-pix_fmt", "yuv420p"])
        return args


class NvencAv1Backend(VideoEncoderBackend):
    encoder_name = "av1_nvenc"
    family = "nvenc"
    codec = "av1"
    display_name = "NVIDIA NVENC AV1"
    is_gpu = True
    supports_hlg_passthrough = True

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        args = _nvenc_common_args("av1_nvenc", req)
        args.extend(["-pix_fmt", "p010le" if is_hdr else "yuv420p"])
        return args
