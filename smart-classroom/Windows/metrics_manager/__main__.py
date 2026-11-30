# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``python -m metrics_manager [--host H] [--port P] [--interval S]``"""

from __future__ import annotations

import argparse
import logging
import sys

import uvicorn

from .settings import configure, get_settings


def main(argv: list[str] | None = None) -> int:
    defaults = get_settings()
    parser = argparse.ArgumentParser(prog="python -m metrics_manager", description=__doc__)
    parser.add_argument("--host", default=defaults.host, help="bind address (env HOST)")
    parser.add_argument("--port", type=int, default=defaults.port, help="port (env METRICS_PORT)")
    parser.add_argument(
        "--interval",
        type=float,
        default=defaults.collection_interval_seconds,
        help="system metric sampling interval in seconds (env COLLECTION_INTERVAL_SECONDS)",
    )
    parser.add_argument("--log-level", default=defaults.log_level, help="env LOG_LEVEL")
    args = parser.parse_args(argv)

    settings = configure(
        host=args.host,
        port=args.port,
        collection_interval_seconds=args.interval,
        log_level=args.log_level.upper(),
    )
    # Plain lines: the backend tees them into its own log as "[metrics_manager] ...".
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )

    from .app import create_app

    uvicorn.run(
        create_app(),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
