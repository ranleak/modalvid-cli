from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from platformdirs import user_config_dir
from pydantic import BaseModel, Field, ValidationError

from .exceptions import ConfigurationError

APP_NAME = "modalvid"
ENV_BASE_URL = "MODALVID_BASE_URL"
MAX_RECENT_JOBS = 20


def default_config_path() -> Path:
    """Return the OS-standard config.json path for modalvid."""
    return Path(user_config_dir(APP_NAME, appauthor=False)) / "config.json"


def normalize_base_url(raw_url: str) -> str:
    """Validate and normalize an HTTP(S) base URL (no trailing slash or fragment)."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ConfigurationError("Base URL cannot be empty.")

    parts = urlsplit(cleaned)
    if parts.scheme not in {"http", "https"}:
        raise ConfigurationError("Base URL must start with http:// or https://.")
    if not parts.netloc:
        raise ConfigurationError("Base URL must include a valid hostname (e.g., https://app.modal.run).")
    if parts.query or parts.fragment:
        raise ConfigurationError("Base URL must not include query parameters or fragments.")

    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc, path, "", ""))


class JobRecord(BaseModel):
    """Lightweight local bookmark for an async server job."""

    job_id: str
    operation: str
    source_name: str
    summary: str
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    last_status: str = "queued"


class AppConfig(BaseModel):
    """Persisted CLI configuration."""

    base_url: str | None = None
    timeout_seconds: float = 600.0
    health_timeout_seconds: float = 10.0
    default_output_dir: str | None = None
    recent_jobs: list[JobRecord] = Field(default_factory=list)


class ConfigManager:
    """Loads, validates, and atomically updates modalvid's config file."""

    def __init__(self, config_path: Path | None = None) -> None:
        self.path = config_path if config_path is not None else default_config_path()

    def load(self) -> AppConfig:
        if not self.path.exists():
            return AppConfig()
        try:
            raw_text = self.path.read_text(encoding="utf-8")
            data = json.loads(raw_text)
            config = AppConfig.model_validate(data)
            if config.base_url:
                config.base_url = normalize_base_url(config.base_url)
            return config
        except (OSError, json.JSONDecodeError, ValidationError, ConfigurationError) as exc:
            raise ConfigurationError(
                f"Failed to read config file at {self.path}: {exc}"
            ) from exc

    def save(self, config: AppConfig) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(config.model_dump(mode="json"), indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".config.", suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return self.path

    def resolve_base_url(self, cli_override: str | None = None) -> tuple[str | None, str]:
        """Return (normalized_url_or_none, source) where source is flag|env|config|none."""
        if cli_override:
            return normalize_base_url(cli_override), "flag"

        env_url = os.environ.get(ENV_BASE_URL, "").strip()
        if env_url:
            return normalize_base_url(env_url), "env"

        cfg = self.load()
        if cfg.base_url:
            return normalize_base_url(cfg.base_url), "config"

        return None, "none"

    def set_base_url(self, raw_url: str) -> AppConfig:
        cfg = self.load()
        cfg.base_url = normalize_base_url(raw_url)
        self.save(cfg)
        return cfg

    def clear_base_url(self) -> AppConfig:
        cfg = self.load()
        cfg.base_url = None
        self.save(cfg)
        return cfg

    def record_job(
        self,
        job_id: str,
        operation: str,
        source_name: str,
        summary: str,
        status: str = "queued",
    ) -> AppConfig:
        cfg = self.load()
        cfg.recent_jobs = [job for job in cfg.recent_jobs if job.job_id != job_id]
        cfg.recent_jobs.insert(
            0,
            JobRecord(
                job_id=job_id,
                operation=operation,
                source_name=source_name,
                summary=summary,
                last_status=status,
            ),
        )
        cfg.recent_jobs = cfg.recent_jobs[:MAX_RECENT_JOBS]
        self.save(cfg)
        return cfg

    def update_job_status(self, job_id: str, status: str) -> None:
        cfg = self.load()
        updated = False
        for job in cfg.recent_jobs:
            if job.job_id == job_id:
                if job.last_status != status:
                    job.last_status = status
                    updated = True
                break
        if updated:
            self.save(cfg)

    def remove_job(self, job_id: str) -> None:
        cfg = self.load()
        before = len(cfg.recent_jobs)
        cfg.recent_jobs = [job for job in cfg.recent_jobs if job.job_id != job_id]
        if len(cfg.recent_jobs) != before:
            self.save(cfg)

    def clear_jobs(self) -> None:
        cfg = self.load()
        cfg.recent_jobs = []
        self.save(cfg)

    def reset(self) -> None:
        if self.path.exists():
            self.path.unlink()