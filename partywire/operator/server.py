"""Executable entry point for the Party Wire operator control plane."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from aiohttp import web

from partywire.config import ConfigurationError, load_config
from partywire.logging import configure_logging, service_logger
from partywire.operator.app import create_app
from partywire.operator.config import load_operator_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the Party Wire operator webhook service")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        operator = load_operator_config(config)
        if not operator.enabled:
            raise ConfigurationError(
                "Party Wire operator is disabled; set PARTYWIRE_OPERATOR_ENABLED=true"
            )
        logger = service_logger(
            configure_logging(config.system.log_dir, verbose=args.verbose), "operator"
        )
        application = create_app(config=config, operator=operator, logger=logger)
    except (ConfigurationError, RuntimeError, OSError) as exc:
        print(f"partywire-operator: {exc}", file=sys.stderr)
        return 2
    web.run_app(application, host=operator.bind_host, port=operator.bind_port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

