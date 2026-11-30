"""Shared filename sanitization helper for infrastructure implementations."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

# Characters that are illegal in Windows filenames
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str) -> str:
    """Remove characters that are illegal in file names."""
    return _ILLEGAL_CHARS.sub("_", name).strip()


def build_output_stem(video_name: str, title: str | None) -> str:
    """Return the output filename stem (without extension).

    When *title* is provided and non-empty after sanitization, returns
    ``<video_name> - <sanitized_title>``. Otherwise returns *video_name* unchanged.
    """
    if title is None:
        return video_name
    safe_title = sanitize_filename(title)
    if not safe_title:
        return video_name
    return f"{video_name} - {safe_title}"


def escape_ffmpeg_filter_path(path: str) -> str:
    """Escape a filesystem path for use as an ffmpeg filtergraph argument (e.g. ``subtitles=``).

    Backslashes and colons (common in Windows paths like ``C:\\foo``) are
    special characters inside a filter's argument string and must be escaped,
    otherwise ffmpeg misparses the filtergraph.
    """
    return path.replace("\\", "/").replace(":", r"\:")


def cleanup_partial_outputs(output_path: Path) -> None:
    """Delete a partially written output file and any MoviePy/subtitle temp files."""
    with contextlib.suppress(OSError):
        output_path.unlink(missing_ok=True)
    if output_path.parent.exists():
        for tmp in output_path.parent.glob(f"{output_path.stem}*TEMP_MPY*"):
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
    tmp_srt = output_path.with_name(output_path.name + ".tmp.srt")
    with contextlib.suppress(OSError):
        tmp_srt.unlink(missing_ok=True)

