"""One-time Spotify for Developers OAuth 2.0 (PKCE) authorization for PhoneBox Lyrics Bridge.

Usage:
  python scripts/setup_spotify_auth.py

In your Spotify Developer Dashboard (https://developer.spotify.com/dashboard),
open your app -> Settings -> Redirect URIs and add:
  http://127.0.0.1:8889/callback
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

REDIRECT_URI = "http://127.0.0.1:8889/callback"
SCOPES = "user-read-playback-state user-read-currently-playing user-modify-playback-state"
AUTH_PATH = Path(os.environ.get("APPDATA", "")) / "PhoneBox" / "spotify_auth.json"


def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode("ascii").rstrip("=")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def main() -> None:
    print("=== PhoneBox + Spotify for Developers Setup ===\n")
    print(f"Asegúrate de agregar esta Redirect URI en tu app de Spotify Developer Dashboard:")
    print(f"  {REDIRECT_URI}\n")

    client_id = input("Pega tu Spotify Client ID: ").strip()
    if not client_id:
        print("Client ID vacío. Abortando.")
        sys.exit(1)
    client_secret = input("Pega tu Client Secret (opcional, Enter para usar PKCE sin secret): ").strip()

    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}
    done = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            result["code"] = (qs.get("code") or [""])[0]
            result["state"] = (qs.get("state") or [""])[0]
            result["error"] = (qs.get("error") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if result["code"]:
                html = "<html><body style='font-family:sans-serif;background:#111;color:#fff;text-align:center;padding:60px'><h2>&#10004; Spotify conectado a PhoneBox</h2><p>Ya puedes cerrar esta pestaña.</p></body></html>"
            else:
                html = f"<html><body style='font-family:sans-serif;background:#111;color:#f87171;text-align:center;padding:60px'><h2>Error: {result['error']}</h2></body></html>"
            self.wfile.write(html.encode("utf-8"))
            done.set()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 8889), CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    auth_url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(params)
    print("\nAbriendo navegador para autorizar Spotify...")
    print(f"Si no se abre automáticamente, entra a:\n{auth_url}\n")
    webbrowser.open(auth_url)

    if not done.wait(timeout=180):
        server.shutdown()
        print("Tiempo agotado esperando autorización.")
        sys.exit(1)

    server.shutdown()
    if result.get("error"):
        print("Spotify devolvió error:", result["error"])
        sys.exit(1)
    if result.get("state") != state or not result.get("code"):
        print("Estado o código inválido.")
        sys.exit(1)

    token_form = {
        "grant_type": "authorization_code",
        "code": result["code"],
        "redirect_uri": REDIRECT_URI,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    if client_secret:
        token_form["client_secret"] = client_secret

    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=urllib.parse.urlencode(token_form).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            tok = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print("Error al intercambiar token:", e.code, e.read().decode("utf-8", "replace"))
        sys.exit(1)

    # Fetch user display name for confirmation
    display_name = "Spotify User"
    try:
        me_req = urllib.request.Request(
            "https://api.spotify.com/v1/me",
            headers={"Authorization": f"Bearer {tok['access_token']}"},
        )
        with urllib.request.urlopen(me_req, timeout=10) as mr:
            me = json.loads(mr.read().decode("utf-8"))
            display_name = me.get("display_name") or me.get("id") or display_name
    except Exception:
        pass

    AUTH_PATH.parent.mkdir(parents=True, exist_ok=True)
    saved = {
        "client_id": client_id,
        "client_secret": client_secret,
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "expires_at": time.time() + int(tok.get("expires_in", 3600)),
        "user_display_name": display_name,
    }
    AUTH_PATH.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    print(f"\nListo! Conectado como: {display_name}")
    print(f"Credenciales guardadas en: {AUTH_PATH}")
    print("PhoneBox Lyrics Bridge las detectará automáticamente en el siguiente segundo.")


if __name__ == "__main__":
    main()
