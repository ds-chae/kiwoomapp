"""Poll the chat server and verify browser signatures on the Raspberry Pi."""

import base64
import logging
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

POLL_INTERVAL = 2
KEY_DIRECTORY = Path("/home/ubuntu/keys")
DEFAULT_STATE_DB = Path("/home/ubuntu/pi-data/pi-chat-state.sqlite3")
CONTEXT = "kiwoom-pi-chat-v1\n"
LOG_DIR = Path("/tmp")
LOG_NAME = re.compile(r"pi[0-9]{8}\.log")
LOG_RETENTION_SECONDS = 48 * 60 * 60
logger = logging.getLogger("pi-message")


class DailyLogHandler(logging.Handler):
    def emit(self, record):
        path = LOG_DIR / datetime.fromtimestamp(record.created).strftime("pi%Y%m%d.log")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as output:
                info = os.fstat(output.fileno())
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1:
                    output.write(self.format(record) + "\n")
        except OSError:
            self.handleError(record)


def prune_logs():
    cutoff = time.time() - LOG_RETENTION_SECONDS
    for path in LOG_DIR.glob("pi*.log"):
        if not LOG_NAME.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_mtime <= cutoff:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("Log cleanup failed for %s (%s)", path.name, type(exc).__name__)


def verify_message(item, signing_key):
    try:
        signature = base64.b64decode(item["signature"], validate=True)
        signed_data = (CONTEXT + item["id"] + "\n" + item["message"]).encode("utf-8")
        signing_key.verify(
            signature, signed_data,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            hashes.SHA256(),
        )
    except (KeyError, TypeError, ValueError, InvalidSignature):
        return "signature_error"
    return "verified"


def receive_number(db, message_id):
    with db:
        db.execute("INSERT OR IGNORE INTO received (id) VALUES (?)", (message_id,))
        return db.execute("SELECT seq FROM received WHERE id = ?", (message_id,)).fetchone()[0]


def upload_camera_images(api_url, token):
    device = os.getenv("PI_CAMERA_DEVICE", "/dev/video0")
    with tempfile.TemporaryDirectory(prefix="pi-camera-") as directory, requests.Session() as session:
        image_path = Path(directory) / "frame.jpg"
        session.verify = os.getenv("PI_CA_BUNDLE") or True
        session.headers.update({"Authorization": "Bearer " + token, "Content-Type": "image/jpeg"})
        while True:
            started = time.monotonic()
            try:
                capture = subprocess.run(
                    ["fswebcam", "-q", "-d", device, "-p", "YUYV", "-r", "320x240",
                     "--no-banner", str(image_path)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=2,
                )
                if capture.returncode != 0:
                    logger.warning("Camera capture failed: %s", capture.stderr.decode("utf-8", "replace").strip())
                else:
                    with image_path.open("rb") as image:
                        response = session.post(f"{api_url}/images", data=image, timeout=2, allow_redirects=False)
                    logger.log(logging.INFO if response.status_code == 204 else logging.WARNING,
                               "Camera upload HTTP %s", response.status_code)
            except (OSError, subprocess.TimeoutExpired, requests.RequestException) as exc:
                logger.warning("Camera request failed (%s): %s", type(exc).__name__, exc)
            time.sleep(max(0, POLL_INTERVAL - (time.monotonic() - started)))


def run():
    base_url = os.environ["PI_SERVER_URL"].rstrip("/")
    url = urlsplit(base_url)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise ValueError("PI_SERVER_URL must be an HTTPS base URL without credentials")
    api_url = base_url + "/stock/api/pi-chat"
    signing_key = serialization.load_pem_public_key(
        (KEY_DIRECTORY / "chat-browser-public.pem").read_bytes(),
        backend=default_backend(),
    )
    if not isinstance(signing_key, rsa.RSAPublicKey) or signing_key.key_size != 2048:
        raise ValueError("chat-browser-public.pem must be a 2048-bit RSA public key")

    state_path = Path(os.getenv("PI_CHAT_STATE_DB", str(DEFAULT_STATE_DB)))
    state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(state_path))) as db, requests.Session() as session:
        db.execute("""
            CREATE TABLE IF NOT EXISTS received (
                seq INTEGER PRIMARY KEY,
                id TEXT UNIQUE NOT NULL
            )
        """)
        session.verify = os.getenv("PI_CA_BUNDLE") or True
        token = os.environ["PI_CHAT_DEVICE_TOKEN"]
        session.headers["Authorization"] = "Bearer " + token
        threading.Thread(target=upload_camera_images, args=(api_url, token),
                         name="pi-camera", daemon=True).start()
        next_cleanup = 0
        logger.info("Pi message client started")
        while True:
            started = time.monotonic()
            if started >= next_cleanup:
                prune_logs()
                next_cleanup = started + 60
            try:
                response = session.post(f"{api_url}/next", timeout=2, allow_redirects=False)
                logger.info("Poll HTTP %s", response.status_code)
                if response.status_code == 200:
                    item = response.json()
                    message_id = str(UUID(item["id"]))
                    number = receive_number(db, message_id)
                    result = session.post(
                        f"{api_url}/{message_id}/result",
                        json={
                            "outcome": verify_message(item, signing_key),
                            "reply": f"[{number}] {item['message']}",
                        },
                        timeout=2, allow_redirects=False,
                    )
                    logger.log(logging.INFO if result.status_code == 204 else logging.WARNING,
                               "Result [%d] HTTP %s", number, result.status_code)
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                logger.warning("Pi chat request failed (%s)", type(exc).__name__)
            time.sleep(max(0, POLL_INTERVAL - (time.monotonic() - started)))


if __name__ == "__main__":
    handler = DailyLogHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        run()
    except Exception:
        logger.exception("Pi message client stopped")
        raise
