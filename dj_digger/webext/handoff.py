"""Public initial destinations accepted by the manual browser handoff."""

import json
import re
from pathlib import Path

_ROUTES = {
    group: re.compile(pattern)
    for group, pattern in json.loads(
        Path(__file__).with_name("extension").joinpath("handoff-routes.json").read_text(encoding="utf-8")
    ).items()
}


def handoff_key(url: str) -> str | None:
    """Canonical page identity, or None if the original URL cannot be sent."""
    if not isinstance(url, str) or len(url) > 512:
        return None
    for group, pattern in _ROUTES.items():
        if pattern.fullmatch(url):
            host, _, path = url[8:].rstrip("/").partition("/")
            if group == "beatport":
                kind, _, number = path.split("/")[-3:]
                return f"{host}/{kind}/{number.lstrip('0')}"
            return f"{host.removeprefix('www.') if group != 'bandcamp' else host}/{path}"
    return None
