"""Shared task schema and Ed25519 wire format."""

import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID

from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing_extensions import Self

Operation = Literal["get_system_status", "restart_app", "sync_config"]


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    sample_interval_seconds: int = Field(ge=1, le=3600)


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    device_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    expires_at: datetime
    operation: Operation
    config: AppConfig | None = None

    @model_validator(mode="after")
    def validate_task(self) -> Self:
        if self.expires_at.utcoffset() is None:
            raise ValueError("expires_at requires a timezone")
        if (self.operation == "sync_config") != (self.config is not None):
            raise ValueError("config is required only for sync_config")
        return self

    def canonical_bytes(self) -> bytes:
        fields = self.model_dump(mode="json")
        fields["expires_at"] = self.expires_at.astimezone(timezone.utc).isoformat()
        return b"kiwoom-pi-task-v1\n" + json.dumps(
            fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")


class SignedTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: Task
    signature: str = Field(pattern=r"^[A-Za-z0-9+/]{86}==$")

    def verify(self, key: Ed25519PublicKey) -> None:
        key.verify(base64.b64decode(self.signature, validate=True), self.task.canonical_bytes())


class TaskResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    status: Literal["succeeded", "failed", "interrupted"]
    metrics: dict[str, float] = Field(default_factory=dict, max_length=8)
    message: str = Field(default="", max_length=240)


def load_public_key(path: str) -> Ed25519PublicKey:
    key = load_pem_public_key(Path(path).read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("An Ed25519 public key is required")
    return key
