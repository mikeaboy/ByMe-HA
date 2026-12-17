"""Select a verified worker before dispatch. Never execute a model here."""
RESIDENT = {"id": "codex", "name": "Codex", "modes": ("direct", "group"),
            "avatar": "codex", "ha_control": False}


def select_worker(status):
    for host in ("ha", "mac"):
        info = status.get(host, {})
        if all(info.get(k) is True for k in ("online", "chatgpt", "isolated", "compatible")):
            return host
    return None
