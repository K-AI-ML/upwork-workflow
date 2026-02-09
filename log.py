# log.py
"""
Structured logging configuration.

Architecture Section 8 – Observability:
  Log each pipeline stage clearly.
  Include correlation IDs (job_id, proposal_id).
  Log failures with enough context to replay manually.
"""

from __future__ import annotations

import logging
import sys

import structlog


def setup_logging(*, log_level: str = "INFO") -> None:
    """Configure structlog with JSON output for production, pretty for dev."""

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.dev.ConsoleRenderer()
            if sys.stderr.isatty()
            else structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelName(log_level)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a named logger with the given module name bound."""
    return structlog.get_logger(module=name)
