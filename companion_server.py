"""Opt-in, private-LAN HTTPS companion for the KITT Local desktop process."""
from __future__ import annotations

import base64
import datetime as dt
import hmac
import http.server
import ipaddress
import io
import json
import plistlib
import secrets
import socket
import ssl
import tempfile
import threading
import uuid
import wave
from pathlib import Path

import numpy as np
import soundfile as sf
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

APP_DIR = Path(__file__).resolve().parent
COMPANION_DIR = APP_DIR / "companion"
TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")
HTTPS_PORT = 8765
PROFILE_PORT = 8764


def is_private_peer(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_private or (ip.version == 4 and ip in TAILSCALE_RANGE)


def local_ipv4_addresses() -> list[str]:
    import psutil
    found = set()
    for records in psutil.net_if_addrs().values():
        for item in records:
            if item.family != socket.AF_INET:
                continue
            try:
                ip = ipaddress.ip_address(item.address)
                if not ip.is_loopback and (ip.is_private or ip in TAILSCALE_RANGE):
                    found.add(str(ip))
            except ValueError:
                continue
    return sorted(found)


def lan_ipv4() -> str:
    # UDP connect selects the local route but sends no packet.
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        address = sock.getsockname()[0]
    finally:
        sock.close()
    if not ipaddress.ip_address(address).is_private:
        raise RuntimeError("No private Wi-Fi/Ethernet address is available.")
    return address


def prepare_tls(tls_dir: Path, addresses: list[str]) -> tuple[ssl.SSLContext, Path, Path, Path, str]:
    """Create a private local CA once and an IP-specific server cert each launch."""
    tls_dir.mkdir(parents=True, exist_ok=True)
    ca_key_path = tls_dir / "phone-ca-key.dpapi"
    ca_pem_path = tls_dir / "phone-ca.pem"
    ca_der_path = tls_dir / "phone-ca.cer"
    profile_path = tls_dir / "phone-ca.mobileconfig"
    from kitt_local import _dpapi
    try:
        ca_key = serialization.load_pem_private_key(_dpapi(ca_key_path.read_bytes(), False), password=None)
        ca_cert = x509.load_pem_x509_certificate(ca_pem_path.read_bytes())
    except (FileNotFoundError, ValueError):
        ca_key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.timezone.utc)
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KITT Local Phone Companion CA")])
        ca_cert = (
            x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
            .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1825))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=False, key_cert_sign=True,
                                         key_agreement=False, content_commitment=False, data_encipherment=False,
                                         encipher_only=None, decipher_only=None, crl_sign=True), critical=True)
            .sign(ca_key, hashes.SHA256())
        )
        ca_key_raw = ca_key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        ca_key_path.write_bytes(_dpapi(ca_key_raw, True))
        ca_pem_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    ca_der_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.DER))
    ca_uuid = str(uuid.uuid4()).upper()
    profile_uuid = str(uuid.uuid4()).upper()
    profile = {
        "PayloadContent": [{"PayloadType": "com.apple.security.root", "PayloadVersion": 1,
            "PayloadIdentifier": "local.kitt.phone.root", "PayloadUUID": ca_uuid,
            "PayloadDisplayName": "KITT Local Phone Certificate", "PayloadDescription": "Trust KITT Local on the private LAN.",
            "PayloadOrganization": "KITT Local", "PayloadCertificateFileName": "KITT Local Phone CA.cer",
            "PayloadContent": ca_der_path.read_bytes()}],
        "PayloadDisplayName": "KITT Local Phone Trust", "PayloadIdentifier": "local.kitt.phone.profile",
        "PayloadOrganization": "KITT Local", "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration", "PayloadUUID": profile_uuid, "PayloadVersion": 1,
    }
    profile_path.write_bytes(plistlib.dumps(profile, fmt=plistlib.FMT_XML, sort_keys=False))

    server_key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    san = [x509.IPAddress(ipaddress.ip_address(address)) for address in addresses]
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KITT Local Companion")])
    server_cert = (
        x509.CertificateBuilder().subject_name(server_name).issuer_name(ca_cert.subject)
        .public_key(server_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    cert_path = tls_dir / "phone-server.pem"
    server_key_raw = server_key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(serialization.Encoding.PEM))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    temp_key = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".pem", delete=False) as handle:
            temp_key = Path(handle.name)
            handle.write(server_key_raw)
        context.load_cert_chain(str(cert_path), str(temp_key))
    finally:
        if temp_key:
            temp_key.unlink(missing_ok=True)
    fingerprint = ca_cert.fingerprint(hashes.SHA256()).hex(":").upper()
    return context, ca_pem_path, ca_der_path, profile_path, fingerprint


def pcm_to_wav(pcm: bytes) -> bytes:
    target = io.BytesIO()
    with wave.open(target, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(pcm)
    return target.getvalue()


class CompanionServer:
    def __init__(self, app, tls_dir: Path | None = None, https_port: int = HTTPS_PORT, profile_port: int = PROFILE_PORT,
                 *, local_only: bool = False, local_code: str = ""):
        self.app = app
        self.tls_dir = tls_dir or (APP_DIR / ".phone_tls")
        self.https_port = https_port
        self.profile_port = profile_port
        self.pin = secrets.token_urlsafe(12)
        self.local_only = local_only
        self.local_code = local_code
        self.server = None
        self.cert_server = None
        self.threads = []
        self.url = ""
        self.cert_url = ""
        self.vpn_url = None
        self.vpn_cert_url = None
        self.ca_pem_path = None
        self.ca_profile_path = None
        self.ca_fingerprint = ""

    def start(self) -> tuple[str, str]:
        ip = "127.0.0.1" if self.local_only else lan_ipv4()
        addresses = ["127.0.0.1"]
        if not self.local_only:
            addresses.extend(local_ipv4_addresses())
            if ip not in addresses:
                addresses.append(ip)
        tls, self.ca_pem_path, _, self.ca_profile_path, self.ca_fingerprint = prepare_tls(self.tls_dir, addresses)
        vpn_ip = next((addr for addr in addresses if ipaddress.ip_address(addr) in TAILSCALE_RANGE), None)
        self.vpn_url = f"https://{vpn_ip}:{self.https_port}/" if vpn_ip else None
        self.vpn_cert_url = f"http://{vpn_ip}:{self.profile_port}/kitt-local-profile.mobileconfig" if vpn_ip else None
        owner = self

        class BaseHandler(http.server.BaseHTTPRequestHandler):
            server_version = "KITTLocalCompanion"

            def log_message(self, _format, *args):
                # Avoid logging transcripts, reply text, access codes, and headers.
                return

            def send_data(self, status: int, data: bytes, content_type: str):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; media-src 'self' blob: data:")
                self.end_headers()
                self.wfile.write(data)

            def authorized(self) -> bool:
                try:
                    if not is_private_peer(self.client_address[0]):
                        self.send_error(403)
                        return False
                except ValueError:
                    self.send_error(403)
                    return False
                authorization = self.headers.get("Authorization", "").encode("latin-1")
                if self.client_address[0] == "127.0.0.1" and owner.local_code:
                    if hmac.compare_digest(authorization, ("Bearer " + owner.local_code).encode("ascii")):
                        return True
                if not owner.local_only and hmac.compare_digest(authorization, ("Bearer " + owner.pin).encode("ascii")):
                    return True
                self.send_error(401, "Enter the one-session code shown by KITT Local")
                return False

        class CertificateHandler(BaseHandler):
            def do_GET(self):
                try:
                    if not is_private_peer(self.client_address[0]):
                        self.send_error(403)
                        return
                except ValueError:
                    self.send_error(403)
                    return
                if self.path != "/kitt-local-profile.mobileconfig":
                    self.send_error(404)
                    return
                self.send_data(200, owner.ca_profile_path.read_bytes(), "application/x-apple-aspen-config")

        class SecureHandler(BaseHandler):
            def do_GET(self):
                if self.path == "/manifest.webmanifest":
                    manifest = {"name": "KITT Local", "short_name": "KITT", "start_url": "/",
                                "display": "standalone", "background_color": "#071018", "theme_color": "#071018"}
                    self.send_data(200, json.dumps(manifest).encode("utf-8"), "application/manifest+json")
                    return
                if self.path == "/api/health":
                    if not self.authorized():
                        return
                    model_ok = False
                    try:
                        import requests
                        from kitt_local import _local_model_name, read_settings
                        tags = requests.get("http://127.0.0.1:11434/api/tags", timeout=(1, 2)).json().get("models", [])
                        installed = {m.get("name", "").removesuffix(":latest") for m in tags}
                        model_ok = _local_model_name(read_settings()["chat_model"]) in installed
                    except Exception:
                        pass
                    content = {"reachable": True, "chat_ready": model_ok,
                               "serious_mode": bool(owner.app.settings.get("serious_mode", False))}
                    self.send_data(200, json.dumps(content).encode("utf-8"), "application/json")
                    return
                if self.path not in ("/", "/index.html"):
                    self.send_error(404)
                    return
                try:
                    page = (COMPANION_DIR / "index.html").read_bytes()
                except OSError:
                    self.send_error(503, "Phone companion page is missing")
                    return
                self.send_data(200, page, "text/html; charset=utf-8")

            def do_POST(self):
                if self.path not in ("/api/chat", "/api/transcribe", "/api/mode"):
                    self.send_error(404)
                    return
                if not self.authorized():
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length < 1 or length > 1_500_000:
                        self.send_error(413)
                        return
                    body = self.rfile.read(length)
                    if self.path == "/api/mode":
                        payload = json.loads(body)
                        mode = bool(payload.get("serious_mode", False))
                        owner.app.set_serious_mode(mode)
                        self.send_data(200, json.dumps({"serious_mode": mode}).encode("utf-8"), "application/json")
                        return
                    if self.path == "/api/transcribe":
                        if self.headers.get_content_type() != "audio/wav":
                            self.send_error(415, "Send a WAV recording")
                            return
                        samples, rate = sf.read(io.BytesIO(body), dtype="float32", always_2d=True)
                        if len(samples) / max(rate, 1) > 20:
                            self.send_error(413, "Phone recording exceeds the 20-second limit")
                            return
                        mono = samples.mean(axis=1)
                        if rate != 16000 and len(mono):
                            out_len = max(1, round(len(mono) * 16000 / rate))
                            mono = np.interp(np.linspace(0, len(mono) - 1, out_len), np.arange(len(mono)), mono).astype(np.float32)
                        transcript = owner.app.transcribe_phone_samples(mono)
                        response = json.dumps({"transcript": transcript}, ensure_ascii=False).encode("utf-8")
                        self.send_data(200, response, "application/json; charset=utf-8")
                        return

                    payload = json.loads(body)
                    text = str(payload.get("text", "")).strip()
                    if not text or len(text) > 2000:
                        self.send_error(400, "Enter a message up to 2,000 characters")
                        return
                    answer = owner.app.answer_text(text, allow_camera=False, serious_mode=payload.get("serious_mode"))
                    owner.app.worker_queue.put(("phone_turn", (text, answer)))
                    response = {"reply": answer, "audio": None, "speech_error": None}
                    if payload.get("speak", True):
                        try:
                            response["audio"] = base64.b64encode(pcm_to_wav(owner.app.phone_speech_audio(answer))).decode("ascii")
                        except Exception as exc:
                            response["speech_error"] = str(exc) if exc.__class__.__name__ == "LocalError" else "KITT's reply is ready as text; phone speech is unavailable."
                    self.send_data(200, json.dumps(response, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                except (ValueError, json.JSONDecodeError):
                    self.send_error(400, "Invalid request")
                except Exception:
                    self.send_error(503, "KITT Local could not answer this request")

        try:
            bind_address = "127.0.0.1" if self.local_only else "0.0.0.0"
            self.cert_server = http.server.ThreadingHTTPServer((bind_address, self.profile_port), CertificateHandler)
            self.server = http.server.ThreadingHTTPServer((bind_address, self.https_port), SecureHandler)
            self.server.daemon_threads = True
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        except Exception:
            # Keep a failed second bind from leaving the plain profile server behind.
            for server in (self.server, self.cert_server):
                if server:
                    server.server_close()
            self.server = self.cert_server = None
            raise
        cert_port = self.cert_server.server_address[1]
        secure_port = self.server.server_address[1]
        self.url = f"https://{ip}:{secure_port}/"
        self.cert_url = f"http://{ip}:{cert_port}/kitt-local-profile.mobileconfig"
        for server, name in ((self.cert_server, "KITT-cert-link"), (self.server, "KITT-phone-link")):
            thread = threading.Thread(target=server.serve_forever, name=name, daemon=True)
            thread.start()
            self.threads.append(thread)
        return self.url, self.pin

    def stop(self):
        for server in (self.server, self.cert_server):
            if server:
                server.shutdown()
                server.server_close()
        self.server = self.cert_server = None
        for thread in self.threads:
            if thread.is_alive():
                thread.join(timeout=2)
        self.threads.clear()
