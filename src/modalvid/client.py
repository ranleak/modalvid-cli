from __future__ import annotations

import contextlib
import io
import mimetypes
import os
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import httpx

from .config import normalize_base_url
from .exceptions import APIError, ConnectionAPIError, ValidationAPIError
from .models import (
    DownloadResult,
    JobSubmission,
    MediaAnalysis,
    OutputFormat,
    QualityPreset,
)

UploadProgressCallback = Callable[[str, int, int], None]
DownloadProgressCallback = Callable[[int, int | None], None]
PhaseCallback = Callable[[str], None]

_EXTRA_MIME_TYPES: dict[str, str] = {
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".m4a": "audio/mp4",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".srt": "application/x-subrip",
    ".vtt": "text/vtt",
    ".ass": "text/plain",
    ".ssa": "text/plain",
    ".ttml": "application/ttml+xml",
}

_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\s]+)")
_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";]+)"?')


class _ProgressFileReader(io.IOBase):
    """Wraps a binary file handle to emit byte progress while httpx streams uploads."""

    def __init__(self, path: Path, on_read: UploadProgressCallback | None = None) -> None:
        self._fp = path.open("rb")
        self._name = path.name
        self._total = path.stat().st_size
        self._bytes_read = 0
        self._on_read = on_read

    @property
    def name(self) -> str:
        return self._name

    @property
    def mode(self) -> str:
        return "rb"

    def fileno(self) -> int:
        return self._fp.fileno()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return self._fp.seekable()

    def tell(self) -> int:
        return self._fp.tell()

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        pos = self._fp.seek(offset, whence)
        self._bytes_read = pos
        return pos

    def read(self, size: int | None = -1) -> bytes:
        chunk = self._fp.read(-1 if size is None else size)
        if chunk:
            self._bytes_read += len(chunk)
            if self._on_read is not None:
                self._on_read(self._name, min(self._bytes_read, self._total), self._total)
        return chunk

    def read1(self, size: int = -1) -> bytes:
        chunk = self._fp.read1(size)
        if chunk:
            self._bytes_read += len(chunk)
            if self._on_read is not None:
                self._on_read(self._name, min(self._bytes_read, self._total), self._total)
        return chunk

    def close(self) -> None:
        if hasattr(self, "_fp") and not self._fp.closed:
            self._fp.close()
        super().close()


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _EXTRA_MIME_TYPES:
        return _EXTRA_MIME_TYPES[ext]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _parse_content_disposition_filename(header_value: str | None) -> str | None:
    if not header_value:
        return None
    star_match = _FILENAME_STAR_RE.search(header_value)
    if star_match:
        candidate = unquote(star_match.group(1)).strip()
        return Path(candidate).name or None
    match = _FILENAME_RE.search(header_value)
    if match:
        candidate = match.group(1).strip()
        return Path(candidate).name or None
    return None


def _bool_form(value: bool) -> str:
    return "true" if value else "false"


def _require_file(path: str | Path) -> Path:
    resolved = Path(path).expanduser()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"File not found: {resolved}")
    return resolved


def _resolve_output_path(
    output_path: str | Path | None,
    suggested_name: str | None,
    fallback_name: str,
    default_dir: Path | None = None,
) -> Path:
    filename = suggested_name or fallback_name
    if output_path is not None:
        target = Path(output_path).expanduser()
        if target.exists() and target.is_dir():
            return target / filename
        if str(output_path).endswith((os.sep, "/")):
            target.mkdir(parents=True, exist_ok=True)
            return target / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    base_dir = default_dir.expanduser() if default_dir else Path.cwd()
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir / filename


def _normalize_csv(value: str | Sequence[str] | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    items = [str(item).strip() for item in value]
    if not any(items):
        return None
    return ",".join(items)


def _raise_for_error(response: httpx.Response, *, streaming: bool = False) -> None:
    if response.status_code < 400:
        return
    if streaming:
        response.read()

    payload: Any = None
    detail = ""
    try:
        payload = response.json()
    except ValueError:
        detail = response.text.strip()[:500] or response.reason_phrase

    if response.status_code == 422 and isinstance(payload, dict) and isinstance(payload.get("detail"), list):
        raise ValidationAPIError(payload["detail"], payload=payload)

    if isinstance(payload, dict):
        raw_detail = payload.get("detail") or payload.get("message") or payload.get("error")
        detail = str(raw_detail) if raw_detail is not None else str(payload)
    elif not detail:
        detail = response.reason_phrase or "Request failed"

    raise APIError(response.status_code, detail, payload=payload)


class ModalVideoClient:
    """Synchronous client for the Modal Video Conversion & Muxing API."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 600.0,
        health_timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.timeout = timeout
        self.health_timeout = health_timeout
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(connect=15.0, read=timeout, write=timeout, pool=15.0),
            follow_redirects=True,
            transport=transport,
        )

    def __enter__(self) -> ModalVideoClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _safe_job_path(self, job_id: str, suffix: str = "") -> str:
        cleaned = job_id.strip()
        if not cleaned:
            raise ValueError("job_id cannot be empty.")
        return f"/v1/jobs/{quote(cleaned, safe='')}{suffix}"

    def _stream_to_disk(
        self,
        response: httpx.Response,
        *,
        output_path: str | Path | None,
        fallback_name: str,
        default_dir: Path | None,
        on_download: DownloadProgressCallback | None,
        on_phase: PhaseCallback | None,
    ) -> DownloadResult:
        suggested = _parse_content_disposition_filename(response.headers.get("content-disposition"))
        target = _resolve_output_path(output_path, suggested, fallback_name, default_dir)
        content_type = response.headers.get("content-type")
        total_header = response.headers.get("content-length")
        total_bytes = int(total_header) if total_header and total_header.isdigit() else None

        if on_phase is not None:
            on_phase("downloading")

        part_path = target.with_name(f"{target.name}.part")
        bytes_written = 0
        try:
            with part_path.open("wb") as out_fp:
                for chunk in response.iter_bytes(chunk_size=65_536):
                    if not chunk:
                        continue
                    out_fp.write(chunk)
                    bytes_written += len(chunk)
                    if on_download is not None:
                        on_download(bytes_written, total_bytes)
            os.replace(part_path, target)
        except Exception:
            part_path.unlink(missing_ok=True)
            raise

        return DownloadResult(
            output_path=target,
            bytes_written=bytes_written,
            content_type=content_type,
            filename=suggested or target.name,
        )

    def _request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.RequestError as exc:
            raise ConnectionAPIError(f"Could not reach {self.base_url}: {exc}") from exc
        _raise_for_error(response)
        try:
            return response.json()
        except ValueError as exc:
            raise APIError(
                response.status_code,
                f"Expected JSON response from {url}, received: {response.text[:200]}",
            ) from exc

    # ── Endpoints ──────────────────────────────────────────────────────────────

    def health(self, *, timeout: float | None = None) -> dict[str, str]:
        """GET /health."""
        req_timeout = self.health_timeout if timeout is None else timeout
        data = self._request_json("GET", "/health", timeout=req_timeout)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {"status": str(data)}

    def ping(self, *, timeout: float | None = None) -> tuple[dict[str, str], float]:
        """GET /health and return (payload, latency_ms)."""
        start = time.perf_counter()
        payload = self.health(timeout=timeout)
        latency_ms = (time.perf_counter() - start) * 1000.0
        return payload, latency_ms

    def capabilities(self) -> dict[str, Any]:
        """GET /v1/capabilities."""
        data = self._request_json("GET", "/v1/capabilities")
        return data if isinstance(data, dict) else {"capabilities": data}

    def probe(
        self,
        file_path: str | Path,
        *,
        on_upload: UploadProgressCallback | None = None,
        on_phase: PhaseCallback | None = None,
    ) -> MediaAnalysis:
        """POST /v1/probe — inspect media metadata, HDR/Dolby Vision, Spatial Audio."""
        path = _require_file(file_path)
        if on_phase is not None:
            on_phase("uploading")

        def _track(name: str, sent: int, total: int) -> None:
            if on_upload is not None:
                on_upload(name, sent, total)
            if sent >= total and on_phase is not None:
                on_phase("processing")

        with _ProgressFileReader(path, _track) as reader:
            data = self._request_json(
                "POST",
                "/v1/probe",
                files=[("file", (path.name, reader, _guess_mime(path)))],
            )
        return MediaAnalysis.model_validate(data)

    def convert(
        self,
        file_path: str | Path,
        *,
        output_format: OutputFormat | str = OutputFormat.MP4,
        video_codec: str = "auto",
        audio_codec: str = "auto",
        resolution: str | None = None,
        quality: QualityPreset | str = QualityPreset.BALANCED,
        preserve_subtitles: bool = True,
        async_mode: bool = False,
        output_path: str | Path | None = None,
        default_dir: Path | None = None,
        on_upload: UploadProgressCallback | None = None,
        on_download: DownloadProgressCallback | None = None,
        on_phase: PhaseCallback | None = None,
    ) -> DownloadResult | JobSubmission:
        """POST /v1/convert — stream converted output or submit an async job."""
        path = _require_file(file_path)
        fmt = output_format.value if isinstance(output_format, OutputFormat) else str(output_format)
        qual = quality.value if isinstance(quality, QualityPreset) else str(quality)

        form_data: dict[str, str] = {
            "output_format": fmt,
            "video_codec": video_codec,
            "audio_codec": audio_codec,
            "quality": qual,
            "preserve_subtitles": _bool_form(preserve_subtitles),
            "async_mode": _bool_form(async_mode),
        }
        if resolution:
            form_data["resolution"] = resolution.strip()

        if on_phase is not None:
            on_phase("uploading")

        def _track(name: str, sent: int, total: int) -> None:
            if on_upload is not None:
                on_upload(name, sent, total)
            if sent >= total and on_phase is not None:
                on_phase("processing")

        fallback_name = f"{path.stem}_converted.{fmt}" if path.suffix.lower() == f".{fmt}" else f"{path.stem}.{fmt}"

        try:
            with (
                _ProgressFileReader(path, _track) as reader,
                self._client.stream(
                    "POST",
                    "/v1/convert",
                    data=form_data,
                    files=[("file", (path.name, reader, _guess_mime(path)))],
                ) as response,
            ):
                _raise_for_error(response, streaming=True)
                content_type = response.headers.get("content-type", "").lower()
                if async_mode or response.status_code == 202 or "application/json" in content_type:
                    response.read()
                    return JobSubmission.from_payload(response.json())
                return self._stream_to_disk(
                    response,
                    output_path=output_path,
                    fallback_name=fallback_name,
                    default_dir=default_dir,
                    on_download=on_download,
                    on_phase=on_phase,
                )
        except httpx.RequestError as exc:
            raise ConnectionAPIError(f"Could not reach {self.base_url}: {exc}") from exc

    def mux(
        self,
        video_path: str | Path,
        *,
        audio_path: str | Path | None = None,
        caption_files: Sequence[str | Path] | None = None,
        caption_languages: str | Sequence[str] | None = None,
        caption_titles: str | Sequence[str] | None = None,
        replace_existing_audio: bool = True,
        shortest: bool = False,
        default_first_caption: bool = False,
        async_mode: bool = False,
        output_path: str | Path | None = None,
        default_dir: Path | None = None,
        on_upload: UploadProgressCallback | None = None,
        on_download: DownloadProgressCallback | None = None,
        on_phase: PhaseCallback | None = None,
    ) -> DownloadResult | JobSubmission:
        """POST /v1/mux — combine video, optional audio, and optional caption tracks."""
        v_path = _require_file(video_path)
        a_path = _require_file(audio_path) if audio_path is not None else None
        c_paths = [_require_file(p) for p in caption_files] if caption_files else []

        form_data: dict[str, str] = {
            "replace_existing_audio": _bool_form(replace_existing_audio),
            "shortest": _bool_form(shortest),
            "default_first_caption": _bool_form(default_first_caption),
            "async_mode": _bool_form(async_mode),
        }
        langs_csv = _normalize_csv(caption_languages)
        titles_csv = _normalize_csv(caption_titles)
        if langs_csv:
            form_data["caption_languages"] = langs_csv
        if titles_csv:
            form_data["caption_titles"] = titles_csv

        all_paths = [v_path] + ([a_path] if a_path else []) + c_paths
        bytes_by_name: dict[str, int] = {p.name: 0 for p in all_paths}
        sizes_by_name: dict[str, int] = {p.name: p.stat().st_size for p in all_paths}
        # Track by index in case multiple files share the same filename across folders.
        total_upload = sum(p.stat().st_size for p in all_paths)
        sent_by_idx: dict[int, int] = {}

        def _make_tracker(idx: int, display_name: str, file_size: int) -> UploadProgressCallback:
            def _track(_name: str, sent: int, total: int) -> None:
                sent_by_idx[idx] = sent
                if on_upload is not None:
                    on_upload(display_name, sent, total)
                if sum(sent_by_idx.values()) >= total_upload and on_phase is not None:
                    on_phase("processing")

            return _track

        if on_phase is not None:
            on_phase("uploading")

        del bytes_by_name, sizes_by_name
        fallback_name = f"{v_path.stem}_muxed{v_path.suffix or '.mp4'}"

        try:
            with contextlib.ExitStack() as stack:
                multipart_files: list[tuple[str, tuple[str, io.IOBase, str]]] = []
                idx = 0

                v_reader = stack.enter_context(
                    _ProgressFileReader(v_path, _make_tracker(idx, v_path.name, v_path.stat().st_size))
                )
                multipart_files.append(("video_file", (v_path.name, v_reader, _guess_mime(v_path))))
                idx += 1

                if a_path is not None:
                    a_reader = stack.enter_context(
                        _ProgressFileReader(a_path, _make_tracker(idx, a_path.name, a_path.stat().st_size))
                    )
                    multipart_files.append(("audio_file", (a_path.name, a_reader, _guess_mime(a_path))))
                    idx += 1

                for c_path in c_paths:
                    c_reader = stack.enter_context(
                        _ProgressFileReader(c_path, _make_tracker(idx, c_path.name, c_path.stat().st_size))
                    )
                    multipart_files.append(("caption_files", (c_path.name, c_reader, _guess_mime(c_path))))
                    idx += 1

                with self._client.stream(
                    "POST",
                    "/v1/mux",
                    data=form_data,
                    files=multipart_files,
                ) as response:
                    _raise_for_error(response, streaming=True)
                    content_type = response.headers.get("content-type", "").lower()
                    if async_mode or response.status_code == 202 or "application/json" in content_type:
                        response.read()
                        return JobSubmission.from_payload(response.json())
                    return self._stream_to_disk(
                        response,
                        output_path=output_path,
                        fallback_name=fallback_name,
                        default_dir=default_dir,
                        on_download=on_download,
                        on_phase=on_phase,
                    )
        except httpx.RequestError as exc:
            raise ConnectionAPIError(f"Could not reach {self.base_url}: {exc}") from exc

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        """GET /v1/jobs/{job_id}."""
        data = self._request_json("GET", self._safe_job_path(job_id))
        return data if isinstance(data, dict) else {"status": str(data)}

    def delete_job(self, job_id: str) -> dict[str, str]:
        """DELETE /v1/jobs/{job_id}."""
        data = self._request_json("DELETE", self._safe_job_path(job_id))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {"message": str(data)}

    def download_job_output(
        self,
        job_id: str,
        *,
        cleanup_after: bool = False,
        output_path: str | Path | None = None,
        default_dir: Path | None = None,
        on_download: DownloadProgressCallback | None = None,
        on_phase: PhaseCallback | None = None,
    ) -> DownloadResult:
        """GET /v1/jobs/{job_id}/download."""
        try:
            with self._client.stream(
                "GET",
                self._safe_job_path(job_id, "/download"),
                params={"cleanup_after": _bool_form(cleanup_after)},
            ) as response:
                _raise_for_error(response, streaming=True)
                return self._stream_to_disk(
                    response,
                    output_path=output_path,
                    fallback_name=f"{job_id.strip()}.mp4",
                    default_dir=default_dir,
                    on_download=on_download,
                    on_phase=on_phase,
                )
        except httpx.RequestError as exc:
            raise ConnectionAPIError(f"Could not reach {self.base_url}: {exc}") from exc