"""Video and photo encoder backends (FR-52)."""

from reclaim.core.encoders.amf import AmfAv1Backend, AmfH264Backend, AmfHevcBackend
from reclaim.core.encoders.base import (
    EncodeProgress,
    EncodeRequest,
    EncodeResult,
    VideoEncoderBackend,
    compute_expected_video_dimensions,
    parse_ffmpeg_progress_line,
)
from reclaim.core.encoders.cpu_x265 import CpuSvtAv1Backend, CpuX264Backend, CpuX265Backend
from reclaim.core.encoders.nvenc import NvencAv1Backend, NvencH264Backend, NvencHevcBackend
from reclaim.core.encoders.photo_encode import PhotoEncodeResult, encode_photo
from reclaim.core.encoders.qsv import QsvAv1Backend, QsvH264Backend, QsvHevcBackend
from reclaim.core.encoders.vaapi import VaapiAv1Backend, VaapiH264Backend, VaapiHevcBackend

ALL_VIDEO_BACKENDS: list[VideoEncoderBackend] = [
    # Auto order of preference (FR-51): NVIDIA NVENC -> Intel QSV -> AMD AMF -> VAAPI -> CPU
    NvencHevcBackend(),
    NvencH264Backend(),
    NvencAv1Backend(),
    QsvHevcBackend(),
    QsvH264Backend(),
    QsvAv1Backend(),
    AmfHevcBackend(),
    AmfH264Backend(),
    AmfAv1Backend(),
    VaapiHevcBackend(),
    VaapiH264Backend(),
    VaapiAv1Backend(),
    CpuX265Backend(),
    CpuX264Backend(),
    CpuSvtAv1Backend(),
]

BACKENDS_BY_NAME: dict[str, VideoEncoderBackend] = {
    b.encoder_name: b for b in ALL_VIDEO_BACKENDS
}

__all__ = [
    "ALL_VIDEO_BACKENDS",
    "BACKENDS_BY_NAME",
    "AmfAv1Backend",
    "AmfH264Backend",
    "AmfHevcBackend",
    "CpuSvtAv1Backend",
    "CpuX264Backend",
    "CpuX265Backend",
    "EncodeProgress",
    "EncodeRequest",
    "EncodeResult",
    "NvencAv1Backend",
    "NvencH264Backend",
    "NvencHevcBackend",
    "PhotoEncodeResult",
    "QsvAv1Backend",
    "QsvH264Backend",
    "QsvHevcBackend",
    "VaapiAv1Backend",
    "VaapiH264Backend",
    "VaapiHevcBackend",
    "VideoEncoderBackend",
    "compute_expected_video_dimensions",
    "encode_photo",
    "parse_ffmpeg_progress_line",
]
