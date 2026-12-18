from __future__ import annotations

import argparse
from pathlib import Path

from rich import box
from rich.panel import Panel
from rich.prompt import Prompt

from . import __version__
from .client import ModalVideoClient
from .config import ConfigManager
from .exceptions import ModalVidError
from .ui import console, print_banner, render_main_menu, render_preflight
from .workflows import (
    ensure_base_url,
    workflow_capabilities,
    workflow_health,
    workflow_jobs,
    workflow_probe,
    workflow_settings,
    workflow_convert,
    workflow_mux,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="modalvid",
        description="Interactive Rich CLI for the Modal Video Conversion & Muxing API.",
    )
    parser.add_argument("--version", action="version", version=f"modalvid {__version__}")
    parser.add_argument("--base-url", help="Temporarily override the saved API base URL.")
    parser.add_argument(
        "--save",
        action="store_true",
        help="Persist --base-url into the saved config file.",
    )
    parser.add_argument(
        "--reset-url",
        action="store_true",
        help="Clear the saved API base URL and prompt for a new one.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Override read/write timeout in seconds.",
    )

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("interactive", help="Launch the interactive Rich hub (default).")
    sub.add_parser("health", help="Check GET /health.")
    sub.add_parser("capabilities", help="Display GET /v1/capabilities.")
    probe_p = sub.add_parser("probe", help="Inspect a media file via POST /v1/probe.")
    probe_p.add_argument("file", type=Path, help="Path to the media file.")
    sub.add_parser("config", help="Show config file path and saved values.")
    return parser


def _show_error(exc: Exception) -> None:
    console.print(Panel(str(exc), title="Error", border_style="red", box=box.ROUNDED))


def _run_interactive(
    config_mgr: ConfigManager,
    base_url: str,
    url_source: str,
    timeout_override: float | None,
) -> int:
    current_url = base_url
    current_source = url_source

    while True:
        cfg = config_mgr.load()
        eff_timeout = timeout_override if timeout_override is not None else cfg.timeout_seconds

        online: bool | None = None
        latency_ms: float | None = None
        with ModalVideoClient(
            current_url,
            timeout=eff_timeout,
            health_timeout=cfg.health_timeout_seconds,
        ) as client:
            try:
                _, latency_ms = client.ping()
                online = True
            except ModalVidError:
                online = False

            console.print()
            print_banner(current_url, current_source, online=online, latency_ms=latency_ms)

            while True:
                console.print()
                render_main_menu()
                choice = Prompt.ask("Select", default="1").strip().lower()

                try:
                    if choice in {"1", "p", "probe"}:
                        workflow_probe(client, config_mgr)
                    elif choice in {"2", "c", "convert"}:
                        workflow_convert(client, config_mgr)
                    elif choice in {"3", "m", "mux"}:
                        workflow_mux(client, config_mgr)
                    elif choice in {"4", "j", "jobs"}:
                        workflow_jobs(client, config_mgr)
                    elif choice in {"5", "k", "cap", "capabilities"}:
                        workflow_capabilities(client)
                    elif choice in {"6", "h", "health"}:
                        workflow_health(client)
                    elif choice in {"7", "s", "settings"}:
                        new_url = workflow_settings(config_mgr)
                        if new_url and new_url != current_url:
                            current_url = new_url
                            current_source = "config"
                            break  # Reconnect client with updated base_url
                    elif choice in {"q", "quit", "exit"}:
                        console.print("[muted]Goodbye![/]")
                        return 0
                    else:
                        console.print("[warn]Unrecognized choice — enter 1–7, a shortcut letter, or q.[/]")
                except (ModalVidError, FileNotFoundError, ValueError) as exc:
                    _show_error(exc)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    config_mgr = ConfigManager()

    try:
        if args.command == "config":
            cfg = config_mgr.load()
            resolved, source = config_mgr.resolve_base_url(args.base_url)
            render_preflight(
                "modalvid Configuration",
                [
                    ("Config Path", str(config_mgr.path)),
                    ("Active Base URL", f"{resolved} ({source})" if resolved else "(not set)"),
                    ("Saved Base URL", cfg.base_url or "(none)"),
                    ("Timeout", f"{cfg.timeout_seconds:.0f} s"),
                    ("Default Output Dir", cfg.default_output_dir or "(input folder / cwd)"),
                    ("Saved Recent Jobs", str(len(cfg.recent_jobs))),
                ],
            )
            return 0

        base_url, url_source = ensure_base_url(
            config_mgr,
            cli_override=args.base_url,
            save_override=args.save,
            reset_url=args.reset_url,
        )
        cfg = config_mgr.load()
        eff_timeout = args.timeout if args.timeout is not None else cfg.timeout_seconds

        if args.command in {None, "interactive"}:
            return _run_interactive(config_mgr, base_url, url_source, args.timeout)

        with ModalVideoClient(
            base_url,
            timeout=eff_timeout,
            health_timeout=cfg.health_timeout_seconds,
        ) as client:
            if args.command == "health":
                workflow_health(client)
            elif args.command == "capabilities":
                workflow_capabilities(client)
            elif args.command == "probe":
                workflow_probe(client, config_mgr, preset_file=args.file)
        return 0
    except KeyboardInterrupt:
        console.print("\n[muted]Interrupted. Goodbye![/]")
        return 130
    except EOFError:
        console.print("\n[muted]Session ended.[/]")
        return 0
    except (ModalVidError, FileNotFoundError, ValueError) as exc:
        _show_error(exc)
        return 1