# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Run the backend: ``python -m edu_agents [--config edu-agents.yaml]``."""

from __future__ import annotations

import argparse
import logging
import sys

import uvicorn

from .api import create_app
from .config import ProfileError, Settings
from .services import Services


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="edu_agents", description="edu-agents backend")
    ap.add_argument("--config", help="settings YAML (default: $EDU_AGENTS_CONFIG)")
    ap.add_argument("--data-root", help="override data_root")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    overrides = {k: v for k, v in {"data_root": args.data_root, "host": args.host, "port": args.port}.items() if v}
    settings = Settings.load(args.config, **overrides)
    try:
        services = Services(settings)
    except ProfileError as exc:
        print(f"edu-agents: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(create_app(services), host=settings.host, port=settings.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
