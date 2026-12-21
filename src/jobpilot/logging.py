"""Structured logging setup using structlog.

Emits human-friendly console output locally and JSON lines in CI (detected via the
``CI`` or ``JOBPILOT_JSON_LOGS`` environment variables).
"""

from __future__ import annotations

import logging
import os
import re
import sys
from typing import Any

import structlog

_configured = False

# CI logs of a public repository are public. These libraries log full request URLs at
# INFO, and Telegram's URLs contain the bot token.
_NOISY_LOGGERS = ("httpx", "httpcore", "groq", "googleapiclient", "google", "msal", "urllib3")
_REDACTIONS = (
    (re.compile(r"\bbot\d+:[\w-]+"), "bot[redacted]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
)


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        for pattern, replacement in _REDACTIONS:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(item) for item in value]
    return value


def redact_event(_logger: Any, _method: str, event_dict: Any) -> Any:
    """structlog processor removing bot tokens and email addresses from an event."""
    return _redact(event_dict)


def _want_json_logs() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("JOBPILOT_JSON_LOGS"))


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog + stdlib logging once.

    Safe to call multiple times; only the first call takes effect.
    """
    global _configured
    if _configured:
        return

    numeric_level = getattr(logging, level.upper(), logging.INFO)

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
    ]

    if _want_json_logs():
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.format_exc_info,
            redact_event,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )
    logging.basicConfig(level=numeric_level, stream=sys.stderr)
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    _configured = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger, configuring logging on first use."""
    if not _configured:
        configure_logging()
    return structlog.get_logger(name)  # type: ignore[no-any-return]
