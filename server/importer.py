"""Install a verified migration bundle once, with restrictive file permissions."""
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from .residents import from_bundle
from .vault import verify


def _write(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def fingerprint(files):
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(len(name).to_bytes(4, "big"))
        digest.update(name.encode())
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def install(files, destination):
    """Atomically install verified grants, archives and replay-safe history.

    Existing state is never overwritten. A matching manifest makes restarts
    idempotent; a different bundle requires a separate destination and review.
    """
    verify(files)
    residents = from_bundle(files)
    hexdigest = fingerprint(files)
    destination = Path(destination)
    manifest = destination / "import.json"
    if destination.is_symlink():
        raise ValueError("import destination")
    if destination.exists():
        if manifest.is_symlink() or not manifest.is_file():
            raise FileExistsError("destination already contains state")
        current = json.loads(manifest.read_bytes())
        if current != {"schema": 1, "sha256": hexdigest}:
            raise FileExistsError("destination belongs to another import")
        return residents, hexdigest

    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="." + destination.name + ".pending-",
                                  dir=destination.parent))
    try:
        os.chmod(stage, 0o700)
        folders = stage / "residents"
        folders.mkdir(mode=0o700)
        for resident in residents:
            folder = folders / resident.key
            folder.mkdir(mode=0o700)
            prefix = resident.key + "/"
            _write(folder / "grant.json", files[prefix + "grant.json"])
            _write(folder / "history.sqlite", files[prefix + "history.sqlite"])
        _write(stage / "messages.sqlite", files["messages.sqlite"])
        _write(stage / "import.json", json.dumps(
            {"schema": 1, "sha256": hexdigest}, sort_keys=True,
            separators=(",", ":")).encode())
        os.rename(stage, destination)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return residents, hexdigest
