"""Pair the installed Com-link client with this Windows user's KITT Local."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

import requests

from kitt_local import APP_DIR, _dpapi

CLIENT_EXE = APP_DIR.parent / "Com-link" / "dist" / "Com-link.exe"
PAIR_FILE = APP_DIR / ".phone_tls" / "com-link.dpapi"


def saved_local_code() -> str:
    try:
        code = _dpapi(PAIR_FILE.read_bytes(), False).decode("ascii")
        return code if len(code) == 43 and all(c.isalnum() or c in "_-" for c in code) else ""
    except Exception:
        return ""


def new_local_code() -> str:
    return saved_local_code() or secrets.token_urlsafe(32)


def _replace_bytes(path: Path, data: bytes) -> None:
    pending = path.with_suffix(path.suffix + ".new")
    try:
        pending.write_bytes(data)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def pair_local_client(server) -> None:
    if not CLIENT_EXE.is_file():
        raise FileNotFoundError("Com-link.exe is missing from Com-link\\dist.")
    base = f"https://127.0.0.1:{server.server.server_address[1]}/"
    ca_file = str(server.ca_pem_path)
    with requests.Session() as connection:
        connection.trust_env = False
        response = connection.get(base + "api/health", verify=ca_file, timeout=(2, 4), allow_redirects=False,
                                  headers={"Authorization": "Bearer " + server.local_code})
        response.raise_for_status()
        if not response.json().get("reachable"):
            raise RuntimeError("The local KITT connection could not be verified.")

    client_dir = Path(os.environ["APPDATA"]) / "Com-link"
    client_dir.mkdir(parents=True, exist_ok=True)
    config_file = client_dir / "client.json"
    try:
        old_config = json.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old_config = {}
    config = {
        "home_url": base,
        "profile_url": f"http://127.0.0.1:{server.cert_server.server_address[1]}/kitt-local-profile.mobileconfig",
        "fingerprint": server.ca_fingerprint,
        "ca_file": ca_file,
        "mic_index": old_config.get("mic_index"),
        "speaker_index": old_config.get("speaker_index"),
    }
    protected_code = _dpapi(server.local_code.encode("ascii"), True)
    _replace_bytes(PAIR_FILE, protected_code)
    _replace_bytes(client_dir / "session.dpapi", protected_code)
    _replace_bytes(config_file, json.dumps(config, indent=2).encode("utf-8"))
