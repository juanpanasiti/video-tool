"""Concrete implementation of ISystemMonitor using psutil."""

from __future__ import annotations

import contextlib
import os

import psutil

from application.ports import ISystemMonitor
from domain.models import ResourceUsage


class PsutilSystemMonitor(ISystemMonitor):
    """Samples CPU (%) and RSS memory (MB) for this process and all descendants.

    Because video encoding runs in external ``ffmpeg`` child processes, measuring
    only the Python process would miss almost all CPU and memory load. Process
    handles are cached by ``(pid, create_time)`` so ``cpu_percent(interval=None)``
    computes accurate deltas between consecutive calls.
    """

    def __init__(self) -> None:
        self._proc_cache: dict[tuple[int, float], psutil.Process] = {}
        self._cpu_count = os.cpu_count() or 1

    def get_usage(self) -> ResourceUsage:
        root = self._get_cached(psutil.Process())
        processes: list[psutil.Process] = [root]
        try:
            for child in root.children(recursive=True):
                processes.append(self._get_cached(child))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

        active_keys: set[tuple[int, float]] = set()
        total_cpu = 0.0
        total_rss = 0

        for proc in processes:
            try:
                key = (proc.pid, proc.create_time())
                active_keys.add(key)
                total_cpu += proc.cpu_percent(interval=None)
                total_rss += proc.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        # Prune exited child processes to keep the cache bounded.
        self._proc_cache = {k: v for k, v in self._proc_cache.items() if k in active_keys}

        normalized_cpu = round(total_cpu / self._cpu_count, 1)
        memory_mb = round(total_rss / (1024 * 1024), 1)
        return ResourceUsage(cpu_percent=normalized_cpu, memory_mb=memory_mb)

    def _get_cached(self, proc: psutil.Process) -> psutil.Process:
        try:
            key = (proc.pid, proc.create_time())
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return proc
        cached = self._proc_cache.get(key)
        if cached is not None:
            return cached
        # Prime the first cpu_percent() sample (returns 0.0) so the next call has a baseline.
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            proc.cpu_percent(interval=None)
        self._proc_cache[key] = proc
        return proc
