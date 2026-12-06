"""Logging helpers with secret redaction for postgres_setup."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterable


def _redact_text(text: str, secrets: Iterable[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "***")
    return redacted


class SecretRedactingFilter(logging.Filter):
    """Defense-in-depth filter that masks known secrets in log record fields."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = [secret for secret in secrets if secret]

    def add_secret(self, secret: str) -> None:
        if secret and secret not in self._secrets:
            self._secrets.append(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _redact_text(record.msg, self._secrets)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: _redact_text(v, self._secrets) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    _redact_text(arg, self._secrets) if isinstance(arg, str) else arg
                    for arg in record.args
                )
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter that also redacts secrets from formatted exception tracebacks."""

    def __init__(self, fmt: str, secrets: Iterable[str] = ()) -> None:
        super().__init__(fmt)
        self._secrets = [secret for secret in secrets if secret]

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return _redact_text(formatted, self._secrets)


def configure_logging(
    verbose: bool = False,
    secrets: Iterable[str] = (),
) -> logging.Logger:
    """Configure and return the package logger."""
    secret_list = [secret for secret in secrets if secret]
    logger = logging.getLogger("postgres_setup")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    handler.setFormatter(
        RedactingFormatter("%(asctime)s [%(levelname)s] %(message)s", secret_list)
    )
    handler.addFilter(SecretRedactingFilter(secret_list))

    logger.addHandler(handler)
    return logger
