"""Stage the public Desktop OAuth pair in a disposable build checkout."""

import json
import sys
from pathlib import Path

from dj_digger.services.youtube_auth import _BUNDLED_CLIENT, YouTubeError, read_client


def prepare(source, destination):
    client = read_client(source, packaging=True)
    with destination.open("x", encoding="utf-8") as stream:
        json.dump({"installed": client}, stream)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m scripts.prepare_youtube_client PRIVATE_DESKTOP_JSON")
    try:
        prepare(Path(sys.argv[1]), _BUNDLED_CLIENT)
    except (YouTubeError, OSError):
        sys.exit("Cannot stage Desktop client. Check the private input and use a clean checkout.")
