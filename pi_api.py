"""Task API for a single Raspberry Pi deployment."""

import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from pi_protocol import SignedTask, TaskResult, load_public_key

router = APIRouter(prefix="/tasks")
bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
DEFAULT_DB = Path(__file__).resolve().parent / "pi-tasks.sqlite3"


def authenticate(role: str, credentials: HTTPAuthorizationCredentials | None) -> None:
    admin = os.getenv("PI_ADMIN_TOKEN", "")
    device = os.getenv("PI_DEVICE_TOKEN", "")
    if min(len(admin), len(device)) < 32 or admin == device:
        raise HTTPException(503, "Task API tokens are not configured", headers={"Cache-Control": "no-store"})
    expected = admin if role == "admin" else device
    if credentials is None or not secrets.compare_digest(
        credentials.credentials.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(401, "Invalid bearer token", headers={
            "WWW-Authenticate": "Bearer", "Cache-Control": "no-store",
        })


def require_admin(credentials: Credentials) -> None:
    authenticate("admin", credentials)


def require_device(credentials: Credentials) -> None:
    authenticate("device", credentials)


@contextmanager
def database():
    connection = sqlite3.connect(os.getenv("PI_TASK_DB", str(DEFAULT_DB)), timeout=10)
    try:
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    envelope TEXT NOT NULL,
                    result TEXT,
                    reported_at REAL
                )
            """)
            yield connection
    finally:
        connection.close()


def device_id() -> str:
    value = os.getenv("PI_DEVICE_ID")
    if not value:
        raise HTTPException(503, "PI_DEVICE_ID is not configured")
    return value


@router.post("", status_code=201, dependencies=[Depends(require_admin)])
def register_task(envelope: SignedTask, response: Response):
    response.headers["Cache-Control"] = "no-store"
    task = envelope.task
    if task.device_id != device_id():
        raise HTTPException(422, "Unknown device")
    try:
        public_key = load_public_key(os.environ["PI_PUBLIC_KEY"])
    except (OSError, KeyError, ValueError):
        raise HTTPException(503, "Ed25519 public key is not configured") from None
    try:
        envelope.verify(public_key)
    except InvalidSignature:
        raise HTTPException(422, "Invalid task signature") from None
    expires_at = task.expires_at.timestamp()
    if not 0 < expires_at - time.time() <= 900:
        raise HTTPException(422, "Expiry must be within the next 15 minutes")
    with database() as db:
        inserted = db.execute(
            """INSERT INTO tasks (task_id, device_id, expires_at, envelope)
               VALUES (?, ?, ?, ?) ON CONFLICT(task_id) DO NOTHING""",
            (str(task.task_id), task.device_id, expires_at, envelope.model_dump_json()),
        )
        if inserted.rowcount == 0:
            raise HTTPException(409, "Task ID already exists")
    return {"task_id": task.task_id}


@router.get("/next", response_model=SignedTask, dependencies=[Depends(require_device)])
def next_task(response: Response):
    headers = {"Cache-Control": "no-store"}
    with database() as db:
        row = db.execute(
            """SELECT envelope FROM tasks
               WHERE device_id = ? AND result IS NULL AND expires_at > ?
               ORDER BY rowid LIMIT 1""",
            (device_id(), time.time()),
        ).fetchone()
    if row is None:
        return Response(status_code=204, headers=headers)
    response.headers.update(headers)
    return SignedTask.model_validate_json(row[0])


@router.post("/{task_id}/result", status_code=204, dependencies=[Depends(require_device)])
def report_result(task_id: UUID, result: TaskResult):
    with database() as db:
        params = (str(task_id), device_id())
        updated = db.execute(
            """UPDATE tasks SET result = ?, reported_at = ?
               WHERE task_id = ? AND device_id = ? AND result IS NULL""",
            (result.model_dump_json(), time.time(), *params),
        )
        if updated.rowcount == 0:
            row = db.execute(
                "SELECT result FROM tasks WHERE task_id = ? AND device_id = ?", params
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Task not found")
            if TaskResult.model_validate_json(row[0]) != result:
                raise HTTPException(409, "A different result already exists")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("", dependencies=[Depends(require_admin)])
def list_tasks(response: Response, before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None):
    response.headers["Cache-Control"] = "no-store"
    with database() as db:
        rows = db.execute(
            """SELECT rowid, envelope, expires_at, result, reported_at FROM tasks
               WHERE device_id = ? AND (? IS NULL OR rowid < ?)
               ORDER BY rowid DESC LIMIT 51""",
            (device_id(), before, before),
        ).fetchall()
    now = time.time()
    tasks = []
    for _, envelope, expiry, raw, reported_at in rows[:50]:
        result = TaskResult.model_validate_json(raw) if raw else None
        status = result.status if result else ("expired" if expiry <= now else "pending")
        tasks.append({
            "task": SignedTask.model_validate_json(envelope).task,
            "status": status,
            "result": result,
            "reported_at": reported_at,
        })
    return {"tasks": tasks, "next_before": rows[49][0] if len(rows) > 50 else None}


@router.get("/ui", include_in_schema=False)
def task_dashboard():
    return FileResponse(Path(__file__).with_name("pi_tasks.html"), headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'"
        ),
    })


@router.get("/ui.js", include_in_schema=False)
def task_dashboard_script():
    return FileResponse(Path(__file__).with_name("pi_tasks.js"), media_type="text/javascript")


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
