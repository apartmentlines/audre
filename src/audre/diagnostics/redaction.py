"""Remove credential values and credential-shaped content before output/storage."""

from __future__ import annotations

from typing import override

import logging
import re
import traceback
from collections.abc import Iterable

from pydantic import JsonValue


class SecretRedactor:
    """Sanitize structured diagnostics and free text using invocation credentials."""

    replacement: str = "[REDACTED]"
    sensitive_key: re.Pattern[str] = re.compile(
        r"password|passwd|secret|cookie|authorization|api[-_]?key|access[-_]?token|"
        + r"refresh[-_]?token|id[-_]?token|credentials|master[-_]?key|^token$",
        re.IGNORECASE,
    )
    assignment: re.Pattern[str] = re.compile(
        r"""(?i)((?:password|passwd|secret|master[_-]?key|api[_-]?key|access[_-]?token|refresh[_-]?token|token)"""
        + r"""["']?\s*[:=]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\s,;&}\]]+)"""
    )
    authorization: re.Pattern[str] = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[^\s\"'<>]+")
    cookies: re.Pattern[str] = re.compile(r"(?im)((?:set-cookie|cookie)\s*:\s*)[^\r\n]+")
    url_userinfo: re.Pattern[str] = re.compile(r"(https?://)[^\s/@]+:[^\s/@]+@", re.IGNORECASE)

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self.secrets: tuple[str, ...] = tuple(
            sorted({value for value in secrets if value}, key=len, reverse=True)
        )

    def text(self, value: str) -> str:
        """Remove known values plus common header, assignment and URL credentials."""
        for secret in self.secrets:
            value = value.replace(secret, self.replacement)
        value = self.cookies.sub(lambda match: f"{match[1]}{self.replacement}", value)
        value = self.authorization.sub(self.replacement, value)
        value = self.url_userinfo.sub(lambda match: f"{match[1]}{self.replacement}@", value)
        return self.assignment.sub(lambda match: f"{match[1]}{self.replacement}", value)

    def data(self, value: JsonValue) -> JsonValue:
        """Recursively sanitize JSON without altering non-sensitive scalar types."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.data(item) for item in value]
        if isinstance(value, dict):
            return {
                self.text(key): (
                    self.replacement if self.sensitive_key.search(key) else self.data(item)
                )
                for key, item in value.items()
            }
        return value


class RedactingFilter(logging.Filter):
    """Sanitize formatted messages, exception traces and stack details at a handler."""

    def __init__(self, redactor: SecretRedactor) -> None:
        super().__init__()
        self.redactor: SecretRedactor = redactor

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        """Ensure handlers never format an unsanitized message or exception."""
        record.msg = self.redactor.text(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = self.redactor.text(
                "".join(traceback.format_exception(*record.exc_info))
            )
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = self.redactor.text(record.exc_text)
        if record.stack_info:
            record.stack_info = self.redactor.text(record.stack_info)
        return True
