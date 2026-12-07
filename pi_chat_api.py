"""Server-side queue for the Raspberry Pi message UI."""

import hmac
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_MESSAGE_BYTES = 64 * 1024
VIDEO_FRAMES = 300
VIDEO_FPS = 10
DB_LOCK_TIMEOUT = 0.75
_db_writer = Lock()
_archive_state = Lock()
_archive_running = False
_archive_requested = False
_archive_retry_after = 0.0
logger = logging.getLogger(__name__)
MOTOR_CONFIG = re.compile(r"motor([12])-config:([0-9]{1,2}(?:,[0-9]{1,2}){3});([0-9]{1,3})")
WIFI_REDACTED = "wifi: [내용 숨김]"
WIFI_REPLIES = {
    "Wi-Fi 인증 오류",
    "Wi-Fi 명령 형식 오류",
    "Wi-Fi 등록 실패",
    "Wi-Fi 자동 연결 목록에 추가됨",
}


class Message(BaseModel):
    id: UUID
    message: str = Field(min_length=1, max_length=4000)
    signature: str = Field(pattern=r"^[A-Za-z0-9+/]{342}==$")


class Result(BaseModel):
    outcome: Literal["verified", "signature_error"]
    reply: str = Field(max_length=4030, pattern=r"^\[[1-9][0-9]{0,18}\] ")


MotorPin = Annotated[int, Field(strict=True, ge=0, le=27)]


class MotorSettings(BaseModel):
    pins: tuple[MotorPin, MotorPin, MotorPin, MotorPin]
    delay_ms: int = Field(strict=True, ge=2, le=100)


class MotorSettingsSnapshot(BaseModel):
    motor1: MotorSettings
    motor2: MotorSettings | None = None

    @model_validator(mode="after")
    def check_pins(self):
        pins = self.motor1.pins + (self.motor2.pins if self.motor2 else ())
        if len(set(pins)) != len(pins):
            raise ValueError("Motor GPIO pins must be distinct")
        return self


def connect(timeout=DB_LOCK_TIMEOUT):
    path = os.getenv("PI_CHAT_DB", str(Path(__file__).with_name("pi-chat.sqlite3")))
    db = sqlite3.connect(path, timeout=timeout)
    db.row_factory = sqlite3.Row
    return db


def database_busy():
    return HTTPException(503, "Pi chat database is busy", headers={"Retry-After": "1"})


@contextmanager
def request_db(*, write=False):
    if write and not _db_writer.acquire(timeout=DB_LOCK_TIMEOUT):
        raise database_busy()
    try:
        with closing(connect()) as db, db:
            yield db
    except sqlite3.OperationalError as exc:
        # Python 3.10 does not expose sqlite_errorcode.
        if str(exc).startswith(("database is locked", "database table is locked",
                                "database schema is locked", "database is busy")):
            raise database_busy() from exc
        raise
    finally:
        if write:
            _db_writer.release()


def init_chat_db():
    with closing(connect(timeout=5)) as db, db:
        version = sqlite3.sqlite_version_info
        # Older SQLite releases have a WAL-reset race with concurrent connections.
        if version >= (3, 51, 3) or version in {(3, 44, 6), (3, 50, 7)}:
            db.execute("PRAGMA journal_mode=WAL").fetchone()
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY,
                id TEXT UNIQUE NOT NULL,
                message TEXT NOT NULL,
                signature TEXT NOT NULL,
                outcome TEXT,
                reply TEXT
            );
            CREATE TABLE IF NOT EXISTS heartbeat (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                polled_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS camera_images (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uploaded_at REAL NOT NULL,
                jpeg BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS camera_videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at REAL NOT NULL,
                ended_at REAL NOT NULL,
                mp4 BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS motor_settings (
                motor INTEGER PRIMARY KEY,
                command_seq INTEGER NOT NULL,
                pins TEXT NOT NULL,
                delay_ms INTEGER NOT NULL
            );
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(messages)")}
        if "reply" not in columns:
            db.execute("ALTER TABLE messages ADD COLUMN reply TEXT")
        if "sealed_signature" in columns:
            db.execute("ALTER TABLE messages RENAME COLUMN sealed_signature TO signature")
            db.execute("""
                UPDATE messages SET signature = '', outcome = 'signature_error'
                WHERE outcome IS NULL
            """)
        db.execute("CREATE INDEX IF NOT EXISTS messages_pending ON messages(seq) WHERE outcome IS NULL")


def require_pi(authorization: str = Header(default="")):
    token = os.getenv("PI_CHAT_DEVICE_TOKEN")
    if not token:
        raise HTTPException(503, "Pi chat device token is missing")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Invalid device token")


def device_is_online(db):
    polled = db.execute("SELECT polled_at FROM heartbeat WHERE id = 1").fetchone()
    return polled is not None and 0 <= time.time() - polled["polled_at"] <= 3


def save_camera_image(jpeg: bytes):
    with request_db(write=True) as db:
        db.execute("INSERT INTO camera_images (uploaded_at, jpeg) VALUES (?, ?)", (time.time(), jpeg))


def archive_camera_batch():
    with request_db() as db:
        frames = db.execute("""
            SELECT id, uploaded_at FROM camera_images ORDER BY id LIMIT ?
        """, (VIDEO_FRAMES,)).fetchall()
    if len(frames) < VIDEO_FRAMES:
        return False

    frame_ids = [frame["id"] for frame in frames]
    with tempfile.TemporaryDirectory(prefix="pi-camera-") as directory:
        path = Path(directory)
        for offset in range(0, VIDEO_FRAMES, 8):
            batch = frame_ids[offset:offset + 8]
            placeholders = ",".join("?" for _ in batch)
            with request_db() as db:
                images = db.execute(f"""
                    SELECT jpeg FROM camera_images WHERE id IN ({placeholders}) ORDER BY id
                """, batch).fetchall()
            if len(images) != len(batch):
                return True
            for index, image in enumerate(images, start=offset):
                (path / f"frame-{index:03d}.jpg").write_bytes(image["jpeg"])
        output = path / "clip.mp4"
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
            "-progress", "pipe:1", "-framerate", str(VIDEO_FPS), "-start_number", "0",
            "-i", str(path / "frame-%03d.jpg"), "-frames:v", str(VIDEO_FRAMES),
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1",
            "-an", "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(output),
        ], capture_output=True, text=True, timeout=180, check=True)
        if f"frame={VIDEO_FRAMES}" not in result.stdout.splitlines():
            raise ValueError("FFmpeg did not encode the full camera batch")
        video = output.read_bytes()

    placeholders = ",".join("?" for _ in frame_ids)
    with request_db(write=True) as db:
        deleted = db.execute(f"DELETE FROM camera_images WHERE id IN ({placeholders})", frame_ids)
        if deleted.rowcount != VIDEO_FRAMES:
            # An individual delete or another server worker changed the batch.
            db.rollback()
            return True
        db.execute("INSERT INTO camera_videos (started_at, ended_at, mp4) VALUES (?, ?, ?)",
                   (frames[0]["uploaded_at"], frames[-1]["uploaded_at"], video))
    return True


def archive_camera_images():
    global _archive_running, _archive_requested, _archive_retry_after
    try:
        while True:
            while archive_camera_batch():
                pass
            with _archive_state:
                if not _archive_requested:
                    _archive_running = False
                    return
                _archive_requested = False
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError, HTTPException):
        logger.exception("Pi camera video conversion failed")
        with _archive_state:
            _archive_running = _archive_requested = False
            _archive_retry_after = time.monotonic() + 30


def schedule_camera_archive(tasks):
    global _archive_running, _archive_requested
    with _archive_state:
        if _archive_running:
            _archive_requested = True
        elif time.monotonic() >= _archive_retry_after:
            _archive_running = True
            tasks.add_task(archive_camera_images)


def video_byte_range(value, size):
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value)
    if not match:
        return None
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    elif last and int(last):
        start, end = max(0, size - int(last)), size - 1
    else:
        return None
    return (start, end) if 0 <= start <= end < size else None


def queue_message(payload):
    with request_db(write=True) as db:
        try:
            db.execute(
                "INSERT INTO messages (id, message, signature) VALUES (?, ?, ?)",
                (str(payload.id), payload.message, payload.signature),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Message ID already exists") from None


def create_chat_router(require_login):
    router = APIRouter(prefix="/stock/api/pi-chat")

    @router.get("", dependencies=[Depends(require_login)])
    def history(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with request_db() as db:
            online = device_is_online(db)
            rows = db.execute("""
                SELECT id, outcome,
                       CASE WHEN substr(message, 1, 5) = 'wifi:' THEN ? ELSE message END AS message,
                       CASE WHEN substr(message, 1, 5) = 'wifi:' AND message != ?
                            THEN NULL ELSE reply END AS reply
                FROM messages ORDER BY seq DESC LIMIT 50
            """, (WIFI_REDACTED, WIFI_REDACTED)).fetchall()
        return {
            "online": online,
            "messages": [dict(row) for row in rows],
        }

    @router.get("/dashboard", dependencies=[Depends(require_login)])
    def dashboard(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with request_db() as db:
            online = device_is_online(db)
            image = db.execute("""
                SELECT id, uploaded_at FROM camera_images ORDER BY id DESC LIMIT 1
            """).fetchone()
            motors = {
                row["motor"]: {"pins": row["pins"], "delay_ms": row["delay_ms"]}
                for row in db.execute("SELECT motor, pins, delay_ms FROM motor_settings")
            }
        motors.setdefault(1, {"pins": "20,21,16,26", "delay_ms": 4})
        return {
            "online": online,
            "image": dict(image) if image is not None else None,
            "motors": motors,
        }

    @router.post("", status_code=202, dependencies=[Depends(require_login)])
    async def submit(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_MESSAGE_BYTES:
                raise HTTPException(413, "Message exceeds size limit")
            body.extend(chunk)
        try:
            payload = Message.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, "Invalid message") from None
        await run_in_threadpool(queue_message, payload)
        return {"id": payload.id}

    @router.post("/next", dependencies=[Depends(require_pi)])
    def poll(response: Response, heartbeat_only: bool = False, settings: MotorSettingsSnapshot | None = None):
        response.headers["Cache-Control"] = "no-store"
        with request_db(write=True) as db:
            db.execute("""
                INSERT INTO heartbeat (id, polled_at) VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET polled_at = excluded.polled_at
            """, (time.time(),))
            if settings is not None:
                for number, motor in ((1, settings.motor1), (2, settings.motor2)):
                    if motor is None:
                        db.execute("DELETE FROM motor_settings WHERE motor = ?", (number,))
                        continue
                    db.execute("""
                        INSERT INTO motor_settings (motor, command_seq, pins, delay_ms) VALUES (?, 0, ?, ?)
                        ON CONFLICT(motor) DO UPDATE SET pins = excluded.pins, delay_ms = excluded.delay_ms
                        WHERE motor_settings.pins != excluded.pins OR motor_settings.delay_ms != excluded.delay_ms
                    """, (number, ",".join(map(str, motor.pins)), motor.delay_ms))
        if heartbeat_only:
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        with request_db() as db:
            row = db.execute("""
                SELECT id, message, signature FROM messages
                WHERE outcome IS NULL ORDER BY seq LIMIT 1
            """).fetchone()
        if row is None:
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        return dict(row)

    @router.post("/{message_id}/result", status_code=204, dependencies=[Depends(require_pi)])
    def report(message_id: UUID, result: Result):
        try:
            result.reply.encode("utf-8")
        except UnicodeEncodeError:
            raise HTTPException(422, "Reply is not valid UTF-8") from None
        with request_db(write=True) as db:
            db.execute("PRAGMA secure_delete = ON")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT seq, message FROM messages WHERE id = ?", (str(message_id),)).fetchone()
            if row is None:
                raise HTTPException(404, "Unknown message")
            message, reply = row["message"], result.reply
            if message.startswith("wifi:"):
                message = WIFI_REDACTED
                prefix, _, status = reply.partition("] ")
                if result.outcome == "signature_error":
                    status = "Wi-Fi 인증 오류"
                elif status not in WIFI_REPLIES:
                    status = "Wi-Fi 명령 미지원"
                reply = f"{prefix}] {status}"
            updated = db.execute("""
                UPDATE messages SET outcome = ?, reply = ?, signature = '', message = ?
                WHERE id = ? AND (outcome IS NULL OR (outcome = ? AND reply = ?))
            """, (result.outcome, reply, message, str(message_id), result.outcome, reply))
            if not updated.rowcount:
                raise HTTPException(409, "Result already recorded")
            if result.outcome == "verified" and reply.partition("] ")[2] == "모터 설정 저장됨":
                config = MOTOR_CONFIG.fullmatch(message)
                if config:
                    number, pins, delay_ms = config.groups()
                    db.execute("""
                        INSERT INTO motor_settings (motor, command_seq, pins, delay_ms) VALUES (?, ?, ?, ?)
                        ON CONFLICT(motor) DO UPDATE SET command_seq = excluded.command_seq,
                            pins = excluded.pins, delay_ms = excluded.delay_ms
                        WHERE excluded.command_seq > motor_settings.command_seq
                    """, (int(number), row["seq"], pins, int(delay_ms)))

    @router.post("/images", status_code=204, dependencies=[Depends(require_pi)])
    async def upload_camera_image(request: Request, background_tasks: BackgroundTasks):
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "image/jpeg":
            raise HTTPException(415, "Expected image/jpeg")
        image = bytearray()
        async for chunk in request.stream():
            if len(image) + len(chunk) > MAX_IMAGE_BYTES:
                raise HTTPException(413, "Image exceeds 2 MiB")
            image.extend(chunk)
        if not image.startswith(b"\xff\xd8\xff") or not image.endswith(b"\xff\xd9"):
            raise HTTPException(422, "Invalid JPEG")
        await run_in_threadpool(save_camera_image, bytes(image))
        schedule_camera_archive(background_tasks)

    @router.get("/images", dependencies=[Depends(require_login)])
    def list_camera_images(response: Response, before: int | None = None):
        response.headers["Cache-Control"] = "no-store"
        with request_db() as db:
            query = "SELECT id, uploaded_at FROM camera_images"
            if before is None:
                rows = db.execute(query + " ORDER BY id DESC LIMIT 51").fetchall()
            else:
                rows = db.execute(query + " WHERE id < ? ORDER BY id DESC LIMIT 51", (before,)).fetchall()
        return {"images": [dict(row) for row in rows[:50]], "next_before": rows[49]["id"] if len(rows) > 50 else None}

    @router.get("/images/{image_id}", dependencies=[Depends(require_login)])
    def get_camera_image(image_id: int):
        with request_db() as db:
            row = db.execute("SELECT jpeg FROM camera_images WHERE id = ?", (image_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Image not found")
        return Response(row["jpeg"], media_type="image/jpeg", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })

    @router.delete("/images/{image_id}", status_code=204, dependencies=[Depends(require_login)])
    def delete_camera_image(image_id: int):
        with request_db(write=True) as db:
            deleted = db.execute("DELETE FROM camera_images WHERE id = ?", (image_id,))
            if not deleted.rowcount:
                raise HTTPException(404, "Image not found")

    @router.get("/videos", dependencies=[Depends(require_login)])
    def list_camera_videos(response: Response, before: int | None = None):
        response.headers["Cache-Control"] = "no-store"
        with request_db() as db:
            query = "SELECT id, started_at, ended_at FROM camera_videos"
            if before is None:
                rows = db.execute(query + " ORDER BY id DESC LIMIT 51").fetchall()
            else:
                rows = db.execute(query + " WHERE id < ? ORDER BY id DESC LIMIT 51", (before,)).fetchall()
        return {"videos": [dict(row) for row in rows[:50]],
                "next_before": rows[49]["id"] if len(rows) > 50 else None}

    @router.get("/videos/{video_id}", dependencies=[Depends(require_login)])
    @router.head("/videos/{video_id}", dependencies=[Depends(require_login)])
    def get_camera_video(video_id: int, request: Request):
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Accept-Ranges": "bytes"}
        with request_db() as db:
            row = db.execute("SELECT length(mp4) FROM camera_videos WHERE id = ?", (video_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Video not found")
            size = row[0]
            if request.method == "HEAD":
                headers["Content-Length"] = str(size)
                return Response(media_type="video/mp4", headers=headers)
            range_value = request.headers.get("range")
            if range_value is None:
                row = db.execute("SELECT mp4 FROM camera_videos WHERE id = ?", (video_id,)).fetchone()
                status = 200
            else:
                bounds = video_byte_range(range_value, size)
                if bounds is None:
                    headers["Content-Range"] = f"bytes */{size}"
                    return Response(status_code=416, headers=headers)
                start, end = bounds
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
                row = db.execute("SELECT substr(mp4, ?, ?) FROM camera_videos WHERE id = ?",
                                 (start + 1, end - start + 1, video_id)).fetchone()
                status = 206
            if row is None:
                raise HTTPException(404, "Video not found")
            return Response(row[0], status_code=status, media_type="video/mp4", headers=headers)

    @router.delete("/videos/{video_id}", status_code=204, dependencies=[Depends(require_login)])
    def delete_camera_video(video_id: int):
        with request_db(write=True) as db:
            deleted = db.execute("DELETE FROM camera_videos WHERE id = ?", (video_id,))
            if not deleted.rowcount:
                raise HTTPException(404, "Video not found")

    return router
