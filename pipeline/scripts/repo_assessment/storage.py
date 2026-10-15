"""Small crash-safe receipts; no credential values are accepted by this module."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import time


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    with temporary.open("w") as handle:
        os.chmod(temporary, 0o600)
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


@contextmanager
def exclusive_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another live controller holds " + str(path)) from None
        yield


class Journal:
    """Append-only audit chain, one writer per attempt (or caller serialization)."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "controller-events.jsonl"
        self.sequence = 0
        self.previous = "0" * 64
        if self.path.exists():
            with self.path.open() as handle:
                for line in handle:
                    entry = json.loads(line)
                    self.sequence = entry["sequence"]
                    self.previous = entry["sha256"]

    def add(self, kind, **fields):
        self.sequence += 1
        payload = {"sequence": self.sequence, "timestamp": now(), "kind": kind,
                   "previous_sha256": self.previous, **fields}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                           separators=(",", ":")).encode()).hexdigest()
        entry = {**payload, "sha256": digest}
        with self.path.open("a") as handle:
            os.chmod(self.path, 0o600)
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.previous = digest
        return entry


def process_live(receipt):
    """A PID receipt is only authoritative on the same host and same process start."""
    if receipt.get("host") != socket.gethostname():
        return None
    if not Path('/proc').is_dir():
        try:
            os.kill(receipt['pid'], 0)
            return None  # Existence is known; process start identity is not.
        except ProcessLookupError:
            return False
        except PermissionError:
            return None
    try:
        parts = Path(f"/proc/{receipt['pid']}/stat").read_text().rsplit(")", 1)[1].split()
        return parts[0] != "Z" and parts[19] == str(receipt.get("start_ticks"))
    except (FileNotFoundError, KeyError, IndexError):
        return False


def process_receipt(pid=None):
    pid = pid or os.getpid()
    value = {"host": socket.gethostname(), "pid": pid, "recorded_epoch": time.time()}
    try:
        value["start_ticks"] = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        value["start_ticks"] = None
    return value
