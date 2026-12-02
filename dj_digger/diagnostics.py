"""Credential-safe diagnostics shared by integrations, CLI and presentation."""

import logging
import re

from .links import redact_url

LOG_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
LOG_RELATIVE_QUERY = re.compile(r"(?<![^=:(\[\s<>\"'])(/[^\s<>\"'?#]*)\?(?=[^\s<>\"'#]*=)[^\s<>\"']+")
EMAIL_LOCAL = r"[\w.!#$%&'*+/=?^`{|}~-]"
LOG_EMAIL = re.compile(rf"(?<!{EMAIL_LOCAL}){EMAIL_LOCAL}+(?:@|%40)[\w.-]+\.[a-z]{{2,}}", re.IGNORECASE)
QUOTED_VALUE = r"""b?(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
HEADER_NAME = r"authorization|proxy-authorization|cookie|set-cookie"
LOG_SECRET = re.compile(
    r"\b([a-z0-9_-]*(?:token|password|authorization|cookie|session|secret)[a-z0-9_-]*"
    r"|client[_-]id|signature|sig|api[_-]key)"
    rf"""['"]?\s*[:=]\s*(?:{QUOTED_VALUE}|(?:(?:OAuth|Bearer)\s+)?[^\s,;]+)""",
    re.IGNORECASE,
)
LOG_HEADERS = re.compile(rf"\b({HEADER_NAME})\s*[:=][^\r\n]*", re.IGNORECASE)
LOG_HEADER_PAIRS = re.compile(rf"""(\(\s*b?['"](?:{HEADER_NAME})['"]\s*,\s*){QUOTED_VALUE}""", re.IGNORECASE)


def redact_text(text: str) -> str:
    text = LOG_URL.sub(lambda match: redact_url(match.group(0)), text)
    text = LOG_RELATIVE_QUERY.sub(r"\1", text)
    text = LOG_HEADER_PAIRS.sub(r"\1'<redacted>'", text)
    text = LOG_HEADERS.sub(lambda match: f'{match.group(1)}=<redacted>', text)
    text = LOG_SECRET.sub(lambda match: f"{match.group(1)}=<redacted>", text)
    return LOG_EMAIL.sub('<email>', text)


def log_safe_text(value: object) -> str:
    return redact_text(" ".join(str(value).split()))[:1000]


class RedactingFormatter(logging.Formatter):
    def format(self, record):
        return redact_text(super().format(record))
