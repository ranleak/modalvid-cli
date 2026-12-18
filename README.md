# modalvid

Interactive **Rich** CLI and Python client library for the **Modal Video Conversion & Muxing API** (`v1.0.0`).

## Features

- **First-run setup**: Prompts for your API base URL on first launch, optionally tests `/health`, and saves it to your OS config directory (`platformdirs`).
- **Full API coverage**: `/health`, `/v1/capabilities`, `/v1/probe`, `/v1/convert`, `/v1/mux`, and `/v1/jobs/{job_id}` (status, live watch, download, delete).
- **Rich interactive studio UI**: Media inspection cards with Dolby Vision, HDR, Spatial Audio, and VFR badges; probe-assisted downscale presets; drag-and-drop file path cleanup; streaming upload → processing → download progress; and a `Live` async job monitor.
- **Recent job memory**: Remembers your last 20 async jobs so you can check, watch, download, or delete them by number.
- **Clean Python library**: Import `ModalVideoClient` directly in scripts and automation.

## Install

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Run the Interactive CLI

```bash
modalvid
# or: python -m modalvid
```

### Useful Flags & Quick Subcommands

```bash
modalvid --base-url [https://your-app.modal.run](https://your-app.modal.run)           # Override for this session
modalvid --base-url [https://your-app.modal.run](https://your-app.modal.run) --save    # Override and remember
modalvid --reset-url                                     # Clear saved URL and re-prompt
modalvid --timeout 900                                   # Override read/write timeout (seconds)

modalvid health
modalvid capabilities
modalvid probe clip.mov
modalvid config
```

You can also override the saved URL via environment variable:

```bash
export MODALVID_BASE_URL="[https://your-app.modal.run](https://your-app.modal.run)"
```

URL resolution precedence: `--base-url` flag > `MODALVID_BASE_URL` env var > saved `config.json`.

## Use as a Python Library

```python
from modalvid import ModalVideoClient, OutputFormat, QualityPreset

with ModalVideoClient("[https://your-app.modal.run](https://your-app.modal.run)") as client:
    analysis = client.probe("input.mov")
    print(analysis.effective_resolution, analysis.has_dolby_vision, analysis.allowed_downscale_presets)

    result = client.convert(
        "input.mov",
        output_format=OutputFormat.MP4,
        video_codec="hevc",
        audio_codec="aac",
        resolution="1080p",
        quality=QualityPreset.BALANCED,
    )
    print(f"Saved {result.bytes_written} bytes to {result.output_path}")
```

## Tests

```bash
pytest
```