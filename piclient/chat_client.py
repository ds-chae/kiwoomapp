"""Poll the chat server and verify browser signatures on the Raspberry Pi."""

import base64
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
MOTOR1_PINS = (20, 21, 16, 26)
MOTOR_PHASES = (
    (1, 0, 0, 0), (1, 1, 0, 0), (0, 1, 0, 0), (0, 1, 1, 0),
    (0, 0, 1, 0), (0, 0, 1, 1), (0, 0, 0, 1), (1, 0, 0, 1),
)
DEFAULT_MOTOR_DELAY_MS = 4
MOTOR_MAX_STEPS = 500
MOTOR_COMMAND = re.compile(r"motor([12]):([+-]?[0-9]{1,3})")
MOTOR_CONFIG = re.compile(r"motor([12])-config:([0-9]{1,2}(?:,[0-9]{1,2}){3});([0-9]{1,3})")
MOTOR_CONFIG_SAVED = "모터 설정 저장됨"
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


class StepperMotor:
    def __init__(self, pins=MOTOR1_PINS):
        from RPi import GPIO

        self.gpio = GPIO
        self.pins = pins
        self.phase = 0
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(self.pins, GPIO.OUT, initial=GPIO.LOW)

    def move(self, steps, phase_seconds=DEFAULT_MOTOR_DELAY_MS / 2000):
        if steps == 0:
            return
        direction = 1 if steps > 0 else -1
        try:
            self.gpio.output(self.pins, MOTOR_PHASES[self.phase])
            time.sleep(phase_seconds)
            for _ in range(2 * abs(steps)):
                self.phase = (self.phase + direction) % len(MOTOR_PHASES)
                self.gpio.output(self.pins, MOTOR_PHASES[self.phase])
                time.sleep(phase_seconds)
        finally:
            self.gpio.output(self.pins, self.gpio.LOW)

    def close(self):
        self.gpio.cleanup(self.pins)


class MotorControls:
    def __init__(self, db):
        self.db = db
        self.settings = {}
        self.motors = {}
        db.execute("""
            CREATE TABLE IF NOT EXISTS motor_settings (
                motor INTEGER PRIMARY KEY, pins TEXT NOT NULL, delay_ms INTEGER NOT NULL
            )
        """)
        with db:
            db.execute("INSERT OR IGNORE INTO motor_settings VALUES (1, ?, ?)",
                       (",".join(map(str, MOTOR1_PINS)), DEFAULT_MOTOR_DELAY_MS))
        for number, pins, delay_ms in db.execute("SELECT motor, pins, delay_ms FROM motor_settings"):
            self.settings[number] = (tuple(map(int, pins.split(","))), delay_ms)

    def snapshot(self):
        return {
            f"motor{number}": {"pins": pins, "delay_ms": delay_ms}
            for number, (pins, delay_ms) in self.settings.items()
        }

    def configure(self, number, pin_text, delay_ms):
        pins = tuple(map(int, pin_text.split(",")))
        if len(set(pins)) != 4 or any(pin > 27 for pin in pins) or not 2 <= delay_ms <= 100:
            return "설정 오류: 서로 다른 BCM 포트 4개(0~27)와 지연 2~100 ms를 입력하세요."
        for other, (other_pins, _) in self.settings.items():
            if other != number and set(pins).intersection(other_pins):
                return f"설정 오류: Motor {other}와 포트가 겹칩니다."
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO motor_settings VALUES (?, ?, ?)",
                            (number, pin_text, delay_ms))
        previous = self.settings.get(number)
        self.settings[number] = (pins, delay_ms)
        if previous and previous[0] != pins and number in self.motors:
            self.motors.pop(number).close()
        return MOTOR_CONFIG_SAVED

    def execute(self, message):
        config = MOTOR_CONFIG.fullmatch(message)
        if config:
            number, pins, delay = config.groups()
            return self.configure(int(number), pins, int(delay))
        move = MOTOR_COMMAND.fullmatch(message)
        if not move:
            return "모터 명령 형식 오류"
        number, steps = map(int, move.groups())
        if not 0 < abs(steps) <= MOTOR_MAX_STEPS:
            return f"Motor {number} 오류: -500~500 범위에서 0이 아닌 정수를 입력하세요."
        if number not in self.settings:
            return f"Motor {number} 오류: 먼저 포트를 설정하세요."
        pins, delay_ms = self.settings[number]
        if number not in self.motors:
            self.motors[number] = StepperMotor(pins)
        self.motors[number].move(steps, phase_seconds=delay_ms / 2000)
        return f"Motor {number}: {steps:+d} 스텝 완료"

    def close(self):
        for motor in self.motors.values():
            motor.close()


def motor_reply(db, motor, message_id, message):
    if MOTOR_CONFIG.fullmatch(message):
        return motor.execute(message)
    with db:
        # Claim before changing hardware so a retried message cannot repeat a move.
        claimed = db.execute(
            "INSERT OR IGNORE INTO motor_commands (id, reply) VALUES (?, ?)",
            (message_id, "모터 명령 중단"),
        ).rowcount
        if not claimed:
            return db.execute("SELECT reply FROM motor_commands WHERE id = ?", (message_id,)).fetchone()[0]
    try:
        reply = motor.execute(message)
    except (OSError, RuntimeError):
        logger.exception("Motor command failed")
        reply = "모터 오류: 하드웨어 구동 실패"
    with db:
        db.execute("UPDATE motor_commands SET reply = ? WHERE id = ?", (reply, message_id))
    return reply


def motor_heartbeat(api_url, token, finished):
    with requests.Session() as session:
        session.verify = os.getenv("PI_CA_BUNDLE") or True
        session.headers["Authorization"] = "Bearer " + token
        while not finished.wait(POLL_INTERVAL):
            try:
                session.post(f"{api_url}/next", params={"heartbeat_only": "true"},
                             timeout=2, allow_redirects=False)
            except requests.RequestException:
                logger.warning("Motor heartbeat request failed")


def upload_camera_images(api_url, token):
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
                        forward_camera_frames(capture, image_path, session, api_url)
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


def forward_camera_frames(capture, image_path, session, api_url):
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
                    f"{api_url}/images", data=jpeg,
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
    with closing(sqlite3.connect(str(state_path))) as db, \
            closing(MotorControls(db)) as motor, requests.Session() as session:
        db.execute("""
            CREATE TABLE IF NOT EXISTS received (
                seq INTEGER PRIMARY KEY,
                id TEXT UNIQUE NOT NULL
            )
        """)
        db.execute("CREATE TABLE IF NOT EXISTS motor_commands (id TEXT PRIMARY KEY, reply TEXT NOT NULL)")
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
                response = session.post(
                    f"{api_url}/next", json=motor.snapshot(), timeout=2, allow_redirects=False,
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
                    if outcome == "verified" and message.startswith(
                            ("motor1:", "motor2:", "motor1-config:", "motor2-config:")):
                        finished = threading.Event()
                        threading.Thread(target=motor_heartbeat, args=(api_url, token, finished),
                                         daemon=True).start()
                        try:
                            reply = motor_reply(db, motor, message_id, message)
                            payload["reply"] = f"[{number}] {reply}"
                        finally:
                            finished.set()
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
