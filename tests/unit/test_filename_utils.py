"""Unit tests for infrastructure/filename_utils.py."""

from __future__ import annotations

from pathlib import Path

from infrastructure.filename_utils import (
    build_output_stem,
    cleanup_partial_outputs,
    escape_ffmpeg_filter_path,
    sanitize_filename,
)


def test_build_output_stem_with_title_appends_sanitized_title() -> None:
    assert build_output_stem("lecture", "part 1: intro?") == "lecture - part 1_ intro_"


def test_build_output_stem_without_title_returns_original_name() -> None:
    assert build_output_stem("lecture", None) == "lecture"
    assert build_output_stem("lecture", "") == "lecture"
    assert build_output_stem("lecture", "   ") == "lecture"


def test_sanitize_filename_replaces_illegal_chars() -> None:
    assert sanitize_filename('a<b>c:d"e/f\\g|h?i*j') == "a_b_c_d_e_f_g_h_i_j"


def test_escape_ffmpeg_filter_path_escapes_backslashes_and_colons() -> None:
    assert escape_ffmpeg_filter_path(r"C:\clips\sub.srt") == r"C\:/clips/sub.srt"


def test_cleanup_partial_outputs_removes_output_temp_and_srt(tmp_path: Path) -> None:
    out = tmp_path / "sample - clip.mp4"
    tmp_audio = tmp_path / "sample - clipTEMP_MPY_wvf_snd.mp3"
    tmp_srt = tmp_path / "sample - clip.mp4.tmp.srt"
    unrelated = tmp_path / "other.mp4"
    for p in (out, tmp_audio, tmp_srt, unrelated):
        p.write_text("x", encoding="utf-8")

    cleanup_partial_outputs(out)

    assert not out.exists()
    assert not tmp_audio.exists()
    assert not tmp_srt.exists()
    assert unrelated.exists()
