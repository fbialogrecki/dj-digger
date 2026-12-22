"""Stage only the public Google Desktop client ID in a clean build checkout."""

import json
import os
import sys

from dj_digger.services.youtube_auth import _BUNDLED_CLIENT, YouTubeError, desktop_id


def prepare(value, destination):
    if not value:
        if destination.exists():
            raise YouTubeError("client")
        return
    client_id = desktop_id(value)
    with destination.open("x", encoding="utf-8") as stream:
        json.dump({"client_id": client_id}, stream)


if __name__ == "__main__":
    try:
        prepare(os.environ.get("DJD_YOUTUBE_DESKTOP_CLIENT_ID", ""), _BUNDLED_CLIENT)
    except (YouTubeError, OSError):
        sys.exit("Cannot stage Desktop ID. Check the ID and use a clean checkout.")
