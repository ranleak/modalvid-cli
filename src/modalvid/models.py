from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OutputFormat(str, Enum):
    MP4 = "mp4"
    WEBM = "webm"
    MOV = "mov"
    MKV = "mkv"


class QualityPreset(str, Enum):
    HIGH = "high"
    BALANCED = "balanced"
    COMPACT = "compact"


class VideoCodec(str, Enum):
    AUTO = "auto"
    H264 = "h264"
    HEVC = "hevc"
    H265 = "h265"
    VP9 = "vp9"
    AV1 = "av1"
    VP8 = "vp8"
    PRORES = "prores"
    MPEG4 = "mpeg4"
    DNXHD = "dnxhd"
    COPY = "copy"


class AudioCodec(str, Enum):
    AUTO = "auto"
    AAC = "aac"
    M4A = "m4a"
    OPUS = "opus"
    MP3 = "mp3"
    AC3 = "ac3"
    EAC3 = "eac3"
    FLAC = "flac"
    ALAC = "alac"
    VORBIS = "vorbis"
    PCM_S16LE = "pcm_s16le"
    COPY = "copy"
    NONE = "none"


VIDEO_CODECS: tuple[str, ...] = tuple(c.value for c in VideoCodec)
AUDIO_CODECS: tuple[str, ...] = tuple(c.value for c in AudioCodec)
RESOLUTION_PRESETS: tuple[str, ...] = (
    "4k",
    "2160p",
    "1440p",
    "1080p",
    "720p",
    "480p",
    "360p",
    "240p",
)
RESOLUTION_HEIGHT_MAP: dict[str, int] = {
    "4k": 2160,
    "2160p": 2160,
    "1440p": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
    "240p": 240,
}
CAPTION_EXTENSIONS: tuple[str, ...] = (".srt", ".vtt", ".ass", ".ssa", ".ttml")


@dataclass(slots=True)
class CaptionTrack:
    """Convenience container for a caption file and optional metadata."""

    path: Path
    language: str | None = None
    title: str | None = None


class ValidationErrorDetail(BaseModel):
    model_config = ConfigDict(extra="allow")

    loc: list[str | int]
    msg: str
    type: str
    input: Any = None
    ctx: dict[str, Any] | None = None


class HTTPValidationError(BaseModel):
    detail: list[ValidationErrorDetail] = Field(default_factory=list)


class MediaAnalysis(BaseModel):
    """Mirror of the API's MediaAnalysis response schema."""

    model_config = ConfigDict(extra="allow")

    container: str
    duration_seconds: float
    size_bytes: int
    bit_rate: int
    has_video: bool

    video_codec: str | None = None
    video_codec_tag: str | None = None
    width: int | None = None
    height: int | None = None
    effective_width: int | None = None
    effective_height: int | None = None
    rotation: int = 0
    fps: float = 0.0
    is_vfr: bool = False
    pix_fmt: str | None = None
    bit_depth: int = 8
    color_primaries: str | None = None
    color_transfer: str | None = None
    color_space: str | None = None
    is_hdr: bool = False
    has_dolby_vision: bool = False
    dv_profile: int | None = None
    dv_bl_compat_id: int | None = None

    has_audio: bool = False
    audio_codec: str | None = None
    audio_profile: str | None = None
    audio_channels: int = 0
    audio_channel_layout: str | None = None
    audio_sample_rate: int = 48000
    audio_bit_rate: int = 0
    has_spatial_audio: bool = False
    spatial_audio_type: str | None = None

    subtitle_codecs: list[str] = Field(default_factory=list)
    allowed_downscale_presets: list[str] = Field(default_factory=list)

    @property
    def effective_resolution(self) -> str | None:
        w = self.effective_width or self.width
        h = self.effective_height or self.height
        if w and h:
            return f"{w}x{h}"
        return None


class JobSubmission(BaseModel):
    """Response wrapper for async convert/mux submissions (202 Accepted)."""

    model_config = ConfigDict(extra="allow")

    job_id: str
    status: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> JobSubmission:
        job_id = data.get("job_id")
        if not job_id or not isinstance(job_id, str):
            from .exceptions import APIError

            raise APIError(500, "Server returned JSON without a valid 'job_id' field.", payload=data)
        raw_status = data.get("status") or data.get("state")
        return cls(
            job_id=job_id,
            status=str(raw_status) if raw_status is not None else "queued",
            raw=data,
        )


class DownloadResult(BaseModel):
    """Metadata returned after streaming a converted/muxed output file to disk."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    output_path: Path
    bytes_written: int
    content_type: str | None = None
    filename: str | None = None