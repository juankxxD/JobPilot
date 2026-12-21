"""Logs must never carry credentials: CI logs of a public repository are public."""

from __future__ import annotations

import logging

from jobpilot.logging import configure_logging, redact_event


def test_redacts_bot_token_and_email() -> None:
    event = redact_event(
        None,
        "info",
        {
            "error": "GET https://api.telegram.org/bot123:AAx_y-z/getMe",
            "nested": {"to": ["person@example.com"]},
            "job_id": 7,
        },
    )
    assert event == {
        "error": "GET https://api.telegram.org/bot[redacted]/getMe",
        "nested": {"to": ["[email]"]},
        "job_id": 7,
    }


def test_http_libraries_do_not_log_urls() -> None:
    configure_logging()
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
