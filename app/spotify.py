"""Spotify: conectar la cuenta (OAuth con código, en el servidor) y apuntar cada 15 min las últimas canciones.

Comprobado en la documentación oficial (10-12-2026, nivel «Personal»):
  · /me/player/recently-played: como mucho 50, con played_at; sin pódcasts y sin «cuánto se escuchó» → se usa la
    duración de la canción. Cada 15 min sobra: 50 canciones son más de 15 min de música.
  · Solo pueden usar la app de Spotify su dueño (con Premium) y 5 personas más, añadidas a mano en el Dashboard
    (User Management). Al resto, la API les responde 403.
  · Desde febrero de 2026 no hay «varias canciones/artistas a la vez», ni géneros, ni popularidad. Playlists:
    POST /me/playlists y /playlists/{id}/items.
  · No hay API para pedir la descarga de datos («Descargar tus datos»): se pide a mano y se sube el ZIP.
"""
from __future__ import annotations

import base64
import os
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()
PUBLIC_URL = os.getenv("REBOBINA_PUBLIC_URL", "http://localhost:8080").rstrip("/")
REDIRECT = f"{PUBLIC_URL}/api/spotify/callback"
SCOPES = "user-read-recently-played playlist-modify-private"
API = "https://api.spotify.com/v1"
POLL_SECONDS = 15 * 60


class SpotifyError(Exception):
    """Mensaje para enseñar tal cual al usuario."""


def ready() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET)


def login_url(state: str) -> str:
    return "https://accounts.spotify.com/authorize?" + urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "scope": SCOPES, "redirect_uri": REDIRECT, "state": state})


def new_state() -> str:
    return secrets.token_urlsafe(24)


def _token(body: dict[str, str]) -> dict[str, Any]:
    basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    r = httpx.post("https://accounts.spotify.com/api/token", data=body, timeout=20,
                   headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"})
    if r.status_code != 200:
        raise SpotifyError("Spotify no ha aceptado la conexión. Vuelve a pulsar «Conectar Spotify».")
    return r.json()


def exchange(code: str) -> dict[str, Any]:
    return _token({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT})


def refresh(refresh_token: str) -> dict[str, Any]:
    return _token({"grant_type": "refresh_token", "refresh_token": refresh_token})


def call(acc: dict, method: str, path: str, **kw) -> Any:
    """Llama a la API con el token de la cuenta (lo renueva si caduca). Devuelve el JSON o None (204)."""
    if acc["expires"] < time.time() + 60:
        t = refresh(acc["refresh"])
        acc.update(access=t["access_token"], expires=int(time.time()) + int(t.get("expires_in", 3600)),
                   refresh=t.get("refresh_token") or acc["refresh"], changed=True)
    r = httpx.request(method, f"{API}{path}", headers={"Authorization": f"Bearer {acc['access']}"}, timeout=20, **kw)
    if r.status_code == 403:
        raise SpotifyError("Spotify no deja usar la app a esta cuenta: el admin tiene que añadir tu correo de Spotify "
                           "en developer.spotify.com › tu app › User Management (como mucho 5 personas).")
    if r.status_code == 429:
        raise SpotifyError("Spotify pide esperar un poco (demasiadas peticiones). Se reintenta solo.")
    if r.status_code >= 400:
        raise SpotifyError(f"Spotify ha respondido {r.status_code}. Prueba en un rato.")
    return r.json() if r.content else None


def recently_played(acc: dict, after_ms: int) -> list[dict]:
    """Las canciones escuchadas después de «after_ms» (como mucho 50 por llamada; se pide hasta vaciar)."""
    out: list[dict] = []
    for _ in range(10):
        params = {"limit": 50, **({"after": after_ms} if after_ms else {})}   # sin cursor: las 50 últimas
        data = call(acc, "GET", "/me/player/recently-played", params=params) or {}
        items = [i for i in data.get("items") or [] if (i.get("track") or {}).get("type") == "track"]
        if not items:
            break
        out += items
        nxt = int((data.get("cursors") or {}).get("after") or 0)
        if not after_ms or len(items) < 50 or nxt <= after_ms:
            break
        after_ms = nxt
    return out


def find(acc: dict, kind: str, name: str, artist: str = "") -> dict | None:
    """Busca una canción («track») o un artista («artist»); el primer resultado o None."""
    q = f'{kind}:"{name}"' + (f' artist:"{artist}"' if artist and kind == "track" else "")
    data = call(acc, "GET", "/search", params={"q": q, "type": kind, "limit": 1}) or {}
    items = (data.get(kind + "s") or {}).get("items") or []
    return items[0] if items else None


def image(obj: dict) -> str | None:
    """La imagen de unos 300 px (Spotify las da de mayor a menor: 640, 300, 64)."""
    imgs = obj.get("images") or (obj.get("album") or {}).get("images") or []
    return (imgs[1] if len(imgs) > 1 else imgs[0])["url"] if imgs else None
