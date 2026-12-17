"""Check only. Never download or install an update."""
import json
import os
import signal
import threading
from pathlib import Path
from urllib.error import HTTPError
from . import check, version


def poll(root, fetch=check):
    options = json.loads((root / "options.json").read_text())
    token = options.get("github_token")
    current = options.get("installed_version")
    if not token or not current:
        return "尚未設定，不連線。"
    version(current)
    notice = fetch(current, token)
    pending = root / "pending.json"
    if not notice:
        pending.unlink(missing_ok=True)
        return "沒有待確認版本。"
    tmp = pending.with_suffix(".tmp")
    tmp.write_text(json.dumps(notice))
    tmp.replace(pending)
    return "發現新版本 " + notice["version"] + "，等待使用者確認。"


def main():
    os.umask(0o077)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    while not stop.is_set():
        try:
            print(poll(Path("/data")), flush=True)
        except HTTPError as exc:
            print(f"GitHub HTTP {exc.code}，停止檢查。", flush=True)
            return
        except (OSError, ValueError, KeyError, TypeError):
            print("設定或連線失敗，停止檢查。", flush=True)
            return
        stop.wait(86400)


if __name__ == "__main__":
    main()
