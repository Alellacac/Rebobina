"""Tu día entero: todo lo que Rebobina sabe de una fecha, en una línea de tiempo. Solo lo ve esa persona, ni los admins.

No guarda nada nuevo: junta las tablas de las otras zonas. Las fotos son de Immich (REBOBINA_IMMICH_*, de una sola
persona), se piden al abrir el día y pasan por aquí: la clave no llega al navegador.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Body, Header, HTTPException, Response

from . import spotify
from .zonas import M, cfg, check_year, local

router = APIRouter()
SETTINGS = {"REBOBINA_IMMICH_URL": False, "REBOBINA_IMMICH_KEY": True, "REBOBINA_IMMICH_USER": False}
GAP = 30 * 60                 # con menos de media hora entre medias es el mismo rato
PHOTOS = 250
EVENT = "rebobina.hoy"        # id del aviso «hoy hace un año» en el servicio de avisos (NOTIFY_URL)
# Dónde mirar si un día tiene algo: por día, o por hora exacta
BY_DAY = ("steps", "health", "rhr", "geo_visits", "geo_trips", "pc_apps", "yt_views")
BY_TS = (("plays", "ts"), ("sleep", "end"), ("workouts", "start"), ("tasks", "created"))


def plural(n: float, one: str, many: str) -> str:
    return f"{M.fmt_n(round(n))} {one if round(n) == 1 else many}"


def dur(minutes: float) -> str:
    h, m = divmod(round(minutes), 60)
    return f"{h} h" + (f" {m} min" if m else "") if h else f"{m} min"


def parse_day(text: str) -> date:
    try:
        d = date.fromisoformat(text)
    except ValueError:
        raise HTTPException(400, "Elige un día válido") from None
    if not 2000 <= d.year <= 2099:
        raise HTTPException(400, "Elige un día entre 2000 y 2099")
    return d


def bounds(d: date) -> tuple[int, int]:
    n = d + timedelta(days=1)            # no son siempre 24 h: hay dos días al año con cambio de hora
    return tuple(int(datetime(x.year, x.month, x.day, tzinfo=M.TZ).timestamp()) for x in (d, n))


def groups(rows: list[dict]) -> list[list[dict]]:
    """Junta en un mismo rato lo que va seguido. rows: con «at» y «end», por orden."""
    out: list[list[dict]] = []
    last = 0
    for r in rows:
        if out and r["at"] - last < GAP:
            out[-1].append(r)
        else:
            out.append([r])
            last = 0
        last = max(last, r["end"])
    return out


def item(kind: str, at: int, end: int | None, title: str, sub: str = "", **extra: Any) -> dict[str, Any]:
    clock = lambda x: local(x).strftime("%H:%M")  # noqa: E731
    return {"kind": kind, "at": at, "t": clock(at), "t2": clock(end) if end and end - at >= 60 else None, "title": title, "sub": sub, **extra}


def top_names(names: list[str], n: int = 3) -> str:
    return ", ".join(k for k, _ in Counter(x for x in names if x).most_common(n))


def plays_of(c: sqlite3.Connection, uid: int, lo: int, hi: int) -> list[dict]:
    rows = [dict(r) for r in c.execute("SELECT p.ts, p.src, p.n, p.ms, p.track_id id, t.track, t.artist FROM plays p JOIN tracks t ON t.id=p.track_id "
                                       "WHERE p.user_id=? AND p.ts>=? AND p.ts<? ORDER BY p.ts", (uid, lo, hi))]
    for r in rows:
        secs = r["ms"] // 1000
        # Spotify apunta cuándo acabó la canción; Jellyfin, cuándo empezó
        r["at"] = max(lo, r["ts"] - secs) if r["src"] in (M.SRC["spotify"], M.LIVE) else r["ts"]
        r["end"] = r["at"] + secs // max(1, r["n"])
    return sorted(rows, key=lambda r: r["at"])


def timeline(c: sqlite3.Connection, uid: int, d: date) -> dict[str, Any]:
    lo, hi = bounds(d)
    key, day = (uid, d.isoformat()), d.isoformat()
    items: list[dict] = []
    tiles: list[list[str]] = []
    allday: list[dict] = []

    # Sueño: la noche es del día en que te despiertas
    nights = c.execute("SELECT * FROM sleep WHERE user_id=? AND end>=? AND end<? ORDER BY start", (uid, lo, hi)).fetchall()
    slept = 0.0
    for r in nights:
        mins = (r["end"] - r["start"]) / 60
        slept += mins
        nap = r["start"] >= lo and mins < 180 and 9 <= local(r["start"]).hour < 20
        st = [f"{dur(r[k])} {w}" for k, w in (("deep", "de sueño profundo"), ("rem", "de REM")) if r[k]]
        items.append(item("sueno", r["start"] if nap else r["end"], r["end"] if nap else None, f"Siesta de {dur(mins)}" if nap else f"Te despiertas: {dur(mins)} de sueño",
                          "" if nap else f"Te acostaste a las {local(r['start']):%H:%M}" + (f". {' y '.join(st)}" if st else "")))
    if slept:
        tiles.append([dur(slept), "durmiendo"])
    steps = c.execute("SELECT steps FROM steps WHERE user_id=? AND day=? AND steps>0", key).fetchone()
    if steps:
        tiles.append([M.fmt_n(steps[0]), "pasos"])

    plays = plays_of(c, uid, lo, hi)
    if plays:
        tiles.append([dur(sum(p["ms"] for p in plays) / 60000), "de música"])
    for g in groups(plays):
        n = sum(p["n"] for p in g)
        items.append(item("musica", g[0]["at"], max(p["end"] for p in g), plural(n, "canción", "canciones"), top_names([p["artist"] for p in g]),
                          art=[["t", i] for i in dict.fromkeys(p["id"] for p in g)][:4],
                          list=[{"t": f"{local(p['at']):%H:%M}", "b": p["track"] + (f" ×{p['n']}" if p["n"] > 1 else ""), "s": p["artist"]} for p in g[:200]]))

    games = [g for g in M.steam_days(c, uid) if g["day"] == day]
    if games:
        tiles.append([dur(sum(g["minutes"] for g in games)), "jugando"])
        allday += [{"kind": "juegos", "title": g["name"], "sub": dur(g["minutes"]), "art": ["g", g["appid"]]} for g in sorted(games, key=lambda g: -g["minutes"])]

    names = {(r["lat"], r["lon"]): r["name"] for r in c.execute("SELECT * FROM geo_names WHERE user_id=?", (uid,))}
    for r in c.execute("SELECT * FROM geo_visits WHERE user_id=? AND start<? AND end>? ORDER BY start", (uid, hi, lo)):
        a, b = max(r["start"], lo), min(r["end"], hi)
        title = names.get((r["lat"], r["lon"])) or {"casa": "Casa", "trabajo": "Trabajo"}.get(r["kind"]) or r["city"] or "En algún sitio"
        sub = [r["city"] if r["city"] != title else "", "desde el día anterior" if r["start"] < lo else "", "hasta el día siguiente" if r["end"] > hi else ""]
        items.append(item("lugares", a, b, title, ", ".join(x for x in sub if x)))
    trips = c.execute("SELECT * FROM geo_trips WHERE user_id=? AND day=? ORDER BY start", key).fetchall()
    for r in trips:
        items.append(item("lugares", r["start"], r["start"] + r["secs"], f"{r['mode']}: {str(round(r['meters'] / 1000, 1)).replace('.', ',')} km"))
    if km := sum(r["meters"] for r in trips) / 1000:
        tiles.append([f"{str(round(km, 1)).replace('.', ',')} km", "recorridos"])

    for r in c.execute("SELECT * FROM workouts WHERE user_id=? AND start>=? AND start<? ORDER BY start", (uid, lo, hi)):
        sub = [r["meters"] and f"{str(round(r['meters'] / 1000, 1)).replace('.', ',')} km", r["kcal"] and f"{round(r['kcal'])} kcal", r["avg_hr"] and f"{round(r['avg_hr'])} ppm"]
        items.append(item("entreno", r["start"], r["end"], f"{r['sport']}: {dur(r['secs'] / 60)}", ", ".join(x for x in sub if x)))

    apps = c.execute("SELECT app, SUM(secs) s FROM pc_apps WHERE user_id=? AND day=? GROUP BY app ORDER BY s DESC", key).fetchall()
    if apps:
        tiles.append([dur(sum(a["s"] for a in apps) / 60), "con el PC"])
        hours = [r[0] for r in c.execute("SELECT hour FROM pc_hours WHERE user_id=? AND day=? GROUP BY hour HAVING SUM(secs)>=60 ORDER BY hour", key)]
        allday.append({"kind": "pc", "title": "En el PC", "sub": ", ".join(f"{a['app']} {dur(a['s'] / 60)}" for a in apps[:5] if a["s"] >= 60)
                       + (f". Entre las {hours[0]}:00 y las {hours[-1] + 1}:00" if hours else "")})

    views = [{**dict(r), "at": r["ts"], "end": r["ts"]} for r in c.execute(
        "SELECT v.ts, v.vid, d.title, d.channel FROM yt_views v JOIN yt_videos d ON d.user_id=v.user_id AND d.vid=v.vid WHERE v.user_id=? AND v.day=? ORDER BY v.ts", key)]
    if views:
        tiles.append([M.fmt_n(len(views)), "vídeo de YouTube" if len(views) == 1 else "vídeos de YouTube"])
    for g in groups(views):
        items.append(item("youtube", g[0]["at"], g[-1]["at"], plural(len(g), "vídeo", "vídeos"), top_names([v["channel"] for v in g]),
                          list=[{"t": f"{local(v['ts']):%H:%M}", "b": v["title"] or "Vídeo borrado", "s": v["channel"], "yt": v["vid"]} for v in g[:200]]))

    for r in c.execute("SELECT * FROM tasks WHERE user_id=? AND created>=? AND created<? ORDER BY created", (uid, lo, hi)):
        took = f", {dur((r['finished'] - r['started']) / 60)}" if r["started"] and r["finished"] and r["finished"] - r["started"] >= 60 else ""
        items.append(item("taller", r["created"], None, r["text"] or "Encargo", f"Encargo {(r['state'] or '').replace('_', ' ')}{took}"))

    hr = {r["metric"]: round(r["value"]) for r in c.execute("SELECT metric, value FROM health WHERE user_id=? AND day=? AND metric IN ('hr_avg','hr_min','hr_max')", key)}
    rest = c.execute("SELECT bpm FROM rhr WHERE user_id=? AND day=?", key).fetchone()
    if hr.get("hr_avg") or rest:
        tiles.append([f"{rest[0] if rest else hr['hr_avg']} ppm", ("en reposo" if rest else "de media")
                      + (f" (de {hr['hr_min']} a {hr['hr_max']})" if hr.get("hr_min") and hr.get("hr_max") else "")])
    items.sort(key=lambda i: i["at"])
    return {"day": day, "tiles": tiles, "allday": allday, "items": items}


def has(c: sqlite3.Connection, uid: int, d: date, played: set[str]) -> bool:
    lo, hi = bounds(d)
    return (d.isoformat() in played or any(c.execute(f"SELECT 1 FROM {t} WHERE user_id=? AND day=? LIMIT 1", (uid, d.isoformat())).fetchone() for t in BY_DAY)
            or any(c.execute(f"SELECT 1 FROM {t} WHERE user_id=? AND {k}>=? AND {k}<? LIMIT 1", (uid, lo, hi)).fetchone() for t, k in BY_TS))


def same_day(c: sqlite3.Connection, uid: int, d: date, back: int = 15) -> list[str]:
    """Este mismo día en otros años, si hay algo guardado."""
    out, played = [], {g["day"] for g in M.steam_days(c, uid)}
    for y in range(d.year - 1, d.year - back - 1, -1):
        try:
            o = d.replace(year=y)
        except ValueError:                # 29 de febrero
            continue
        if has(c, uid, o, played):
            out.append(o.isoformat())
    return out


@router.get("/api/day")
def day_status(date: str, x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    # Sin «user»: un día entero dice dónde estuviste y qué hiciste. No lo ve ni el admin
    name, d = M.who(x_auth_user, x_auth_admin), parse_day(date)
    with M.db() as c:
        uid = M.user_id(c, name)
        return {**timeline(c, uid, d), "others": same_day(c, uid, d), "photos": photos_of(name)}


@router.get("/api/day/calendar")
def day_calendar(year: str, x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """De cuántas zonas hay algo cada día del año."""
    name = M.who(x_auth_user, x_auth_admin)
    check_year(year)
    if year == "all":
        raise HTTPException(400, "Elige un año")
    zone = {"steps": "s", "health": "s", "rhr": "s", "geo_visits": "l", "geo_trips": "l"}
    seen: set[tuple[str, str]] = set()
    years: set[str] = set()
    with M.db() as c:
        uid = M.user_id(c, name)
        for t in BY_DAY:
            seen |= {(r[0], zone.get(t, t)) for r in c.execute(f"SELECT DISTINCT day FROM {t} WHERE user_id=? AND substr(day,1,4)=?", (uid, year))}
            years |= {r[0] for r in c.execute(f"SELECT DISTINCT substr(day,1,4) FROM {t} WHERE user_id=?", (uid,))}
        for t, k in BY_TS:                # por cuartos de hora: con años de escuchas son muchas filas
            for (q,) in c.execute(f"SELECT DISTINCT {k}/900 FROM {t} WHERE user_id=? AND {k}>0", (uid,)):
                dd = local(q * 900).date().isoformat()
                years.add(dd[:4])
                if dd[:4] == year:
                    seen.add((dd, t))
        for g in M.steam_days(c, uid):
            years.add(g["day"][:4])
            if g["day"][:4] == year:
                seen.add((g["day"], "steam"))
    return {"years": sorted(years, reverse=True), "calendar": dict(Counter(dd for dd, _ in seen))}


# ======================================================================================================== fotos ===
def photos_of(name: str) -> bool:
    return bool(cfg("REBOBINA_IMMICH_URL") and cfg("REBOBINA_IMMICH_KEY") and cfg("REBOBINA_IMMICH_USER").lower() == name)


def immich(method: str, path: str, **kw: Any) -> httpx.Response:
    try:
        r = httpx.request(method, cfg("REBOBINA_IMMICH_URL").rstrip("/") + path, headers={"x-api-key": cfg("REBOBINA_IMMICH_KEY")}, timeout=30, **kw)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Immich no contesta. Si está apagado, enciéndelo y vuelve a abrir el día.") from exc
    if r.status_code in (401, 403):
        raise HTTPException(502, "Immich no acepta la clave guardada: necesita los permisos asset.read y asset.view.")
    if r.status_code >= 400:
        raise HTTPException(404 if r.status_code == 404 else 502, f"Immich ha contestado {r.status_code}.")
    return r


@router.get("/api/day/photos")
def day_photos(date: str, x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name, d = M.who(x_auth_user, x_auth_admin), parse_day(date)
    if not photos_of(name):
        raise HTTPException(403, "Las fotos solo las ve su dueño")
    lo, hi = bounds(d)
    iso = lambda x: datetime.fromtimestamp(x, M.TZ).isoformat()  # noqa: E731
    # Solo la cronología: lo archivado y la carpeta con candado se quedan en Immich
    a = immich("POST", "/api/search/metadata", json={"takenAfter": iso(lo), "takenBefore": iso(hi - 1), "size": PHOTOS, "order": "asc",
                                                     "visibility": "timeline"}).json()["assets"]
    rows = [{"id": x["id"], "video": x.get("type") == "VIDEO", "at": t, "end": t} for x in a["items"] if (t := M.to_epoch(x.get("fileCreatedAt")))]
    rows.sort(key=lambda r: r["at"])
    return {"more": bool(a.get("nextPage")), "items": [item("fotos", g[0]["at"], g[-1]["at"], plural(len(g), "foto", "fotos"),
                                                            photos=[{"id": r["id"], "video": r["video"], "t": f"{local(r['at']):%H:%M}"} for r in g]) for g in groups(rows)]}


@router.get("/api/photo/{pid}")
def photo(pid: str, big: bool = False, x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> Response:
    if not photos_of(M.who(x_auth_user, x_auth_admin)):
        raise HTTPException(403, "Las fotos solo las ve su dueño")
    if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", pid):
        raise HTTPException(404, "No existe")
    r = immich("GET", f"/api/assets/{pid}/thumbnail", params={"size": "preview" if big else "thumbnail"})
    kind = r.headers.get("content-type", "")
    if not re.fullmatch(r"image/(jpeg|webp|png|avif)", kind):
        raise HTTPException(502, "Immich no ha devuelto una imagen")
    return Response(r.content, media_type=kind, headers={"Cache-Control": "private, max-age=86400"})


# ============================================================================================== «hoy hace un año» ===
def memory(c: sqlite3.Connection, uid: int, today: date) -> tuple[str, str, str] | None:
    """(día, título, texto) del aviso. Va por mensajería: ni lugares, ni salud, ni títulos de vídeos."""
    old = same_day(c, uid, today)
    if not old:
        return None
    d = date.fromisoformat(old[0])
    lo, hi = bounds(d)
    parts = []
    if plays := plays_of(c, uid, lo, hi):
        who = top_names([p["artist"] for p in plays], 1)
        parts.append(f"Escuchaste {plural(sum(p['n'] for p in plays), 'canción', 'canciones')}" + (f", sobre todo de {who}" if who else "") + ".")
    if games := [g for g in M.steam_days(c, uid) if g["day"] == old[0]]:
        g = max(games, key=lambda g: g["minutes"])
        parts.append(f"Jugaste {dur(g['minutes'])} a {g['name']}.")
    n = today.year - d.year
    return old[0], "🕰️ Hoy hace " + ("un año" if n == 1 else f"{n} años"), " ".join([*parts, "Entra para ver el día entero."])


def notify_tick(now: datetime | None = None) -> list[str]:
    """Una vez por minuto: a quien lo tiene activado a esta hora, si ese día de otro año tiene algo."""
    now = now or datetime.now(M.TZ)
    names = (M.notify_call("GET", "/internal/scheduled", params={"event": EVENT, "time": now.strftime("%H:%M"), "date": now.strftime("%m-%d")}) or {}).get("users") or []
    sent = []
    for name in names:
        with M.db() as c:
            m = memory(c, M.user_id(c, name.lower()), now.date())
        if m:
            M.notify_call("POST", "/internal/notify", json={"event": EVENT, "title": m[1], "body": m[2], "users": [name],
                                                             "url": f"{urlsplit(spotify.PUBLIC_URL).path.rstrip('/')}/#dia={m[0]}"})
            sent.append(name)
    return sent


@router.post("/api/day/notice")
def day_notice(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name, at = M.who(x_auth_user, x_auth_admin), str(body.get("time") or "")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise HTTPException(400, "Elige una hora válida")
    if M.notify_call("POST", f"/internal/prefs/{name}", json={"events": {EVENT: bool(body.get("enabled"))}, "times": {EVENT: at}, "prefix": EVENT}) is None:
        raise HTTPException(503, "El bot de avisos no responde: no se ha guardado. Prueba en un rato.")
    return {"message": f"Te avisaremos a las {at} los días que haya algo que recordar." if body.get("enabled") else "Aviso desactivado."}
