"""
Запуск и остановка стратегий zapret.

Каждый bat-файл стратегии сам запускает движок из папки bin (через `start /min`),
поэтому нам достаточно:
  - для запуска: выполнить .bat файл (он вернёт управление почти сразу,
    а движок останется работать в фоне);
  - для остановки: завершить движок из папки нашей установки.

Модуль работает только на Windows; на других ОС вызовы - no-op с понятной
ошибкой, чтобы GUI можно было хотя бы открыть и посмотреть на Linux/mac
при разработке.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import psutil

from core.strategies import Strategy
from core.paths import ZAPRET_DIR, ZAPRET_ENGINE_NAMES
from core.diagnostic_log import logger

WINWS_PROCESS_NAMES = frozenset(name.lower() for name in ZAPRET_ENGINE_NAMES)

IS_WINDOWS = sys.platform == "win32"
_launched_strategy: str | None = None
_launched_processes: dict[int, float] = {}


def inspect_processes() -> dict:
    own = {}
    foreign = 0
    unknown = 0
    for proc in psutil.process_iter(["name"]):
        if (proc.info.get("name") or "").lower() not in WINWS_PROCESS_NAMES:
            continue
        try:
            executable = Path(proc.exe()).resolve()
            if executable.parent == (ZAPRET_DIR / "bin").resolve() and executable.name.lower() in WINWS_PROCESS_NAMES:
                own[proc.pid] = proc.create_time()
            else:
                foreign += 1
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, OSError):
            unknown += 1
    return {"own": own, "foreign": foreign, "unknown": unknown,
            "strategy": _launched_strategy if own and own == _launched_processes else None}


class ProcessManagerError(RuntimeError):
    pass


def _require_windows() -> None:
    if not IS_WINDOWS:
        raise ProcessManagerError(
            "Управление zapret доступно только на Windows "
            "(движок zapret и драйвер WinDivert - компоненты Windows)."
        )


def _is_own_process(proc) -> bool:
    try:
        executable = Path(proc.exe()).resolve()
        return ((proc.info.get("name") or "").lower() in WINWS_PROCESS_NAMES
                and executable.name.lower() in WINWS_PROCESS_NAMES
                and executable.parent == (ZAPRET_DIR / "bin").resolve())
    except (psutil.Error, OSError):
        return False


def is_running() -> bool:
    for proc in psutil.process_iter(["name"]):
        try:
            if _is_own_process(proc):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def running_pids() -> list[int]:
    pids = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            if _is_own_process(proc):
                pids.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


def stop_all(timeout: float = 5.0) -> None:
    """Останавливает только движок из нашей папки установки."""
    _require_windows()
    global _launched_strategy, _launched_processes

    procs = []
    for proc in psutil.process_iter(["name"]):
        try:
            if _is_own_process(proc):
                procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    for proc in procs:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    _, alive = psutil.wait_procs(procs, timeout=timeout)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


    _, remaining = psutil.wait_procs(alive, timeout=timeout)
    if remaining:
        raise ProcessManagerError("Не удалось остановить свой процесс zapret. Проверьте права администратора.")
    _launched_strategy, _launched_processes = None, {}
    logger.info("Собственные процессы winws остановлены")


def start_strategy(strategy: Strategy, wait_seconds: float = 2.5) -> None:
    """
    Запускает .bat стратегии. Предварительно останавливает уже запущенный
    движок, чтобы стратегии не накладывались друг на друга.
    """
    _require_windows()
    global _launched_strategy, _launched_processes

    if not strategy.path.exists():
        raise ProcessManagerError(f"Файл стратегии не найден: {strategy.path}")

    if is_running():
        stop_all()

    creationflags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    subprocess.Popen(
        ["cmd.exe", "/c", str(strategy.path)],
        cwd=str(strategy.path.parent),
        creationflags=creationflags,
    )

    if wait_seconds > 0:
        time.sleep(wait_seconds)
    deadline = time.monotonic() + 5
    observed = inspect_processes()
    while not observed["own"] and time.monotonic() < deadline:
        time.sleep(0.1)
        observed = inspect_processes()
    if not observed["own"]:
        raise ProcessManagerError("Стратегия запущена, но работающий движок zapret не найден. Откройте диагностику и проверьте конфликты.")
    _launched_strategy, _launched_processes = strategy.file_name, observed["own"]
    logger.info("Запущена стратегия %s, подтверждено процессов: %s", strategy.file_name, len(observed["own"]))
