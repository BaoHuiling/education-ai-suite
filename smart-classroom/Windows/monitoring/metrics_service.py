"""Locate, and if needed launch, the metrics service (``metrics_manager``).

Resource utilization comes from a separate process with a metrics-manager
compatible API. By default the backend starts it like its other child services:
output is teed into the backend's stdout as ``[metrics_manager] ...`` and it
is stopped when the backend exits. Set ``monitoring.metrics_manager.url`` in
config.yaml (or the ``METRICS_MANAGER_URL`` environment variable) to use a
service that is already running elsewhere instead.

"""

import atexit
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import requests

from utils.config_loader import config

logger = logging.getLogger(__name__)

_SC_ROOT = Path(__file__).resolve().parents[1]
_LOG_TAG = "metrics_manager"
DEFAULT_PORT = 9095

_lock = threading.Lock()
_process = None
_http = requests.Session()
# Local hop: a corporate HTTP(S)_PROXY would otherwise route it off-host.
_http.trust_env = False


def _cfg():
    return getattr(getattr(config, "monitoring", None), "metrics_manager", None)


def _configured_url() -> str:
    url = os.environ.get("METRICS_MANAGER_URL") or getattr(_cfg(), "url", None) or ""
    return str(url).strip().rstrip("/")


def port() -> int:
    return int(getattr(_cfg(), "port", None) or DEFAULT_PORT)


def interval_seconds() -> float:
    return float(getattr(getattr(config, "monitoring", None), "interval", None) or 2)


def is_external() -> bool:
    return bool(_configured_url())


def base_url() -> str:
    return _configured_url() or f"http://127.0.0.1:{port()}"


def get(path: str, timeout: float = 3.0) -> requests.Response:
    return _http.get(f"{base_url()}{path}", timeout=timeout)


def is_healthy(timeout: float = 1.0) -> bool:
    try:
        return get("/health", timeout=timeout).status_code == 200
    except requests.RequestException:
        return False


def ensure_running() -> None:
    """Start the bundled service unless it, or an external one, is already up.

    Returns without waiting for it to become healthy; callers tolerate an
    unreachable service.
    """
    global _process
    with _lock:
        if is_external():
            return
        if _process is not None and _process.poll() is None:
            return
        if is_healthy():
            logger.info("Using the metrics service already listening at %s", base_url())
            return

        cmd = [
            sys.executable, "-m", "metrics_manager",
            "--host", "127.0.0.1",
            "--port", str(port()),
            "--interval", str(interval_seconds()),
        ]
        try:
            _process = subprocess.Popen(
                cmd,
                cwd=str(_SC_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as e:
            logger.error("Could not start the metrics service: %s", e)
            _process = None
            return
        threading.Thread(target=_tee, args=(_process.stdout,), name="metrics-manager-tee", daemon=True).start()
        logger.info("Started metrics service (pid=%s) at %s", _process.pid, base_url())


def _tee(pipe) -> None:
    try:
        for raw in pipe:
            print(f"[{_LOG_TAG}] {raw.rstrip()}", flush=True)
    except Exception:  # noqa: BLE001 - pipe closed on exit
        pass


def stop() -> None:
    """Stop the service if this process started it."""
    global _process
    with _lock:
        proc, _process = _process, None
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    logger.info("Metrics service stopped.")


atexit.register(stop)
