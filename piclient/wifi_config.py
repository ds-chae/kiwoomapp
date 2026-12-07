#!/usr/bin/python3
"""Register a WPA-PSK network for wlan0 without changing the live connection."""

import fcntl
import hashlib
import os
import re
import shutil
import string
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

NETPLAN_DIR = Path("/etc/netplan")
PROFILE_NAME = "99-pi-message-wifi.yaml"
COMMAND = re.compile(r"wifi:'((?:[^'\\]|\\['\\])*)','((?:[^'\\]|\\['\\])*)'")


def parse_command(text):
    match = COMMAND.fullmatch(text)
    if not match:
        raise ValueError
    ssid, password = (re.sub(r"\\(['\\])", r"\1", field) for field in match.groups())
    ssid_bytes = ssid.encode("utf-8")
    if not 1 <= len(ssid_bytes) <= 32 or not ssid.isprintable() or '"' in ssid:
        raise ValueError
    if len(password) == 64 and all(char in string.hexdigits for char in password):
        return ssid, password.lower()
    if not 8 <= len(password) <= 63 or any(not " " <= char <= "~" for char in password):
        raise ValueError
    psk = hashlib.pbkdf2_hmac("sha1", password.encode("ascii"), ssid_bytes, 4096, 32)
    return ssid, psk.hex()


def register(ssid, psk, config_dir=NETPLAN_DIR):
    target = config_dir / PROFILE_NAME
    profiles = {}
    if target.exists():
        current = yaml.safe_load(target.read_text(encoding="utf-8"))
        profiles = current["network"]["wifis"]["wlan0"]["access-points"]
    profiles[ssid] = {"password": psk}
    content = yaml.safe_dump(
        {"network": {"version": 2, "wifis": {"wlan0": {"access-points": profiles}}}},
        allow_unicode=True, default_flow_style=False,
    )

    with tempfile.TemporaryDirectory(prefix="pi-netplan-") as directory:
        root = Path(directory)
        configs = {}
        for source in (Path("/lib/netplan"), config_dir, Path("/run/netplan")):
            destination = root / ("etc/netplan" if source == config_dir else str(source).lstrip("/"))
            destination.mkdir(parents=True, exist_ok=True)
            for file in source.glob("*.yaml"):
                if file.name != PROFILE_NAME:
                    shutil.copyfile(str(file), str(destination / file.name))
                    configs[file.name] = file
        for file in configs.values():
            data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
            access_points = data.get("network", {}).get("wifis", {}).get("wlan0", {}).get("access-points", {})
            if ssid in access_points:
                raise ValueError("SSID is already configured outside the managed profile")
        staged = root / "etc/netplan" / PROFILE_NAME
        staged.write_text(content, encoding="utf-8")
        subprocess.run(
            ["/usr/sbin/netplan", "generate", "--root-dir", str(root)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, check=True,
        )
        generated = (root / "run/netplan/wpa-wlan0.conf").read_text(encoding="utf-8")
        if '  ssid="{}"\n  key_mgmt=WPA-PSK\n  psk={}\n'.format(ssid, psk) not in generated:
            raise ValueError("Generated profile did not match the request")

    with tempfile.NamedTemporaryFile(dir=str(config_dir), prefix=".pi-message-wifi-",
                                     mode="w", encoding="utf-8", delete=False) as candidate:
        try:
            candidate.write(content)
            candidate.flush()
            os.fsync(candidate.fileno())
            os.replace(candidate.name, str(target))
        finally:
            if os.path.exists(candidate.name):
                os.unlink(candidate.name)


def main():
    if len(sys.argv) != 1:
        return 2
    try:
        ssid, psk = parse_command(sys.stdin.buffer.read(512).decode("utf-8"))
    except ValueError:
        return 2
    try:
        with open("/run/pi-message-wifi.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            register(ssid, psk)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, yaml.YAMLError):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
