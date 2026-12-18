from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar

from rich import box
from rich.columns import Columns
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    Task,
    TaskID,
    TextColumn,
    TimeElapsedColumn,
    TransferSpeedColumn,
)
from rich.prompt import Confirm, Prompt
from rich.table import Table
from rich.text import Text
from rich.theme import Theme
from rich.tree import Tree

from .config import JobRecord
from .models import MediaAnalysis

T = TypeVar("T")

APP_THEME = Theme(
    {
        "brand": "bold bright_cyan",
        "accent": "cyan",
        "muted": "dim",
        "ok": "bold green",
        "warn": "bold yellow",
        "err": "bold red",
        "badge.dv": "bold white on magenta",
        "badge.hdr": "bold black on yellow",
        "badge.spatial": "bold black on bright_cyan",
        "badge.vfr": "bold white on dark_orange3",
        "badge.preset": "bold bright_cyan",
        "key": "bold bright_yellow",
    }
)

console = Console(theme=APP_THEME)


class _OptionalDownloadColumn(DownloadColumn):
    def render(self, task: Task) -> Text:
        if task.fields.get("phase_only"):
            return Text("")
        return super().render(task)


class _OptionalSpeedColumn(TransferSpeedColumn):
    def render(self, task: Task) -> Text:
        if task.fields.get("phase_only"):
            return Text("")
        return super().render(task)


class _OptionalBarColumn(BarColumn):
    def render(self, task: Task) -> Any:
        if task.fields.get("phase_only"):
            return Text("waiting on server...", style="muted")
        return super().render(task)


def format_bytes(num_bytes: int | float) -> str:
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} TB"


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_bitrate(bps: int) -> str:
    if bps <= 0:
        return "—"
    if bps >= 1_000_000:
        return f"{bps / 1_000_000:.2f} Mbps"
    if bps >= 1_000:
        return f"{bps / 1_000:.0f} kbps"
    return f"{bps} bps"


def clean_path_input(raw: str) -> str:
    """Clean drag-and-drop terminal paths (wrapping quotes and POSIX escaped spaces)."""
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        cleaned = cleaned[1:-1]
    elif os.name != "nt":
        cleaned = re.sub(r"\\([ \(\)\[\]&'\"])", r"\1", cleaned)
    return cleaned


def status_style(status: str) -> str:
    low = status.lower()
    if low in {"ok", "healthy", "completed", "complete", "done", "succeeded", "success", "finished", "ready"}:
        return "ok"
    if low in {"failed", "failure", "error", "cancelled", "canceled", "deleted"}:
        return "err"
    return "warn"


def extract_job_status(data: dict[str, Any]) -> str:
    for key in ("status", "state", "job_status"):
        val = data.get(key)
        if val is not None:
            return str(val)
    return "unknown"


def print_banner(
    base_url: str | None,
    url_source: str,
    online: bool | None = None,
    latency_ms: float | None = None,
) -> None:
    title = Text()
    title.append("MODALVID", style="bold bright_cyan")
    title.append("  ·  ", style="muted")
    title.append("L40S Video Converter & Muxing Studio", style="bold white")

    info = Text()
    if base_url:
        info.append("Endpoint: ", style="muted")
        info.append(base_url, style="accent")
        info.append(f" ({url_source})   ", style="muted")
        if online is True:
            lat = f" · {latency_ms:.0f} ms" if latency_ms is not None else ""
            info.append(f"● ONLINE{lat}", style="ok")
        elif online is False:
            info.append("● UNREACHABLE", style="err")
    else:
        info.append("Endpoint: not configured yet", style="warn")

    body = Text.assemble(title, "\n", info)
    console.print(Panel(body, border_style="bright_cyan", box=box.ROUNDED, padding=(0, 2)))


def render_main_menu() -> None:
    table = Table(
        title="What would you like to do?",
        title_style="bold white",
        box=box.ROUNDED,
        border_style="cyan",
        show_header=False,
        padding=(0, 2),
    )
    table.add_column("Key", justify="right", style="key", no_wrap=True)
    table.add_column("Action", style="bold white", no_wrap=True)
    table.add_column("Description", style="muted")

    entries = [
        ("1  [p]", "Probe Media", "Inspect codecs, HDR, Dolby Vision, Spatial Audio & downscale presets"),
        ("2  [c]", "Convert Video", "Transcode format, codec, audio, resolution & quality (sync or async)"),
        ("3  [m]", "Mux Tracks", "Combine video, optional audio & multi-language captions"),
        ("4  [j]", "Jobs", "Browse recent async jobs, live-watch, download or delete"),
        ("5  [k]", "Capabilities", "View server encoders, formats & feature flags"),
        ("6  [h]", "Health Check", "Ping /health and measure latency"),
        ("7  [s]", "Settings", "Change saved URL, timeout, output folder, or reset config"),
        ("q", "Quit", "Exit modalvid"),
    ]
    for key, action, desc in entries:
        table.add_row(key, action, desc)
    console.print(table)


def render_media_analysis(analysis: MediaAnalysis, source_name: str) -> None:
    badges = Text()
    if analysis.has_dolby_vision:
        dv = f"P{analysis.dv_profile}" if analysis.dv_profile is not None else ""
        badges.append(f" DOLBY VISION {dv} ".rstrip() + " ", style="badge.dv")
        badges.append(" ")
    if analysis.is_hdr:
        badges.append(" HDR ", style="badge.hdr")
        badges.append(" ")
    if analysis.has_spatial_audio:
        spatial = analysis.spatial_audio_type or "SPATIAL AUDIO"
        badges.append(f" {spatial.upper()} ", style="badge.spatial")
        badges.append(" ")
    if analysis.is_vfr:
        badges.append(" VFR ", style="badge.vfr")
        badges.append(" ")

    header = Text()
    header.append(source_name, style="bold white")
    header.append(f"  ({analysis.container.upper()})\n", style="accent")
    header.append(
        f"Duration {format_duration(analysis.duration_seconds)}  ·  "
        f"Size {format_bytes(analysis.size_bytes)}  ·  "
        f"Overall {format_bitrate(analysis.bit_rate)}",
        style="muted",
    )
    if badges.plain:
        header.append("\n")
        header.append(badges)

    console.print(Panel(header, title="Media Probe", border_style="bright_cyan", box=box.ROUNDED))

    cards: list[Table] = []

    if analysis.has_video:
        vt = Table(title="Video Stream", box=box.SIMPLE_HEAVY, show_header=False, border_style="cyan")
        vt.add_column("Field", style="muted")
        vt.add_column("Value", style="white")
        codec = analysis.video_codec or "—"
        if analysis.video_codec_tag:
            codec = f"{codec} ({analysis.video_codec_tag})"
        vt.add_row("Codec", codec)
        if analysis.width and analysis.height:
            res = f"{analysis.width}x{analysis.height}"
            if analysis.rotation:
                eff = analysis.effective_resolution or res
                res = f"{res} (rot {analysis.rotation}° → {eff})"
            vt.add_row("Resolution", res)
        vt.add_row("Frame Rate", f"{analysis.fps:.3f} fps ({'VFR' if analysis.is_vfr else 'CFR'})")
        vt.add_row("Pixel Format", f"{analysis.pix_fmt or '—'} · {analysis.bit_depth}-bit")
        if analysis.color_primaries or analysis.color_transfer or analysis.color_space:
            color = " / ".join(
                part
                for part in (analysis.color_primaries, analysis.color_transfer, analysis.color_space)
                if part
            )
            vt.add_row("Color", color)
        if analysis.has_dolby_vision and analysis.dv_bl_compat_id is not None:
            vt.add_row("DV Compat ID", str(analysis.dv_bl_compat_id))
        cards.append(vt)

    if analysis.has_audio:
        at = Table(title="Audio Stream", box=box.SIMPLE_HEAVY, show_header=False, border_style="cyan")
        at.add_column("Field", style="muted")
        at.add_column("Value", style="white")
        a_codec = analysis.audio_codec or "—"
        if analysis.audio_profile:
            a_codec = f"{a_codec} ({analysis.audio_profile})"
        at.add_row("Codec", a_codec)
        layout = analysis.audio_channel_layout or "—"
        at.add_row("Channels", f"{analysis.audio_channels} ch ({layout})")
        at.add_row("Sample Rate", f"{analysis.audio_sample_rate:,} Hz")
        at.add_row("Bitrate", format_bitrate(analysis.audio_bit_rate))
        if analysis.has_spatial_audio:
            at.add_row("Spatial", analysis.spatial_audio_type or "Yes")
        cards.append(at)

    if cards:
        console.print(Columns(cards, padding=(0, 3)))

    extras = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    extras.add_column("Field", style="muted")
    extras.add_column("Value")
    subs = ", ".join(analysis.subtitle_codecs) if analysis.subtitle_codecs else "None"
    extras.add_row("Subtitles", subs)
    if analysis.allowed_downscale_presets:
        preset_text = Text()
        for preset in analysis.allowed_downscale_presets:
            preset_text.append(f"[{preset}] ", style="badge.preset")
        extras.add_row("Allowed Downscales", preset_text)
    else:
        extras.add_row("Allowed Downscales", "None reported")
    console.print(extras)


def _populate_tree(node: Tree, value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                branch = node.add(f"[bold cyan]{key}[/]")
                _populate_tree(branch, item)
            else:
                node.add(f"[muted]{key}:[/] [white]{item}[/]")
    elif isinstance(value, list):
        if all(not isinstance(item, (dict, list)) for item in value):
            node.add(", ".join(str(item) for item in value) if value else "[muted](empty)[/]")
        else:
            for idx, item in enumerate(value, start=1):
                branch = node.add(f"[muted]#{idx}[/]")
                _populate_tree(branch, item)
    else:
        node.add(str(value))


def render_capabilities(data: dict[str, Any]) -> None:
    tree = Tree("[bold bright_cyan]Server Capabilities[/]", guide_style="cyan")
    _populate_tree(tree, data)
    console.print(Panel(tree, border_style="cyan", box=box.ROUNDED))


def render_health(payload: dict[str, str], latency_ms: float) -> None:
    table = Table(box=box.SIMPLE_HEAVY, show_header=False)
    table.add_column("Key", style="muted")
    table.add_column("Value", style="white")
    for key, val in payload.items():
        style = status_style(val) if key.lower() == "status" else "white"
        table.add_row(key, Text(val, style=style))
    table.add_row("latency", f"{latency_ms:.1f} ms")
    console.print(Panel(table, title="Health Check", border_style="green", box=box.ROUNDED))


def render_job_status(job_id: str, data: dict[str, Any], elapsed_s: float | None = None) -> Panel:
    state = extract_job_status(data)
    table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    table.add_column("Field", style="muted")
    table.add_column("Value")

    table.add_row("Job ID", Text(job_id, style="bold white"))
    table.add_row("Status", Text(state.upper(), style=status_style(state)))
    if elapsed_s is not None:
        table.add_row("Watch Time", format_duration(elapsed_s))

    for key, val in data.items():
        if key.lower() in {"job_id", "status", "state", "job_status"}:
            continue
        rendered = str(val)
        if key.lower() == "progress" and isinstance(val, (int, float)):
            rendered = f"{val:.1f}%" if val <= 100 else str(val)
        table.add_row(key, rendered)

    border = "green" if status_style(state) == "ok" else "red" if status_style(state) == "err" else "yellow"
    return Panel(table, title="Async Job Status", border_style=border, box=box.ROUNDED)


def render_recent_jobs(jobs: Sequence[JobRecord]) -> None:
    table = Table(title="Recent Jobs", box=box.ROUNDED, border_style="cyan")
    table.add_column("#", style="key", justify="right")
    table.add_column("Job ID", style="white")
    table.add_column("Op", style="accent")
    table.add_column("Source", style="white")
    table.add_column("Settings", style="muted")
    table.add_column("Status")
    table.add_column("Created (UTC)", style="muted")

    for idx, job in enumerate(jobs, start=1):
        table.add_row(
            str(idx),
            job.job_id,
            job.operation,
            job.source_name,
            job.summary,
            Text(job.last_status.upper(), style=status_style(job.last_status)),
            job.created_at.replace("T", " ").replace("+00:00", ""),
        )
    console.print(table)


def render_preflight(title: str, rows: Sequence[tuple[str, str]]) -> None:
    table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    table.add_column("Option", style="muted")
    table.add_column("Value", style="bold white")
    for label, value in rows:
        table.add_row(label, value)
    console.print(Panel(table, title=title, border_style="bright_cyan", box=box.ROUNDED))


def prompt_existing_file(
    label: str,
    *,
    allow_empty: bool = False,
    valid_exts: Sequence[str] | None = None,
) -> Path | None:
    hint = " [muted](press Enter to skip)[/]" if allow_empty else ""
    while True:
        raw = Prompt.ask(f"{label}{hint}")
        if not raw.strip():
            if allow_empty:
                return None
            console.print("[warn]Please enter a file path.[/]")
            continue

        path = Path(clean_path_input(raw)).expanduser()
        if not path.exists() or not path.is_file():
            console.print(f"[err]File not found:[/] {path}")
            continue

        if valid_exts and path.suffix.lower() not in {e.lower() for e in valid_exts}:
            allowed = ", ".join(valid_exts)
            console.print(f"[warn]Extension '{path.suffix}' is not in recommended formats ({allowed}).[/]")
            if not Confirm.ask("Use this file anyway?", default=False):
                continue

        return path


def prompt_output_path(suggested: Path) -> Path:
    while True:
        raw = Prompt.ask("Output file path", default=str(suggested))
        candidate = Path(clean_path_input(raw)).expanduser()
        if candidate.exists() and candidate.is_dir():
            candidate = candidate / suggested.name
        if candidate.exists():
            if not Confirm.ask(f"[warn]{candidate} already exists.[/] Overwrite?", default=False):
                continue
        return candidate


def prompt_choice_table(
    title: str,
    options: Sequence[tuple[str, str]],
    *,
    default_value: str | None = None,
) -> str:
    """Display options in a compact table and return the chosen canonical value."""
    table = Table(title=title, box=box.ROUNDED, border_style="cyan", show_header=False, padding=(0, 2))
    table.add_column("#", style="key", justify="right", no_wrap=True)
    table.add_column("Value", style="bold white", no_wrap=True)
    table.add_column("Note", style="muted")

    value_lookup: dict[str, str] = {}
    default_num = "1"
    for idx, (val, note) in enumerate(options, start=1):
        marker = " (default)" if default_value is not None and val == default_value else ""
        table.add_row(str(idx), val, f"{note}{marker}".strip())
        value_lookup[str(idx)] = val
        value_lookup[val.lower()] = val
        if default_value is not None and val == default_value:
            default_num = str(idx)

    console.print(table)
    while True:
        answer = Prompt.ask("Choose number or name", default=default_num).strip()
        if answer in value_lookup:
            return value_lookup[answer]
        if answer.lower() in value_lookup:
            return value_lookup[answer.lower()]
        console.print("[warn]Invalid selection — try a number or option name from the list.[/]")


def run_with_transfer_progress(
    operation: Callable[
        [
            Callable[[str, int, int], None],
            Callable[[int, int | None], None],
            Callable[[str], None],
        ],
        T,
    ],
    *,
    processing_label: str = "Server processing...",
) -> T:
    """Execute a client transfer call with upload → processing → download Rich progress."""
    progress = Progress(
        SpinnerColumn(style="bright_cyan"),
        TextColumn("[bold]{task.description}"),
        _OptionalBarColumn(bar_width=28, complete_style="bright_cyan", finished_style="green"),
        _OptionalDownloadColumn(),
        _OptionalSpeedColumn(),
        TimeElapsedColumn(),
        console=console,
    )

    upload_tasks: dict[str, TaskID] = {}
    process_task: TaskID | None = None
    download_task: TaskID | None = None

    def on_phase(phase: str) -> None:
        nonlocal process_task, download_task
        if phase == "processing" and process_task is None:
            for tid in upload_tasks.values():
                task = progress._tasks.get(tid)
                if task is not None and task.total is not None:
                    progress.update(tid, completed=task.total)
            process_task = progress.add_task(processing_label, total=None, phase_only=True)
        elif phase == "downloading":
            if process_task is not None:
                progress.update(process_task, description="Server ready", completed=1, total=1)
                progress.stop_task(process_task)
            if download_task is None:
                download_task = progress.add_task("Downloading output", total=None, phase_only=False)

    def on_upload(filename: str, sent: int, total: int) -> None:
        if filename not in upload_tasks:
            upload_tasks[filename] = progress.add_task(
                f"Upload {filename}",
                total=max(total, 1),
                phase_only=False,
            )
        progress.update(upload_tasks[filename], completed=sent, total=max(total, 1))

    def on_download(received: int, total: int | None) -> None:
        nonlocal download_task
        if download_task is None:
            download_task = progress.add_task("Downloading output", total=total, phase_only=False)
        progress.update(download_task, completed=received, total=total)

    with progress:
        result = operation(on_upload, on_download, on_phase)
        if process_task is not None:
            progress.update(process_task, description="Processing complete", completed=1, total=1)
            progress.stop_task(process_task)
        if download_task is not None:
            task = progress._tasks.get(download_task)
            if task is not None and task.total is None:
                progress.update(download_task, total=task.completed)
    return result