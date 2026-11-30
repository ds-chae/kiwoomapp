"""Poll the chat server and verify browser signatures on the Raspberry Pi."""

import base64
import json
import logging
import os
import re
import signal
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
CAMERA_STALL_SECONDS = 12
KEY_DIRECTORY = Path("/home/ubuntu/keys")
DEFAULT_STATE_DB = Path("/home/ubuntu/pi-data/pi-chat-state.sqlite3")
CONTEXT = "kiwoom-pi-chat-v1\n"
LOG_DIR = Path("/tmp")
LOG_NAME = re.compile(r"pi[0-9]{8}\.log")
LOG_RETENTION_SECONDS = 48 * 60 * 60
GPIO_PORTS = (20, 21, 23, 24)
GPIO_PORT_NAMES = {str(port): port for port in GPIO_PORTS}
GPIO_COMMAND = re.compile(r"cmd:(?:<([0-9]+)>|([0-9]+))(on|off|toggle|delay)")
MAX_GPIO_DELAY_MS = int(threading.TIMEOUT_MAX * 1000)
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


class GPIOController:
    def __init__(self):
        from RPi import GPIO

        self.gpio = GPIO
        self.delay_ms = 200
        self.lock = threading.Lock()
        self.pulses = {}
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(GPIO_PORTS, GPIO.OUT, initial=GPIO.HIGH)

    def execute(self, message):
        match = GPIO_COMMAND.fullmatch(message)
        if not match:
            return "GPIO error: invalid command"
        bracketed_value, plain_value, action = match.groups()
        value = bracketed_value or plain_value
        if action == "delay":
            digits = value.lstrip("0") or "0"
            if len(digits) > len(str(MAX_GPIO_DELAY_MS)) or int(digits) > MAX_GPIO_DELAY_MS:
                return "GPIO error: invalid delay"
            milliseconds = int(digits)
            with self.lock:
                self.delay_ms = milliseconds
            return f"GPIO delay {milliseconds} ms"

        port = GPIO_PORT_NAMES.get(value)
        if port is None:
            return "GPIO error: invalid port"
        with self.lock:
            self.gpio.output(port, self.gpio.HIGH if action == "on" else self.gpio.LOW)
            previous = self.pulses.pop(port, None)
            if previous is not None:
                previous.cancel()
            if action == "toggle":
                pulse = threading.Timer(self.delay_ms / 1000, self.finish_pulse, args=(port,))
                pulse.daemon = True
                self.pulses[port] = pulse
                try:
                    pulse.start()
                except RuntimeError:
                    del self.pulses[port]
                    self.gpio.output(port, self.gpio.HIGH)
                    raise
        return f"GPIO {port} {action}"

    def finish_pulse(self, port):
        with self.lock:
            if self.pulses.get(port) is threading.current_thread():
                try:
                    self.gpio.output(port, self.gpio.HIGH)
                except (OSError, RuntimeError):
                    logger.exception("Failed to end GPIO %d pulse", port)
                finally:
                    del self.pulses[port]

    def snapshot(self):
        with self.lock:
            ports = {str(port): bool(self.gpio.input(port)) for port in GPIO_PORTS}
            return {"observed_at": time.time(), "ports": ports, "delay_ms": self.delay_ms}

    def state_headers(self):
        return {"X-Pi-GPIO": json.dumps(self.snapshot(), separators=(",", ":"))}

    def close(self):
        with self.lock:
            for pulse in self.pulses.values():
                pulse.cancel()
            self.pulses.clear()
            self.gpio.output(GPIO_PORTS, self.gpio.LOW)


def gpio_reply(db, gpio, message_id, message):
    with db:
        # Claim before changing hardware so a retried message cannot repeat a pulse.
        claimed = db.execute(
            "INSERT OR IGNORE INTO gpio_commands (id, reply) VALUES (?, ?)",
            (message_id, "GPIO error: command interrupted"),
        ).rowcount
        if not claimed:
            return db.execute("SELECT reply FROM gpio_commands WHERE id = ?", (message_id,)).fetchone()[0]
    try:
        reply = gpio.execute(message)
    except (OSError, RuntimeError):
        logger.exception("GPIO command failed")
        reply = "GPIO error: hardware operation failed"
    with db:
        db.execute("UPDATE gpio_commands SET reply = ? WHERE id = ?", (reply, message_id))
    return reply


def upload_camera_images(api_url, token, gpio):
    device = os.getenv("PI_CAMERA_DEVICE", "/dev/video0")
    with tempfile.TemporaryDirectory(prefix="pi-camera-") as directory, requests.Session() as session:
        image_path = Path(directory) / "frame.jpg"
        session.verify = os.getenv("PI_CA_BUNDLE") or True
        session.headers.update({"Authorization": "Bearer " + token, "Content-Type": "image/jpeg"})
        while True:
            try:
                if image_path.exists():
                    image_path.unlink()
                # Keep the device open and discard startup frames while exposure settles.
                with subprocess.Popen([
                    "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "video4linux2", "-input_format", "mjpeg", "-video_size", "1280x720",
                    "-framerate", "30", "-i", device, "-vf", f"trim=start=1,fps=1/{POLL_INTERVAL}",
                    "-c:v", "mjpeg", "-q:v", "4", "-f", "image2", "-update", "1",
                    "-atomic_writing", "1", str(image_path),
                ], stdout=subprocess.DEVNULL) as capture:
                    try:
                        forward_camera_frames(capture, image_path, session, api_url, gpio)
                    finally:
                        if capture.poll() is None:
                            capture.terminate()
                            try:
                                capture.wait(timeout=2)
                            except subprocess.TimeoutExpired:
                                capture.kill()
            except OSError as exc:
                logger.warning("Camera capture failed (%s): %s", type(exc).__name__, exc)
            time.sleep(POLL_INTERVAL)


def forward_camera_frames(capture, image_path, session, api_url, gpio):
    last_frame = time.monotonic()
    last_mtime = None
    while capture.poll() is None:
        now = time.monotonic()
        try:
            with image_path.open("rb") as image:
                mtime = os.fstat(image.fileno()).st_mtime_ns
                jpeg = image.read() if mtime != last_mtime else None
        except FileNotFoundError:
            jpeg = None

        if jpeg is not None:
            last_mtime = mtime
            last_frame = now
            try:
                response = session.post(
                    f"{api_url}/images", data=jpeg, headers=gpio.state_headers(),
                    timeout=2, allow_redirects=False,
                )
                logger.log(logging.INFO if response.status_code == 204 else logging.WARNING,
                           "Camera upload HTTP %s", response.status_code)
            except (RuntimeError, requests.RequestException) as exc:
                logger.warning("Camera upload failed (%s)", type(exc).__name__)
        elif now - last_frame >= CAMERA_STALL_SECONDS:
            logger.warning("Camera produced no frames for %s seconds; restarting capture",
                           CAMERA_STALL_SECONDS)
            return
        time.sleep(0.2)
    logger.warning("Camera capture exited (status %s); restarting capture", capture.returncode)


def register_wifi(message):
    try:
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", "/usr/local/sbin/pi-message-wifi"],
            input=message.encode("utf-8"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "Wi-Fi 등록 실패"
    if result.returncode == 2:
        return "Wi-Fi 명령 형식 오류"
    if result.returncode != 0:
        return "Wi-Fi 등록 실패"
    return "Wi-Fi 자동 연결 목록에 추가됨"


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
    with closing(GPIOController()) as gpio, \
            closing(sqlite3.connect(str(state_path))) as db, requests.Session() as session:
        db.execute("""
            CREATE TABLE IF NOT EXISTS received (
                seq INTEGER PRIMARY KEY,
                id TEXT UNIQUE NOT NULL
            )
        """)
        db.execute("CREATE TABLE IF NOT EXISTS gpio_commands (id TEXT PRIMARY KEY, reply TEXT NOT NULL)")
        session.verify = os.getenv("PI_CA_BUNDLE") or True
        token = os.environ["PI_CHAT_DEVICE_TOKEN"]
        session.headers["Authorization"] = "Bearer " + token
        threading.Thread(target=upload_camera_images, args=(api_url, token, gpio),
                         name="pi-camera", daemon=True).start()
        next_cleanup = 0
        logger.info("Pi message client started")
        while True:
            started = time.monotonic()
            if started >= next_cleanup:
                prune_logs()
                next_cleanup = started + 60
            try:
                response = session.post(
                    f"{api_url}/next", headers=gpio.state_headers(), timeout=2, allow_redirects=False,
                )
                logger.info("Poll HTTP %s", response.status_code)
                if response.status_code == 200:
                    item = response.json()
                    message_id = str(UUID(item["id"]))
                    number = receive_number(db, message_id)
                    outcome = verify_message(item, signing_key)
                    message = item["message"]
                    if message.startswith("wifi:"):
                        reply = register_wifi(message) if outcome == "verified" else "Wi-Fi 인증 오류"
                        payload = {"outcome": outcome, "reply": f"[{number}] {reply}"}
                    else:
                        payload = {"outcome": outcome, "reply": f"[{number}] {message}"}
                    if outcome == "verified" and message.startswith("cmd:"):
                        reply = gpio_reply(db, gpio, message_id, message)
                        payload.update(reply=f"[{number}] {reply}", gpio=gpio.snapshot())
                    result = session.post(
                        f"{api_url}/{message_id}/result",
                        json=payload,
                        timeout=2, allow_redirects=False,
                    )
                    logger.log(logging.INFO if result.status_code == 204 else logging.WARNING,
                               "Result [%d] HTTP %s", number, result.status_code)
            except (requests.RequestException, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
                logger.warning("Pi chat request failed (%s)", type(exc).__name__)
            time.sleep(max(0, POLL_INTERVAL - (time.monotonic() - started)))


def stop_service(signum, frame):
    raise SystemExit(0)


if __name__ == "__main__":
    handler = DailyLogHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    signal.signal(signal.SIGTERM, stop_service)
    try:
        run()
    except Exception:
        logger.exception("Pi message client stopped")
        raise
