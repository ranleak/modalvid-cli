from __future__ import annotations

import re
import time
from pathlib import Path

from rich import box
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm, FloatPrompt, IntPrompt, Prompt
from rich.text import Text

from .client import ModalVideoClient
from .config import ConfigManager, normalize_base_url
from .exceptions import ConfigurationError, ModalVidError
from .models import (
    AUDIO_CODECS,
    CAPTION_EXTENSIONS,
    RESOLUTION_HEIGHT_MAP,
    RESOLUTION_PRESETS,
    VIDEO_CODECS,
    DownloadResult,
    JobSubmission,
    MediaAnalysis,
    OutputFormat,
    QualityPreset,
)
from .ui import (
    clean_path_input,
    console,
    extract_job_status,
    format_bytes,
    print_banner,
    prompt_choice_table,
    prompt_existing_file,
    prompt_output_path,
    render_capabilities,
    render_health,
    render_job_status,
    render_media_analysis,
    render_preflight,
    render_recent_jobs,
    run_with_transfer_progress,
    status_style,
)

TERMINAL_SUCCESS = {"completed", "complete", "done", "succeeded", "success", "finished", "ready"}
TERMINAL_FAILURE = {"failed", "failure", "error", "cancelled", "canceled", "deleted"}
_WXH_RE = re.compile(r"^\d{2,5}x\d{2,5}$", re.IGNORECASE)


def _prompt_and_save_url(config_mgr: ConfigManager, *, first_run: bool = False) -> str:
    if first_run:
        welcome = Text()
        welcome.append("Welcome to modalvid!\n\n", style="bold bright_cyan")
        welcome.append(
            "Enter your Modal Video Conversion & Muxing API base URL once and it will be "
            "remembered at:\n",
            style="white",
        )
        welcome.append(str(config_mgr.path), style="accent")
        welcome.append("\n\nTip: You can change it anytime from Settings or via MODALVID_BASE_URL.", style="muted")
        console.print(Panel(welcome, title="First-Time Setup", border_style="bright_cyan", box=box.ROUNDED))

    while True:
        raw = Prompt.ask("API Base URL (e.g. https://your-app.modal.run)")
        try:
            url = normalize_base_url(raw)
        except ConfigurationError as exc:
            console.print(f"[err]{exc}[/]")
            continue

        cfg = config_mgr.load()
        reachable = False
        with console.status(f"Checking [accent]{url}/health[/]...", spinner="dots"):
            try:
                with ModalVideoClient(url, health_timeout=cfg.health_timeout_seconds) as test_client:
                    payload, latency_ms = test_client.ping()
                reachable = True
            except ModalVidError as exc:
                console.print(f"[warn]Health check failed:[/] {exc}")

        if reachable:
            state = payload.get("status", "ok")
            console.print(
                f"[ok]Connected![/] Status: [bold]{state}[/] ({latency_ms:.0f} ms)"
            )
            config_mgr.set_base_url(url)
            console.print(f"[muted]Saved base URL to {config_mgr.path}[/]")
            return url

        if Confirm.ask("Save this URL anyway (e.g. if the Modal app is cold/offline)?", default=True):
            config_mgr.set_base_url(url)
            console.print(f"[muted]Saved base URL to {config_mgr.path}[/]")
            return url


def ensure_base_url(
    config_mgr: ConfigManager,
    *,
    cli_override: str | None = None,
    save_override: bool = False,
    reset_url: bool = False,
) -> tuple[str, str]:
    """Ensure a valid base URL exists, prompting interactively on first run."""
    if reset_url:
        config_mgr.clear_base_url()

    if cli_override:
        url = normalize_base_url(cli_override)
        if save_override:
            config_mgr.set_base_url(url)
            console.print(f"[muted]Saved base URL to {config_mgr.path}[/]")
            return url, "config"
        return url, "flag"

    resolved, source = config_mgr.resolve_base_url()
    if resolved:
        return resolved, source

    url = _prompt_and_save_url(config_mgr, first_run=not reset_url)
    return url, "config"


def _default_output_dir(config_mgr: ConfigManager) -> Path | None:
    cfg = config_mgr.load()
    return Path(cfg.default_output_dir).expanduser() if cfg.default_output_dir else None


def _show_download_success(result: DownloadResult, input_size: int | None = None) -> None:
    text = Text()
    text.append("Saved to: ", style="muted")
    text.append(str(result.output_path), style="bold white")
    text.append(f"\nSize: {format_bytes(result.bytes_written)}", style="accent")
    if input_size and input_size > 0:
        pct = ((result.bytes_written - input_size) / input_size) * 100.0
        direction = "smaller" if pct < 0 else "larger"
        text.append(f"  ({abs(pct):.1f}% {direction} than input)", style="ok" if pct < 0 else "warn")
    if result.content_type:
        text.append(f"\nContent-Type: {result.content_type}", style="muted")
    console.print(Panel(text, title="Done", border_style="green", box=box.ROUNDED))


def workflow_health(client: ModalVideoClient) -> None:
    with console.status("Pinging /health...", spinner="dots"):
        payload, latency_ms = client.ping()
    render_health(payload, latency_ms)


def workflow_capabilities(client: ModalVideoClient) -> None:
    with console.status("Fetching /v1/capabilities...", spinner="dots"):
        data = client.capabilities()
    render_capabilities(data)


def workflow_probe(
    client: ModalVideoClient,
    config_mgr: ConfigManager,
    preset_file: Path | None = None,
) -> None:
    file_path = preset_file or prompt_existing_file("Video/media file to probe")
    if file_path is None:
        return

    analysis = run_with_transfer_progress(
        lambda on_up, _on_dn, on_ph: client.probe(file_path, on_upload=on_up, on_phase=on_ph),
        processing_label="Probing media metadata on CPU...",
    )
    render_media_analysis(analysis, file_path.name)

    action = Prompt.ask(
        "Next step: [key]c[/]=Convert this file  [key]m[/]=Mux this file  [key]Enter[/]=Back",
        default="",
    ).strip().lower()
    if action == "c":
        workflow_convert(client, config_mgr, preset_file=file_path, preset_analysis=analysis)
    elif action == "m":
        workflow_mux(client, config_mgr, preset_file=file_path)


def _prompt_resolution(analysis: MediaAnalysis | None) -> str | None:
    options: list[tuple[str, str]] = [("original", "Keep source resolution")]
    if analysis and analysis.allowed_downscale_presets:
        for preset in analysis.allowed_downscale_presets:
            options.append((preset, "Verified downscale target from probe"))
    else:
        for preset in RESOLUTION_PRESETS:
            options.append((preset, "Downscale preset (upscaling rejected by API)"))
    options.append(("custom", "Enter explicit WxH (e.g., 1280x720)"))

    choice = prompt_choice_table("Resolution (Downscale-Only)", options, default_value="original")
    if choice == "original":
        return None

    if choice == "custom":
        while True:
            val = Prompt.ask("Enter WxH (e.g., 1280x720)").strip().lower()
            if not _WXH_RE.match(val):
                console.print("[warn]Expected format WxH, such as 1280x720.[/]")
                continue
            if analysis and analysis.effective_width and analysis.effective_height:
                w, h = (int(part) for part in val.split("x"))
                if w > analysis.effective_width or h > analysis.effective_height:
                    console.print(
                        f"[warn]{val} exceeds probed size "
                        f"{analysis.effective_width}x{analysis.effective_height}; API rejects upscaling.[/]"
                    )
                    if not Confirm.ask("Send anyway?", default=False):
                        continue
            return val

    if analysis and analysis.effective_height and choice.lower() in RESOLUTION_HEIGHT_MAP:
        target_h = RESOLUTION_HEIGHT_MAP[choice.lower()]
        max_dim = max(analysis.effective_width or 0, analysis.effective_height)
        min_dim = min(analysis.effective_width or 0, analysis.effective_height)
        if target_h > min_dim and target_h > max_dim:
            console.print(f"[warn]{choice} looks larger than source ({analysis.effective_resolution}).[/]")
            if not Confirm.ask("Send anyway?", default=False):
                return _prompt_resolution(analysis)
    return choice


def workflow_convert(
    client: ModalVideoClient,
    config_mgr: ConfigManager,
    preset_file: Path | None = None,
    preset_analysis: MediaAnalysis | None = None,
) -> None:
    file_path = preset_file or prompt_existing_file("Input video file")
    if file_path is None:
        return

    analysis = preset_analysis
    if analysis is None and Confirm.ask("Probe file first to inspect HDR/Dolby Vision & valid downscales?", default=True):
        try:
            analysis = run_with_transfer_progress(
                lambda on_up, _on_dn, on_ph: client.probe(file_path, on_upload=on_up, on_phase=on_ph),
                processing_label="Probing media metadata...",
            )
            render_media_analysis(analysis, file_path.name)
        except ModalVidError as exc:
            console.print(f"[warn]Probe skipped due to error:[/] {exc}")

    fmt_options = [
        (OutputFormat.MP4.value, "Universal playback (H.264/HEVC/AV1 + AAC)"),
        (OutputFormat.WEBM.value, "Web-friendly (VP9/AV1 + Opus)"),
        (OutputFormat.MOV.value, "Apple / editing workflows (ProRes/HEVC/H.264)"),
        (OutputFormat.MKV.value, "Flexible container (all codecs & subtitles)"),
    ]
    out_fmt = prompt_choice_table("Output Format", fmt_options, default_value=OutputFormat.MP4.value)

    v_options = [(codec, "Copy stream without re-encode" if codec == "copy" else "Let API choose best" if codec == "auto" else "") for codec in VIDEO_CODECS]
    video_codec = prompt_choice_table("Video Codec", v_options, default_value="auto")

    a_options = [
        (
            codec,
            "Strip audio track" if codec == "none"
            else "Copy stream without re-encode" if codec == "copy"
            else "Let API choose best" if codec == "auto"
            else "",
        )
        for codec in AUDIO_CODECS
    ]
    audio_codec = prompt_choice_table("Audio Codec", a_options, default_value="auto")

    resolution = _prompt_resolution(analysis)

    q_options = [
        (QualityPreset.HIGH.value, "Larger file, highest visual fidelity"),
        (QualityPreset.BALANCED.value, "Best size-to-quality trade-off"),
        (QualityPreset.COMPACT.value, "Smallest file size for sharing"),
    ]
    quality = prompt_choice_table("Quality Preset", q_options, default_value=QualityPreset.BALANCED.value)

    preserve_subtitles = Confirm.ask("Preserve embedded subtitles?", default=True)
    async_mode = Confirm.ask("Run in async mode (returns job_id instead of streaming directly)?", default=False)

    output_path: Path | None = None
    if not async_mode:
        default_dir = _default_output_dir(config_mgr) or file_path.parent
        ext = f".{out_fmt}"
        default_name = f"{file_path.stem}_converted{ext}" if file_path.suffix.lower() == ext else f"{file_path.stem}{ext}"
        output_path = prompt_output_path(default_dir / default_name)

    summary_rows = [
        ("Input", f"{file_path} ({format_bytes(file_path.stat().st_size)})"),
        ("Format", out_fmt),
        ("Video / Audio", f"{video_codec} / {audio_codec}"),
        ("Resolution", resolution or "Keep original"),
        ("Quality", quality),
        ("Preserve Subtitles", "Yes" if preserve_subtitles else "No"),
        ("Mode", "Async Job (202)" if async_mode else f"Sync Stream → {output_path}"),
    ]
    render_preflight("Conversion Plan", summary_rows)
    if not Confirm.ask("Start conversion?", default=True):
        console.print("[muted]Cancelled.[/]")
        return

    result = run_with_transfer_progress(
        lambda on_up, on_dn, on_ph: client.convert(
            file_path,
            output_format=out_fmt,
            video_codec=video_codec,
            audio_codec=audio_codec,
            resolution=resolution,
            quality=quality,
            preserve_subtitles=preserve_subtitles,
            async_mode=async_mode,
            output_path=output_path,
            on_upload=on_up,
            on_download=on_dn,
            on_phase=on_ph,
        ),
        processing_label="Submitting & converting on L40S NVENC...",
    )

    if isinstance(result, JobSubmission):
        config_mgr.record_job(
            result.job_id,
            "convert",
            file_path.name,
            f"{out_fmt}/{video_codec}/{quality}",
            result.status or "queued",
        )
        console.print(render_job_status(result.job_id, result.raw))
        if Confirm.ask("Watch job live now?", default=True):
            monitor_job(client, config_mgr, result.job_id)
    else:
        _show_download_success(result, input_size=file_path.stat().st_size)


def workflow_mux(
    client: ModalVideoClient,
    config_mgr: ConfigManager,
    preset_file: Path | None = None,
) -> None:
    video_file = preset_file or prompt_existing_file("Input video file")
    if video_file is None:
        return

    audio_file = prompt_existing_file("Optional audio track to mux", allow_empty=True)
    replace_existing_audio = True
    if audio_file is not None:
        replace_existing_audio = Confirm.ask(
            "Replace existing video audio track? (No = append as extra track)",
            default=True,
        )

    caption_paths: list[Path] = []
    caption_langs: list[str] = []
    caption_titles: list[str] = []
    if Confirm.ask("Attach caption/subtitle file(s)?", default=False):
        while True:
            cap_path = prompt_existing_file(
                f"Caption file #{len(caption_paths) + 1}",
                allow_empty=True,
                valid_exts=CAPTION_EXTENSIONS,
            )
            if cap_path is None:
                break
            lang = Prompt.ask("ISO 639-2 language code (e.g. eng, spa, fra; optional)", default="").strip()
            title = Prompt.ask("Track title (e.g. English; optional)", default="").strip()
            caption_paths.append(cap_path)
            caption_langs.append(lang)
            caption_titles.append(title)
            if not Confirm.ask("Add another caption track?", default=False):
                break

    default_first_caption = False
    if caption_paths:
        default_first_caption = Confirm.ask("Mark first caption track as default?", default=False)

    shortest = Confirm.ask("Trim output to the shortest stream?", default=False)
    async_mode = Confirm.ask("Run in async mode (returns job_id)?", default=False)

    output_path: Path | None = None
    if not async_mode:
        default_dir = _default_output_dir(config_mgr) or video_file.parent
        output_path = prompt_output_path(default_dir / f"{video_file.stem}_muxed{video_file.suffix or '.mp4'}")

    summary_rows = [
        ("Video", f"{video_file} ({format_bytes(video_file.stat().st_size)})"),
        ("Audio", f"{audio_file.name} ({'replace' if replace_existing_audio else 'append'})" if audio_file else "Keep original"),
        ("Captions", f"{len(caption_paths)} file(s)" if caption_paths else "None"),
        ("Default 1st Caption", "Yes" if default_first_caption else "No"),
        ("Shortest", "Yes" if shortest else "No"),
        ("Mode", "Async Job (202)" if async_mode else f"Sync Stream → {output_path}"),
    ]
    render_preflight("Mux Plan", summary_rows)
    if not Confirm.ask("Start muxing?", default=True):
        console.print("[muted]Cancelled.[/]")
        return

    result = run_with_transfer_progress(
        lambda on_up, on_dn, on_ph: client.mux(
            video_file,
            audio_path=audio_file,
            caption_files=caption_paths or None,
            caption_languages=caption_langs if any(caption_langs) else None,
            caption_titles=caption_titles if any(caption_titles) else None,
            replace_existing_audio=replace_existing_audio,
            shortest=shortest,
            default_first_caption=default_first_caption,
            async_mode=async_mode,
            output_path=output_path,
            on_upload=on_up,
            on_download=on_dn,
            on_phase=on_ph,
        ),
        processing_label="Muxing streams on CPU...",
    )

    if isinstance(result, JobSubmission):
        config_mgr.record_job(
            result.job_id,
            "mux",
            video_file.name,
            f"audio={'yes' if audio_file else 'no'}, caps={len(caption_paths)}",
            result.status or "queued",
        )
        console.print(render_job_status(result.job_id, result.raw))
        if Confirm.ask("Watch job live now?", default=True):
            monitor_job(client, config_mgr, result.job_id)
    else:
        _show_download_success(result, input_size=video_file.stat().st_size)


def _download_job_interactive(client: ModalVideoClient, config_mgr: ConfigManager, job_id: str) -> None:
    cleanup = Confirm.ask("Delete server Volume artifacts after download (cleanup_after)?", default=False)
    default_dir = _default_output_dir(config_mgr) or Path.cwd()
    raw_out = Prompt.ask("Output file or directory", default=str(default_dir))
    target = Path(clean_path_input(raw_out)).expanduser() if raw_out.strip() else default_dir

    result = run_with_transfer_progress(
        lambda _on_up, on_dn, on_ph: client.download_job_output(
            job_id,
            cleanup_after=cleanup,
            output_path=target,
            default_dir=default_dir,
            on_download=on_dn,
            on_phase=on_ph,
        ),
        processing_label="Requesting output stream...",
    )
    _show_download_success(result)
    if cleanup:
        config_mgr.remove_job(job_id)


def monitor_job(
    client: ModalVideoClient,
    config_mgr: ConfigManager,
    job_id: str,
    poll_interval: float = 2.0,
) -> None:
    started = time.monotonic()
    last_data: dict[str, object] = {"status": "polling"}
    final_state = ""

    console.print("[muted]Polling every %.1fs — press Ctrl+C to stop watching (job continues on server).[/]" % poll_interval)
    try:
        with Live(render_job_status(job_id, last_data, 0.0), console=console, refresh_per_second=4) as live:
            while True:
                data = client.get_job_status(job_id)
                last_data = data
                state = extract_job_status(data)
                config_mgr.update_job_status(job_id, state)
                live.update(render_job_status(job_id, data, time.monotonic() - started))

                low = state.lower()
                if low in TERMINAL_SUCCESS or low in TERMINAL_FAILURE:
                    final_state = low
                    break
                time.sleep(poll_interval)
    except KeyboardInterrupt:
        console.print("\n[muted]Stopped watching.[/]")
        return

    if final_state in TERMINAL_SUCCESS:
        console.print("[ok]Job finished![/]")
        if Confirm.ask("Download output now?", default=True):
            _download_job_interactive(client, config_mgr, job_id)
    elif final_state in TERMINAL_FAILURE:
        console.print(f"[err]Job ended with status: {final_state.upper()}[/]")


def workflow_jobs(client: ModalVideoClient, config_mgr: ConfigManager) -> None:
    cfg = config_mgr.load()
    job_id = ""
    if cfg.recent_jobs:
        render_recent_jobs(cfg.recent_jobs)
        raw = Prompt.ask("Select job # or paste a job_id (Enter to go back)", default="").strip()
        if not raw:
            return
        if raw.isdigit() and 1 <= int(raw) <= len(cfg.recent_jobs):
            job_id = cfg.recent_jobs[int(raw) - 1].job_id
        else:
            job_id = raw
    else:
        job_id = Prompt.ask("No recent jobs saved yet. Enter a job_id (Enter to go back)", default="").strip()
        if not job_id:
            return

    action = prompt_choice_table(
        f"Job Action ({job_id})",
        [
            ("status", "Check status once"),
            ("watch", "Live-poll until completion"),
            ("download", "Download output file"),
            ("delete", "Delete job & artifacts on server"),
            ("back", "Return to main menu"),
        ],
        default_value="status",
    )

    if action == "status":
        with console.status("Fetching job status...", spinner="dots"):
            data = client.get_job_status(job_id)
        config_mgr.update_job_status(job_id, extract_job_status(data))
        console.print(render_job_status(job_id, data))
    elif action == "watch":
        monitor_job(client, config_mgr, job_id)
    elif action == "download":
        _download_job_interactive(client, config_mgr, job_id)
    elif action == "delete":
        if Confirm.ask(f"[warn]Permanently delete job {job_id} on server?[/]", default=False):
            with console.status("Deleting job...", spinner="dots"):
                resp = client.delete_job(job_id)
            config_mgr.remove_job(job_id)
            msg = ", ".join(f"{k}={v}" for k, v in resp.items()) or "deleted"
            console.print(f"[ok]Deleted:[/] {msg}")


def workflow_settings(config_mgr: ConfigManager) -> str | None:
    """Interactive settings manager. Returns a new base_url if updated, else None."""
    cfg = config_mgr.load()
    rows = [
        ("Config File", str(config_mgr.path)),
        ("Saved Base URL", cfg.base_url or "(none)"),
        ("Request Timeout", f"{cfg.timeout_seconds:.0f} s"),
        ("Health Timeout", f"{cfg.health_timeout_seconds:.0f} s"),
        ("Default Output Dir", cfg.default_output_dir or "(input folder / cwd)"),
        ("Recent Jobs Saved", str(len(cfg.recent_jobs))),
    ]
    render_preflight("Current Settings", rows)

    action = prompt_choice_table(
        "Settings",
        [
            ("url", "Change & test saved base URL"),
            ("timeout", "Update request timeout (seconds)"),
            ("outdir", "Set or clear default output directory"),
            ("clear-jobs", "Clear recent job history"),
            ("reset", "Delete config file and re-run first-time setup"),
            ("back", "Return to main menu"),
        ],
        default_value="back",
    )

    if action == "url":
        return _prompt_and_save_url(config_mgr, first_run=False)
    if action == "timeout":
        val = FloatPrompt.ask("Request timeout in seconds", default=cfg.timeout_seconds)
        cfg.timeout_seconds = max(5.0, val)
        health_val = IntPrompt.ask("Health check timeout in seconds", default=int(cfg.health_timeout_seconds))
        cfg.health_timeout_seconds = float(max(2, health_val))
        config_mgr.save(cfg)
        console.print("[ok]Timeouts updated.[/]")
    elif action == "outdir":
        raw = Prompt.ask("Default output directory (blank to clear)", default=cfg.default_output_dir or "")
        if raw.strip():
            path = Path(clean_path_input(raw)).expanduser()
            path.mkdir(parents=True, exist_ok=True)
            cfg.default_output_dir = str(path)
        else:
            cfg.default_output_dir = None
        config_mgr.save(cfg)
        console.print("[ok]Default output directory updated.[/]")
    elif action == "clear-jobs":
        config_mgr.clear_jobs()
        console.print("[ok]Cleared recent job history.[/]")
    elif action == "reset":
        if Confirm.ask("Delete all saved settings and enter a new base URL?", default=False):
            config_mgr.reset()
            return _prompt_and_save_url(config_mgr, first_run=True)
    return None