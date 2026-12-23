# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Recording proxy for edu-agents' model calls: forwards to SC and saves each POST with its reply.

edu-agents sends its model calls here when started with ``eval/edu-agents.yaml``. ``run.py`` runs the proxy
in a thread and points it at the folder of the mission that is running; calls outside a mission (the
startup probe) go to ``unassigned``.
"""

from __future__ import annotations

import http.server
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from common import OPENER

FORWARD_HEADERS = ("content-type", "x-sc-stage", "accept")


class CaptureProxy:
    def __init__(self, port: int, upstream: str, unassigned: Path):
        self.upstream = upstream.rstrip("/")
        self.unassigned = unassigned
        self._folder = unassigned
        self._counts: dict[Path, int] = {}
        self._lock = threading.Lock()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _handler(self))
        self.thread = threading.Thread(target=self.server.serve_forever, name="capture-proxy", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def record_into(self, folder: Path | None) -> None:
        with self._lock:
            self._folder = folder or self.unassigned

    def folder(self) -> Path:
        with self._lock:
            return self._folder

    def save(self, record: dict[str, Any], folder: Path) -> None:
        with self._lock:
            n = self._counts.get(folder, len(list(folder.glob("*.json"))) if folder.is_dir() else 0) + 1
            self._counts[folder] = n
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{n:03d}-{record['status']}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")


def _handler(proxy: CaptureProxy) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def _forward(self, body: bytes | None) -> tuple[int, bytes, str, dict[str, str]] | None:
            headers = {k: v for k, v in self.headers.items() if k.lower() in FORWARD_HEADERS}
            req = urllib.request.Request(proxy.upstream + self.path, data=body, method=self.command, headers=headers)
            try:
                with OPENER.open(req, timeout=900) as r:
                    return r.status, r.read(), r.headers.get("Content-Type", ""), _retry_after(r.headers)
            except urllib.error.HTTPError as e:
                return e.code, e.read(), e.headers.get("Content-Type", ""), _retry_after(e.headers)
            except OSError:
                return None

        def _reply(self, status: int, data: bytes, ctype: str, extra: dict[str, str]) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype or "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - http.server's naming
            out = self._forward(None)
            if out is None:
                self.close_connection = True
                return
            self._reply(*out)

        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            folder = proxy.folder()       # a call still running after its mission ended stays with that mission
            started = datetime.now(UTC).isoformat(timespec="milliseconds")
            t0 = time.monotonic()
            out = self._forward(body)
            if out is None:     # SC is down: drop the connection so edu-agents sees an outage, not a reply
                self.close_connection = True
                return
            status, data, ctype, extra = out
            proxy.save({"path": self.path, "status": status, "started_at": started,
                        "seconds": round(time.monotonic() - t0, 2), "stage": self.headers.get("x-sc-stage"),
                        "request": _json_or_text(body), "response": _json_or_text(data)}, folder)
            self._reply(status, data, ctype, extra)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    return Handler


def _retry_after(headers: Any) -> dict[str, str]:
    value = headers.get("Retry-After")
    return {"Retry-After": value} if value else {}


def _json_or_text(data: bytes) -> Any:
    try:
        return json.loads(data)
    except ValueError:
        return data.decode("utf-8", "replace")
