"""PC: horas por programa, de la exportación de ActivityWatch (gratis y local). Cada uno sube la suya.

Solo se guardan sumas: segundos por día y programa, y por día y hora. Los títulos de las ventanas (webs, documentos,
chats) se descartan al leer. Si está el vigilante de ausencia (aw-watcher-afk), no cuenta el rato en que no estabas.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3
import tempfile
import zipfile
from array import array
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request

from .lugares import elements, number, texts, when
from .zonas import M, check_year, local, save_upload, tmp_dir

router = APIRouter()
TABLES = ("pc_apps", "pc_hours")
SCHEMA = """
CREATE TABLE IF NOT EXISTS pc_apps (user_id INTEGER NOT NULL, day TEXT NOT NULL, host TEXT NOT NULL, app TEXT NOT NULL,
  secs INTEGER NOT NULL, PRIMARY KEY (user_id, day, host, app)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pc_hours (user_id INTEGER NOT NULL, day TEXT NOT NULL, host TEXT NOT NULL, hour INTEGER NOT NULL,
  secs INTEGER NOT NULL, PRIMARY KEY (user_id, day, host, hour)) WITHOUT ROWID;
"""
IGNORE = {"", "unknown", "lockapp", "loginwindow", "logonui", "screensaverengine"}   # bloqueado no es usarlo


def init(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)


def app_name(raw: Any) -> str:
    n = re.sub(r"\.(exe|app)$", "", str(raw or "").strip(), flags=re.I)[:60]
    return "" if n.lower() in IGNORE else n[:1].upper() + n[1:]


def field(head: str, key: str) -> str:
    """El último «clave»: «valor» antes de la lista de eventos: es el del equipo al que pertenecen."""
    found = re.findall(rf'"{key}"\s*:\s*"([^"]*)"', head)
    return found[-1] if found else ""


class Usage:
    def __init__(self) -> None:
        self.index: dict[str, int] = {}
        # por equipo: inicio, duración y programa de cada ventana (en arrays: son millones)
        self.win: dict[str, tuple[array, array, array]] = defaultdict(lambda: (array("d"), array("d"), array("I")))
        self.here: dict[str, list[tuple[float, float]]] = defaultdict(list)       # ratos en los que estabas
        self.afk_hosts: set[str] = set()

    def add(self, head: str, o: dict) -> None:
        kind, host = field(head, "type"), field(head, "hostname") or "pc"
        t, d = when(o.get("timestamp")), number(o.get("duration"))
        data = o.get("data") if isinstance(o.get("data"), dict) else {}
        if not t or not d:
            return
        if kind == "currentwindow":
            if n := app_name(data.get("app")):
                s, l, a = self.win[host]
                s.append(t.timestamp()); l.append(d); a.append(self.index.setdefault(n, len(self.index)))
        elif kind == "afkstatus":
            self.afk_hosts.add(host)
            if data.get("status") == "not-afk":
                self.here[host].append((t.timestamp(), t.timestamp() + d))

    def totals(self) -> tuple[Counter, Counter]:
        """(día, equipo, programa) → segundos y (día, equipo, hora) → segundos."""
        apps, hours, names = Counter(), Counter(), list(self.index)
        for host, (starts, lens, idx) in self.win.items():
            spans: list[list[float]] = []
            for a, b in sorted(self.here[host]):
                if spans and a <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], b)
                else:
                    spans.append([a, b])
            k, prev = 0, 0.0
            for i in sorted(range(len(starts)), key=starts.__getitem__):
                a, b = max(starts[i], prev), starts[i] + lens[i]      # dos ventanas a la vez no cuentan doble
                prev = max(prev, b)
                if host not in self.afk_hosts:
                    parts = [(a, b)]
                else:
                    while k < len(spans) and spans[k][1] <= a:
                        k += 1
                    parts, j = [], k
                    while j < len(spans) and spans[j][0] < b:
                        parts.append((max(a, spans[j][0]), min(b, spans[j][1]))); j += 1
                for x, y in parts:
                    while x < y:                                       # se reparte entre las horas que toca
                        t = local(x)
                        end = min(y, x + 3600 - (t.minute * 60 + t.second + t.microsecond / 1e6))
                        day = t.date().isoformat()
                        apps[day, host, names[idx[i]]] += end - x
                        hours[day, host, t.hour] += end - x
                        x = end if end > x else y
        return apps, hours


def parse(path: str) -> Usage:
    u = Usage()
    try:
        for fh in texts(path):
            for head, o in elements(fh, "events"):
                u.add(head, o)
    except (zipfile.BadZipFile, OSError, EOFError) as exc:
        raise HTTPException(400, "Ese ZIP está roto. Descárgalo otra vez.") from exc
    if not u.win:
        raise HTTPException(400, "No he encontrado programas. En ActivityWatch: Raw Data › Export all buckets as JSON.")
    return u


def save(name: str, u: Usage) -> dict[str, Any]:
    apps, hours = u.totals()
    with M.db() as c:
        uid = M.user_id(c, name)
        for day, host in {k[:2] for k in apps}:      # la copia nueva manda en los días que trae
            for t in TABLES:
                c.execute(f"DELETE FROM {t} WHERE user_id=? AND day=? AND host=?", (uid, day, host))
        c.executemany("INSERT INTO pc_apps VALUES (?,?,?,?,?)", [(uid, *k, round(v)) for k, v in apps.items() if v >= 1])
        c.executemany("INSERT INTO pc_hours VALUES (?,?,?,?,?)", [(uid, *k, round(v)) for k, v in hours.items() if v >= 1])
    days = len({k[0] for k in apps})
    msg = f"Listo: {round(sum(apps.values()) / 3600)} horas en {days} días."
    if set(u.win) - u.afk_hosts:
        msg += " Falta el vigilante de ausencia (aw-watcher-afk): cuenta también el rato con el PC solo."
    return {"days": days, "message": msg}


@router.post("/api/pc/import")
async def pc_import(request: Request, x_auth_user: str | None = Header(default=None),
                    x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with tempfile.NamedTemporaryFile(dir=tmp_dir()) as t:
        await save_upload(request, t)
        return await asyncio.to_thread(lambda: save(name, parse(t.name)))


def summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any]:
    q = "user_id=? AND (?='all' OR substr(day,1,4)=?)"
    args = (uid, year, year)
    out: dict[str, Any] = {"years": [r[0] for r in c.execute("SELECT DISTINCT substr(day,1,4) FROM pc_apps WHERE user_id=? ORDER BY 1 DESC", (uid,))]}
    cal = {r["day"]: r["s"] for r in c.execute(f"SELECT day, SUM(secs) s FROM pc_apps WHERE {q} GROUP BY day ORDER BY day", args)}
    out["days"] = len(cal)
    if not cal:
        return out
    total = sum(cal.values())
    apps = [dict(r) for r in c.execute(f"SELECT app name, SUM(secs) s, COUNT(DISTINCT day) days FROM pc_apps WHERE {q} GROUP BY app ORDER BY s DESC", args)]
    hours = [0] * 24
    for r in c.execute(f"SELECT hour, SUM(secs) s FROM pc_hours WHERE {q} GROUP BY hour", args):
        hours[r["hour"]] = round(r["s"] / 3600)
    months, week, wn = [0] * 12, [0] * 7, [0] * 7
    for d, s in cal.items():
        wd = datetime.fromisoformat(d).weekday()
        months[int(d[5:7]) - 1] += s; week[wd] += s; wn[wd] += 1
    best = max(cal.items(), key=lambda x: x[1])
    return {**out, "minutes": round(total / 60), "avg_min": round(total / 60 / len(cal)), "apps_count": len(apps),
            "apps": [{"name": a["name"], "min": round(a["s"] / 60), "days": a["days"]} for a in apps[:15]],
            "best": {"day": best[0], "min": round(best[1] / 60)}, "since": min(cal), "hours": hours,
            "months": [round(m / 3600) for m in months] if year != "all" else None,
            "weekdays": [round(s / 360 / n) / 10 if n else 0 for s, n in zip(week, wn)],
            "calendar": {d: round(s / 60) for d, s in cal.items()}}


@router.get("/api/pc")
def pc_status(year: str = "all", x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    check_year(year)
    with M.db() as c:
        return summary(c, M.user_id(c, name), year)


@router.delete("/api/pc")
def pc_delete(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with M.db() as c:
        uid = M.user_id(c, name)
        for t in TABLES:
            c.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    return {"ok": True, "message": "Borradas tus horas de PC."}
