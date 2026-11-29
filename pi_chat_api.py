"""Server-side queue for the Raspberry Pi message UI."""

import hmac
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

MAX_IMAGE_BYTES = 2 * 1024 * 1024


class Message(BaseModel):
    id: UUID
    message: str = Field(min_length=1, max_length=4000)
    signature: str = Field(pattern=r"^[A-Za-z0-9+/]{342}==$")


class Result(BaseModel):
    outcome: Literal["verified", "signature_error"]
    reply: str = Field(max_length=4030, pattern=r"^\[[1-9][0-9]{0,18}\] ")


def connect():
    path = os.getenv("PI_CHAT_DB", str(Path(__file__).with_name("pi-chat.sqlite3")))
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def init_chat_db():
    with closing(connect()) as db, db:
        db.executescript("""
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
        db.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(messages)")}
        if "reply" not in columns:
            db.execute("ALTER TABLE messages ADD COLUMN reply TEXT")
        if "sealed_signature" in columns:
            db.execute("ALTER TABLE messages RENAME COLUMN sealed_signature TO signature")
            db.execute("""
                UPDATE messages SET signature = '', outcome = 'signature_error'
                WHERE outcome IS NULL
            """)


def require_pi(authorization: str = Header(default="")):
    token = os.getenv("PI_CHAT_DEVICE_TOKEN")
    if not token:
        raise HTTPException(503, "Pi chat device token is missing")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Invalid device token")


def save_camera_image(jpeg: bytes):
    with closing(connect()) as db, db:
        db.execute("INSERT INTO camera_images (uploaded_at, jpeg) VALUES (?, ?)", (time.time(), jpeg))


def create_chat_router(require_login):
    router = APIRouter(prefix="/stock/api/pi-chat")

    @router.get("", dependencies=[Depends(require_login)])
    def history(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with closing(connect()) as db:
            polled = db.execute("SELECT polled_at FROM heartbeat WHERE id = 1").fetchone()
            rows = db.execute("""
                SELECT id, message, outcome, reply FROM messages ORDER BY seq DESC LIMIT 50
            """).fetchall()
        return {
            "online": polled is not None and 0 <= time.time() - polled["polled_at"] <= 3,
            "messages": [dict(row) for row in rows],
        }

    @router.post("", status_code=202, dependencies=[Depends(require_login)])
    def submit(payload: Message):
        try:
            payload.message.encode("utf-8")
        except UnicodeEncodeError:
            raise HTTPException(422, "Message is not valid UTF-8") from None
        with closing(connect()) as db, db:
            try:
                db.execute(
                    "INSERT INTO messages (id, message, signature) VALUES (?, ?, ?)",
                    (str(payload.id), payload.message, payload.signature),
                )
            except sqlite3.IntegrityError:
                raise HTTPException(409, "Message ID already exists") from None
        return {"id": payload.id}

    @router.post("/next", dependencies=[Depends(require_pi)])
    def poll(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with closing(connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO heartbeat VALUES (1, ?)", (time.time(),))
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
        with closing(connect()) as db, db:
            updated = db.execute("""
                UPDATE messages SET outcome = ?, reply = ?, signature = ''
                WHERE id = ? AND (outcome IS NULL OR (outcome = ? AND reply = ?))
            """, (result.outcome, result.reply, str(message_id), result.outcome, result.reply))
            if not updated.rowcount:
                row = db.execute("SELECT outcome FROM messages WHERE id = ?", (str(message_id),))
                if row.fetchone() is None:
                    raise HTTPException(404, "Unknown message")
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
        with closing(connect()) as db:
            query = "SELECT id, uploaded_at FROM camera_images"
            if before is None:
                rows = db.execute(query + " ORDER BY id DESC LIMIT 51").fetchall()
            else:
                rows = db.execute(query + " WHERE id < ? ORDER BY id DESC LIMIT 51", (before,)).fetchall()
        return {"images": [dict(row) for row in rows[:50]], "next_before": rows[49]["id"] if len(rows) > 50 else None}

    @router.get("/images/{image_id}", dependencies=[Depends(require_login)])
    def get_camera_image(image_id: int):
        with closing(connect()) as db:
            row = db.execute("SELECT jpeg FROM camera_images WHERE id = ?", (image_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Image not found")
        return Response(row["jpeg"], media_type="image/jpeg", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })

    @router.delete("/images", status_code=204, dependencies=[Depends(require_login)])
    def delete_camera_images():
        with closing(connect()) as db, db:
            db.execute("DELETE FROM camera_images")

    return router
