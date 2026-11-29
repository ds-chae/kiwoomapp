"""Poll and execute signed tasks on a Raspberry Pi."""

import logging
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import psutil
import requests
from cryptography.exceptions import InvalidSignature
from pydantic import ValidationError

from pi_protocol import SignedTask, Task, TaskResult, load_public_key

logger = logging.getLogger("pi-client")
LOG_DIR = Path("/tmp")
LOG_NAME = re.compile(r"pi[0-9]{8}\.log")
LOG_RETENTION_SECONDS = 48 * 60 * 60


class RequestLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        path = LOG_DIR / datetime.fromtimestamp(record.created).strftime("pi%Y%m%d.log")
        try:
            with os.fdopen(os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
            ), "w", encoding="utf-8") as output:
                info = os.fstat(output.fileno())
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1:
                    output.write(self.format(record) + "\n")
        except OSError:
            self.handleError(record)


def prune_request_logs() -> None:
    cutoff = time.time() - LOG_RETENTION_SECONDS
    for path in LOG_DIR.iterdir():
        if not LOG_NAME.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_mtime <= cutoff:
                path.unlink()
        except OSError as exc:
            logger.debug("Could not clean up %s (%s)", path.name, type(exc).__name__)


def get_system_status(task: Task) -> TaskResult:
    return TaskResult(status="succeeded", metrics={
        "cpu_percent": psutil.cpu_percent(interval=0.1),
        "memory_percent": psutil.virtual_memory().percent,
        "disk_percent": psutil.disk_usage("/").percent,
    })


def restart_app(task: Task) -> TaskResult:
    subprocess.run(
        ["/usr/bin/systemctl", "--no-ask-password", "restart", "kiwoomapp.service"],
        check=True, timeout=45, capture_output=True,
    )
    return TaskResult(status="succeeded")


def sync_config(task: Task) -> TaskResult:
    config_path = Path(os.environ["PI_CONFIG_PATH"])
    if not config_path.is_absolute():
        raise ValueError("PI_CONFIG_PATH must be absolute")
    assert task.config is not None
    fd, temporary_path = tempfile.mkstemp(prefix=".pi-config-", dir=config_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(task.config.model_dump_json(indent=2) + "\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, config_path)
        directory = os.open(config_path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary_path).unlink(missing_ok=True)
    return TaskResult(status="succeeded")


OPERATIONS = {
    "get_system_status": get_system_status,
    "restart_app": restart_app,
    "sync_config": sync_config,
}


def execute_once(db: sqlite3.Connection, envelope: SignedTask) -> None:
    task = envelope.task
    task_id = str(task.task_id)
    with db:
        inserted = db.execute(
            "INSERT INTO seen (task_id) VALUES (?) ON CONFLICT(task_id) DO NOTHING",
            (task_id,),
        )
    if inserted.rowcount == 0:
        return
    if task.expires_at <= datetime.now(timezone.utc):
        result = TaskResult(status="failed", message="Task expired before execution")
    else:
        try:
            result = OPERATIONS[task.operation](task)
        except (OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
            logger.warning("Task %s failed (%s)", task_id, type(exc).__name__)
            result = TaskResult(status="failed", message=type(exc).__name__)
    with db:
        db.execute("UPDATE seen SET result = ? WHERE task_id = ?", (result.model_dump_json(), task_id))


def flush_results(db: sqlite3.Connection, session: requests.Session, base_url: str) -> None:
    for task_id, result in db.execute(
        "SELECT task_id, result FROM seen WHERE reported = 0 AND result IS NOT NULL ORDER BY rowid LIMIT 20"
    ).fetchall():
        with session.post(
            f"{base_url}/tasks/{task_id}/result", data=result,
            headers={"Content-Type": "application/json"}, timeout=(3, 5), allow_redirects=False,
        ) as response:
            logger.info("POST /tasks/%s/result HTTP %s", task_id, response.status_code)
            if response.status_code in (404, 409):
                logger.error("Server rejected result for %s (HTTP %s)", task_id, response.status_code)
                report_state = -1
            elif response.status_code == 204:
                report_state = 1
            else:
                raise requests.RequestException(f"Result upload returned HTTP {response.status_code}")
        with db:
            db.execute("UPDATE seen SET reported = ? WHERE task_id = ?", (report_state, task_id))


def poll(db: sqlite3.Connection, session: requests.Session, base_url: str, device_id: str, public_key) -> None:
    with session.get(f"{base_url}/tasks/next", timeout=(3, 5), allow_redirects=False) as response:
        logger.info("GET /tasks/next HTTP %s", response.status_code)
        if response.status_code == 204:
            return
        if response.status_code != 200:
            raise requests.RequestException(f"Task poll returned HTTP {response.status_code}")
        envelope = SignedTask.model_validate_json(response.content)
    envelope.verify(public_key)
    task = envelope.task
    now = datetime.now(timezone.utc)
    if task.device_id != device_id or not 0 < (task.expires_at - now).total_seconds() <= 900:
        logger.warning("Rejected task %s due to device or expiry", task.task_id)
        return
    execute_once(db, envelope)


def main() -> None:
    import fcntl

    os.umask(0o077)
    request_log = RequestLogHandler()
    request_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.setLevel(logging.INFO)
    logger.addHandler(request_log)
    logging.basicConfig(level=logging.WARNING)
    base_url = os.environ["PI_SERVER_URL"].rstrip("/")
    url = urlsplit(base_url)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("PI_SERVER_URL must be an HTTPS base URL without credentials")
    public_key = load_public_key(os.environ["PI_PUBLIC_KEY"])
    device_id = os.environ["PI_DEVICE_ID"]
    state_path = Path(os.environ["PI_STATE_DB"]).resolve()
    with state_path.with_suffix(state_path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(state_path)) as db, requests.Session() as session:
            session.trust_env = False
            session.verify = os.getenv("PI_CA_BUNDLE") or True
            session.headers["Authorization"] = "Bearer " + os.environ["PI_DEVICE_TOKEN"]
            with db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS seen (
                        task_id TEXT PRIMARY KEY,
                        result TEXT,
                        reported INTEGER NOT NULL DEFAULT 0
                    )
                """)
                interrupted = TaskResult(status="interrupted", message="Client stopped during task processing")
                db.execute("UPDATE seen SET result = ? WHERE result IS NULL", (interrupted.model_dump_json(),))
            next_cleanup = 0.0
            while True:
                started = time.monotonic()
                if started >= next_cleanup:
                    prune_request_logs()
                    next_cleanup = started + 60
                try:
                    flush_results(db, session, base_url)
                    poll(db, session, base_url, device_id, public_key)
                    flush_results(db, session, base_url)
                except (requests.RequestException, InvalidSignature, ValidationError) as exc:
                    logger.warning("Polling cycle rejected or unavailable (%s)", type(exc).__name__)
                time.sleep(max(0, 2 - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
