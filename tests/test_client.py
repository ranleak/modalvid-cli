from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from modalvid import (
    APIError,
    ConfigManager,
    ConfigurationError,
    DownloadResult,
    JobSubmission,
    MediaAnalysis,
    ModalVideoClient,
    OutputFormat,
    QualityPreset,
    ValidationAPIError,
    normalize_base_url,
)
from modalvid.ui import clean_path_input

BASE_URL = "https://video-api.modal.run"


def test_normalize_base_url_strips_trailing_slash() -> None:
    assert normalize_base_url("  https://Example.Modal.Run/api///  ") == "https://Example.Modal.Run/api"


@pytest.mark.parametrize("bad_url", ["", "example.com", "ftp://example.com", "https://"])
def test_normalize_base_url_rejects_invalid(bad_url: str) -> None:
    with pytest.raises(ConfigurationError):
        normalize_base_url(bad_url)


def test_config_persistence_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = ConfigManager(tmp_path / "config.json")
    assert mgr.resolve_base_url() == (None, "none")

    mgr.set_base_url("https://saved.modal.run/")
    assert mgr.resolve_base_url() == ("https://saved.modal.run", "config")

    monkeypatch.setenv("MODALVID_BASE_URL", "https://env.modal.run/")
    assert mgr.resolve_base_url() == ("https://env.modal.run", "env")
    assert mgr.resolve_base_url("https://flag.modal.run/") == ("https://flag.modal.run", "flag")

    for i in range(25):
        mgr.record_job(f"job-{i}", "convert", f"clip{i}.mov", "mp4/auto/balanced")
    cfg = mgr.load()
    assert len(cfg.recent_jobs) == 20
    assert cfg.recent_jobs[0].job_id == "job-24"

    mgr.update_job_status("job-24", "completed")
    assert mgr.load().recent_jobs[0].last_status == "completed"

    mgr.remove_job("job-24")
    assert mgr.load().recent_jobs[0].job_id == "job-23"


def test_clean_path_input() -> None:
    assert clean_path_input("'/Users/me/My Video.mov'") == "/Users/me/My Video.mov"
    assert clean_path_input('"/tmp/clip.mp4"') == "/tmp/clip.mp4"


def test_health_and_capabilities() -> None:
    with respx.mock(base_url=BASE_URL) as mock:
        mock.get("/health").respond(200, json={"status": "ok"})
        mock.get("/v1/capabilities").respond(200, json={"nvenc": True, "formats": ["mp4", "webm"]})

        with ModalVideoClient(BASE_URL) as client:
            health, latency = client.ping()
            assert health == {"status": "ok"}
            assert latency >= 0.0
            assert client.capabilities() == {"nvenc": True, "formats": ["mp4", "webm"]}


def test_probe_parses_media_analysis(tmp_path: Path) -> None:
    sample = tmp_path / "hdr_clip.mov"
    sample.write_bytes(b"fake-video-bytes" * 32)
    phases: list[str] = []

    payload = {
        "container": "mov",
        "duration_seconds": 12.5,
        "size_bytes": sample.stat().st_size,
        "bit_rate": 15_000_000,
        "has_video": True,
        "video_codec": "hevc",
        "width": 3840,
        "height": 2160,
        "is_hdr": True,
        "has_dolby_vision": True,
        "dv_profile": 8,
        "has_audio": True,
        "audio_codec": "eac3",
        "has_spatial_audio": True,
        "spatial_audio_type": "Dolby Atmos",
        "allowed_downscale_presets": ["1440p", "1080p", "720p"],
    }

    with respx.mock(base_url=BASE_URL) as mock:
        mock.post("/v1/probe").respond(200, json=payload)
        with ModalVideoClient(BASE_URL) as client:
            analysis = client.probe(sample, on_phase=phases.append)

    assert isinstance(analysis, MediaAnalysis)
    assert analysis.has_dolby_vision is True
    assert analysis.dv_profile == 8
    assert analysis.spatial_audio_type == "Dolby Atmos"
    assert analysis.allowed_downscale_presets == ["1440p", "1080p", "720p"]
    assert phases == ["uploading", "processing"]


def test_convert_sync_streams_and_sanitizes_filename(tmp_path: Path) -> None:
    src = tmp_path / "raw.mov"
    src.write_bytes(b"source-data")
    out_dir = tmp_path / "out"
    upload_events: list[int] = []
    download_events: list[int] = []

    with respx.mock(base_url=BASE_URL) as mock:
        route = mock.post("/v1/convert").respond(
            200,
            content=b"converted-mp4-bytes",
            headers={
                "content-type": "video/mp4",
                "content-length": str(len(b"converted-mp4-bytes")),
                "content-disposition": 'attachment; filename="../../evil_name.mp4"',
            },
        )
        with ModalVideoClient(BASE_URL) as client:
            result = client.convert(
                src,
                output_format=OutputFormat.MP4,
                video_codec="hevc",
                audio_codec="aac",
                resolution="1080p",
                quality=QualityPreset.HIGH,
                preserve_subtitles=False,
                default_dir=out_dir,
                on_upload=lambda _n, sent, _t: upload_events.append(sent),
                on_download=lambda recv, _t: download_events.append(recv),
            )

    assert isinstance(result, DownloadResult)
    assert result.output_path == out_dir / "evil_name.mp4"
    assert result.output_path.read_bytes() == b"converted-mp4-bytes"
    assert upload_events[-1] == len(b"source-data")
    assert download_events[-1] == len(b"converted-mp4-bytes")

    body = route.calls[0].request.content
    assert b'name="resolution"' in body
    assert b"1080p" in body
    assert b"false" in body


def test_convert_async_returns_job_submission(tmp_path: Path) -> None:
    src = tmp_path / "raw.mp4"
    src.write_bytes(b"abc")

    with respx.mock(base_url=BASE_URL) as mock:
        mock.post("/v1/convert").respond(202, json={"job_id": "job-123", "status": "queued"})
        with ModalVideoClient(BASE_URL) as client:
            res = client.convert(src, async_mode=True)

    assert isinstance(res, JobSubmission)
    assert res.job_id == "job-123"
    assert res.status == "queued"


def test_mux_with_audio_and_multiple_captions(tmp_path: Path) -> None:
    video = tmp_path / "main.mkv"
    audio = tmp_path / "dub.wav"
    sub1 = tmp_path / "en.srt"
    sub2 = tmp_path / "es.vtt"
    for fp, data in ((video, b"v"), (audio, b"a"), (sub1, b"s1"), (sub2, b"s2")):
        fp.write_bytes(data)

    with respx.mock(base_url=BASE_URL) as mock:
        route = mock.post("/v1/mux").respond(
            200,
            content=b"muxed-output",
            headers={"content-type": "video/x-matroska"},
        )
        with ModalVideoClient(BASE_URL) as client:
            res = client.mux(
                video,
                audio_path=audio,
                caption_files=[sub1, sub2],
                caption_languages=["eng", "spa"],
                caption_titles=["English", "Spanish"],
                replace_existing_audio=False,
                default_first_caption=True,
                default_dir=tmp_path,
            )

    assert isinstance(res, DownloadResult)
    assert res.output_path.read_bytes() == b"muxed-output"
    body = route.calls[0].request.content
    assert b'name="audio_file"' in body
    assert body.count(b'name="caption_files"') == 2
    assert b"eng,spa" in body
    assert b"English,Spanish" in body


def test_job_lifecycle_and_validation_error(tmp_path: Path) -> None:
    with respx.mock(base_url=BASE_URL) as mock:
        mock.get("/v1/jobs/abc-1").respond(200, json={"status": "completed", "progress": 100})
        dl_route = mock.get("/v1/jobs/abc-1/download").respond(
            200,
            content=b"done-video",
            headers={"content-disposition": "attachment; filename*=UTF-8''final%20clip.mp4"},
        )
        mock.delete("/v1/jobs/abc-1").respond(200, json={"status": "deleted"})
        mock.get("/v1/jobs/bad").respond(
            422,
            json={
                "detail": [
                    {"loc": ["path", "job_id"], "msg": "invalid format", "type": "value_error"}
                ]
            },
        )
        mock.get("/v1/jobs/missing").respond(404, json={"detail": "Job not found"})

        with ModalVideoClient(BASE_URL) as client:
            assert client.get_job_status("abc-1")["status"] == "completed"
            dl = client.download_job_output("abc-1", cleanup_after=True, default_dir=tmp_path)
            assert dl.output_path == tmp_path / "final clip.mp4"
            assert dl.output_path.read_bytes() == b"done-video"
            assert dl_route.calls[0].request.url.params["cleanup_after"] == "true"
            assert client.delete_job("abc-1") == {"status": "deleted"}

            with pytest.raises(ValidationAPIError) as exc_422:
                client.get_job_status("bad")
            assert "path.job_id: invalid format" in str(exc_422.value)

            with pytest.raises(APIError) as exc_404:
                client.get_job_status("missing")
            assert exc_404.value.status_code == 404