"""Unit tests for infrastructure/filename_utils.py."""

from __future__ import annotations

from infrastructure.filename_utils import build_output_stem, escape_ffmpeg_filter_path, sanitize_filename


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
