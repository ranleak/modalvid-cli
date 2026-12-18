from .client import ModalVideoClient
from .config import AppConfig, ConfigManager, JobRecord, normalize_base_url
from .exceptions import (
    APIError,
    ConfigurationError,
    ConnectionAPIError,
    ModalVidError,
    ValidationAPIError,
)
from .models import (
    AUDIO_CODECS,
    CAPTION_EXTENSIONS,
    RESOLUTION_PRESETS,
    VIDEO_CODECS,
    AudioCodec,
    CaptionTrack,
    DownloadResult,
    HTTPValidationError,
    JobSubmission,
    MediaAnalysis,
    OutputFormat,
    QualityPreset,
    ValidationErrorDetail,
    VideoCodec,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "AUDIO_CODECS",
    "CAPTION_EXTENSIONS",
    "RESOLUTION_PRESETS",
    "VIDEO_CODECS",
    "APIError",
    "AppConfig",
    "AudioCodec",
    "CaptionTrack",
    "ConfigManager",
    "ConfigurationError",
    "ConnectionAPIError",
    "DownloadResult",
    "HTTPValidationError",
    "JobRecord",
    "JobSubmission",
    "MediaAnalysis",
    "ModalVidError",
    "ModalVideoClient",
    "OutputFormat",
    "QualityPreset",
    "ValidationAPIError",
    "ValidationErrorDetail",
    "VideoCodec",
    "normalize_base_url",
]