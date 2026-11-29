"""Create a signed task on the administrator's workstation."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
from getpass import getpass
from pathlib import Path
from typing import get_args
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from pi_protocol import AppConfig, Operation, SignedTask, Task


def sign_task(task: Task, key_path: Path, password: bytes | None) -> SignedTask:
    key = load_pem_private_key(key_path.read_bytes(), password=password)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("An Ed25519 private key is required")
    signature = base64.b64encode(key.sign(task.canonical_bytes())).decode("ascii")
    return SignedTask(task=task, signature=signature)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--device", required=True)
    parser.add_argument("--ttl", type=int, default=300, choices=range(1, 901), metavar="1-900")
    parser.add_argument("--config", type=Path)
    parser.add_argument("operation", choices=get_args(Operation))
    args = parser.parse_args()
    if (args.operation == "sync_config") != (args.config is not None):
        parser.error("--config is required only for sync_config")
    password = getpass("Ed25519 private key password (Enter if unencrypted): ")
    task = Task(
        task_id=uuid4(), device_id=args.device, operation=args.operation,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=args.ttl),
        config=AppConfig.model_validate_json(args.config.read_bytes()) if args.config else None,
    )
    print(sign_task(task, args.key, password.encode() if password else None).model_dump_json())


if __name__ == "__main__":
    main()
