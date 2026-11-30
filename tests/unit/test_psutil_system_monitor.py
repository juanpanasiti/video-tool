"""Unit tests for infrastructure/psutil_system_monitor.py."""

from __future__ import annotations

from types import SimpleNamespace

import psutil
from pytest_mock import MockerFixture

from infrastructure.psutil_system_monitor import PsutilSystemMonitor


def test_get_usage_returns_positive_memory_and_non_negative_cpu() -> None:
    monitor = PsutilSystemMonitor()

    first = monitor.get_usage()
    second = monitor.get_usage()

    assert first.memory_mb > 0
    assert first.cpu_percent >= 0.0
    assert second.memory_mb > 0
    assert second.cpu_percent >= 0.0


def test_get_usage_aggregates_child_processes_and_prunes_exited(mocker: MockerFixture) -> None:
    child_alive = mocker.MagicMock(spec=psutil.Process)
    child_alive.pid = 200
    child_alive.create_time.return_value = 10.0
    child_alive.cpu_percent.side_effect = [0.0, 40.0]
    child_alive.memory_info.return_value = SimpleNamespace(rss=50 * 1024 * 1024)

    child_gone = mocker.MagicMock(spec=psutil.Process)
    child_gone.pid = 300
    child_gone.create_time.side_effect = psutil.NoSuchProcess(300)

    root = mocker.MagicMock(spec=psutil.Process)
    root.pid = 100
    root.create_time.return_value = 1.0
    root.cpu_percent.side_effect = [0.0, 20.0]
    root.memory_info.return_value = SimpleNamespace(rss=100 * 1024 * 1024)
    root.children.return_value = [child_alive, child_gone]

    mocker.patch("infrastructure.psutil_system_monitor.psutil.Process", return_value=root)
    mocker.patch("infrastructure.psutil_system_monitor.os.cpu_count", return_value=2)

    monitor = PsutilSystemMonitor()
    usage = monitor.get_usage()

    # (20% + 40%) / 2 cores = 30.0%
    assert usage.cpu_percent == 30.0
    # 100 MB + 50 MB = 150.0 MB
    assert usage.memory_mb == 150.0
    # Only alive processes remain in cache
    assert set(monitor._proc_cache.keys()) == {(100, 1.0), (200, 10.0)}
