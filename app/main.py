"""
Rebobina: tu resumen musical del año con lo que escuchas en Jellyfin, Spotify (o ListenBrainz) y sin conexión.

De dónde salen las escuchas (probado contra Jellyfin 12.4; ver docs/fuentes.md):
  · Registro de actividad de Jellyfin (/System/ActivityLog/Entries): cada vez que una app empieza («AudioPlayback») y
    termina («AudioPlaybackStopped») una canción. Da la hora exacta y cuánto se escuchó de verdad. Jellyfin lo guarda
    30 días (ActivityLogRetentionDays); la 1.ª vez se lee entero y luego cada REBOBINA_POLL_MINUTES con 6 h de solape.
  · Contador de reproducciones (UserData.PlayCount / LastPlayedDate): sube al EMPEZAR cada canción y también cuando una
    app sube después lo escuchado SIN CONEXIÓN (/UserPlayedItems?datePlayed=…). Esto último no deja rastro en el
    registro de actividad, así que: escuchas sin conexión = lo que ha subido el contador − los inicios del registro.
  · Importar (cada usuario, desde la web): historial de Spotify (el ZIP tal cual) u otra app. El navegador lee el archivo
    y manda lo justo.
  · Spotify en directo (spotify.py): quien conecta su cuenta, cada 15 min se apuntan sus últimas canciones. Cuando sube
    el archivo de Spotify, el archivo manda (trae cuánto se escuchó de verdad) y se quita lo «en directo» que cubre.

Carátulas y fotos: de Jellyfin (/Items/{id}/Images/Primary) y, si no, de Spotify; se guardan en /data/art.

Datos compactos: canciones en su tabla (texto una sola vez) y cada escucha son 6 enteros (≈25 bytes en disco).
ts = segundos Unix (UTC); 0 = escucha de Jellyfin de antes de instalar la app, sin fecha conocida.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import unicodedata
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from functools import lru_cache
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from . import auth, spotify

DATA_DIR = os.getenv("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "rebobina.db")
JELLYFIN_URL = os.getenv("JELLYFIN_URL", "").rstrip("/")
JELLYFIN_API_KEY = os.getenv("JELLYFIN_API_KEY", "").strip()
POLL_MINUTES = max(1, int(os.getenv("REBOBINA_POLL_MINUTES", "10") or 10))
NOTIFY_URL = os.getenv("NOTIFY_URL", "").rstrip("/")   # opcional: un servicio de avisos compatible
INTERNAL_TOKEN = os.getenv("SERVICES_INTERNAL_TOKEN", "").strip()
TZ = ZoneInfo(os.getenv("TZ", "Europe/Madrid") or "Europe/Madrid")
SRC = {"jellyfin": 0, "spotify": 1, "offline": 2}
LIVE = 3                     # Spotify en directo (cuenta conectada); se enseña como «spotify»
SRC_NAME = {**{v: k for k, v in SRC.items()}, LIVE: "spotify"}
ART_DIR = os.path.join(DATA_DIR, "art")
SOURCES = {"jellyfin": "Jellyfin", "spotify": "Spotify", "offline": "Sin conexión (importado)"}
MAX_IMPORT = 5000            # filas por petición (el navegador manda el archivo en trozos)
MIN_MS = 30_000              # como Spotify: menos de 30 s es un salto, no una escucha
OVERLAP = 6 * 3600           # se relee el registro con 6 h de solape: una canción en pausa aún puede terminar
NEAR = 120                   # s: una LastPlayedDate tan cerca de un inicio del registro es esa misma escucha
EVENT = "music.wrapped"      # id del aviso anual en el servicio de avisos (NOTIFY_URL)
DEFAULT_DAY = "12-01"

app = FastAPI(title="rebobina", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def no_store(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("Cache-Control", "no-store")     # las carátulas ponen su propia caché
    return resp

status: dict[str, Any] = {"last_sync": None, "error": None, "running": False, "added": 0}
_sync_lock = threading.Lock()


# ------------------------------------------------------------------------------------------------ base de datos ---
@contextmanager
def db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init_db() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with db() as c:
        # Primera versión (texto en cada fila): se guarda aparte para pasar lo importado; lo de Jellyfin se relee
        if "source" in [r[1] for r in c.execute("PRAGMA table_info(plays)")]:
            c.executescript("ALTER TABLE plays RENAME TO plays_v1; DROP TABLE IF EXISTS jf_users; DROP TABLE IF EXISTS jf_counts;")
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
          wrap_day TEXT NOT NULL DEFAULT '12-01', notified_year INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS tracks (id INTEGER PRIMARY KEY, track TEXT NOT NULL, artist TEXT NOT NULL,
          album TEXT NOT NULL, UNIQUE (track, artist, album));
        CREATE TABLE IF NOT EXISTS plays (user_id INTEGER NOT NULL, ts INTEGER NOT NULL, src INTEGER NOT NULL,
          track_id INTEGER NOT NULL, n INTEGER NOT NULL, ms INTEGER NOT NULL,
          PRIMARY KEY (user_id, ts, src, track_id)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS jf_users (jf_id TEXT PRIMARY KEY, jf_name TEXT NOT NULL, user_id INTEGER NOT NULL,
          synced INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS jf_counts (jf_id TEXT NOT NULL, item_id TEXT NOT NULL, play_count INTEGER NOT NULL,
          PRIMARY KEY (jf_id, item_id)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS artists (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, jf_id TEXT, sp_id TEXT,
          sp_art TEXT);
        CREATE TABLE IF NOT EXISTS sp_accounts (user_id INTEGER PRIMARY KEY, sp_user TEXT NOT NULL, sp_name TEXT NOT NULL,
          refresh TEXT NOT NULL, access TEXT NOT NULL, expires INTEGER NOT NULL, connected_at INTEGER NOT NULL,
          after_ms INTEGER NOT NULL DEFAULT 0, last_poll INTEGER NOT NULL DEFAULT 0, error TEXT);
        CREATE TABLE IF NOT EXISTS lb_accounts (user_id INTEGER PRIMARY KEY, lb_user TEXT NOT NULL,
          after INTEGER NOT NULL DEFAULT 0, connected_at INTEGER NOT NULL, last_poll INTEGER NOT NULL DEFAULT 0, error TEXT);
        CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS steam_accounts (user_id INTEGER PRIMARY KEY, steamid TEXT NOT NULL, api_key TEXT NOT NULL,
          persona TEXT, connected_at INTEGER NOT NULL, last_poll INTEGER NOT NULL DEFAULT 0, error TEXT);
        CREATE TABLE IF NOT EXISTS steam (user_id INTEGER NOT NULL, day TEXT NOT NULL, appid INTEGER NOT NULL,
          name TEXT NOT NULL, minutes INTEGER NOT NULL, PRIMARY KEY (user_id, appid, day)) WITHOUT ROWID;
        """)
        for z in (zonas, lugares, pc, youtube):
            z.init(c)
        ucols = [r[1] for r in c.execute("PRAGMA table_info(users)")]
        for col in ("pw TEXT", "admin INTEGER NOT NULL DEFAULT 0"):
            if col.split()[0] not in ucols:
                c.execute(f"ALTER TABLE users ADD COLUMN {col}")
        have = [r[1] for r in c.execute("PRAGMA table_info(tracks)")]
        for col in ("jf_item TEXT", "jf_album TEXT", "sp_id TEXT", "sp_art TEXT", "year INTEGER", "genre TEXT"):
            if col.split()[0] not in have:
                c.execute(f"ALTER TABLE tracks ADD COLUMN {col}")
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='plays_v1'").fetchone():
            for r in c.execute("SELECT * FROM plays_v1 WHERE source!='jellyfin' AND ts IS NOT NULL").fetchall():
                ts = int(datetime.strptime(r["ts"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp())
                add_play(c, user_id(c, r["user"]), ts, SRC[r["source"]], track_id(c, r["track"], r["artist"], r["album"]),
                         r["n"], r["ms"] * r["n"])
            c.execute("DROP TABLE plays_v1")
        if not kv_get(c, "art_v2") and os.path.isdir(ART_DIR):
            # Una vez: los artistas sin foto ahora usan la carátula de un disco; se vuelven a buscar ya
            for f in os.listdir(ART_DIR):
                if f.endswith(".none"):
                    os.remove(os.path.join(ART_DIR, f))
        kv_set(c, "art_v2", "1")
        if not kv_get(c, "steam_v2"):
            # Una vez: lo leído de madrugada se apuntaba al día nuevo y era de la víspera. El primer apunte no se mueve.
            for uid, first in c.execute("SELECT user_id, MIN(day) FROM steam GROUP BY user_id").fetchall():
                for r in c.execute("SELECT * FROM steam WHERE user_id=? AND day>date(?, '+1 day') ORDER BY day", (uid, first)).fetchall():
                    c.execute("DELETE FROM steam WHERE user_id=? AND appid=? AND day=?", (uid, r["appid"], r["day"]))
                    c.execute("INSERT OR REPLACE INTO steam VALUES (?,?,?,?,?)",
                              (uid, str(date.fromisoformat(r["day"]) - timedelta(days=1)), r["appid"], r["name"], r["minutes"]))
        kv_set(c, "steam_v2", "1")


def user_id(c: sqlite3.Connection, name: str) -> int:
    c.execute("INSERT OR IGNORE INTO users (name) VALUES (?)", (name,))
    return c.execute("SELECT id FROM users WHERE name=?", (name,)).fetchone()[0]


def track_id(c: sqlite3.Connection, track: str, artist: str, album: str) -> int:
    key = (track[:300] or "?", artist[:300], album[:300])
    c.execute("INSERT OR IGNORE INTO tracks (track, artist, album) VALUES (?,?,?)", key)
    return c.execute("SELECT id FROM tracks WHERE track=? AND artist=? AND album=?", key).fetchone()[0]


def artist_id(c: sqlite3.Connection, name: str) -> int | None:
    if not name:
        return None
    c.execute("INSERT OR IGNORE INTO artists (name) VALUES (?)", (name[:300],))
    return c.execute("SELECT id FROM artists WHERE name=?", (name[:300],)).fetchone()[0]


def kv_get(c: sqlite3.Connection, k: str) -> str | None:
    r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def kv_set(c: sqlite3.Connection, k: str, v: str) -> None:
    c.execute("INSERT INTO kv (k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def to_epoch(value: Any) -> int | None:
    """Fecha ISO (con Z, con zona, sin zona = UTC, con 7 decimales como Jellyfin) o epoch (s o ms) → segundos Unix."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
            v = float(value)
            ts = v / 1000 if v > 1e11 else v
        else:
            s = re.sub(r"(\.\d{6})\d+", r"\1", str(value).strip().replace("Z", "+00:00"))
            dt = datetime.fromisoformat(s)
            ts = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return int(ts) if 946684800 <= ts <= 4102444800 else None      # 2000 … 2100


def local(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, TZ)


def year_bounds(year: int) -> tuple[int, int]:
    return int(datetime(year, 1, 1, tzinfo=TZ).timestamp()), int(datetime(year + 1, 1, 1, tzinfo=TZ).timestamp())


# ----------------------------------------------------------------------------------------------------- Jellyfin ---
def jf_get(path: str, **params) -> Any:
    # Jellyfin 12 ya no acepta «X-Emby-Token»: solo la cabecera Authorization (vale también en 10.x)
    r = httpx.get(f"{JELLYFIN_URL}{path}", params=params, timeout=60,
                  headers={"Authorization": f'MediaBrowser Token="{JELLYFIN_API_KEY}"'})
    r.raise_for_status()
    return r.json()


def jf_req(method: str, path: str, **kw) -> httpx.Response:
    r = httpx.request(method, f"{JELLYFIN_URL}{path}", timeout=60, **kw,
                      headers={"Authorization": f'MediaBrowser Token="{JELLYFIN_API_KEY}"'})
    r.raise_for_status()
    return r


def jf_find(kind: str, name: str, artist: str = "") -> dict | None:
    """Busca en la biblioteca de Jellyfin una canción («Audio») o un artista («MusicArtist») por su nombre."""
    if not JELLYFIN_API_KEY or not name:
        return None
    path = "/Artists" if kind == "MusicArtist" else "/Items"
    extra = {} if kind == "MusicArtist" else {"IncludeItemTypes": "Audio", "Recursive": "true"}
    items = jf_get(path, searchTerm=name[:100], Limit=20, **extra).get("Items") or []
    low = lambda v: (v or "").casefold().strip()  # noqa: E731
    same = [i for i in items if low(i.get("Name")) == low(name)]
    if artist and kind == "Audio":
        same = [i for i in same if low(artist) in [low(a) for a in i.get("Artists") or []]] or same[:0]
    return same[0] if same else None


def jf_played_items(jf_id: str) -> list[dict]:
    """Todas las canciones que el usuario ha empezado alguna vez, con su contador (de 1000 en 1000)."""
    out, start = [], 0
    while True:
        page = jf_get("/Items", userId=jf_id, Recursive="true", IncludeItemTypes="Audio", Filters="IsPlayed",
                      EnableUserData="true", EnableImages="false", Fields="Genres", StartIndex=start, Limit=1000)
        items = page.get("Items") or []
        out += items
        start += len(items)
        if not items or start >= (page.get("TotalRecordCount") or 0):
            return out


def jf_activity(since: int) -> list[dict]:
    """Inicios y finales de canciones del registro de actividad desde «since», de más antiguo a más nuevo."""
    out, start = {}, 0
    when = {"minDate": datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")} if since > 0 else {}
    while True:
        page = jf_get("/System/ActivityLog/Entries", hasUserId="true", startIndex=start, limit=1000, **when)
        items = page.get("Items") or []
        # por Id: si Jellyfin apunta algo mientras se pagina, las páginas se desplazan y una entrada saldría dos veces
        out |= {e.get("Id"): e for e in items if e.get("Type") in ("AudioPlayback", "AudioPlaybackStopped") and e.get("ItemId")}
        start += len(items)
        if not items or start >= (page.get("TotalRecordCount") or 0):
            break
    for e in out.values():
        e["t"] = to_epoch(e.get("Date")) or 0
    return sorted(out.values(), key=lambda e: e["t"])


def pair_activity(events: list[dict], now: int) -> list[tuple[str, str, int, int | None, bool]]:
    """Una escucha por cada canción que suena: (usuario, canción, hora, segundos, ¿hubo «empieza»?).

    Cada app avisa a su manera (✅ visto en el registro real con Amcfy y Jellyfin Web):
      · «empieza» y «termina» → hora del inicio y lo que sonó de verdad.
      · solo «termina» (Amcfy a veces solo manda el progreso, y Jellyfin no apunta el inicio ni sube el contador) →
        hora del final; lo que sonó = el rato desde el aviso anterior de esa persona (como mucho, la canción entera).
      · «termina» repetido (llega dos veces) → una sola escucha.
    Toda canción que empieza cuenta, aunque se salte. segundos: -1 = no se sabe (entera) · None = aún suena.
    """
    by_user: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        by_user[e["UserId"].replace("-", "")].append(e)
    out = []
    for uid, evs in by_user.items():
        playing: dict[str, int] = {}          # canción → hora a la que empezó
        ended: dict[str, int] = {}            # canción → hora a la que terminó su última escucha
        prev = None
        for e in evs:
            item, t = e["ItemId"].replace("-", ""), e["t"]
            if e["Type"] == "AudioPlayback":
                for other, t0 in list(playing.items()):    # empieza otra: la que sonaba ha terminado
                    out.append((uid, other, t0, t - t0 if other != item else -1, True))
                    ended[other] = t
                    del playing[other]
                playing[item] = t
            elif item in playing:
                t0 = playing.pop(item)
                out.append((uid, item, t0, t - t0, True))
                ended[item] = t
            elif t - ended.get(item, -10**12) > 90:
                out.append((uid, item, t, t - prev if prev is not None else -1, False))
                ended[item] = t
            prev = t
        for item, t0 in playing.items():
            out.append((uid, item, t0, -1 if now - t0 > OVERLAP else None, True))
    return out


def add_play(c: sqlite3.Connection, uid: int, ts: int, src: int, tid: int, n: int, ms: int, add: bool = False) -> int:
    """Guarda n escuchas. add=True suma si ya estaba (contador); si no, se ignora el repetido (registro, importar)."""
    conflict = "DO UPDATE SET n = n + excluded.n, ms = ms + excluded.ms" if add else "DO NOTHING"
    cur = c.execute(f"INSERT INTO plays (user_id, ts, src, track_id, n, ms) VALUES (?,?,?,?,?,?) "
                    f"ON CONFLICT(user_id, ts, src, track_id) {conflict}", (uid, ts, src, tid, n, ms))
    return cur.rowcount


def sync_jellyfin() -> dict[str, Any]:
    if not (JELLYFIN_URL and JELLYFIN_API_KEY):
        status["error"] = "Jellyfin sin configurar: ponlo en Admin › Ajustes"
        return status
    if not _sync_lock.acquire(blocking=False):
        return status
    status["running"] = True
    try:
        added = _sync()
        status.update(last_sync=local(int(time.time())).strftime("%Y-%m-%d %H:%M"), error=None, added=added)
        if added:
            print(f"[rebobina] Jellyfin: {added} escuchas nuevas", flush=True)
    except Exception as exc:  # noqa: BLE001
        status["error"] = (f"No se ha podido leer Jellyfin ({type(exc).__name__}). ¿Está encendido y la clave de API "
                           "(JELLYFIN_API_KEY) es de un administrador?")
        print(f"[rebobina] error leyendo Jellyfin: {exc!r}", flush=True)
    finally:
        status["running"] = False
        _sync_lock.release()
    return status


def _sync() -> int:
    t_counts = int(time.time())
    users = jf_get("/Users")
    libs = {str(u["Id"]).replace("-", ""): (str(u.get("Name") or ""), jf_played_items(str(u["Id"]))) for u in users}
    with db() as c:
        prev = int(kv_get(c, "last_counts") or 0)
        reread = not kv_get(c, "log_v2")   # una vez: la versión anterior no contaba los «solo termina» (Amcfy) ni los saltos
    events = jf_activity(prev - OVERLAP if prev and not reread else 0)   # la 1.ª vez, todo lo que Jellyfin guarde
    status["log_entries"] = jf_get("/System/ActivityLog/Entries", limit=0).get("TotalRecordCount") or 0  # para el admin
    plays = pair_activity(events, int(time.time()))
    added = 0
    with db() as c:
        for jf_id, (name, items) in libs.items():
            c.execute("INSERT INTO jf_users (jf_id, jf_name, user_id) VALUES (?,?,?) ON CONFLICT(jf_id) DO UPDATE "
                      "SET jf_name=excluded.jf_name", (jf_id, name, user_id(c, name.lower())))
            uid, synced = c.execute("SELECT user_id, synced FROM jf_users WHERE jf_id=?", (jf_id,)).fetchone()
            first = not synced
            info = {str(it["Id"]).replace("-", ""): it for it in items}
            # Canciones que sonaron sin subir el contador (solo «termina», p. ej. Amcfy): se piden aparte
            missing = sorted({p[1] for p in plays if p[0] == jf_id and p[1] not in info})
            for i in range(0, len(missing), 100):
                for it in jf_get("/Items", userId=jf_id, Ids=",".join(missing[i:i + 100]), EnableUserData="true",
                                 EnableImages="false", Fields="Genres").get("Items") or []:
                    info[str(it["Id"]).replace("-", "")] = it
            mine = [p for p in plays if p[0] == jf_id and p[1] in info]
            starts: dict[str, list[int]] = defaultdict(list)
            seen: dict[str, list[int]] = defaultdict(list)   # todas, también las de solo «termina» (cambian LastPlayedDate)
            for _, item, t0, secs, started in mine:
                seen[item].append(t0)
                if started:
                    starts[item].append(t0)       # solo los «empieza» suben el contador de Jellyfin
                it = info[item]
                full = int((it.get("RunTimeTicks") or 0) // 10_000)
                if secs is None:
                    continue
                ms = full if secs < 0 else min(secs * 1000, full or secs * 1000)
                added += add_play(c, uid, t0, 0, track_of(c, it), 1, ms)
            old = {r[0]: r[1] for r in c.execute("SELECT item_id, play_count FROM jf_counts WHERE jf_id=?", (jf_id,))}
            for item, it in info.items():
                ud = it.get("UserData") or {}
                pc = int(ud.get("PlayCount") or 0)
                window = [s for s in starts.get(item, []) if first or prev < s <= t_counts]
                extra = pc - old.get(item, 0) - len(window)       # subidas sin registro = sin conexión
                if extra > 0:
                    full = int((it.get("RunTimeTicks") or 0) // 10_000)
                    last = to_epoch(ud.get("LastPlayedDate"))
                    dated = last and not any(abs(last - s) < NEAR for s in seen.get(item, []))
                    tid = track_of(c, it)
                    if dated:
                        # Si suben varias de golpe, todas toman la fecha de la última
                        n_dated = 1 if first else extra
                        added += add_play(c, uid, last, 0, tid, n_dated, n_dated * full, add=True) and n_dated
                        extra -= n_dated
                    if extra > 0:
                        added += add_play(c, uid, 0 if first else t_counts, 0, tid, extra, extra * full, add=True) and extra
                c.execute("INSERT INTO jf_counts (jf_id, item_id, play_count) VALUES (?,?,?) ON CONFLICT(jf_id, item_id) "
                          "DO UPDATE SET play_count=excluded.play_count", (jf_id, item, pc))
            c.execute("UPDATE jf_users SET synced=1 WHERE jf_id=?", (jf_id,))
        kv_set(c, "last_counts", str(t_counts))
        kv_set(c, "log_v2", "1")
    return added


def track_of(c: sqlite3.Connection, it: dict) -> int:
    """La canción de un ítem de Jellyfin, apuntando de paso su carátula, año, género y la foto del artista."""
    artist = (it.get("Artists") or [None])[0] or it.get("AlbumArtist") or ""
    tid = track_id(c, it.get("Name") or "?", artist, it.get("Album") or "")
    c.execute("UPDATE tracks SET jf_item=?, jf_album=COALESCE(?, jf_album), year=COALESCE(?, year), genre=COALESCE(?, genre) "
              "WHERE id=?", (it.get("Id"), it.get("AlbumId") or it.get("Id"), it.get("ProductionYear") or None,
                             (it.get("Genres") or [None])[0], tid))
    aid, art = artist_id(c, artist), (it.get("ArtistItems") or [{}])[0].get("Id")
    if aid and art:
        c.execute("UPDATE artists SET jf_id=? WHERE id=?", (art, aid))
    return tid


# ---------------------------------------------------------------------------------------------- aviso anual ---
def notify_call(method: str, path: str, **kw) -> Any:
    if not INTERNAL_TOKEN or not NOTIFY_URL:
        return None
    try:
        r = httpx.request(method, f"{NOTIFY_URL}{path}", headers={"X-Internal-Token": INTERNAL_TOKEN}, timeout=15, **kw)
        return r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


def wrap_year(today: datetime) -> int:
    """En diciembre se avisa del año en curso; si alguien elige enero (o cualquier otro mes), del año anterior."""
    return today.year if today.month == 12 else today.year - 1


def notify_tick(now: datetime | None = None) -> list[str]:
    """Una vez por minuto: avisa a quien hoy es su día del resumen, a la hora que eligió, una vez por año."""
    now = now or datetime.now(TZ)
    # El día y la hora los guarda el servicio de avisos: solo vuelven los de hoy a esta hora
    wanted = (notify_call("GET", "/internal/scheduled", params={"event": EVENT, "time": now.strftime("%H:%M"),
                                                                "date": now.strftime("%m-%d")}) or {}).get("users") or []
    sent = []
    year = wrap_year(now)
    for name in wanted:
        with db() as c:
            uid = user_id(c, name)
            done = c.execute("SELECT notified_year FROM users WHERE id=?", (uid,)).fetchone()[0]
            if done >= year:
                continue
            c.execute("UPDATE users SET notified_year=? WHERE id=?", (year, uid))
        w = summary(name, year)
        if not w["plays"]:
            continue
        top = w["top_artists"][0]["artist"] if w["top_artists"] else "—"
        song = w["top_tracks"][0] if w["top_tracks"] else None
        body = (f"{fmt_n(w['minutes'])} minutos y {fmt_n(w['plays'])} escuchas. Tu artista: {top}."
                + (f" Tu canción: {song['track']} ({song['plays']} veces)." if song else "")
                + " Entra para ver tus historias y compartirlas.")
        notify_call("POST", "/internal/notify", json={"event": EVENT, "title": f"🎧 Tu {year} en música ya está aquí",
                                                       "body": body, "url": urlsplit(spotify.PUBLIC_URL).path.rstrip("/") + "/", "users": [name]})
        sent.append(name)
    return sent


def fmt_n(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def loops() -> None:
    last_sync = last_sp = last_lb = 0.0
    while True:
        if time.time() - last_sync >= POLL_MINUTES * 60:
            last_sync = time.time()
            sync_jellyfin()
        if spotify.ready() and time.time() - last_sp >= spotify.POLL_SECONDS:
            last_sp = time.time()
            poll_spotify()
        if time.time() - last_lb >= spotify.POLL_SECONDS:
            last_lb = time.time()
            poll_listenbrainz()
        poll_steam()
        zonas.tick()
        try:
            notify_tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[rebobina] aviso anual: {exc!r}", flush=True)
        try:
            dia.notify_tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[rebobina] aviso «hoy hace un año»: {exc!r}", flush=True)
        time.sleep(60 - time.time() % 60)


@app.on_event("startup")
def startup() -> None:
    init_db()
    apply_settings()
    if os.getenv("REBOBINA_POLL", "true") != "false":
        threading.Thread(target=loops, daemon=True).start()


# ---------------------------------------------------------------------------------------------------- identidad ---
def who(user: str | None, admin: str | None, as_user: str | None = None) -> str:
    if not user:
        raise HTTPException(401, "Inicia sesión")
    if as_user and as_user.lower() != user.lower():
        if admin != "true":
            raise HTTPException(403, "Solo un admin puede ver el resumen de otra persona")
        return as_user.lower()
    return user.lower()


def require_admin(user: str | None, admin: str | None) -> None:
    who(user, admin)
    if admin != "true":
        raise HTTPException(403, "Solo para admins")


# ------------------------------------------------------------------------------------------------------ resumen ---
def rows_for(name: str, year: str | int, source: str = "all") -> list[sqlite3.Row]:
    sql = ("SELECT p.ts, p.src, p.n, p.ms, p.track_id, t.track, t.artist, t.album, t.year, t.genre, "
           "t.jf_album IS NOT NULL AS jf, t.sp_art IS NOT NULL AS sp FROM plays p JOIN tracks t ON t.id = p.track_id "
           "JOIN users u ON u.id = p.user_id WHERE u.name=?")
    args: list[Any] = [name]
    if str(year) != "all":
        lo, hi = year_bounds(int(year))
        sql += " AND p.ts >= ? AND p.ts < ?"
        args += [lo, hi]
    if source == "spotify":
        sql += f" AND p.src IN ({SRC['spotify']}, {LIVE})"
    elif source != "all":
        sql += " AND p.src=?"
        args.append(SRC[source])
    with db() as c:
        return c.execute(sql + " ORDER BY p.ts", args).fetchall()


def art_of(jf: int, sp: int) -> str | None:
    return "jf" if jf else "sp" if sp else None


def listener(s: dict[str, Any], hours: Counter, top_share: float) -> dict[str, str]:
    """Tu «tipo de oyente»: la primera regla que se cumple, con el porqué."""
    n = sum(hours.values()) or 1
    night = sum(hours[h] for h in (23, 0, 1, 2, 3, 4)) / n
    morning = sum(hours[h] for h in (6, 7, 8, 9)) / n
    per_day = s["minutes"] / max(1, s["days_count"])
    new = s["discoveries"]["artists"] / max(1, s["artists_count"])
    top = s["top_artists"][0]["artist"] if s["top_artists"] else ""
    rules = [
        (top_share >= .25, "Fiel", "💛", f"El {round(top_share * 100)} % de tu tiempo fue para {top}."),
        (per_day >= 180, "Maratoniano", "🏃", f"Los días que escuchas, le das {round(per_day)} minutos de media."),
        (night >= .3, "Búho nocturno", "🦉", f"El {round(night * 100)} % de tus escuchas fueron entre las 23 y las 5."),
        (morning >= .3, "Madrugador", "🌅", f"El {round(morning * 100)} % de tus escuchas fueron entre las 6 y las 10."),
        (new >= .6 and s["artists_count"] >= 30, "Explorador", "🧭",
         f"{s['discoveries']['artists']} de tus {s['artists_count']} artistas eran nuevos para ti."),
        (s["artists_count"] >= 150, "Ecléctico", "🎛️", f"Has escuchado a {s['artists_count']} artistas distintos."),
    ]
    for ok, name, emoji, why in rules:
        if ok:
            return {"type": name, "emoji": emoji, "why": why}
    return {"type": "Melómano", "emoji": "🎧", "why": f"Música {s['days_count']} días del año, a tu ritmo."}


# Spotify y Jellyfin escriben distinto la misma canción («Shiver» / «Shiver - 2019 Remaster», «Daft Punk» /
# «Daft Punk, Pharrell Williams»): para contar se agrupa por una clave normalizada; lo guardado no cambia.
_FLUFF = re.compile(r"\s*[(\[][^)\]]*\b(remaster(ed)?|feat|ft|with|version|edit|mix|live|deluxe|edition|mono|stereo|bonus)\b[^)\]]*[)\]]"
                    r"|\s+-\s+[^-]*\b(remaster(ed)?|version|edit|mix|live|mono|stereo)\b.*$", re.I)
_SPLIT = re.compile(r"\s*(?:;|,|&|\bfeat\.?|\bft\.?|\bwith\b)\s*", re.I)
_VARIOUS = {"various artists", "varios artistas", "various", "va"}


@lru_cache(maxsize=100_000)
def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", _FLUFF.sub("", text or ""))
    return re.sub(r"[\W_]+", " ", "".join(ch for ch in t if not unicodedata.combining(ch)).casefold()).strip()


class Keys:
    """Claves para juntar variantes. El artista principal solo se separa («A, B» → A) si A también sale suelto en tus
    escuchas: así «Earth, Wind & Fire» sigue entero."""

    def __init__(self, rows: list) -> None:
        self.alone = {norm(a) for a in {r["artist"] for r in rows} if a and not _SPLIT.search(a)}
        self._a: dict[str, str] = {}

    def artist(self, a: str) -> str:
        if a not in self._a:
            first = norm(_SPLIT.split(a or "")[0])
            self._a[a] = first if first in self.alone or first in _VARIOUS else norm(a)
        return self._a[a]

    def track(self, r) -> tuple[str, str]:
        return norm(r["track"]) or r["track"], self.artist(r["artist"])

    def album(self, r) -> tuple[str, str]:
        a = self.artist(r["artist"])
        return norm(r["album"]) or r["album"], "" if a in _VARIOUS else a


def summary(name: str, year: str | int, source: str = "all", top: int = 10) -> dict[str, Any]:
    rows = rows_for(name, year, source)
    keys = Keys(rows)
    shown: dict[tuple, tuple[str, str]] = {}       # clave → cómo se enseña (la 1.ª variante con carátula de Jellyfin)
    album_tracks: dict[tuple, Counter] = defaultdict(Counter)
    tracks, tracks_ms, artists, artists_ms, albums = Counter(), Counter(), Counter(), Counter(), Counter()
    months, hours, days, by_source, genres, decades = Counter(), Counter(), Counter(), Counter(), Counter(), Counter()
    per_day_track: Counter = Counter()
    tid_of: dict[tuple, tuple] = {}
    total_n = total_ms = 0
    first = None
    per_track: dict[int, tuple] = {}
    for r in rows:
        n, ms = r["n"], r["ms"]
        total_n += n
        total_ms += ms
        by_source[SRC_NAME[r["src"]]] += ms
        if r["track_id"] not in per_track:      # las claves, una vez por canción (no por escucha)
            per_track[r["track_id"]] = (keys.track(r), ("artist", keys.artist(r["artist"])), ("album", *keys.album(r)))
        key, ak, bk = per_track[r["track_id"]]
        tracks[key] += n
        tracks_ms[key] += ms
        best = (r["track_id"], r["jf"], r["sp"])
        if key not in tid_of or (r["jf"], r["sp"], -len(r["track"])) > (*tid_of[key][1:], -len(shown[key][0])):
            tid_of[key] = best             # la versión con carátula (mejor de Jellyfin); si empatan, el nombre más limpio
            shown[key] = (r["track"], r["artist"])
        if r["artist"] and ak[1] not in _VARIOUS:    # «Various Artists» es un recopilatorio, no un artista
            artists[ak] += n
            artists_ms[ak] += ms
            if ak not in shown or norm(r["artist"]) == ak[1] and norm(shown[ak][0]) != ak[1]:
                shown[ak] = (r["artist"], "")                        # mejor el nombre suelto («Daft Punk»)
        if r["album"]:
            albums[bk] += n
            album_tracks[bk][best] += n
            shown.setdefault(bk, (r["album"], r["artist"]))
        if r["genre"]:
            genres[r["genre"]] += ms
        if r["year"]:
            decades[r["year"] // 10 * 10] += ms
        if r["ts"]:
            d = local(r["ts"])
            months[d.month] += ms
            hours[d.hour] += n
            day = d.strftime("%Y-%m-%d")
            days[day] += ms
            per_day_track[(day, key)] += n
            first = first or {"track": r["track"], "artist": r["artist"], "when": d.strftime("%Y-%m-%d %H:%M"),
                              "id": r["track_id"]}
    mins = lambda v: round(v / 60000)  # noqa: E731
    top_day = days.most_common(1)
    # El álbum, con la carátula de su canción más escuchada que tenga imagen (antes: la primera que salía)
    album_art = {k: max(v, key=lambda t: (t[1] or t[2], t[1], v[t]))[0:3] for k, v in album_tracks.items()}
    with db() as c:
        aids = {a: artist_id(c, shown[a][0]) for a, _ in artists_ms.most_common(top)}
        aart = {r[0]: art_of(r[1], r[2]) for r in c.execute(
            "SELECT id, jf_id IS NOT NULL, sp_art IS NOT NULL FROM artists WHERE id IN (%s)" % ",".join("?" * len(aids)),
            list(aids.values()))} if aids else {}
        # Descubrimientos: canciones y artistas que escuchaste por primera vez este año (mirando todos los años)
        disc_t = disc_a = 0
        new_artist = None
        if str(year) != "all":
            lo, hi = year_bounds(int(year))
            uid = user_id(c, name)
            disc_t = c.execute("SELECT COUNT(*) FROM (SELECT t.track, t.artist FROM plays p JOIN tracks t ON t.id=p.track_id "
                               "WHERE p.user_id=? AND p.ts>0 GROUP BY 1, 2 HAVING MIN(p.ts) >= ? AND MIN(p.ts) < ?)",
                               (uid, lo, hi)).fetchone()[0]
            fresh = {r[0] for r in c.execute("SELECT t.artist FROM plays p JOIN tracks t ON t.id=p.track_id WHERE p.user_id=? "
                                             "AND p.ts>0 AND t.artist!='' GROUP BY 1 HAVING MIN(p.ts) >= ? AND MIN(p.ts) < ?",
                                             (uid, lo, hi))}
            disc_a = len(fresh)
            fresh_keys = {("artist", keys.artist(a)) for a in fresh}
            best_new = next((a for a, _ in artists_ms.most_common() if a in fresh_keys), None)
            if best_new:
                new_artist = {"artist": shown[best_new][0], "minutes": mins(artists_ms[best_new]),
                              "id": artist_id(c, shown[best_new][0])}
    # Racha: días seguidos con música
    streak, run, prev, streak_end = 0, 0, None, None
    for day in sorted(days):
        d = datetime.strptime(day, "%Y-%m-%d").date()
        run = run + 1 if prev and (d - prev).days == 1 else 1
        if run > streak:
            streak, streak_end = run, d
        prev = d
    rep = per_day_track.most_common(1)
    out = {
        "minutes": mins(total_ms), "plays": total_n, "tracks_count": len(tracks), "artists_count": len(artists),
        "days_count": len(days),
        "top_tracks": [{"track": shown[k][0], "artist": shown[k][1], "plays": v, "minutes": mins(tracks_ms[k]),
                        "id": tid_of[k][0], "art": art_of(*tid_of[k][1:])} for k, v in tracks.most_common(top)],
        "top_artists": [{"artist": shown[k][0], "plays": artists[k], "minutes": mins(v), "id": aids[k], "art": aart.get(aids[k])}
                        for k, v in artists_ms.most_common(top)],
        "top_albums": [{"album": shown[k][0], "artist": shown[k][1], "plays": v, "id": album_art[k][0],
                        "art": art_of(*album_art[k][1:])} for k, v in albums.most_common(max(6, top))],
        "months": [mins(months[m]) for m in range(1, 13)],
        "hours": [hours[h] for h in range(24)],
        "calendar": {d: mins(v) for d, v in days.items()},
        "sources": {s: mins(v) for s, v in by_source.items()},
        "genres": [{"genre": g, "minutes": mins(v)} for g, v in genres.most_common(8)],
        "decades": [{"decade": d, "minutes": mins(v)} for d, v in sorted(decades.items())],
        "top_day": {"day": top_day[0][0], "minutes": mins(top_day[0][1])} if top_day else None,
        "first": first,
        "streak": {"days": streak, "to": streak_end.isoformat() if streak_end else None,
                   "from": (streak_end - timedelta(days=streak - 1)).isoformat() if streak_end else None},
        "repeat": {"track": shown[rep[0][0][1]][0], "artist": shown[rep[0][0][1]][1], "day": rep[0][0][0], "plays": rep[0][1],
                   "id": tid_of[rep[0][0][1]][0]} if rep and rep[0][1] > 1 else None,
        "discoveries": {"tracks": disc_t, "artists": disc_a, "top_new_artist": new_artist},
    }
    top_share = (artists_ms.most_common(1)[0][1] / total_ms) if artists_ms and total_ms else 0
    out["listener"] = listener(out, hours, top_share)
    return out


# -------------------------------------------------------------------------------------------------------- API ---
@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True}


@app.get("/api/me")
def me(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    user = who(x_auth_user, x_auth_admin)
    with db() as c:
        uid = user_id(c, user)
        years = sorted({local(r[0]).year for r in c.execute(
            "SELECT MIN(ts) FROM plays WHERE user_id=? AND ts>0 UNION SELECT MAX(ts) FROM plays WHERE user_id=? AND ts>0",
            (uid, uid)) if r[0]}, reverse=True)
        years = list(range(years[0], years[-1] - 1, -1)) if years else []
        linked = [r[0] for r in c.execute("SELECT jf_name FROM jf_users WHERE user_id=?", (uid,))]
        day = c.execute("SELECT wrap_day FROM users WHERE id=?", (uid,)).fetchone()[0]
        users = [r[0] for r in c.execute("SELECT DISTINCT u.name FROM users u JOIN plays p ON p.user_id=u.id ORDER BY 1")] \
            if x_auth_admin == "true" else []
        sp = sp_status(c, uid)
    prefs = notify_call("GET", f"/internal/prefs/{user}") or {}
    ev, mem = (next((e for e in prefs.get("events") or [] if e["id"] == k), None) for k in (EVENT, dia.EVENT))
    if ev and day != DEFAULT_DAY and ev.get("day") == DEFAULT_DAY:
        # Una vez: el día que se eligió aquí antes de guardarlo en el servicio de avisos pasa allí
        if notify_call("POST", f"/internal/prefs/{user}", json={"days": {EVENT: day}, "prefix": EVENT}):
            ev["day"] = day
            with db() as c:
                c.execute("UPDATE users SET wrap_day=? WHERE id=?", (DEFAULT_DAY, user_id(c, user)))
    return {"user": user, "admin": x_auth_admin == "true", "auth": "trusted" if auth.TRUSTED else "local", "years": [str(y) for y in years], "jellyfin_users": linked,
            "jellyfin_ready": bool(JELLYFIN_URL and JELLYFIN_API_KEY), "last_sync": status["last_sync"], "users": users,
            "poll_minutes": POLL_MINUTES, "spotify": sp, "zones": zonas.zones_for(user, x_auth_admin == "true"),
            "notice": {"day": (ev or {}).get("day") or DEFAULT_DAY, "time": (ev or {}).get("time") or "20:00", "enabled": bool(ev and ev["enabled"]),
                       "linked": bool(prefs.get("linked")), "available": ev is not None},
            "memory": {"time": (mem or {}).get("time") or "09:00", "enabled": bool(mem and mem["enabled"]), "linked": bool(prefs.get("linked")), "available": mem is not None}}


@app.post("/api/settings")
def settings(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
             x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    user = who(x_auth_user, x_auth_admin)
    day, hhmm = str(body.get("day") or DEFAULT_DAY), str(body.get("time") or "20:00")
    try:
        datetime.strptime(f"2024-{day}", "%Y-%m-%d")       # 2024: así vale también el 29 de febrero
    except ValueError:
        raise HTTPException(400, "Elige un día válido") from None
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hhmm):
        raise HTTPException(400, "Elige una hora válida")
    if notify_call("POST", f"/internal/prefs/{user}", json={"events": {EVENT: bool(body.get("enabled"))}, "times": {EVENT: hhmm},
                                                          "days": {EVENT: day}, "prefix": EVENT}) is None:
        raise HTTPException(503, "El bot de avisos no responde: no se ha guardado. Prueba en un rato.")
    return me(x_auth_user, x_auth_admin)


@app.get("/api/wrap")
def wrap(year: str = "all", source: str = "all", user: str | None = None, x_auth_user: str | None = Header(default=None),
         x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    target = who(x_auth_user, x_auth_admin, user)
    if year != "all" and not re.fullmatch(r"20\d\d", year):
        raise HTTPException(400, "El año no es válido")
    if source != "all" and source not in SRC:
        raise HTTPException(400, "Esa fuente no existe")
    with db() as c:
        undated = c.execute("SELECT COALESCE(SUM(n),0) FROM plays p JOIN users u ON u.id=p.user_id WHERE u.name=? AND ts=0",
                            (target,)).fetchone()[0]
    return {"user": target, "year": year, "source": source, "undated_plays": undated, **summary(target, year, source)}


@app.get("/api/top/{kind}")
def top_list(kind: str, year: str = "all", source: str = "all", user: str | None = None,
             x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """La lista entera («Ver todos») de canciones, artistas o álbumes, hasta 500."""
    target = who(x_auth_user, x_auth_admin, user)
    if kind not in ("tracks", "artists", "albums"):
        raise HTTPException(404, "No existe")
    if year != "all" and not re.fullmatch(r"20\d\d", year):
        raise HTTPException(400, "El año no es válido")
    if source != "all" and source not in SRC:
        raise HTTPException(400, "Esa fuente no existe")
    return {"items": summary(target, year, source, top=500)[f"top_{kind}"]}


@app.get("/api/recent")
def recent(user: str | None = None, x_auth_user: str | None = Header(default=None),
           x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    target = who(x_auth_user, x_auth_admin, user)
    with db() as c:
        uid = user_id(c, target)
        rows = c.execute("SELECT p.ts, p.src, p.n, p.track_id, t.track, t.artist, t.album FROM plays p JOIN tracks t "
                         "ON t.id=p.track_id WHERE p.user_id=? AND p.ts>0 ORDER BY p.ts DESC LIMIT 100", (uid,)).fetchall()
        imported = {SRC_NAME[r[0]]: r[1] for r in c.execute(
            "SELECT src, SUM(n) FROM plays WHERE user_id=? AND src IN (1, 2) GROUP BY src", (uid,))}
    return {"plays": [{"ts": local(r["ts"]).strftime("%Y-%m-%d %H:%M"), "source": SRC_NAME[r["src"]], "n": r["n"],
                       "id": r["track_id"],
                       "track": r["track"], "artist": r["artist"], "album": r["album"]} for r in rows],
            "imported": imported}


@app.get("/api/export")
def export(year: str = "all", x_auth_user: str | None = Header(default=None),
           x_auth_admin: str | None = Header(default=None)) -> list[dict[str, Any]]:
    """Tus escuchas en el formato del historial ampliado de Spotify: así Rebobina (u otra app) las lee tal cual."""
    target = who(x_auth_user, x_auth_admin)
    if year != "all" and not re.fullmatch(r"20\d\d", year):
        raise HTTPException(400, "El año no es válido")
    out = []
    for r in rows_for(target, year):
        if not r["ts"]:
            continue
        ts = datetime.fromtimestamp(r["ts"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for _ in range(r["n"]):
            out.append({"ts": ts, "ms_played": r["ms"] // r["n"], "master_metadata_track_name": r["track"],
                        "master_metadata_album_artist_name": r["artist"], "master_metadata_album_album_name": r["album"],
                        "platform": SRC_NAME[r["src"]]})
    return out


def clean_play(p: Any) -> tuple | None:
    if not isinstance(p, dict):
        return None
    track = str(p.get("track") or "").strip()
    ts = to_epoch(p.get("ts"))
    try:
        ms = int(p.get("ms") or 0)
    except (TypeError, ValueError):
        return None
    if not track or not ts or ms < MIN_MS or ms > 6 * 3600_000:
        return None
    uri = str(p.get("uri") or "")
    return (ts, ms, track, str(p.get("artist") or "").strip(), str(p.get("album") or "").strip(),
            uri[14:36] if uri.startswith("spotify:track:") else None)


@app.post("/api/import")
def import_plays(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
                 x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    user = who(x_auth_user, x_auth_admin)
    source, plays = body.get("source"), body.get("plays")
    if source not in ("spotify", "offline"):
        raise HTTPException(400, "Elige de dónde vienen las escuchas: Spotify u otra app")
    if not isinstance(plays, list) or not 0 < len(plays) <= MAX_IMPORT:
        raise HTTPException(400, f"Manda entre 1 y {MAX_IMPORT} escuchas por vez")
    rows = [r for r in map(clean_play, plays) if r]
    added = 0
    with db() as c:
        uid = user_id(c, user)
        for ts, ms, track, artist, album, sp_id in rows:
            tid = track_id(c, track, artist, album)
            if sp_id:
                c.execute("UPDATE tracks SET sp_id=? WHERE id=? AND sp_id IS NULL", (sp_id, tid))
            added += add_play(c, uid, ts, SRC[source], tid, 1, ms)
        if source == "spotify":
            # El archivo manda: trae cuánto se escuchó de verdad. Se quita lo «en directo» del periodo que cubre.
            c.execute("DELETE FROM plays WHERE user_id=? AND src=? AND ts <= (SELECT MAX(ts) FROM plays WHERE user_id=? "
                      "AND src=?)", (uid, LIVE, uid, SRC["spotify"]))
    return {"added": added, "repeated": len(rows) - added, "skipped": len(plays) - len(rows)}


@app.delete("/api/import/{source}")
def delete_imported(source: str, x_auth_user: str | None = Header(default=None),
                    x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    user = who(x_auth_user, x_auth_admin)
    if source not in ("spotify", "offline"):
        raise HTTPException(400, "Solo se puede borrar lo importado (Spotify u otra app)")
    with db() as c:
        n = c.execute("DELETE FROM plays WHERE user_id=? AND src=?", (user_id(c, user), SRC[source])).rowcount
        c.execute("DELETE FROM tracks WHERE id NOT IN (SELECT DISTINCT track_id FROM plays)")
        c.execute("DELETE FROM artists WHERE name NOT IN (SELECT DISTINCT artist FROM tracks)")
    return {"deleted": n}


@app.get("/api/admin/jellyfin")
def admin_jellyfin(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    require_admin(x_auth_user, x_auth_admin)
    with db() as c:
        users = [dict(r) for r in c.execute(
            "SELECT j.jf_id, j.jf_name, u.name AS owner FROM jf_users j JOIN users u ON u.id=j.user_id ORDER BY j.jf_name")]
        size = os.path.getsize(DB_PATH) + (os.path.getsize(DB_PATH + "-wal") if os.path.exists(DB_PATH + "-wal") else 0)
        plays = c.execute("SELECT COUNT(*), COALESCE(SUM(n),0) FROM plays").fetchone()
    return {"users": users, "status": status, "ready": bool(JELLYFIN_API_KEY), "poll_minutes": POLL_MINUTES,
            "db_kb": round(size / 1024), "rows": plays[0], "plays": plays[1]}


@app.post("/api/admin/jellyfin/{jf_id}")
def admin_owner(jf_id: str, body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
                x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Cambia a qué usuario del servidor van las escuchas de un usuario de Jellyfin (también las ya guardadas)."""
    require_admin(x_auth_user, x_auth_admin)
    owner = str(body.get("owner") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9._@-]{1,64}", owner):
        raise HTTPException(400, "Escribe un usuario de Rebobina (letras minúsculas, números, . _ - @)")
    with db() as c:
        r = c.execute("SELECT user_id FROM jf_users WHERE jf_id=?", (jf_id,)).fetchone()
        if not r:
            raise HTTPException(404, "Ese usuario de Jellyfin ya no existe; pulsa «Sincronizar ahora»")
        old, new = r[0], user_id(c, owner)
        if old != new:
            # shortcut: mueve todas las escuchas de Jellyfin del dueño anterior; si tenía 2 usuarios de Jellyfin, van juntas
            # Se suman sus escuchas de Jellyfin a las del nuevo dueño (si coinciden en hora y canción, se juntan)
            c.execute("INSERT INTO plays (user_id, ts, src, track_id, n, ms) SELECT ?, ts, src, track_id, n, ms FROM plays "
                      "WHERE user_id=? AND src=0 ON CONFLICT(user_id, ts, src, track_id) DO UPDATE SET "
                      "n = n + excluded.n, ms = ms + excluded.ms", (new, old))
            c.execute("DELETE FROM plays WHERE user_id=? AND src=0", (old,))
            c.execute("UPDATE jf_users SET user_id=? WHERE jf_id=?", (new, jf_id))
    return {"ok": True}


@app.post("/api/admin/sync")
def admin_sync(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    require_admin(x_auth_user, x_auth_admin)
    threading.Thread(target=sync_jellyfin, daemon=True).start()
    return {"ok": True}


# ----------------------------------------------------------------------------------------------------- Spotify ---
def fmt_ts(ts: int | None) -> str | None:
    return local(ts).strftime("%Y-%m-%d %H:%M") if ts else None


def sp_account(c: sqlite3.Connection, uid: int | None = None) -> dict | None:
    """La cuenta de Spotify de un usuario o, para buscar carátulas, cualquiera que funcione."""
    r = c.execute("SELECT * FROM sp_accounts WHERE user_id=?", (uid,)).fetchone() if uid else \
        c.execute("SELECT * FROM sp_accounts WHERE error IS NULL ORDER BY connected_at LIMIT 1").fetchone()
    return dict(r) if r else None


def sp_save(acc: dict, **extra) -> None:
    with db() as c:
        c.execute("UPDATE sp_accounts SET access=?, refresh=?, expires=? WHERE user_id=?",
                  (acc["access"], acc["refresh"], acc["expires"], acc["user_id"]))
        for k, v in extra.items():
            c.execute(f"UPDATE sp_accounts SET {k}=? WHERE user_id=?", (v, acc["user_id"]))


def sp_status(c: sqlite3.Connection, uid: int) -> dict[str, Any]:
    acc = sp_account(c, uid)
    lb = c.execute("SELECT * FROM lb_accounts WHERE user_id=?", (uid,)).fetchone()
    since = min([a["connected_at"] for a in (acc, lb) if a] or [0])
    f_lo, f_hi = c.execute("SELECT MIN(ts), MAX(ts) FROM plays WHERE user_id=? AND src=?", (uid, SRC["spotify"])).fetchone()
    live_hi = c.execute("SELECT MAX(ts) FROM plays WHERE user_id=? AND src=?", (uid, LIVE)).fetchone()[0]
    req = kv_get(c, f"sp_req:{uid}")
    return {"ready": spotify.ready(), "connected": bool(acc), "name": acc and acc["sp_name"], "error": acc and acc["error"],
            "live_since": fmt_ts(acc and acc["connected_at"]), "last_poll": fmt_ts(acc and acc["last_poll"]),
            "live_last": fmt_ts(live_hi), "file_from": fmt_ts(f_lo), "file_until": fmt_ts(f_hi),
            "requested_at": fmt_ts(int(req)) if req else None,
            "lb": lb and {"user": lb["lb_user"], "since": fmt_ts(lb["connected_at"]), "last_poll": fmt_ts(lb["last_poll"]),
                          "error": lb["error"]},
            "gap": bool(since and f_hi and f_hi < since - 86400)}


def sp_track(c: sqlite3.Connection, t: dict) -> int:
    """Guarda una canción de Spotify (con su id, carátula, año y artista)."""
    artist = (t.get("artists") or [{}])[0]
    album = t.get("album") or {}
    tid = track_id(c, t.get("name") or "?", artist.get("name") or "", album.get("name") or "")
    year = (album.get("release_date") or "")[:4]
    c.execute("UPDATE tracks SET sp_id=?, sp_art=COALESCE(sp_art, ?), year=COALESCE(year, ?) WHERE id=?",
              (t.get("id"), spotify.image(t), int(year) if year.isdigit() else None, tid))
    aid = artist_id(c, artist.get("name") or "")
    if aid and artist.get("id"):
        c.execute("UPDATE artists SET sp_id=? WHERE id=?", (artist["id"], aid))
    return tid


def poll_spotify(only: int | None = None) -> int:
    """Apunta las últimas canciones de cada cuenta conectada (cada 15 min). Devuelve cuántas escuchas nuevas."""
    with db() as c:
        accs = [dict(r) for r in c.execute("SELECT * FROM sp_accounts")]
    total = 0
    for acc in accs:
        if only and acc["user_id"] != only:
            continue
        uid, after = acc["user_id"], acc["after_ms"]
        try:
            items = spotify.recently_played(acc, after)
            with db() as c:
                until = c.execute("SELECT COALESCE(MAX(ts), 0) FROM plays WHERE user_id=? AND src=?",
                                  (uid, SRC["spotify"])).fetchone()[0]
                for it in items:
                    ts, t = to_epoch(it.get("played_at")), it["track"]
                    if not ts or ts <= until or (t.get("duration_ms") or 0) < MIN_MS:
                        continue            # ya está en el archivo de Spotify (que manda)
                    total += add_play(c, uid, ts, LIVE, sp_track(c, t), 1, int(t["duration_ms"]))
                    after = max(after, ts * 1000)
            sp_save(acc, after_ms=after, last_poll=int(time.time()), error=None)
        except spotify.SpotifyError as exc:
            sp_save(acc, error=str(exc), last_poll=int(time.time()))
        except Exception as exc:  # noqa: BLE001
            print(f"[rebobina] error leyendo Spotify de {uid}: {exc!r}", flush=True)
            sp_save(acc, error="Spotify no responde. Se reintenta solo en 15 minutos.")
    if total:
        print(f"[rebobina] Spotify: {total} escuchas nuevas", flush=True)
    return total


@app.get("/api/spotify/login")
def sp_login(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, str]:
    user = who(x_auth_user, x_auth_admin)
    if not spotify.ready():
        raise HTTPException(503, "Spotify aún no está configurado en el servidor: avisa al admin.")
    state = spotify.new_state()
    with db() as c:
        c.execute("DELETE FROM kv WHERE k LIKE 'state:%' AND CAST(substr(v, instr(v, '|') + 1) AS INTEGER) < ?",
                  (int(time.time()),))
        kv_set(c, f"state:{state}", f"{user}|{int(time.time()) + 600}")
    return {"url": spotify.login_url(state)}


@app.get("/api/spotify/callback")
def sp_callback(code: str = "", state: str = "", error: str = "", x_auth_user: str | None = Header(default=None),
                x_auth_admin: str | None = Header(default=None)):
    user = who(x_auth_user, x_auth_admin)
    back = lambda why: RedirectResponse(f"{spotify.PUBLIC_URL}/?spotify={why}#fuentes", status_code=303)  # noqa: E731
    with db() as c:
        saved = kv_get(c, f"state:{state}") if state else None
        c.execute("DELETE FROM kv WHERE k=?", (f"state:{state}",))
    if error or not code:
        return back("cancelado")
    if not saved or saved.split("|")[0] != user or int(saved.split("|")[1]) < time.time():
        return back("caducado")            # otro navegador, otra sesión o más de 10 min: que vuelva a empezar
    try:
        t = spotify.exchange(code)
        acc = {"access": t["access_token"], "refresh": t["refresh_token"], "expires": int(time.time()) + int(t["expires_in"])}
        prof = spotify.call(acc, "GET", "/me") or {}
    except spotify.SpotifyError as exc:
        print(f"[rebobina] Spotify: no se pudo conectar a {user}: {exc}", flush=True)
        return back("error")
    with db() as c:
        uid = user_id(c, user)
        c.execute("INSERT OR REPLACE INTO sp_accounts (user_id, sp_user, sp_name, refresh, access, expires, connected_at) "
                  "VALUES (?,?,?,?,?,?,?)", (uid, prof.get("id") or "", prof.get("display_name") or prof.get("id") or "",
                                             acc["refresh"], acc["access"], acc["expires"], int(time.time())))
    threading.Thread(target=poll_spotify, args=(uid,), daemon=True).start()
    return back("ok")


@app.post("/api/spotify/{action}")
def sp_action(action: str, x_auth_user: str | None = Header(default=None),
              x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """disconnect: olvida la cuenta (las escuchas se quedan) · requested: «ya he pedido el archivo» · poll: leer ya."""
    user = who(x_auth_user, x_auth_admin)
    with db() as c:
        uid = user_id(c, user)
        if action == "disconnect":
            c.execute("DELETE FROM sp_accounts WHERE user_id=?", (uid,))
        elif action == "requested":
            kv_set(c, f"sp_req:{uid}", str(int(time.time())))
        elif action != "poll":
            raise HTTPException(404, "No existe")
    if action == "poll":
        poll_spotify(uid)
        poll_listenbrainz(uid)
    with db() as c:
        return sp_status(c, uid)


# ---------------------------------------------------------------------------------------- carátulas y fotos ---
def _download(url: str, headers: dict | None = None) -> bytes | None:
    try:
        r = httpx.get(url, headers=headers or {}, timeout=20, follow_redirects=True)
        return r.content if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/") else None
    except httpx.HTTPError:
        return None


def _jf_image(item_id: str | None) -> bytes | None:
    if not item_id or not JELLYFIN_API_KEY:
        return None
    return _download(f"{JELLYFIN_URL}/Items/{item_id}/Images/Primary?maxWidth=500&quality=85&format=Jpg",
                     {"Authorization": f'MediaBrowser Token="{JELLYFIN_API_KEY}"'})


def _sp_lookup(kind: str, sp_id: str | None, name: str, artist: str = "") -> dict | None:
    with db() as c:
        acc = sp_account(c)
    if not acc:
        return None
    try:
        obj = spotify.call(acc, "GET", f"/{kind}s/{sp_id}") if sp_id else spotify.find(acc, kind, name, artist)
    except spotify.SpotifyError:
        obj = None
    if acc.get("changed"):
        sp_save(acc)
    return obj


def resolve_art(kind: str, rid: int) -> tuple[bytes | None, str]:
    """Busca la imagen: primero Jellyfin (ya enlazada o buscando por nombre) y, si no, Spotify."""
    with db() as c:
        r = c.execute("SELECT * FROM tracks WHERE id=?" if kind == "t" else "SELECT * FROM artists WHERE id=?", (rid,)).fetchone()
    if not r:
        return None, "none"
    r = dict(r)
    try:
        if kind == "t":
            jf = r["jf_album"]
            if not jf and (hit := jf_find("Audio", r["track"], r["artist"])):
                jf = hit.get("AlbumId") or hit["Id"]
                with db() as c:
                    c.execute("UPDATE tracks SET jf_item=?, jf_album=? WHERE id=?", (hit["Id"], jf, rid))
        else:
            jf = r["jf_id"]
            if not jf and (hit := jf_find("MusicArtist", r["name"])):
                jf = hit["Id"]
                with db() as c:
                    c.execute("UPDATE artists SET jf_id=? WHERE id=?", (jf, rid))
        if data := _jf_image(jf):
            return data, "jf"
    except httpx.HTTPError:
        pass
    url = r["sp_art"]
    if not url:
        obj = _sp_lookup("track" if kind == "t" else "artist", r["sp_id"], r["track"] if kind == "t" else r["name"],
                         r.get("artist") or "")
        if obj and (url := spotify.image(obj)):
            with db() as c:
                c.execute(f"UPDATE {'tracks' if kind == 't' else 'artists'} SET sp_id=?, sp_art=? WHERE id=?",
                          (obj.get("id"), url, rid))
    if url and (data := _download(url)):
        return data, "sp"
    if kind == "a":     # artista sin foto: la carátula de uno de sus discos, mejor que nada
        with db() as c:
            alb = c.execute("SELECT jf_album FROM tracks WHERE artist=? AND jf_album IS NOT NULL ORDER BY id LIMIT 1",
                            (r["name"],)).fetchone()
        if alb and (data := _jf_image(alb[0])):
            return data, "jf"
    return None, "none"


# Carátulas de juego: la vertical de la biblioteca de Steam y, si el juego no tiene,
# su cabecera. Salen del CDN público de Steam, sin clave, y se guardan aquí como las demás.
STEAM_CDN = os.getenv("STEAM_CDN", "https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps").rstrip("/")


def steam_art(appid: int) -> tuple[bytes | None, str]:
    for name in ("library_600x900.jpg", "library_600x900_2x.jpg", "header.jpg"):
        if data := _download(f"{STEAM_CDN}/{appid}/{name}"):
            return data, "st"
    return None, "none"


@app.get("/api/art/{kind}/{rid}")
def art(kind: str, rid: int, x_auth_user: str | None = Header(default=None),
        x_auth_admin: str | None = Header(default=None)) -> Response:
    who(x_auth_user, x_auth_admin)
    if kind not in ("t", "a", "g") or not 0 < rid < 10**10:
        raise HTTPException(404, "No existe")
    os.makedirs(ART_DIR, exist_ok=True)
    base = os.path.join(ART_DIR, f"{kind}{rid}")
    found = next((f"{base}.{s}" for s in ("jf", "sp", "st", "none") if os.path.exists(f"{base}.{s}")), None)
    if found and found.endswith(".none") and time.time() - os.path.getmtime(found) > 7 * 86400:
        os.remove(found)                   # sin imagen: se vuelve a buscar cada semana
        found = None
    if not found:
        data, src = steam_art(rid) if kind == "g" else resolve_art(kind, rid)
        found = f"{base}.{src if data else 'none'}"
        with open(found, "wb") as f:
            f.write(data or b"")
    if found.endswith(".none"):
        return Response(status_code=404, headers={"Cache-Control": "private, max-age=86400"})
    with open(found, "rb") as f:
        data = f.read()
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=2592000",
                                                            "X-Art-Source": found.rsplit(".", 1)[1]})


# ------------------------------------------------------------------------------------- ficha y «hace un año» ---
@app.get("/api/detail")
def detail(kind: str, id: int, year: str = "all", source: str = "all", user: str | None = None, x_auth_user: str | None = Header(default=None),
           x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Ficha de una canción, un artista o un álbum (id = una de sus canciones): totales, puesto, primera y última vez,
    meses y (artista y álbum) sus canciones."""
    target = who(x_auth_user, x_auth_admin, user)
    if year != "all" and not re.fullmatch(r"20\d\d", year):
        raise HTTPException(400, "El año no es válido")
    with db() as c:
        r = c.execute({"track": "SELECT track, artist FROM tracks WHERE id=?", "album": "SELECT album, artist FROM tracks WHERE id=?",
                       "artist": "SELECT name FROM artists WHERE id=?"}[kind], (id,)).fetchone() \
            if kind in ("track", "artist", "album") else None
    if not r:
        raise HTTPException(404, "No se encuentra")
    if source != "all" and source not in SRC:
        raise HTTPException(400, "Esa fuente no existe")
    rows = rows_for(target, year, source)
    keys = Keys(rows)
    of = {"track": keys.track, "album": keys.album, "artist": lambda x: keys.artist(x["artist"])}[kind]
    # El puesto se cuenta igual que las listas: sin «Various Artists» ni escuchas sin artista o sin álbum
    counts = {"track": lambda x: True, "album": lambda x: bool(x["album"]),
              "artist": lambda x: bool(x["artist"]) and keys.artist(x["artist"]) not in _VARIOUS}[kind]
    key = of({"track": r[0], "album": r[0], "artist": r[0] if kind == "artist" else r[1]})
    totals: Counter = Counter()
    mine, songs, months = [], Counter(), Counter()
    for x in rows:
        if counts(x):                     # artistas por minutos; canciones y álbumes por escuchas (como sus listas)
            totals[of(x)] += x["ms"] if kind == "artist" else x["n"]
        if of(x) == key:
            mine.append(x)
            songs[(norm(x["track"]), x["track"], x["track_id"])] += x["n"]
            if x["ts"]:
                months[local(x["ts"]).month] += x["ms"]
    dated = [x for x in mine if x["ts"]]
    rank = sorted(totals, key=totals.get, reverse=True).index(key) + 1 if key in totals else None
    seen: dict[str, Any] = {}
    for (k, name, tid), n in songs.most_common():
        seen.setdefault(k, {"track": name, "plays": 0, "id": tid})["plays"] += n
    return {"kind": kind, "name": r[0], "artist": r[0] if kind == "artist" else r[1], "rank": rank,
            "plays": sum(x["n"] for x in mine), "minutes": round(sum(x["ms"] for x in mine) / 60000),
            "first": fmt_ts(dated[0]["ts"]) if dated else None, "last": fmt_ts(dated[-1]["ts"]) if dated else None,
            "months": [round(months[m] / 60000) for m in range(1, 13)],
            "tracks": sorted(seen.values(), key=lambda v: -v["plays"])[:50] if kind != "track" else []}


@app.get("/api/onthisday")
def onthisday(user: str | None = None, x_auth_user: str | None = Header(default=None),
              x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Lo que escuchabas un día como hoy en años anteriores (hasta 5)."""
    target = who(x_auth_user, x_auth_admin, user)
    today = datetime.now(TZ)
    out = []
    with db() as c:
        uid = user_id(c, target)
        for back in range(1, 6):
            try:
                d = today.replace(year=today.year - back, hour=0, minute=0, second=0, microsecond=0)
            except ValueError:              # 29 de febrero
                continue
            lo = int(d.timestamp())
            rows = c.execute("SELECT MIN(p.track_id), t.track, t.artist, SUM(p.n), SUM(p.ms) FROM plays p JOIN tracks t "
                             "ON t.id=p.track_id WHERE p.user_id=? AND p.ts>=? AND p.ts<? GROUP BY t.track, t.artist "
                             "ORDER BY 4 DESC, 5 DESC", (uid, lo, lo + 86400)).fetchall()
            if rows:
                out.append({"year": d.year, "minutes": round(sum(r[4] for r in rows) / 60000),
                            "tracks": [{"id": r[0], "track": r[1], "artist": r[2], "plays": r[3]} for r in rows[:3]]})
    return {"day": today.strftime("%m-%d"), "years": out}


# ----------------------------------------------------------------------------------------------- playlists ---
def top_for_playlist(name: str, year: str, limit: int = 50) -> list[dict[str, Any]]:
    """Las mismas canciones y en el mismo orden que «Tus canciones» (variantes juntas), con su id de Jellyfin y Spotify."""
    out = []
    with db() as c:
        for t in summary(name, year, "all", top=limit)["top_tracks"]:
            r = c.execute("SELECT track, artist FROM tracks WHERE id=?", (t["id"],)).fetchone()
            ids = c.execute("SELECT MAX(jf_item), MAX(sp_id) FROM tracks WHERE id=? OR (track=? AND artist=?)",
                            (t["id"], r["track"], r["artist"])).fetchone()
            out.append({"track": t["track"], "artist": t["artist"], "jf_item": ids[0], "sp_id": ids[1]})
    return out


@app.post("/api/playlist")
def playlist(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
             x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Crea (o rehace) la lista con tus 50 canciones más escuchadas del año (o de siempre), en Jellyfin o en Spotify."""
    user = who(x_auth_user, x_auth_admin)
    year, target = str(body.get("year") or ""), body.get("target")
    if not re.fullmatch(r"20\d\d", year) and year != "all":
        raise HTTPException(400, "Elige un año")
    if target not in ("jellyfin", "spotify"):
        raise HTTPException(400, "Elige Jellyfin o Spotify")
    top = top_for_playlist(user, year)
    if not top:
        raise HTTPException(400, f"No hay escuchas en {year}" if year != "all" else "Aún no hay escuchas")
    name = f"Tu top de {year} · Rebobina" if year != "all" else "Tu top de siempre · Rebobina"
    with db() as c:
        uid = user_id(c, user)
        key = f"pl:{target}:{uid}:{year}"
        old = kv_get(c, key)
        jf_user = c.execute("SELECT jf_id FROM jf_users WHERE user_id=? ORDER BY synced DESC LIMIT 1", (uid,)).fetchone()
        acc = sp_account(c, uid)
    if target == "jellyfin":
        if not JELLYFIN_API_KEY or not jf_user:
            raise HTTPException(400, "No tienes un usuario de Jellyfin enlazado: pide al admin que lo enlace.")
        ids = []
        for r in top:
            item = r["jf_item"] or ((jf_find("Audio", r["track"], r["artist"]) or {}).get("Id"))
            if item:
                ids.append(item)
        if not ids:
            raise HTTPException(400, "Ninguna de tus canciones top está en la biblioteca de Jellyfin.")
        try:
            if old:
                try:
                    jf_req("DELETE", f"/Items/{old}")
                except httpx.HTTPStatusError:
                    pass                    # ya la habían borrado a mano
            new = jf_req("POST", "/Playlists", json={"Name": name, "Ids": ids, "UserId": jf_user[0],
                                                     "MediaType": "Audio", "IsPublic": False}).json()["Id"]
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Jellyfin no ha dejado crear la lista ({type(exc).__name__}). Prueba en un rato.") from None
        url = "/jellyfin/"
    else:
        if not acc:
            raise HTTPException(400, "Primero conecta tu cuenta de Spotify (en Fuentes).")
        try:
            uris = []
            for r in top:
                sp_id = r["sp_id"] or ((spotify.find(acc, "track", r["track"], r["artist"]) or {}).get("id"))
                if sp_id:
                    uris.append(f"spotify:track:{sp_id}")
            if not uris:
                raise HTTPException(400, "No he encontrado tus canciones top en Spotify.")
            new = old
            if old:
                try:
                    spotify.call(acc, "PUT", f"/playlists/{old}/items", json={"uris": uris[:100]})
                except spotify.SpotifyError:
                    new = None              # la borraron: se crea otra
            if not new:
                new = spotify.call(acc, "POST", "/me/playlists", json={
                    "name": name, "public": False, "description": "Tus canciones más escuchadas (Jellyfin + Spotify), según Rebobina."})["id"]
                spotify.call(acc, "POST", f"/playlists/{new}/items", json={"uris": uris[:100]})
        except spotify.SpotifyError as exc:
            raise HTTPException(502, str(exc)) from None
        finally:
            if acc.get("changed"):
                sp_save(acc)
        ids, url = uris, f"https://open.spotify.com/playlist/{new}"
    with db() as c:
        kv_set(c, key, new)
    return {"ok": True, "name": name, "tracks": len(ids), "of": len(top), "url": url}


# ------------------------------------------------------------------------------- ListenBrainz (Spotify gratis) ---
# Spotify solo deja usar su API a apps cuyo dueño tiene Premium, y Last.fm cobra la suya (cuenta Pro) desde el
# 1-12-2026. ListenBrainz (MetaBrainz, sin ánimo de lucro) lee tu Spotify con su propia app, también en cuentas
# gratuitas, y su API pública de lectura no pide clave. Ojo: en ListenBrainz tus escuchas son públicas.
LB_API = os.getenv("LISTENBRAINZ_API", "https://api.listenbrainz.org").rstrip("/")
LB_PAGE = 1000                # máximo de la API por petición


def lb_get(path: str, **params) -> dict:
    # MetaBrainz bloquea los User-Agent genéricos (blog de MetaBrainz, agosto de 2026)
    r = httpx.get(f"{LB_API}{path}", params=params, timeout=30, headers={"User-Agent": "Rebobina/0.1"})
    if r.status_code == 404:
        raise LookupError(path)
    r.raise_for_status()
    return r.json()


def poll_listenbrainz(only: int | None = None) -> int:
    """Apunta lo escuchado en Spotify que ListenBrainz tenga de cada usuario conectado (cada 15 min)."""
    with db() as c:
        accs = [dict(r) for r in c.execute("SELECT * FROM lb_accounts")]
    total = 0
    for acc in accs:
        if only and acc["user_id"] != only:
            continue
        uid, after, newest, max_ts = acc["user_id"], acc["after"], acc["after"], None
        try:
            while True:     # de lo más nuevo hacia atrás, hasta lo ya leído
                ls = lb_get(f"/1/user/{quote(acc['lb_user'], safe='')}/listens", count=LB_PAGE,
                            **({"max_ts": max_ts} if max_ts else {}))["payload"]["listens"]
                ls = [x for x in ls if int(x.get("listened_at") or 0) > after]
                with db() as c:
                    until = c.execute("SELECT COALESCE(MAX(ts), 0) FROM plays WHERE user_id=? AND src=?",
                                      (uid, SRC["spotify"])).fetchone()[0]
                    for x in ls:
                        ts, md = int(x["listened_at"]), x.get("track_metadata") or {}
                        ai = md.get("additional_info") or {}
                        newest = max(newest, ts)
                        dur = int(ai.get("duration_ms") or 0)
                        if ai.get("music_service") != "spotify.com" or ts <= until or dur < MIN_MS:
                            continue    # solo Spotify (Jellyfin ya se lee directo); lo del archivo de Spotify manda
                        tid = track_id(c, md.get("track_name") or "?", md.get("artist_name") or "", md.get("release_name") or "")
                        sid = (ai.get("spotify_id") or "").rstrip("/").rsplit("/", 1)[-1]
                        if sid:
                            c.execute("UPDATE tracks SET sp_id=COALESCE(sp_id, ?) WHERE id=?", (sid, tid))
                        total += add_play(c, uid, ts, LIVE, tid, 1, dur)
                if len(ls) < LB_PAGE:
                    break
                max_ts = min(int(x["listened_at"]) for x in ls)
            err = None
        except LookupError:
            err = "Ese usuario ya no existe en ListenBrainz. Revisa el nombre."
        except Exception as exc:  # noqa: BLE001
            print(f"[rebobina] error leyendo ListenBrainz de {uid}: {exc!r}", flush=True)
            err = "ListenBrainz no responde ahora. Se reintenta solo en 15 minutos (no se pierde nada)."
        with db() as c:
            c.execute("UPDATE lb_accounts SET after=?, last_poll=?, error=? WHERE user_id=?",
                      (newest if err is None else acc["after"], int(time.time()), err, uid))
    if total:
        print(f"[rebobina] ListenBrainz: {total} escuchas nuevas de Spotify", flush=True)
    return total


@app.post("/api/listenbrainz")
def lb_connect(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
               x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Guarda tu usuario de ListenBrainz ({"user": "nombre"}); {"user": ""} lo quita (tus escuchas se quedan)."""
    user = who(x_auth_user, x_auth_admin)
    name = str(body.get("user") or "").strip().strip("/")
    if len(name) > 64 or "/" in name:
        raise HTTPException(400, "Ese nombre de usuario no es válido.")
    if name:
        try:
            lb_get(f"/1/user/{quote(name, safe='')}/listen-count")
        except LookupError:
            raise HTTPException(400, f"No hay ningún usuario «{name}» en ListenBrainz. Cópialo tal cual sale en tu perfil.")
        except Exception:  # noqa: BLE001
            raise HTTPException(502, "ListenBrainz no responde ahora. Prueba en un rato.")
    with db() as c:
        uid = user_id(c, user)
        c.execute("DELETE FROM lb_accounts WHERE user_id=?", (uid,))
        if name:
            c.execute("INSERT INTO lb_accounts (user_id, lb_user, connected_at) VALUES (?,?,?)", (uid, name, int(time.time())))
    if name:
        threading.Thread(target=poll_listenbrainz, args=(uid,), daemon=True).start()
    with db() as c:
        return sp_status(c, uid)



# ---------------------------------------------------------------------------------------------------- ajustes ---
# Lo que antes iba en .env se configura desde Admin › Ajustes y se guarda en la base de datos. Si una variable de
# entorno con el mismo nombre tiene valor, manda ella (y en la app sale como «fijada en el servidor»).
SETTINGS = {  # nombre: secreto
    "REBOBINA_PUBLIC_URL": False, "JELLYFIN_URL": False, "JELLYFIN_API_KEY": True,
    "SPOTIFY_CLIENT_ID": False, "SPOTIFY_CLIENT_SECRET": True,
}


def setting(c: sqlite3.Connection, name: str) -> tuple[str, bool]:
    env = os.getenv(name, "").strip()
    return (env, True) if env else ((kv_get(c, f"cfg:{name}") or "").strip(), False)


def apply_settings() -> None:
    global JELLYFIN_URL, JELLYFIN_API_KEY
    with db() as c:
        v = {k: setting(c, k)[0] for k in SETTINGS}
    JELLYFIN_URL, JELLYFIN_API_KEY = v["JELLYFIN_URL"].rstrip("/"), v["JELLYFIN_API_KEY"]
    spotify.CLIENT_ID, spotify.CLIENT_SECRET = v["SPOTIFY_CLIENT_ID"], v["SPOTIFY_CLIENT_SECRET"]
    spotify.PUBLIC_URL = v["REBOBINA_PUBLIC_URL"].rstrip("/")
    spotify.REDIRECT = os.getenv("REBOBINA_SPOTIFY_REDIRECT", "").strip() or f"{spotify.PUBLIC_URL}/api/spotify/callback"


@app.get("/api/admin/settings")
def get_settings(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    require_admin(x_auth_user, x_auth_admin)
    out = {}
    with db() as c:
        for k, secret in SETTINGS.items():
            val, fixed = setting(c, k)
            out[k] = {"set": bool(val), "fixed": fixed, "value": None if secret else val}   # los secretos no vuelven nunca
    return {"settings": out, "redirect_uri": spotify.REDIRECT, "jellyfin": status}


@app.post("/api/admin/settings")
def save_settings(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
                  x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Guarda solo lo que llega; un secreto vacío no borra el guardado (para borrarlo: {"clear": ["NOMBRE"]})."""
    require_admin(x_auth_user, x_auth_admin)
    vals = {k: str(body[k]).strip() for k in SETTINGS if body.get(k) is not None and str(body[k]).strip()}
    for k in [k for k in SETTINGS if k.endswith("_URL")]:
        if k in vals and not re.fullmatch(r"https?://[^\s\"'<>]+", vals[k]):
            raise HTTPException(400, f"{k}: escribe una dirección que empiece por http:// o https://")
    if any(len(v) > 500 for v in vals.values()):
        raise HTTPException(400, "Algún valor es demasiado largo")
    with db() as c:
        for k, v in vals.items():
            kv_set(c, f"cfg:{k}", v.rstrip("/") if k.endswith("_URL") else v)
        for k in body.get("clear") or []:
            if k in SETTINGS:
                c.execute("DELETE FROM kv WHERE k=?", (f"cfg:{k}",))
    apply_settings()
    if JELLYFIN_URL and JELLYFIN_API_KEY and ({"JELLYFIN_URL", "JELLYFIN_API_KEY"} & set(vals)):
        try:
            n = len(jf_get("/Users"))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"Guardado, pero Jellyfin no responde con esos datos ({type(exc).__name__}). "
                                     "Revisa la dirección (desde el contenedor) y que la clave sea de un admin.") from None
        threading.Thread(target=sync_jellyfin, daemon=True).start()
        return {**get_settings(x_auth_user, x_auth_admin), "message": f"Jellyfin conectado: {n} usuarios. Leyendo escuchas…"}
    return {**get_settings(x_auth_user, x_auth_admin), "message": "Guardado"}


# ------------------------------------------------------------------------------------------------------ cuentas ---
NAME_RE = re.compile(r"[a-z0-9._@-]{1,64}")


def session_user(token: str) -> tuple[str | None, bool]:
    with db() as c:
        r = c.execute("SELECT u.name, u.admin FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires>? "
                      "AND u.pw IS NOT NULL", (auth.token_hash(token), int(time.time()))).fetchone()
    return (r["name"], bool(r["admin"])) if r else (None, False)


def trusted_user(name: str, header_admin: bool) -> tuple[str | None, bool]:
    if not NAME_RE.fullmatch(name):
        return None, False
    with db() as c:
        r = c.execute("SELECT admin FROM users WHERE name=?", (name,)).fetchone()
    return name, bool(header_admin or (r and r["admin"]))


def needs_setup(c: sqlite3.Connection) -> bool:
    return not auth.TRUSTED and not c.execute("SELECT 1 FROM users WHERE pw IS NOT NULL AND admin=1").fetchone()


def check_new(name: str, pw: str) -> None:
    if not NAME_RE.fullmatch(name):
        raise HTTPException(400, "El usuario: de 1 a 64 letras minúsculas, números o . _ - @")
    if len(pw) < 8:
        raise HTTPException(400, "La contraseña: 8 caracteres como mínimo")


def login_response(c: sqlite3.Connection, request: Request, uid: int) -> JSONResponse:
    resp = JSONResponse({"ok": True})
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    resp.set_cookie(auth.COOKIE, auth.new_session(c, uid), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=https, path="/")
    return resp


@app.get("/api/auth/state")
def auth_state() -> dict[str, Any]:
    with db() as c:
        return {"mode": "trusted" if auth.TRUSTED else "local", "needs_setup": needs_setup(c)}


@app.post("/api/auth/setup")
def auth_setup(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """La primera vez: la cuenta que se crea aquí es la del admin. Después ya no se puede usar."""
    name, pw = str(body.get("user") or "").strip().lower(), str(body.get("password") or "")
    check_new(name, pw)
    with db() as c:
        if not needs_setup(c):
            raise HTTPException(409, "Rebobina ya tiene admin: entra con tu cuenta")
        uid = user_id(c, name)
        c.execute("UPDATE users SET pw=?, admin=1 WHERE id=?", (auth.hash_pw(pw), uid))
        url = str(body.get("public_url") or "").strip().rstrip("/")   # la dirección desde la que se abre (para Spotify)
        if re.fullmatch(r"https?://[^\s\"'<>]{1,200}", url) and not setting(c, "REBOBINA_PUBLIC_URL")[0]:
            kv_set(c, "cfg:REBOBINA_PUBLIC_URL", url)
        resp = login_response(c, request, uid)
    apply_settings()
    return resp


@app.post("/api/auth/login")
def auth_login(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    name, pw = str(body.get("user") or "").strip().lower(), str(body.get("password") or "")
    with db() as c:
        r = c.execute("SELECT id, pw FROM users WHERE name=?", (name,)).fetchone()
        if auth.TRUSTED or not r or not auth.check_pw(pw, r["pw"]):
            time.sleep(1)                     # frena a quien pruebe contraseñas a ciegas
            raise HTTPException(401, "Usuario o contraseña incorrectos")
        return login_response(c, request, r["id"])


@app.post("/api/auth/logout")
def auth_logout(request: Request) -> JSONResponse:
    token = request.cookies.get(auth.COOKIE)
    if token:
        with db() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (auth.token_hash(token),))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.post("/api/auth/password")
def auth_password(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
                  x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = who(x_auth_user, x_auth_admin)
    new = str(body.get("new") or "")
    check_new(name, new)
    with db() as c:
        r = c.execute("SELECT id, pw FROM users WHERE name=?", (name,)).fetchone()
        if auth.TRUSTED or not r or not auth.check_pw(str(body.get("old") or ""), r["pw"]):
            raise HTTPException(400, "La contraseña actual no es esa")
        c.execute("UPDATE users SET pw=? WHERE id=?", (auth.hash_pw(new), r["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=?", (r["id"],))
    return {"ok": True, "message": "Contraseña cambiada: vuelve a entrar"}


@app.get("/api/admin/users")
def admin_users(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    require_admin(x_auth_user, x_auth_admin)
    with db() as c:
        rows = c.execute("SELECT u.name, u.admin, u.pw IS NOT NULL AS has_pw, COALESCE(SUM(p.n),0) AS plays, "
                         "(SELECT GROUP_CONCAT(jf_name, ', ') FROM jf_users j WHERE j.user_id=u.id) AS jellyfin "
                         "FROM users u LEFT JOIN plays p ON p.user_id=u.id GROUP BY u.id ORDER BY u.name").fetchall()
    return {"mode": "trusted" if auth.TRUSTED else "local", "users": [dict(r) for r in rows]}


@app.post("/api/admin/users")
def admin_user_save(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
                    x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Crea un usuario o le pone contraseña nueva ({user, password}); o cambia si es admin ({user, admin})."""
    me_ = who(x_auth_user, x_auth_admin)
    require_admin(x_auth_user, x_auth_admin)
    name = str(body.get("user") or "").strip().lower()
    with db() as c:
        if "admin" in body:
            if not NAME_RE.fullmatch(name):
                raise HTTPException(400, "Usuario no válido")
            if not body["admin"] and name == me_:
                raise HTTPException(400, "No puedes quitarte el admin a ti mismo: pídeselo a otro admin")
            c.execute("UPDATE users SET admin=? WHERE id=?", (1 if body["admin"] else 0, user_id(c, name)))
        else:
            if auth.TRUSTED:
                raise HTTPException(400, "Las cuentas las lleva tu servidor: aquí no hay contraseñas")
            pw = str(body.get("password") or "")
            check_new(name, pw)
            uid = user_id(c, name)
            c.execute("UPDATE users SET pw=? WHERE id=?", (auth.hash_pw(pw), uid))
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    return admin_users(x_auth_user, x_auth_admin)


@app.delete("/api/admin/users/{name}")
def admin_user_delete(name: str, x_auth_user: str | None = Header(default=None),
                      x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Borra la cuenta y TODO lo suyo (escuchas, conexiones, juegos). La web pide escribir BORRAR antes."""
    me_ = who(x_auth_user, x_auth_admin)
    require_admin(x_auth_user, x_auth_admin)
    if name == me_:
        raise HTTPException(400, "No puedes borrar tu propia cuenta")
    with db() as c:
        r = c.execute("SELECT id FROM users WHERE name=?", (name,)).fetchone()
        if not r:
            raise HTTPException(404, "Ese usuario no existe")
        if c.execute("SELECT 1 FROM jf_users WHERE user_id=?", (r["id"],)).fetchone():
            raise HTTPException(400, "Tiene un usuario de Jellyfin enlazado: pásaselo antes a otra persona (abajo)")
        for t in ("plays", "sessions", "sp_accounts", "lb_accounts", "steam_accounts", "steam",
                  "sleep", "steps", "rhr", "health", "workouts", "tasks", *lugares.TABLES, *pc.TABLES, *youtube.TABLES):
            c.execute(f"DELETE FROM {t} WHERE user_id=?", (r["id"],))
        c.execute("DELETE FROM kv WHERE k=?", (f"watch:{r['id']}",))
        c.execute("DELETE FROM users WHERE id=?", (r["id"],))
    return admin_users(x_auth_user, x_auth_admin)


# ------------------------------------------------------------------------------------------------------- Steam ---
# Steam solo da el total de minutos de cada juego. Una vez al día se apunta el total de los que han cambiado; la
# diferencia con el apunte anterior son los minutos jugados ese día. Por eso las horas por mes empiezan el día que se
# conecta. Cada uno pone su SteamID y su propia clave de la Web API (la clave nunca vuelve al navegador).
STEAM_API = os.getenv("STEAM_API", "https://api.steampowered.com").rstrip("/")


def steam_get(path: str, **params) -> dict:
    r = httpx.get(f"{STEAM_API}/{path}", params=params, timeout=40, headers={"User-Agent": "Rebobina/0.2"})
    if r.status_code in (401, 403):
        raise HTTPException(400, "Steam rechaza tu clave de la Web API: revísala")
    if r.status_code == 429:
        raise HTTPException(429, "Steam está limitando las peticiones: prueba en unos minutos")
    r.raise_for_status()
    return r.json()


def steam_snapshot(c: sqlite3.Connection, uid: int, today: str, games: list[dict]) -> int:
    """Apunta los juegos cuyo total ha cambiado desde el último apunte. Devuelve cuántos."""
    last = {r["appid"]: r["minutes"] for r in c.execute(
        "SELECT appid, minutes FROM steam s WHERE user_id=? AND day=(SELECT MAX(day) FROM steam WHERE user_id=s.user_id "
        "AND appid=s.appid)", (uid,))}
    n = 0
    for g in games:
        appid, minutes = int(g.get("appid") or 0), int(g.get("playtime_forever") or 0)
        if appid and minutes and minutes != last.get(appid):
            c.execute("INSERT OR REPLACE INTO steam VALUES (?,?,?,?,?)", (uid, today, appid, str(g.get("name") or appid)[:120], minutes))
            n += 1
    return n


def poll_steam(only: int | None = None, now: datetime | None = None) -> None:
    """Una vez al día por cuenta (aunque falle: Steam limita las peticiones). only = una cuenta ya mismo. Se lee nada más
    pasar la medianoche, así que lo de antes de las 6:00 se apunta a la víspera, que es cuando se jugó."""
    now = now or datetime.now(TZ)
    day = now.strftime("%Y-%m-%d")
    start = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ).timestamp())
    with db() as c:
        accs = [dict(r) for r in c.execute("SELECT * FROM steam_accounts WHERE (? IS NULL AND last_poll < ?) OR user_id=?",
                                           (only, start, only))]
    for a in accs:
        err = None
        try:
            res = steam_get("IPlayerService/GetOwnedGames/v1/", key=a["api_key"], steamid=a["steamid"],
                            include_appinfo=1, include_played_free_games=1).get("response", {})
            if "games" not in res:
                err = "Steam no enseña tus juegos: en tu perfil › Privacidad, pon «Detalles del juego» en Público"
        except HTTPException as exc:
            err = exc.detail
        except (httpx.HTTPError, ValueError) as exc:
            err = f"Steam no responde ({type(exc).__name__}); se vuelve a probar mañana"
        with db() as c:
            n = 0 if err else steam_snapshot(c, a["user_id"], (now - timedelta(hours=6)).strftime("%Y-%m-%d"), res.get("games") or [])
            c.execute("UPDATE steam_accounts SET last_poll=?, error=? WHERE user_id=?", (int(time.time()), err, a["user_id"]))
        print(f"[rebobina] Steam {a['user_id']}: {err or f'{n} juegos con horas nuevas'}", flush=True)


def steam_days(c: sqlite3.Connection, uid: int) -> list[dict[str, Any]]:
    """Minutos jugados cada día a cada juego: [{day, appid, name, minutes}]."""
    rows = c.execute("SELECT day, appid, name, minutes FROM steam WHERE user_id=? ORDER BY appid, day", (uid,)).fetchall()
    first, prev, out = min((r["day"] for r in rows), default=None), {}, []
    for r in rows:
        # El primer apunte es el punto de partida (no se sabe cuándo se jugó); un juego que aparece después
        # (comprado o jugado por primera vez) cuenta entero ese día.
        delta = r["minutes"] - prev.get(r["appid"], 0) if r["day"] != first else 0
        prev[r["appid"]] = r["minutes"]
        if delta > 0:
            out.append({**dict(r), "minutes": delta})
    return out


def steam_summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any]:
    span = [r[0] for r in c.execute("SELECT DISTINCT day FROM steam WHERE user_id=? ORDER BY day", (uid,))]
    first = span[0] if span else None
    months, weeks, games, days = [0] * 12, [0] * 53, {}, {}
    for r in steam_days(c, uid):
        delta = r["minutes"]
        if year != "all" and r["day"][:4] != year:
            continue
        months[int(r["day"][5:7]) - 1] += delta
        d = date.fromisoformat(r["day"])
        # Semana del año: la 1 empieza el 1 de enero (así no hay semanas de otro año)
        weeks[min(52, (d.timetuple().tm_yday - 1) // 7)] += delta
        days[r["day"]] = days.get(r["day"], 0) + delta
        g = games.setdefault(r["appid"], {"appid": r["appid"], "name": r["name"], "minutes": 0})
        g["minutes"] += delta
        g["name"] = r["name"]
    top = sorted(games.values(), key=lambda g: -g["minutes"])
    acc = c.execute("SELECT steamid, persona, connected_at, last_poll, error FROM steam_accounts WHERE user_id=?", (uid,)).fetchone()
    return {"connected": bool(acc), "persona": acc and acc["persona"], "error": acc and acc["error"],
            "years": sorted({d[:4] for d in span}, reverse=True),
            "last_poll": fmt_ts(acc and acc["last_poll"]), "since": first, "minutes": sum(months),
            "months": months if year != "all" else None, "top": top[:10], "games_count": len(top),
            "weeks": weeks if year != "all" else None, "days_played": len(days), "calendar": days,
            "best_week": ({"week": weeks.index(max(weeks)) + 1, "minutes": max(weeks)} if year != "all" and max(weeks) else None),
            "best_day": ({"day": k, "minutes": v} if (k := max(days, key=days.get, default=None)) and (v := days[k]) else None)}


@app.get("/api/steam")
def steam_status(year: str = "all", user: str | None = None, x_auth_user: str | None = Header(default=None),
                 x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = who(x_auth_user, x_auth_admin, user)
    if year != "all" and not re.fullmatch(r"\d{4}", year):
        raise HTTPException(400, "Año no válido")
    with db() as c:
        return steam_summary(c, user_id(c, name), year)


@app.post("/api/steam")
def steam_connect(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
                  x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = who(x_auth_user, x_auth_admin)
    text, key = str(body.get("steam") or "").strip(), str(body.get("api_key") or "").strip().upper()
    if not re.fullmatch(r"[A-F0-9]{32}", key):
        raise HTTPException(400, "La clave de la Web API de Steam son 32 caracteres (0-9 y A-F)")
    m = re.search(r"steamcommunity\.com/profiles/(\d{17})", text) or re.fullmatch(r"(\d{17})", text)
    if m:
        sid = m.group(1)
    else:
        v = re.search(r"steamcommunity\.com/id/([A-Za-z0-9_-]{2,32})", text) or re.fullmatch(r"([A-Za-z0-9_-]{2,32})", text)
        if not v:
            raise HTTPException(400, "Pon tu SteamID64 (17 cifras), la URL de tu perfil o tu nombre personalizado")
        res = steam_get("ISteamUser/ResolveVanityURL/v1/", key=key, vanityurl=v.group(1)).get("response", {})
        if res.get("success") != 1:
            raise HTTPException(404, "No encuentro ese perfil de Steam")
        sid = res["steamid"]
    players = steam_get("ISteamUser/GetPlayerSummaries/v2/", key=key, steamids=sid).get("response", {}).get("players") or []
    if not players:
        raise HTTPException(404, "Steam no encuentra ese perfil")
    with db() as c:
        uid = user_id(c, name)
        c.execute("INSERT OR REPLACE INTO steam_accounts (user_id, steamid, api_key, persona, connected_at) VALUES (?,?,?,?,?)",
                  (uid, sid, key, str(players[0].get("personaname") or "")[:64], int(time.time())))
    poll_steam(only=uid)                         # el primer apunte (punto de partida), ya
    with db() as c:
        return steam_summary(c, uid, "all")


@app.delete("/api/steam")
def steam_disconnect(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = who(x_auth_user, x_auth_admin)
    with db() as c:
        c.execute("DELETE FROM steam_accounts WHERE user_id=?", (user_id(c, name),))
    return {"ok": True, "message": "Steam desconectado. Las horas ya apuntadas se quedan."}


from . import dia, historia, lugares, pc, youtube, zonas  # noqa: E402  (las otras zonas; usan lo de arriba)

SETTINGS.update(zonas.SETTINGS | dia.SETTINGS)
for _z in (zonas, lugares, pc, youtube, dia, historia):
    app.include_router(_z.router)
app.add_middleware(auth.Identity, lookup=session_user, trusted=trusted_user)

# La web (index.html, app.js…) se sirve desde aquí mismo: todo lo que no es /api/ ni /health. La web no lleva nada
# privado: los datos solo salen por /api/, que pide sesión.
from fastapi.staticfiles import StaticFiles  # noqa: E402

app.mount("/", StaticFiles(directory=os.getenv("WEB_DIR", os.path.join(os.path.dirname(__file__), "..", "web")), html=True), name="web")
