"""Concrete implementation of IAudioExtractor using moviepy v2."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from application.ports import IAudioExtractor
from domain.exceptions import ClipProcessingError, JobCancelledError
from domain.models import AudioResult, ClipInterval, Quality, VideoFile
from infrastructure.filename_utils import build_output_stem, cleanup_partial_outputs
from infrastructure.progress_logger import FrameProgressLogger

logger = logging.getLogger("video_tool.moviepy_audio_extractor")


class MoviePyAudioExtractor(IAudioExtractor):
    """Extracts audio from a video clip and writes it as an MP3 file."""

    def extract(
        self,
        video: VideoFile,
        interval: ClipInterval,
        target: Path,
        cancel_event: threading.Event | None = None,
    ) -> AudioResult:
        """Extract audio from *video* within *interval* and write an MP3 to *target*.

        Output filename: ``<video.name> - <interval.title>.mp3`` when
        ``interval.title`` is set, or ``<video.name>.mp3`` when omitted.
        """
        stem = build_output_stem(video.name, interval.title)
        output_name = f"{stem}.mp3"
        output_path = target / output_name
        label = interval.title or video.name

        try:
            from moviepy import VideoFileClip

            with VideoFileClip(str(video.path)) as clip:
                if clip.audio is None:
                    return AudioResult(
                        title=interval.title,
                        output_path=output_path,
                        success=False,
                        error="The video file has no audio track.",
                    )

                subclip = clip.subclipped(interval.start_seconds, interval.end_seconds)

                _BITRATE_BY_QUALITY: dict[Quality, str] = {
                    Quality.ORIGINAL: "320k",
                    Quality.HIGH: "320k",
                    Quality.MEDIUM: "192k",
                    Quality.LOW: "128k",
                }
                audio_bitrate = _BITRATE_BY_QUALITY[interval.quality]

                subclip.audio.write_audiofile(
                    str(output_path),
                    codec="libmp3lame",
                    bitrate=audio_bitrate,
                    logger=FrameProgressLogger(cancel_event=cancel_event) if cancel_event else None,
                )

        except JobCancelledError:
            logger.info("Cancelled audio extraction '%s' from %s; removing partial files", label, video.path)
            cleanup_partial_outputs(output_path)
            return AudioResult(
                title=interval.title,
                output_path=output_path,
                success=False,
                cancelled=True,
                error="Cancelled by user.",
            )
        except Exception as exc:
            logger.exception("Failed to extract audio for '%s' from %s", label, video.path)
            cleanup_partial_outputs(output_path)
            return AudioResult(
                title=interval.title,
                output_path=output_path,
                success=False,
                error=str(ClipProcessingError(label, str(exc))),
            )

        return AudioResult(
            title=interval.title,
            output_path=output_path,
            success=True,
        )
