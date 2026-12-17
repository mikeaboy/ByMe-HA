"""Read-only release check. No installation or asset execution."""
import json
import re
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def version(tag):
    if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("expected a stable release")
    return tuple(map(int, tag.removeprefix("v").split(".")))


def check(current, token, opener=None):
    if not token:
        raise ValueError("missing credential")
    req = Request("https://api.github.com/repos/mikeaboy/ByMe-HA/releases/latest",
                  headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    with (opener or build_opener(NoRedirect())).open(req, timeout=10) as response:
        release = json.load(response)
    if release["draft"] or release["prerelease"]:
        return None
    tag = release["tag_name"]
    if version(tag) > version(current):
        return {"version": tag, "requires_confirmation": True}
    return None
