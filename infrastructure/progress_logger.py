"""Shared proglog ProgressBarLogger supporting progress reporting and cancellation."""

from __future__ import annotations

import threading
from collections.abc import Callable

from proglog import ProgressBarLogger

from domain.exceptions import JobCancelledError


class FrameProgressLogger(ProgressBarLogger):
    """Bridges proglog frame-level callbacks to ``(current, total)`` and checks cancellation."""

    def __init__(
        self,
        on_progress: Callable[[float, float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        super().__init__()
        self._on_progress = on_progress
        self._cancel_event = cancel_event
        self._totals: dict[str, float] = {}

    def bars_callback(self, bar: str, attr: str, value: float, old_value: float | None = None) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise JobCancelledError()
        if self._on_progress is None:
            return
        if attr == "total":
            self._totals[bar] = float(value)
        elif attr == "index":
            total = self._totals.get(bar, 0.0)
            if total > 0:
                self._on_progress(float(value), total)
