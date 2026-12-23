"""YouTube: lo que has abierto, del historial que exporta Google Takeout. Cada uno sube el suyo y solo lo ve esa persona.

El archivo dice qué abriste y cuándo, no cuánto rato lo viste: aquí no se calculan horas. Los anuncios y YouTube Music se
descartan (la música tiene su pestaña). No se pide nada a Google: ni miniaturas ni nombres.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3
import tempfile
import zipfile
from collections import Counter
from datetime import date
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request

from .dia import plural
from .lugares import elements, texts, when
from .zonas import M, check_year, save_upload, tmp_dir

router = APIRouter()
TABLES = ("yt_views", "yt_videos")
SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_videos (user_id INTEGER NOT NULL, vid TEXT NOT NULL, title TEXT NOT NULL, channel TEXT NOT NULL,
  PRIMARY KEY (user_id, vid)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS yt_views (user_id INTEGER NOT NULL, day TEXT NOT NULL, ts INTEGER NOT NULL, vid TEXT NOT NULL,
  hour INTEGER NOT NULL, PRIMARY KEY (user_id, day, ts, vid)) WITHOUT ROWID;
"""
VIDEO = re.compile(r"[?&]v=([\w-]{6,20})|/shorts/([\w-]{6,20})")
WATCHED = re.compile(r"^(?:Watched|Has visto|Ha visto|Has mirat|Heu mirat)\s+")
HOW = ("En takeout.google.com marca solo «YouTube y YouTube Music», deja solo «historial» y en «Varios formatos» cambia "
       "Historial de HTML a JSON.")


def init(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)


def strip_prefix(titles: list[str]) -> list[str]:
    """Google pone delante «Has visto», en el idioma de la cuenta. Con archivos normales se quita lo que repiten casi todos
    los títulos, sea el idioma que sea; con muy pocos vídeos, solo lo conocido."""
    if len(titles) >= 20 and sum(bool(WATCHED.match(t)) for t in titles) < 0.8 * len(titles):
        for n in (3, 2, 1):
            top, k = Counter(" ".join(t.split()[:n]) for t in titles).most_common(1)[0]
            if top and k >= 0.8 * len(titles):
                return [t[len(top):].strip() if t.startswith(top) else t for t in titles]
    return [WATCHED.sub("", t) for t in titles]


class History:
    def __init__(self) -> None:
        self.views: list[tuple[str, int, int, str, str, str]] = []      # día, ts, hora, vídeo, título, canal
        self.ads = self.music = 0

    def add(self, o: dict) -> None:
        url, t = str(o.get("titleUrl") or ""), when(o.get("time"))
        m = VIDEO.search(url)
        if not m or not t:
            return                                                   # búsquedas, publicaciones, encuestas…
        if o.get("details"):                                         # en YouTube solo lo llevan los anuncios («From Google Ads»)
            self.ads += 1
            return
        if "music.youtube." in url or o.get("header") == "YouTube Music":
            self.music += 1
            return
        sub = o.get("subtitles")
        ch = sub[0].get("name") if isinstance(sub, list) and sub and isinstance(sub[0], dict) else ""
        title = " ".join(str(o.get("title") or "").split())
        self.views.append((t.date().isoformat(), int(t.timestamp()), t.hour, m[1] or m[2], title, str(ch or "")[:120]))


def parse(path: str) -> History:
    h = History()
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                names = [n.lower() for n in z.namelist()]
            if any(n.endswith(".html") for n in names) and not any(n.endswith(".json") for n in names):
                raise HTTPException(400, f"Ese ZIP trae el historial en HTML y hace falta en JSON. {HOW}")
        else:
            with open(path, "rb") as fh:
                if fh.read(200).lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
                    raise HTTPException(400, f"Ese archivo es el HTML y hace falta el JSON. {HOW}")
        for fh in texts(path):
            for _, o in elements(fh, "watch-history"):
                h.add(o)
    except (zipfile.BadZipFile, OSError, EOFError) as exc:
        raise HTTPException(400, "Ese ZIP está roto. Descárgalo otra vez.") from exc
    if not h.views:
        raise HTTPException(400, f"No he encontrado vídeos vistos en ese archivo. {HOW}")
    return h


def save(name: str, h: History) -> dict[str, Any]:
    titles = strip_prefix([v[4] for v in h.views])
    with M.db() as c:
        uid = M.user_id(c, name)
        for (_, _, _, vid, _, ch), t in zip(h.views, titles):
            # Un vídeo borrado llega sin canal y con su dirección por título: no pisa el nombre que ya se supiera
            known = "" if "youtube.com/" in t else t[:300]
            c.execute("INSERT INTO yt_videos VALUES (?,?,?,?) ON CONFLICT(user_id, vid) DO UPDATE SET "
                      "title=CASE WHEN excluded.title='' THEN title ELSE excluded.title END, "
                      "channel=CASE WHEN excluded.channel='' THEN channel ELSE excluded.channel END", (uid, vid, known, ch))
        before = c.total_changes
        c.executemany("INSERT OR IGNORE INTO yt_views VALUES (?,?,?,?,?)", [(uid, d, ts, vid, hr) for d, ts, hr, vid, _, _ in h.views])
        added = c.total_changes - before
    old = len(h.views) - added
    skipped = [t for t in (h.music and f"{M.fmt_n(h.music)} de YouTube Music", h.ads and plural(h.ads, "anuncio", "anuncios")) if t]
    return {"added": added, "repeated": old,
            "message": f"Listo: {plural(added, 'vídeo nuevo', 'vídeos nuevos')}" + (f" y {M.fmt_n(old)} que ya {'estaba' if old == 1 else 'estaban'}" if old else "")
            + "." + (f" Sin contar {' ni '.join(skipped)}." if skipped else "")}


@router.post("/api/youtube/import")
async def youtube_import(request: Request, x_auth_user: str | None = Header(default=None),
                         x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with tempfile.NamedTemporaryFile(dir=tmp_dir()) as t:
        await save_upload(request, t)
        return await asyncio.to_thread(lambda: save(name, parse(t.name)))


def summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any]:
    q, args = "v.user_id=? AND (?='all' OR substr(v.day,1,4)=?)", (uid, year, year)
    join = "yt_views v JOIN yt_videos d ON d.user_id=v.user_id AND d.vid=v.vid"
    out: dict[str, Any] = {"years": [r[0] for r in c.execute("SELECT DISTINCT substr(day,1,4) FROM yt_views WHERE user_id=? ORDER BY 1 DESC", (uid,))]}
    cal = {r[0]: r[1] for r in c.execute(f"SELECT day, COUNT(*) FROM yt_views v WHERE {q} GROUP BY day ORDER BY day", args)}
    out["days"] = len(cal)
    if not cal:
        return out
    hours, months, week = [0] * 24, [0] * 12, [0] * 7
    for h, n in c.execute(f"SELECT hour, COUNT(*) FROM yt_views v WHERE {q} GROUP BY hour", args):
        hours[h] = n
    streak = top_streak = 0
    prev = None
    for d, n in cal.items():
        dd = date.fromisoformat(d)
        months[dd.month - 1] += n
        week[dd.weekday()] += n
        streak = streak + 1 if prev and (dd - prev).days == 1 else 1
        top_streak, prev = max(top_streak, streak), dd
    # «A los que más vuelves»: por días distintos, no por vídeos (una maratón de un día no es volver)
    channels = [dict(r) for r in c.execute(f"SELECT d.channel name, COUNT(DISTINCT v.day) days, COUNT(*) n FROM {join} WHERE {q} "
                                           "AND d.channel!='' GROUP BY d.channel ORDER BY days DESC, n DESC, name LIMIT 15", args)]
    repeats = [dict(r) for r in c.execute(f"SELECT v.vid, d.title, d.channel, COUNT(*) n FROM {join} WHERE {q} AND d.title!='' "
                                          "GROUP BY v.vid HAVING n > 1 ORDER BY n DESC, d.title LIMIT 10", args)]
    n_ch, n_vid = c.execute(f"SELECT COUNT(DISTINCT NULLIF(d.channel,'')), COUNT(DISTINCT v.vid) FROM {join} WHERE {q}", args).fetchone()
    best, total = max(cal.items(), key=lambda x: x[1]), sum(cal.values())
    return {**out, "views": total, "videos": n_vid, "channels_count": n_ch, "channels": channels, "repeats": repeats,
            "since": min(cal), "until": max(cal), "per_day": round(total / len(cal), 1), "best": {"day": best[0], "n": best[1]}, "best_streak": top_streak,
            "hours": hours, "weekdays": week, "months": months if year != "all" else None, "calendar": cal,
            "night_pct": round(100 * sum(hours[:6]) / total)}


@router.get("/api/youtube")
def youtube_status(year: str = "all", x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    # Sin «user»: lo que ves no lo ve ni el admin
    name = M.who(x_auth_user, x_auth_admin)
    check_year(year)
    with M.db() as c:
        return summary(c, M.user_id(c, name), year)


@router.delete("/api/youtube")
def youtube_delete(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with M.db() as c:
        uid = M.user_id(c, name)
        for t in TABLES:
            c.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    return {"ok": True, "message": "Borrado tu historial de YouTube."}
