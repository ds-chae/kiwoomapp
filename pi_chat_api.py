"""Server-side queue for the Raspberry Pi message UI."""

import hmac
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_MESSAGE_BYTES = 64 * 1024
DB_LOCK_TIMEOUT = 0.75
_db_writer = Lock()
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
        return {
            "online": online,
            "image": dict(image) if image is not None else None,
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
    def poll(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with request_db(write=True) as db:
            db.execute("""
                INSERT INTO heartbeat (id, polled_at) VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET polled_at = excluded.polled_at
            """, (time.time(),))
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
            row = db.execute("SELECT message FROM messages WHERE id = ?", (str(message_id),)).fetchone()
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

    @router.post("/images", status_code=204, dependencies=[Depends(require_pi)])
    async def upload_camera_image(request: Request):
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

    @router.delete("/images", status_code=204, dependencies=[Depends(require_login)])
    def delete_camera_images():
        with request_db(write=True) as db:
            db.execute("DELETE FROM camera_images")

    return router
