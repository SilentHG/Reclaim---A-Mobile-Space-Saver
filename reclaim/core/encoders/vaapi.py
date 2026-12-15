"""Linux VAAPI GPU encoder backends with required hwupload filter chain (FR-51, FR-52)."""

from __future__ import annotations

from pathlib import Path

from reclaim.core.encoders.base import EncodeRequest, VideoEncoderBackend, build_scale_filter


class _VaapiBase(VideoEncoderBackend):
    family = "vaapi"
    is_gpu = True
    device_path = "/dev/dri/renderD128"

    def build_probe_args(self, ffmpeg_path: Path) -> list[str]:
        return [
            str(ffmpeg_path),
            "-hide_banner",
            "-loglevel",
            "error",
            "-vaapi_device",
            self.device_path,
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=1280x720:rate=30",
            "-frames:v",
            "15",
            "-vf",
            "format=nv12,hwupload",
            "-c:v",
            self.encoder_name,
            "-f",
            "null",
            "-",
        ]

    def build_input_args(self, req: EncodeRequest) -> list[str]:
        args = super().build_input_args(req)
        return ["-vaapi_device", self.device_path, *args]

    def build_filter_args(self, req: EncodeRequest) -> list[str]:
        parts: list[str] = []
        scale = build_scale_filter(req.probe, req.profile)
        if scale:
            parts.append(scale)
        is_hdr = req.probe.is_hdr and req.profile.include_hdr
        parts.append("format=p010,hwupload" if is_hdr else "format=nv12,hwupload")
        return ["-vf", ",".join(parts)]

    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        return [
            "-c:v",
            self.encoder_name,
            "-qp",
            str(req.profile.video_gpu_cq),
        ]


class VaapiHevcBackend(_VaapiBase):
    encoder_name = "hevc_vaapi"
    codec = "hevc"
    display_name = "VAAPI H.265"


class VaapiH264Backend(_VaapiBase):
    encoder_name = "h264_vaapi"
    codec = "h264"
    display_name = "VAAPI H.264"


class VaapiAv1Backend(_VaapiBase):
    encoder_name = "av1_vaapi"
    codec = "av1"
    display_name = "VAAPI AV1"
