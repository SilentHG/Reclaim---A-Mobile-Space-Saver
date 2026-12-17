"""Phase 2 acceptance tests: compression engine, presets, skip rules, encoders, HW detect, verify."""

from __future__ import annotations

import math
import time
from pathlib import Path

import piexif
import pytest
from PIL import Image

from reclaim import __marker__
from reclaim.core.encoders import (
    AmfHevcBackend,
    CpuX265Backend,
    EncodeProgress,
    EncodeRequest,
    NvencHevcBackend,
    QsvHevcBackend,
    VaapiHevcBackend,
    compute_expected_video_dimensions,
    encode_photo,
    parse_ffmpeg_progress_line,
)
from reclaim.core.hw_detect import (
    EncoderProbeResult,
    HardwareProbeReport,
    probe_encoders,
    select_video_backend,
)
from reclaim.core.media_probe import parse_ffprobe_json, probe_media, probe_photo
from reclaim.core.profiles import (
    CompressionProfile,
    SavingsEstimator,
    load_presets_catalog,
    profile_from_preset,
)
from reclaim.core.resource_limiter import GpuMonitor, PhotoRateLimiter, WindowsJobObject
from reclaim.core.skip_rules import (
    evaluate_post_encode_skip,
    evaluate_post_probe_skip,
    evaluate_pre_pull_skip,
)
from reclaim.core.tools import resolve_tool
from reclaim.core.types import (
    CloudPolicy,
    EncoderMode,
    MediaProbeInfo,
    MediaType,
    RemoteFile,
    SkipReason,
)
from reclaim.core.verify import compute_photo_ssim, verify_photo, verify_video
from reclaim.core.video_encode import encode_video


def _make_rich_test_image(width: int = 1600, height: int = 1200) -> Image.Image:
    """Create a smooth multi-frequency photographic gradient (compresses well with high SSIM)."""
    img = Image.new("RGB", (width, height))
    px = img.load()
    assert px is not None
    for y in range(height):
        fy = y / height
        for x in range(width):
            fx = x / width
            r = int(127 + 90 * math.sin(fx * 6.0) * math.cos(fy * 4.0))
            g = int(127 + 80 * math.cos(fx * 5.0 + fy * 3.0))
            b = int(127 + 90 * math.sin((fx + fy) * 4.0))
            px[x, y] = (r, g, b)
    return img


def _make_exif_bytes(
    capture_date: str = "2024:06:15 14:30:22",
    orientation: int = 6,
    with_gps: bool = True,
) -> bytes:
    exif_dict: dict[str, object] = {
        "0th": {
            piexif.ImageIFD.Make: b"Google",
            piexif.ImageIFD.Model: b"Pixel 8",
            piexif.ImageIFD.Orientation: orientation,
            piexif.ImageIFD.DateTime: capture_date.encode("ascii"),
        },
        "Exif": {
            piexif.ExifIFD.DateTimeOriginal: capture_date.encode("ascii"),
        },
        "GPS": {},
        "1st": {},
        "thumbnail": None,
    }
    if with_gps:
        exif_dict["GPS"] = {
            piexif.GPSIFD.GPSLatitudeRef: b"N",
            piexif.GPSIFD.GPSLatitude: ((37, 1), (25, 1), (1900, 100)),
            piexif.GPSIFD.GPSLongitudeRef: b"W",
            piexif.GPSIFD.GPSLongitude: ((122, 1), (5, 1), (600, 100)),
        }
    return piexif.dump(exif_dict)


def test_presets_loaded_from_toml_and_safe_defaults() -> None:
    cat = load_presets_catalog()
    assert set(cat.presets.keys()) >= {"light", "balanced", "aggressive"}
    assert cat.default_preset == "balanced"

    bal = profile_from_preset("balanced", cat)
    assert bal.photo_jpeg_quality == 82
    assert bal.video_codec == "hevc"
    assert bal.video_cpu_crf == 26
    assert bal.video_gpu_cq == 32
    assert bal.video_ssim_threshold == 0.90
    assert bal.include_hdr is False
    assert bal.allow_av1 is False
    assert bal.convert_heic_to_jpeg is False

    # AV1 rejected without explicit opt-in (FR-28, FR-29)
    with pytest.raises(ValueError):
        CompressionProfile(video_codec="av1", allow_av1=False)
    ok_av1 = CompressionProfile(video_codec="av1", allow_av1=True)
    assert ok_av1.video_codec == "av1"


def test_savings_estimator_refines_with_measurements() -> None:
    profile = profile_from_preset("balanced")
    est = SavingsEstimator.from_profile(profile, is_gpu=False)
    files = [
        RemoteFile("/sdcard/DCIM/1.jpg", 4_000_000, 1700000000, MediaType.PHOTO),
        RemoteFile("/sdcard/DCIM/2.mp4", 50_000_000, 1700000000, MediaType.VIDEO),
    ]
    initial = est.estimate_files(files)
    assert not initial.is_measured
    assert initial.estimated_saved_bytes > 0

    for _ in range(3):
        est.record_measurement(MediaType.PHOTO, 4_000_000, 1_000_000, 0.2)
    refined = est.estimate_files(files)
    assert refined.is_measured
    assert refined.estimated_saved_bytes > initial.estimated_saved_bytes


def test_photo_encode_verify_metadata_ssim_and_reprocess_marker(tmp_path: Path) -> None:
    src = tmp_path / "photo_orig.jpg"
    dst = tmp_path / "photo_comp.jpg"
    img = _make_rich_test_image(1400, 1000)
    exif_bytes = _make_exif_bytes("2024:06:15 14:30:22", orientation=6, with_gps=True)
    # Save uncompressed-ish Q=99 subsampling=0 so Balanced Q=82 gives substantial savings
    img.save(src, format="JPEG", quality=99, subsampling=0, exif=exif_bytes)
    assert src.stat().st_size > 150_000

    orig_probe = probe_photo(src)
    assert not orig_probe.corrupt
    assert orig_probe.capture_date == "2024:06:15 14:30:22"
    assert orig_probe.has_gps is True
    assert orig_probe.orientation == 6
    assert orig_probe.processed_marker is None

    profile = profile_from_preset("balanced")
    profile.min_photo_size_bytes = 10_000  # test image size
    enc = encode_photo(src, dst, profile)
    assert enc.success, enc.error
    assert dst.stat().st_size < src.stat().st_size * 0.85

    ver = verify_photo(src, dst, orig_probe, profile, check_ssim=True)
    assert ver.passed, ver.errors
    assert ver.ssim is not None and ver.ssim >= 0.95

    # Re-probing compressed output must detect Reclaim marker -> skip as ALREADY_PROCESSED by default
    out_probe = probe_photo(dst)
    assert out_probe.processed_marker == __marker__
    assert evaluate_post_probe_skip(out_probe, profile) == SkipReason.ALREADY_PROCESSED
    # Opt-in allow_reprocess permits re-running on previously processed files
    assert evaluate_post_probe_skip(out_probe, profile.model_copy(update={"allow_reprocess": True})) is None


def test_photo_cmyk_and_heic_and_aggressive_resize(tmp_path: Path) -> None:
    # CMYK JPEG
    cmyk_src = tmp_path / "cmyk.jpg"
    cmyk_dst = tmp_path / "cmyk_out.jpg"
    _make_rich_test_image(800, 600).convert("CMYK").save(cmyk_src, format="JPEG", quality=98)
    profile = profile_from_preset("balanced")
    profile.min_photo_size_bytes = 1000
    res = encode_photo(cmyk_src, cmyk_dst, profile)
    assert res.success, res.error
    assert compute_photo_ssim(cmyk_src, cmyk_dst) is not None

    # HEIC keeps .heic extension by default (FR-22)
    heic_src = tmp_path / "sample.heic"
    heic_dst = tmp_path / "sample_out.heic"
    _make_rich_test_image(640, 480).save(heic_src, format="HEIF", quality=98)
    res_heic = encode_photo(heic_src, heic_dst, profile)
    assert res_heic.success, res_heic.error
    assert res_heic.output_path.suffix == ".heic"

    # Opt-in HEIC -> JPEG changes suffix
    profile_conv = profile_from_preset("balanced")
    profile_conv.convert_heic_to_jpeg = True
    res_conv = encode_photo(heic_src, tmp_path / "conv.heic", profile_conv)
    assert res_conv.success
    assert res_conv.output_path.suffix == ".jpg"


def test_special_photo_detection_zero_false_negatives(tmp_path: Path) -> None:
    """V-7: Motion Photo, Ultra HDR, MPF/depth, trailing data, 360 panorama must ALWAYS be skipped."""
    profile = profile_from_preset("balanced")
    profile.min_photo_size_bytes = 100
    base_jpg = tmp_path / "base.jpg"
    _make_rich_test_image(200, 150).save(base_jpg, format="JPEG", quality=95)
    base_bytes = base_jpg.read_bytes()

    # 1. Motion Photo with trailing MP4 box after EOI
    mp = tmp_path / "motion.jpg"
    mp.write_bytes(base_bytes + b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2000)
    p_mp = probe_photo(mp)
    assert p_mp.is_motion_photo
    assert evaluate_post_probe_skip(p_mp, profile) == SkipReason.MOTION_PHOTO

    # 2. Motion Photo with XMP MotionPhoto marker
    mp_xmp = tmp_path / "motion_xmp.jpg"
    xmp_hdr = b"<x:xmpmeta><rdf:Description GCamera:MotionPhoto=\"1\"/></x:xmpmeta>"
    mp_xmp.write_bytes(base_bytes[:2] + b"\xff\xe1" + (len(xmp_hdr) + 2).to_bytes(2, "big") + xmp_hdr + base_bytes[2:])
    assert evaluate_post_probe_skip(probe_photo(mp_xmp), profile) == SkipReason.MOTION_PHOTO

    # 3. Ultra HDR / Gain Map (with realistic MPF APP2 + trailing gain-map JPEG)
    uhdr = tmp_path / "ultrahdr.jpg"
    gm_xmp = b"<x:xmpmeta><rdf:Description hdrgm:Version=\"1.0\" GainMap=\"1\"/></x:xmpmeta>"
    mpf_hdr = b"MPF\x00" + b"\x00" * 16
    gain_map_tail = b"\xff\xd8" + b"\x00" * 800 + b"\xff\xd9"
    uhdr.write_bytes(
        base_bytes[:2]
        + b"\xff\xe1" + (len(gm_xmp) + 2).to_bytes(2, "big") + gm_xmp
        + b"\xff\xe2" + (len(mpf_hdr) + 2).to_bytes(2, "big") + mpf_hdr
        + base_bytes[2:]
        + gain_map_tail
    )
    uhdr_probe = probe_photo(uhdr)
    # Safe default OFF: skipped as ULTRA_HDR_GAIN_MAP
    assert evaluate_post_probe_skip(uhdr_probe, profile) == SkipReason.ULTRA_HDR_GAIN_MAP
    # Explicit opt-in ON: allowed to convert to clean SDR JPEG (strips gain-map XMP/MPF)
    prof_uhdr = profile.model_copy(update={"include_ultra_hdr_photos": True})
    assert evaluate_post_probe_skip(uhdr_probe, prof_uhdr) is None
    uhdr_out = tmp_path / "ultrahdr_sdr.jpg"
    enc_uhdr = encode_photo(uhdr, uhdr_out, prof_uhdr)
    assert enc_uhdr.success, enc_uhdr.error
    out_uhdr_probe = probe_photo(uhdr_out)
    assert not out_uhdr_probe.is_ultra_hdr
    assert not out_uhdr_probe.has_depth_or_mpf
    assert not out_uhdr_probe.has_trailing_data

    # 4. MPF APP2 segment
    mpf = tmp_path / "mpf.jpg"
    mpf_payload = b"MPF\x00" + b"\x00" * 16
    mpf.write_bytes(base_bytes[:2] + b"\xff\xe2" + (len(mpf_payload) + 2).to_bytes(2, "big") + mpf_payload + base_bytes[2:])
    assert evaluate_post_probe_skip(probe_photo(mpf), profile) == SkipReason.DEPTH_OR_MPF

    # 5. Trailing vendor data after EOI (> 512 bytes)
    trailer = tmp_path / "trailer.jpg"
    trailer.write_bytes(base_bytes + b"VENDOR_TRAILER_" * 100)
    assert evaluate_post_probe_skip(probe_photo(trailer), profile) == SkipReason.TRAILING_DATA_JPEG

    # 6. 360 Panorama
    pano = tmp_path / "pano.jpg"
    pano_xmp = b"<x:xmpmeta><rdf:Description GPano:ProjectionType=\"equirectangular\"/></x:xmpmeta>"
    pano.write_bytes(base_bytes[:2] + b"\xff\xe1" + (len(pano_xmp) + 2).to_bytes(2, "big") + pano_xmp + base_bytes[2:])
    assert evaluate_post_probe_skip(probe_photo(pano), profile) == SkipReason.PANORAMA_360

    # 7. Zero-byte & corrupt
    zb = tmp_path / "empty.jpg"
    zb.write_bytes(b"")
    assert evaluate_post_probe_skip(probe_photo(zb), profile) == SkipReason.ZERO_BYTE
    corrupt = tmp_path / "corrupt.jpg"
    corrupt.write_bytes(b"not a real jpeg" * 50)
    assert evaluate_post_probe_skip(probe_photo(corrupt), profile) == SkipReason.UNREADABLE_OR_CORRUPT


def test_pre_pull_and_video_skip_rules() -> None:
    profile = profile_from_preset("balanced")
    now = 1_750_000_000.0

    # RAW always skipped
    assert evaluate_pre_pull_skip(RemoteFile("/sdcard/DCIM/a.dng", 20_000_000, int(now - 999999), MediaType.RAW), profile, now=now) == SkipReason.RAW_FORMAT
    # Recently modified (< 10 min)
    assert evaluate_pre_pull_skip(RemoteFile("/sdcard/DCIM/a.jpg", 2_000_000, int(now - 120), MediaType.PHOTO), profile, now=now) == SkipReason.RECENTLY_MODIFIED
    # Settle window (Backup-first, < 3 days)
    assert evaluate_pre_pull_skip(RemoteFile("/sdcard/DCIM/a.jpg", 2_000_000, int(now - 3600 * 24), MediaType.PHOTO), profile, now=now) == SkipReason.SETTLE_WINDOW
    # Accept-duplicates ignores settle window
    prof_accept = profile.model_copy(update={"cloud_policy": CloudPolicy.ACCEPT_DUPLICATES})
    assert evaluate_pre_pull_skip(RemoteFile("/sdcard/DCIM/a.jpg", 2_000_000, int(now - 3600 * 24), MediaType.PHOTO), prof_accept, now=now) is None

    # Video ffprobe parsing: HDR10, Dolby Vision, slow-mo, extra data stream, already efficient
    hdr10_json = {
        "format": {"duration": "12.5", "bit_rate": "25000000", "tags": {"creation_time": "2024-05-01T10:00:00Z", "location": "+37.42-122.08/"}},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "width": 3840,
                "height": 2160,
                "pix_fmt": "yuv420p10le",
                "color_primaries": "bt2020",
                "color_transfer": "smpte2084",
                "color_space": "bt2020nc",
                "r_frame_rate": "30/1",
                "avg_frame_rate": "30/1",
                "side_data_list": [
                    {"side_data_type": "Content light level metadata", "max_content": 1000, "max_average": 400}
                ],
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }
    p_hdr = parse_ffprobe_json(hdr10_json, 40_000_000)
    assert p_hdr.is_hdr and p_hdr.hdr_format == "HDR10" and p_hdr.max_cll == "1000,400"
    assert evaluate_post_probe_skip(p_hdr, profile) == SkipReason.HDR_VIDEO_DISABLED
    prof_hdr = profile.model_copy(update={"include_hdr": True})
    assert evaluate_post_probe_skip(p_hdr, prof_hdr) is None

    # Dolby Vision ALWAYS skipped even when include_hdr=True
    dovi_json = {
        "format": {"duration": "10.0", "bit_rate": "30000000"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "codec_tag_string": "dvh1",
                "width": 3840,
                "height": 2160,
                "pix_fmt": "yuv420p10le",
            }
        ],
    }
    assert evaluate_post_probe_skip(parse_ffprobe_json(dovi_json, 30_000_000), prof_hdr) == SkipReason.DOLBY_VISION

    # Extra data streams skipped unless allowed (unknown stream vs benign Pixel/iPhone telemetry)
    extra_json = {
        "format": {"duration": "10.0", "bit_rate": "15000000"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "r_frame_rate": "30/1", "avg_frame_rate": "30/1"},
            {"codec_type": "data", "codec_name": "bin_data"},
        ],
    }
    p_extra = parse_ffprobe_json(extra_json, 20_000_000)
    assert p_extra.data_stream_count == 1 and p_extra.unknown_data_stream_count == 1
    assert evaluate_post_probe_skip(p_extra, profile) == SkipReason.EXTRA_DATA_STREAMS
    assert evaluate_post_probe_skip(p_extra, profile.model_copy(update={"allow_drop_extra_streams": True})) is None

    pixel_json = {
        "format": {"duration": "10.0", "bit_rate": "15000000"},
        "streams": [
            {"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080, "r_frame_rate": "30/1", "avg_frame_rate": "30/1"},
            {"codec_type": "audio", "codec_name": "aac"},
            {"codec_type": "data", "codec_tag_string": "mett", "tags": {"handler_name": "MetaHandle"}},
        ],
    }
    p_pixel = parse_ffprobe_json(pixel_json, 20_000_000)
    assert p_pixel.data_stream_count == 1 and p_pixel.unknown_data_stream_count == 0
    assert evaluate_post_probe_skip(p_pixel, profile) is None

    # ISO 6709 GPS matching tolerates FFmpeg zero-padding & +000.000 default altitude
    from reclaim.core.media_probe import extract_gps_match

    assert extract_gps_match("+24.9487+67.1637/", "+24.9487+067.1637+000.000/")
    assert extract_gps_match("+24.7301+46.6236/", "+24.7301+046.6236+000.000/")
    assert extract_gps_match("+37.4220-122.0841+015.500/", "+37.4220-122.0841+015.500/")
    assert not extract_gps_match("+24.9487+67.1637/", "+24.9487-067.1637+000.000/")
    assert not extract_gps_match("+24.9487+67.1637/", "+25.0000+067.1637+000.000/")
    assert not extract_gps_match("+24.9487+67.1637/", None)

    # Slow motion (>= 120 fps) skipped
    slomo_json = {
        "format": {"duration": "5.0", "bit_rate": "40000000"},
        "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "r_frame_rate": "240/1", "avg_frame_rate": "240/1"}],
    }
    assert evaluate_post_probe_skip(parse_ffprobe_json(slomo_json, 25_000_000), profile) == SkipReason.SLOW_MOTION_VIDEO

    # Already efficiently compressed (< 1800 kbps 1080p HEVC)
    eff_json = {
        "format": {"duration": "60.0", "bit_rate": "1200000"},
        "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080, "bit_rate": "1100000", "r_frame_rate": "30/1", "avg_frame_rate": "30/1"}],
    }
    assert evaluate_post_probe_skip(parse_ffprobe_json(eff_json, 9_000_000), profile) == SkipReason.ALREADY_EFFICIENT

    # Post-encode min_savings
    assert evaluate_post_encode_skip(1000, 900, 15) == SkipReason.NO_GAIN
    assert evaluate_post_encode_skip(1000, 800, 15) is None


def test_encoder_argument_builders_and_hardware_selection(tmp_path: Path) -> None:
    probe_sdr = MediaProbeInfo(
        media_type=MediaType.VIDEO,
        size_bytes=50_000_000,
        width=3840,
        height=2160,
        duration_sec=30.0,
        video_stream_count=1,
        audio_stream_count=1,
        color_primaries="bt709",
        color_transfer="bt709",
        color_space="bt709",
        creation_time="2024-01-01T12:00:00Z",
        location_tag="+37.42-122.08/",
    )
    probe_hdr = MediaProbeInfo(
        media_type=MediaType.VIDEO,
        size_bytes=60_000_000,
        width=3840,
        height=2160,
        duration_sec=30.0,
        video_stream_count=1,
        audio_stream_count=1,
        is_hdr=True,
        hdr_format="HDR10",
        bit_depth=10,
        color_primaries="bt2020",
        color_transfer="smpte2084",
        color_space="bt2020nc",
        master_display="G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)",
        max_cll="1000,400",
    )

    prof = profile_from_preset("aggressive")
    req = EncodeRequest(
        input_path=tmp_path / "in.mp4",
        output_path=tmp_path / "out.mp4",
        probe=probe_sdr,
        profile=prof,
        threads=4,
        speed_cap_rate=4.0,
    )
    ff = Path("ffmpeg")

    # CPU x265 (also verify high thread counts don't exceed X265_MAX_FRAME_THREADS)
    req_many = EncodeRequest(
        input_path=tmp_path / "in.mp4",
        output_path=tmp_path / "out.mp4",
        probe=probe_sdr,
        profile=prof,
        threads=24,
        speed_cap_rate=4.0,
    )
    args_x265 = CpuX265Backend().build_full_args(ff, req_many)
    assert "-threads" not in args_x265
    assert any("pools=24" in a and "frame-threads=4" in a for a in args_x265)
    assert "-readrate" in args_x265 and "4" in args_x265
    assert "-crf" in args_x265 and "29" in args_x265
    assert "-vf" in args_x265 and "scale=1920:1080:flags=lanczos" in args_x265
    assert "-c:a" in args_x265 and "aac" in args_x265 and "96k" in args_x265
    assert f"comment={__marker__}" in args_x265

    # NVENC (efficiency flags + VFR passthrough + 90kHz MP4 timescale + SDR bt709 preservation)
    args_nv = NvencHevcBackend().build_full_args(ff, req)
    assert "-rc" in args_nv and "vbr" in args_nv and "-cq" in args_nv and "-b:v" in args_nv
    assert "-tune" in args_nv and "hq" in args_nv
    assert "-multipass" in args_nv and "-rc-lookahead" in args_nv
    assert "-spatial-aq" in args_nv and "-temporal-aq" in args_nv
    assert "-fps_mode" in args_nv and "vfr" in args_nv
    assert "-video_track_timescale" in args_nv and "90000" in args_nv
    assert "-color_primaries" in args_nv and "bt709" in args_nv

    # QSV, AMF, VAAPI
    assert "-global_quality" in QsvHevcBackend().build_full_args(ff, req)
    assert "-qp_i" in AmfHevcBackend().build_full_args(ff, req)
    vaapi_args = VaapiHevcBackend().build_full_args(ff, req)
    assert "-vaapi_device" in vaapi_args and "hwupload" in " ".join(vaapi_args)

    # HDR10 on CPU x265 carries master-display and max-cll
    prof_hdr = profile_from_preset("balanced").model_copy(update={"include_hdr": True})
    req_hdr = EncodeRequest(tmp_path / "in.mp4", tmp_path / "out.mp4", probe_hdr, prof_hdr, threads=4)
    hdr_args = CpuX265Backend().build_full_args(ff, req_hdr)
    assert "yuv420p10le" in hdr_args
    assert any("master-display=" in a and "max-cll=1000,400" in a for a in hdr_args)

    # Hardware selection preference & HDR10 CPU fallback
    fake_hw = HardwareProbeReport(
        ffmpeg_path="ffmpeg",
        probed_at=time.time(),
        results=[
            EncoderProbeResult("hevc_nvenc", "nvenc", "hevc", "NVIDIA NVENC H.265", True, True, True),
            EncoderProbeResult("hevc_qsv", "qsv", "hevc", "Intel QSV H.265", True, True, True),
            EncoderProbeResult("libx265", "cpu", "hevc", "CPU H.265 (libx265)", False, True, True),
            EncoderProbeResult("libsvtav1", "cpu", "av1", "CPU AV1 (SVT-AV1)", False, True, True),
        ],
    )
    chosen, fb, reason = select_video_backend(fake_hw, profile_from_preset("balanced"), probe_sdr)
    assert chosen.encoder_name == "hevc_nvenc"
    assert fb is not None and fb.encoder_name == "libx265"
    assert "NVENC" in reason

    # HDR10 static metadata forces CPU libx265 (FR-27)
    chosen_hdr, _, _ = select_video_backend(fake_hw, prof_hdr, probe_hdr)
    assert chosen_hdr.encoder_name == "libx265"

    # CPU mode forces CPU
    chosen_cpu, fb_cpu, _ = select_video_backend(
        fake_hw, profile_from_preset("balanced").model_copy(update={"encoder_mode": EncoderMode.CPU})
    )
    assert chosen_cpu.encoder_name == "libx265" and fb_cpu is None

    # Dimension helper never upscales
    assert compute_expected_video_dimensions(1280, 720, 1080) == (1280, 720)
    assert compute_expected_video_dimensions(3840, 2160, 1080) == (1920, 1080)
    # Portrait 4K -> 1080x1920
    assert compute_expected_video_dimensions(2160, 3840, 1080) == (1080, 1920)
    # Rotated 90-deg landscape-coded 4K (Display Matrix) scales to portrait 1080x1920, NOT squashed 1920x1080
    probe_rot = MediaProbeInfo(
        media_type=MediaType.VIDEO,
        size_bytes=50_000_000,
        width=3840,
        height=2160,
        rotation=90,
        duration_sec=10.0,
        video_stream_count=1,
        audio_stream_count=1,
    )
    req_rot = EncodeRequest(tmp_path / "r.mp4", tmp_path / "ro.mp4", probe_rot, prof, threads=4)
    assert "scale=1080:1920:flags=lanczos" in NvencHevcBackend().build_full_args(ff, req_rot)

    # Progress parser
    prog = EncodeProgress()
    parse_ffmpeg_progress_line("out_time_us=15000000", 30.0, prog)
    parse_ffmpeg_progress_line("speed=2.5x", 30.0, prog)
    assert 49.0 <= prog.percent <= 51.0 and prog.speed_x == 2.5


def test_resource_limiter_components() -> None:
    job = WindowsJobObject()
    job.close()

    mon = GpuMonitor()
    try:
        # On a machine with NVIDIA GPU, NVML returns numeric utilization
        if mon.backend_name == "nvml":
            total, enc = mon.sample()
            assert total is not None and 0.0 <= total <= 100.0
    finally:
        mon.shutdown()

    limits = profile_from_preset("balanced").resources.model_copy(update={"photo_rate_limit_ips": 50.0})
    rl = PhotoRateLimiter(limits)
    t0 = time.perf_counter()
    rl.wait_slot()
    rl.wait_slot()
    assert time.perf_counter() - t0 >= 0.01


def test_real_ffmpeg_encode_verify_and_gpu_fallback(tmp_path: Path) -> None:
    """Runs real video encode & verification + GPU-to-CPU fallback whenever ffmpeg is installed."""
    ff = resolve_tool("ffmpeg").path
    fp = resolve_tool("ffprobe").path
    if ff is None or fp is None:
        pytest.skip("ffmpeg/ffprobe not installed on PATH yet")

    hw = probe_encoders(ff, use_cache=False)
    assert hw.working_cpu_encoders, "FFmpeg must have at least one working CPU encoder"

    # Generate a 2-second 1080p high-bitrate synthetic MP4 with audio and creation_time
    import subprocess

    src_vid = tmp_path / "sample_1080p.mp4"
    subprocess.run(
        [
            str(ff),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-crf",
            "10",
            "-c:a",
            "aac",
            "-metadata",
            "creation_time=2024-06-01T12:00:00Z",
            str(src_vid),
        ],
        check=True,
        capture_output=True,
    )

    probe = probe_media(src_vid, ffprobe_path=fp)
    assert not probe.corrupt
    assert probe.video_stream_count == 1 and probe.audio_stream_count == 1

    profile = profile_from_preset("balanced")
    out_vid = tmp_path / "compressed.mp4"
    res = encode_video(src_vid, out_vid, probe, profile, hw, ffmpeg_path=ff)
    assert res.success, res.error

    ver = verify_video(src_vid, out_vid, probe, profile, ffmpeg_path=ff, ffprobe_path=fp)
    assert ver.passed, ver.errors
    assert ver.ssim is not None and ver.ssim >= 0.95

    # Test GPU failure -> automatic single CPU retry (FR-21) using a deliberately broken GPU backend
    class BrokenGpuBackend(NvencHevcBackend):
        encoder_name = "nonexistent_gpu_encoder_xyz"

    out_fb = tmp_path / "fallback.mp4"
    res_fb = encode_video(
        src_vid,
        out_fb,
        probe,
        profile,
        hw,
        ffmpeg_path=ff,
        force_backend=BrokenGpuBackend(),
    )
    assert res_fb.success, res_fb.error
    assert res_fb.used_cpu_fallback is True
    assert "nonexistent_gpu_encoder_xyz" in res_fb.fallback_reason
