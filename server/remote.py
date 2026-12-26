"""Opt-in device API for a separate HTTPS Tunnel on the HA app network."""
import re


def test_host(options, imported):
    host = options.get("mac_test_host", "")
    if not host or imported:
        return ""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if not isinstance(host,str) or len(host)>253 or not re.fullmatch(rf"{label}(?:\.{label})+",host):
        raise ValueError("mac_test_host requires a lowercase DNS name without scheme or path")
    return host


def allowed(request, host):
    # Routing checks, not authentication. Device APIs also require authenticated requests.
    if (request.headers.get_all("Host") != [host] or
            request.headers.get_all("X-Forwarded-Proto") != ["https"] or
            request.headers.get_all("Transfer-Encoding") or
            request.headers.get_all("Origin") not in (None, ["https://"+host])):
        return False
    if request.command == "GET":
        return request.path in ("/mobile/members","/v1/events","/mobile/sw.js","/mobile","/v1/rooms","/v1/directory","/mobile/","/mobile/app.js","/mobile/style.css","/mobile/icon.svg","/mobile/icon-180.png","/mobile/icon-192.png","/mobile/icon-512.png","/mobile/manifest.webmanifest") or bool(re.fullmatch(r"/v1/messages\?after=[0-9]{1,19}",request.path))
    lengths = request.headers.get_all("Content-Length", [])
    return (request.command == "POST" and request.path in ("/mobile/members","/v1/account","/v1/agy","/v1/push","/v1/pair","/v1/session","/v1/messages","/v1/directory","/v1/logout")
            and len(lengths)==1 and lengths[0].isdecimal() and len(lengths[0])<=6
            and 0<int(lengths[0])<=(640000 if request.path=="/v1/messages" else 65536) and request.headers.get_content_type()=="application/json")
