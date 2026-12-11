"""Las otras zonas de Rebobina, además de la música: sueño, encargos y servidor (los juegos de Steam viven en main).

· Sueño: cada uno sube el archivo que exporta su reloj o móvil (Mi Fitness de Xiaomi, Health Connect de Android o un
  CSV propio). Nada sale de tu casa: se lee aquí y se guarda en la base de datos.
· Encargos: Rebobina lee cada pocos minutos una dirección que devuelve tus encargos (REBOBINA_TASKS_URL) y si el
  equipo que los hace está encendido. Son de una sola persona (REBOBINA_TASKS_USER).
· Servidor (solo admins): Rebobina apunta cada 5 minutos la foto del servidor que da REBOBINA_SERVER_URL (RAM, CPU,
  procesos, contenedores y discos) y con eso saca medias, picos y quién gasta más.
Los formatos están en docs/fuentes.md.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import statistics
import tempfile
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, Header, HTTPException, Request

import importlib


class _Main:
    """main importa este módulo al final; se lee main cuando se usa, así se puede importar en cualquier orden."""
    def __getattr__(self, name: str) -> Any:
        return getattr(importlib.import_module(f"{__package__}.main"), name)


M = _Main()

router = APIRouter()
MAX_UPLOAD = 60 * 1024 * 1024
TASKS_EVERY, SERVER_EVERY = 300, 300          # s entre lecturas
KEEP_DAYS = 400                               # lo del servidor se guarda algo más de un año

SCHEMA = """
CREATE TABLE IF NOT EXISTS sleep (user_id INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
  deep INTEGER, light INTEGER, rem INTEGER, awake INTEGER, score INTEGER, source TEXT NOT NULL,
  PRIMARY KEY (user_id, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created INTEGER NOT NULL, started INTEGER,
  finished INTEGER, dest TEXT, text TEXT, state TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS pc_up (ts INTEGER PRIMARY KEY, awake INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS srv (ts INTEGER PRIMARY KEY, cpu REAL, mem_used INTEGER, mem_total INTEGER, swap_used INTEGER,
  load1 REAL, temp REAL, uptime INTEGER);
CREATE TABLE IF NOT EXISTS srv_ct (ts INTEGER NOT NULL, name TEXT NOT NULL, mem INTEGER, cpu REAL, PRIMARY KEY (ts, name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS srv_proc (ts INTEGER NOT NULL, name TEXT NOT NULL, mem INTEGER, PRIMARY KEY (ts, name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS srv_disk (ts INTEGER NOT NULL, label TEXT NOT NULL, used INTEGER, total INTEGER, PRIMARY KEY (ts, label)) WITHOUT ROWID;
"""
SETTINGS = {"REBOBINA_TASKS_URL": False, "REBOBINA_TASKS_TOKEN": True, "REBOBINA_TASKS_USER": False,
            "REBOBINA_SERVER_URL": False, "REBOBINA_SERVER_TOKEN": True}
status: dict[str, Any] = {"tasks": None, "server": None, "tasks_error": None, "server_error": None}
_last = {"tasks": 0.0, "server": 0.0}


def init(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)


def cfg(name: str) -> str:
    with M.db() as c:
        return M.setting(c, name)[0]


def local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, M.TZ)


def in_year(ts: float, year: str) -> bool:
    return year == "all" or local(ts).year == int(year)


def check_year(year: str) -> None:
    if year != "all" and not re.fullmatch(r"\d{4}", year):
        raise HTTPException(400, "Año no válido")


def pull(url: str, token: str) -> Any:
    """Lee una fuente propia. El token va en las dos cabeceras más corrientes (vale con que la fuente mire una)."""
    hdr = {"User-Agent": "Rebobina"}
    if token:
        hdr |= {"Authorization": f"Bearer {token}", "X-Internal-Token": token}
    r = httpx.get(url, headers=hdr, timeout=20)
    r.raise_for_status()
    return r.json()


def tick(now: float | None = None) -> None:
    """Desde el bucle de main, cada minuto: cada fuente se lee solo cuando le toca."""
    now = now or time.time()
    for key, every, fn in (("tasks", TASKS_EVERY, poll_tasks), ("server", SERVER_EVERY, poll_server)):
        if now - _last[key] >= every:
            _last[key] = now
            try:
                fn(now)
                status[key + "_error"] = None
            except Exception as exc:  # noqa: BLE001
                status[key + "_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
                print(f"[rebobina] {key}: {exc!r}", flush=True)


# ======================================================================================================== SUEÑO ===
STAGE_KEYS = {"deep": ("deep",), "light": ("light", "shallow"), "rem": ("rem",), "awake": ("awake", "wake_dur", "sober")}


def epoch(v: Any) -> int | None:
    """Fecha en segundos, milisegundos o texto ISO → segundos."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)) or re.fullmatch(r"-?\d+(\.\d+)?", str(v).strip()):
        n = float(v)
        return int(n / 1000) if n > 1e11 else int(n) if n > 1e8 else None
    try:
        d = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    return int((d if d.tzinfo else d.replace(tzinfo=M.TZ)).timestamp())


def num(v: Any) -> float | None:
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None


def session(start: int | None, end: int | None, stages: dict[str, float | None], score: Any, source: str) -> dict | None:
    if not start or not end or end <= start or not 20 * 60 <= end - start <= 20 * 3600:
        return None
    total = (end - start) / 60
    st = {k: v for k, v in stages.items() if v is not None and v >= 0}
    # Las fases pueden venir en segundos o en minutos: si suman mucho más que la noche, eran segundos
    if st and sum(st.values()) > total * 1.5:
        st = {k: v / 60 for k, v in st.items()}
    sc = num(score)
    return {"start": start, "end": end, **{k: round(st[k]) if k in st else None for k in STAGE_KEYS},
            "score": round(sc) if sc is not None and 0 < sc <= 100 else None, "source": source}


def from_json(obj: Any, source: str, out: list[dict]) -> None:
    """Un registro de sueño en JSON (Mi Fitness y parecidos): busca inicio, fin y fases por el nombre de la clave."""
    if isinstance(obj, list):
        for o in obj:
            from_json(o, source, out)
        return
    if not isinstance(obj, dict):
        return
    low = {str(k).lower(): v for k, v in obj.items()}
    pick = lambda *names: next((low[k] for k in low for n in names if k == n), None)  # noqa: E731
    start = epoch(pick("bedtime", "bed_time", "sleep_start", "start_time", "starttime", "start", "begin", "gobedtime"))
    end = epoch(pick("wake_up_time", "wakeup_time", "wake_time", "sleep_end", "end_time", "endtime", "end", "waketime", "leavebedtime"))
    stages = {}
    for k, words in STAGE_KEYS.items():
        stages[k] = next((num(v) for kk, v in low.items() if any(w in kk for w in words) and
                          ("dur" in kk or "time" in kk or "min" in kk) and not isinstance(v, (dict, list))), None)
    s = session(start, end, stages, pick("sleep_score", "score", "sleepscore"), source)
    if s:
        out.append(s)
    for v in low.values():                   # siestas o tramos dentro del registro del día
        if isinstance(v, (list, dict)):
            from_json(v, source, out)


def from_csv(text: str, out: list[dict]) -> None:
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
    if not rows:
        return
    cols = {c.lower().strip(): c for c in rows[0] if c}
    if "key" in cols and "value" in cols:    # exportación de Mi Fitness: una fila por dato, el valor en JSON
        for r in rows:
            if "sleep" in str(r[cols["key"]]).lower():
                try:
                    from_json(json.loads(r[cols["value"]]), "mifitness", out)
                except (ValueError, TypeError):
                    continue
        return
    col = lambda *names: next((cols[c] for c in cols for n in names if n in c), None)  # noqa: E731
    cs, ce = col("inicio", "start", "bedtime", "acost"), col("fin", "end", "wake", "despert")
    if not cs or not ce:
        return
    st = {k: col(*({"deep": ("profund", "deep"), "light": ("liger", "light"), "rem": ("rem",), "awake": ("despierto", "awake")}[k]))
          for k in STAGE_KEYS}
    sc = col("puntu", "score", "nota")
    for r in rows:
        s = session(epoch(r[cs]), epoch(r[ce]), {k: num(r[c]) if c else None for k, c in st.items()}, r[sc] if sc else None, "csv")
        if s:
            out.append(s)


HC_STAGE = {1: "awake", 3: "awake", 7: "awake", 4: "light", 5: "deep", 6: "rem"}


def from_sqlite(path: str, out: list[dict]) -> None:
    """Copia de Health Connect (Android): tabla de sesiones de sueño y, si la hay, la de fases."""
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        sess = next((n for n in names if "sleep_session" in n.lower()), None)
        if not sess:
            return
        scol = [r[1] for r in c.execute(f'PRAGMA table_info("{sess}")')]
        if "start_time" not in scol or "end_time" not in scol:
            return
        stages: list[tuple[int, int, int]] = []
        stab = next((n for n in names if "sleep_stage" in n.lower()), None)
        if stab:
            tcol = [r[1] for r in c.execute(f'PRAGMA table_info("{stab}")')]
            a, b, t = (next((x for x in tcol if x.endswith(s)), None) for s in ("start_time", "end_time", "type"))
            if a and b and t:
                stages = [(epoch(r[0]) or 0, epoch(r[1]) or 0, int(r[2] or 0)) for r in c.execute(f'SELECT "{a}","{b}","{t}" FROM "{stab}"')]
        for st, en in c.execute(f'SELECT start_time, end_time FROM "{sess}"'):
            s0, e0 = epoch(st), epoch(en)
            if not s0 or not e0:
                continue
            m: dict[str, float] = defaultdict(float)
            for a, b, t in stages:
                if a >= s0 and b <= e0 and t in HC_STAGE:
                    m[HC_STAGE[t]] += (b - a) / 60
            s = session(s0, e0, {k: m.get(k) if m else None for k in STAGE_KEYS}, None, "healthconnect")
            if s:
                out.append(s)
    finally:
        c.close()


def parse_upload(name: str, data: bytes) -> list[dict]:
    out: list[dict] = []
    if data[:2] == b"PK":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            for info in z.infolist():
                if info.flag_bits & 0x1:
                    raise HTTPException(400, "El ZIP tiene contraseña. Descomprímelo en el móvil o el PC (Xiaomi te manda la "
                                             "contraseña en el correo) y sube los archivos .csv que trae.")
                if info.file_size > MAX_UPLOAD * 4:
                    continue
                low = info.filename.lower()
                if low.endswith(".csv") and ("sleep" in low or "fitness" in low or "sueño" in low or "sueno" in low or len(z.infolist()) < 4):
                    from_csv(z.read(info).decode("utf-8", "replace"), out)
                elif low.endswith((".db", ".sqlite")):
                    with tempfile.NamedTemporaryFile(suffix=".db") as t:
                        t.write(z.read(info)); t.flush()
                        from_sqlite(t.name, out)
                elif low.endswith(".json"):
                    try:
                        from_json(json.loads(z.read(info)), "json", out)
                    except ValueError:
                        pass
        except zipfile.BadZipFile:
            raise HTTPException(400, "Ese ZIP no se puede abrir") from None
    elif data[:16] == b"SQLite format 3\x00":
        with tempfile.NamedTemporaryFile(suffix=".db") as t:
            t.write(data); t.flush()
            from_sqlite(t.name, out)
    elif name.lower().endswith(".json") or data.lstrip()[:1] in (b"{", b"["):
        try:
            from_json(json.loads(data), "json", out)
        except ValueError:
            raise HTTPException(400, "Ese JSON no se puede leer") from None
    else:
        from_csv(data.decode("utf-8", "replace"), out)
    return out


def merge_sleep(c: sqlite3.Connection, uid: int, found: list[dict]) -> tuple[int, int]:
    """Guarda sin duplicar: una sesión que se solapa más de la mitad con otra ya guardada es la misma noche. Gana la que
    trae fases (si las dos las traen, la nueva)."""
    added = repeated = 0
    for s in sorted(found, key=lambda s: s["start"]):
        old = c.execute("SELECT start, end, deep FROM sleep WHERE user_id=? AND start < ? AND end > ?", (uid, s["end"], s["start"])).fetchall()
        same = [o for o in old if min(o["end"], s["end"]) - max(o["start"], s["start"]) > 0.5 * min(o["end"] - o["start"], s["end"] - s["start"])]
        if same:
            if s["deep"] is None and any(o["deep"] is not None for o in same):
                repeated += 1
                continue
            for o in same:
                c.execute("DELETE FROM sleep WHERE user_id=? AND start=?", (uid, o["start"]))
            repeated += 1
        else:
            added += 1
        c.execute("INSERT OR REPLACE INTO sleep VALUES (?,?,?,?,?,?,?,?,?)",
                  (uid, s["start"], s["end"], s["deep"], s["light"], s["rem"], s["awake"], s["score"], s["source"]))
    return added, repeated


@router.post("/api/sleep/import")
async def sleep_import(request: Request, x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None),
                       x_file_name: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    data = await request.body()
    if not data:
        raise HTTPException(400, "El archivo está vacío")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "El archivo pasa de 60 MB: sube solo el .csv o el .db del sueño")
    found = parse_upload(unquote(x_file_name or ""), data)     # el navegador lo manda con encodeURIComponent
    if not found:
        raise HTTPException(400, "No he encontrado noches en ese archivo. Sirven la exportación de Mi Fitness (los .csv), "
                                 "la copia de Health Connect (.zip o .db) o un CSV con columnas inicio y fin.")
    with M.db() as c:
        added, repeated = merge_sleep(c, M.user_id(c, name), found)
    return {"added": added, "repeated": repeated, "message": f"Listo: {added} noches nuevas y {repeated} que ya estaban (o mejores ahora)."}


@router.delete("/api/sleep")
def sleep_delete(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with M.db() as c:
        n = c.execute("DELETE FROM sleep WHERE user_id=?", (M.user_id(c, name),)).rowcount
    return {"ok": True, "message": f"Borradas {n} noches."}


def clock_min(ts: int, pivot: int = 12) -> float:
    """Minutos desde las 12:00 del mediodía anterior: así las 23:30 y la 01:00 quedan seguidas y se pueden promediar."""
    d = local(ts)
    return ((d.hour - pivot) % 24) * 60 + d.minute


def hhmm(m: float, pivot: int = 12) -> str:
    m = round(m) % 1440
    return f"{(m // 60 + pivot) % 24:02d}:{m % 60:02d}"


def sleep_summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any]:
    rows = [dict(r) for r in c.execute("SELECT * FROM sleep WHERE user_id=? ORDER BY start", (uid,))]
    years = sorted({local(r["end"]).year for r in rows}, reverse=True)
    rows = [r for r in rows if in_year(r["end"], year)]
    for r in rows:
        r["min"] = (r["end"] - r["start"]) / 60
        h = local(r["start"]).hour
        r["nap"] = r["min"] < 180 and 9 <= h < 20
    nights = [r for r in rows if not r["nap"]]
    naps = [r for r in rows if r["nap"]]
    base = {"years": [str(y) for y in years], "nights": len(nights), "naps": len(naps)}
    if not nights:
        return base
    # Una noche por día (el del despertar): si hay dos tramos, se suman
    by_day: dict[str, dict] = {}
    for r in nights:
        d = local(r["end"]).date().isoformat()
        n = by_day.setdefault(d, {"day": d, "min": 0, "start": r["start"], "end": r["end"], "score": r["score"]})
        n["min"] += r["min"]
        n["start"], n["end"] = min(n["start"], r["start"]), max(n["end"], r["end"])
    days = sorted(by_day.values(), key=lambda n: n["day"])
    mins = [n["min"] for n in days]
    beds, wakes = [clock_min(n["start"]) for n in days], [clock_min(n["end"], 0) for n in days]
    months, mcount, wd, wdc = [0.0] * 12, [0] * 12, [0.0] * 7, [0] * 7
    bed_hist = [0] * 12                       # de 18:00 a 05:59, por horas
    for n, b in zip(days, beds):
        d = datetime.fromisoformat(n["day"])
        months[d.month - 1] += n["min"]; mcount[d.month - 1] += 1
        wd[d.weekday()] += n["min"]; wdc[d.weekday()] += 1
        bed_hist[min(11, max(0, int(b // 60) - 6))] += 1
    streak = best = 0
    prev = None
    for n in days:
        d = datetime.fromisoformat(n["day"]).date()
        ok = n["min"] >= 420
        streak = (streak + 1 if prev and (d - prev).days == 1 and streak else 1) if ok else 0
        best = max(best, streak)
        prev = d
    staged = [r for r in nights if r["deep"] is not None]
    st_tot = {k: sum((r[k] or 0) for r in staged) for k in STAGE_KEYS}
    stt = sum(st_tot.values()) or 1
    weekend = [n["min"] for n in days if datetime.fromisoformat(n["day"]).weekday() in (5, 6)]
    weekday = [n["min"] for n in days if datetime.fromisoformat(n["day"]).weekday() < 5]
    longest, shortest = max(days, key=lambda n: n["min"]), min(days, key=lambda n: n["min"])
    scores = [n["score"] for n in days if n["score"]]
    return {**base,
            "avg_min": round(statistics.mean(mins)), "total_min": round(sum(mins)),
            "bedtime": hhmm(statistics.mean(beds)), "wake": hhmm(statistics.mean(wakes), 0),
            "bed_spread": round(statistics.pstdev(beds)) if len(beds) > 1 else 0,
            "good_pct": round(100 * sum(m >= 420 for m in mins) / len(mins)), "best_streak": best,
            "longest": {"day": longest["day"], "min": round(longest["min"])}, "shortest": {"day": shortest["day"], "min": round(shortest["min"])},
            "months": [round(m / k) if k else 0 for m, k in zip(months, mcount)] if year != "all" else None,
            "weekdays": [round(m / k) if k else 0 for m, k in zip(wd, wdc)],
            "weekend_diff": round(statistics.mean(weekend) - statistics.mean(weekday)) if weekend and weekday else None,
            "bed_hist": bed_hist,
            "stages": {k: round(100 * v / stt) for k, v in st_tot.items()} if staged else None,
            "score": round(statistics.mean(scores)) if scores else None,
            "last": [{"day": n["day"], "min": round(n["min"]), "bed": hhmm(clock_min(n["start"])), "wake": hhmm(clock_min(n["end"], 0), 0)}
                     for n in days[-30:]],
            "since": days[0]["day"]}


@router.get("/api/sleep")
def sleep_status(year: str = "all", user: str | None = None, x_auth_user: str | None = Header(default=None),
                 x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin, user)
    check_year(year)
    with M.db() as c:
        return sleep_summary(c, M.user_id(c, name), year)


# ===================================================================================================== ENCARGOS ===
KINDS = [  # (tipo, palabras): el primero que encaja
    ("Vídeo", ("vídeo", "video", "clip", "montaje", "render", "youtube", "obs", "premiere", "davinci", "subtítulo", "subtitulo")),
    ("Presentación", ("powerpoint", "ppt", "diapositiva", "presentación", "presentacion", "slides")),
    ("Código", ("código", "codigo", "script", "programa", "python", "repo", "bug", "compila", "test", "github")),
    ("Diseño", ("canva", "diseño", "diseno", "logo", "miniatura", "póster", "poster", "imagen", "foto", "cartel")),
    ("Música", ("canción", "cancion", "música", "musica", "songscanner", "audio", "mp3", "playlist")),
    ("Documentos", ("documento", "word", "pdf", "resumen", "informe", "excel", "hoja", "tfg", "apuntes", "traduce")),
    ("Sistema", ("windows", "instala", "actualiza", "disco", "limpia", "versión", "version", "driver", "copia", "backup")),
    ("Búsqueda", ("busca", "investiga", "compara", "precio", "averigua", "mira", "qué es", "que es")),
]


def kind_of(text: str) -> str:
    t = (text or "").lower()
    return next((k for k, words in KINDS if any(w in t for w in words)), "Otros")


def poll_tasks(now: float) -> None:
    url, user = cfg("REBOBINA_TASKS_URL"), cfg("REBOBINA_TASKS_USER").lower()
    if not url or not user:
        return
    data = pull(url, cfg("REBOBINA_TASKS_TOKEN"))
    jobs = data.get("jobs") if isinstance(data, dict) else data
    with M.db() as c:
        uid = M.user_id(c, user)
        for j in jobs or []:
            if not isinstance(j, dict) or j.get("id") is None or not epoch(j.get("created")):
                continue
            text = str(j.get("text") or j.get("texto") or "")[:300]
            c.execute("INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?,?,?,?)",
                      (str(j["id"]), uid, epoch(j["created"]), epoch(j.get("started")), epoch(j.get("finished")),
                       str(j.get("dest") or j.get("destino") or "")[:40], text, str(j.get("state") or j.get("estado") or "")[:20],
                       str(j.get("kind") or j.get("tipo") or "") or kind_of(text)))
        pc = data.get("pc") if isinstance(data, dict) else None
        if isinstance(pc, dict) and "awake" in pc:
            c.execute("INSERT OR REPLACE INTO pc_up VALUES (?,?)", (int(now), 1 if pc["awake"] else 0))
    status["tasks"] = M.fmt_ts(now)


def tasks_summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any]:
    rows = [dict(r) for r in c.execute("SELECT * FROM tasks WHERE user_id=? ORDER BY created", (uid,))]
    years = sorted({local(r["created"]).year for r in rows}, reverse=True)
    rows = [r for r in rows if in_year(r["created"], year)]
    ups = c.execute("SELECT ts, awake FROM pc_up ORDER BY ts").fetchall()
    up_months, up_days = [0.0] * 12, set()
    for (ts, aw), nxt in zip(ups, ups[1:] + [None]):
        if aw and in_year(ts, year):
            gap = min((nxt[0] if nxt else ts + TASKS_EVERY) - ts, 2 * TASKS_EVERY)   # sin lecturas no se cuenta como encendido
            up_months[local(ts).month - 1] += gap / 60
            up_days.add(local(ts).date())
    out: dict[str, Any] = {"years": [str(y) for y in years], "total": len(rows),
                           "pc_hours": round(sum(up_months) / 60, 1), "pc_days": len(up_days),
                           "pc_months": [round(m / 60, 1) for m in up_months] if year != "all" else None,
                           "since": local(rows[0]["created"]).date().isoformat() if rows else None, "last_read": status["tasks"],
                           "error": status["tasks_error"]}
    if not rows:
        return out
    done = [r for r in rows if r["state"] == "hecho"]
    durs = [(r, (r["finished"] - r["started"]) / 60) for r in done if r["started"] and r["finished"] and r["finished"] >= r["started"]]
    months, hours, wd = [0] * 12, [0] * 24, [0] * 7
    per_day = Counter()
    for r in rows:
        d = local(r["created"])
        months[d.month - 1] += 1; hours[d.hour] += 1; wd[d.weekday()] += 1
        per_day[d.date().isoformat()] += 1
    busy = per_day.most_common(1)[0]
    longest = max(durs, key=lambda x: x[1]) if durs else None
    return {**out,
            "states": dict(Counter(r["state"] or "?" for r in rows).most_common()),
            "kinds": Counter(r["kind"] for r in rows).most_common(),
            "dests": dict(Counter(r["dest"] or "?" for r in rows).most_common()),
            "ok_pct": round(100 * len(done) / max(1, sum(r["state"] in ("hecho", "fallido") for r in rows))),
            "avg_min": round(statistics.mean(d for _, d in durs), 1) if durs else None,
            "work_hours": round(sum(d for _, d in durs) / 60, 1),
            "longest": {"text": longest[0]["text"][:120], "min": round(longest[1])} if longest else None,
            "busiest": {"day": busy[0], "n": busy[1]},
            "months": months if year != "all" else None, "hours": hours, "weekdays": wd,
            "recent": [{"text": r["text"][:140], "state": r["state"], "dest": r["dest"], "kind": r["kind"],
                        "day": local(r["created"]).strftime("%Y-%m-%d %H:%M")} for r in rows[-12:][::-1]]}


@router.get("/api/tasks")
def tasks_status(year: str = "all", x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    check_year(year)
    owner = cfg("REBOBINA_TASKS_USER").lower()
    if not owner or name != owner:
        raise HTTPException(403, "Los encargos solo los ve su dueño")
    with M.db() as c:
        return tasks_summary(c, M.user_id(c, name), year)


# ===================================================================================================== SERVIDOR ===
def poll_server(now: float) -> None:
    url = cfg("REBOBINA_SERVER_URL")
    if not url:
        return
    s = pull(url, cfg("REBOBINA_SERVER_TOKEN"))
    ts = int(now)
    mem, cpu = s.get("memory") or {}, s.get("cpu") or {}
    temps = [t.get("current") for t in s.get("temps") or [] if isinstance(t, dict) and isinstance(t.get("current"), (int, float))]
    load = cpu.get("load") or [None]
    with M.db() as c:
        c.execute("INSERT OR REPLACE INTO srv VALUES (?,?,?,?,?,?,?,?)",
                  (ts, cpu.get("percent"), mem.get("used"), mem.get("total"), (s.get("swap") or {}).get("used"),
                   load[0] if isinstance(load, list) else None, max(temps) if temps else None, s.get("uptime_seconds")))
        for ct in s.get("containers") or []:
            if ct.get("state", "running") == "running" and ct.get("name") and ct.get("mem_bytes") is not None:
                c.execute("INSERT OR REPLACE INTO srv_ct VALUES (?,?,?,?)", (ts, str(ct["name"])[:80], int(ct["mem_bytes"]), ct.get("cpu_percent")))
        procs: dict[str, int] = defaultdict(int)     # por nombre: los 30 «php-fpm» cuentan juntos
        for p in s.get("processes") or []:
            if p.get("name") and p.get("mem"):
                procs[str(p["name"])[:60]] += int(p["mem"])
        for n, m in sorted(procs.items(), key=lambda x: -x[1])[:15]:
            c.execute("INSERT OR REPLACE INTO srv_proc VALUES (?,?,?)", (ts, n, m))
        for d in s.get("disks") or []:
            if d.get("label") and d.get("total"):
                c.execute("INSERT OR REPLACE INTO srv_disk VALUES (?,?,?,?)", (ts, str(d["label"])[:60], d.get("used"), d.get("total")))
        old, month = ts - KEEP_DAYS * 86400, ts - 30 * 86400
        for t in ("srv", "srv_ct", "srv_proc", "srv_disk", "pc_up"):
            c.execute(f"DELETE FROM {t} WHERE ts < ?", (old,))
            if t != "pc_up":
                # shortcut: pasado un mes queda una lectura por hora (la vista de un año pesa más el último mes); si hace falta exactitud, guardar medias por hora
                c.execute(f"DELETE FROM {t} WHERE ts < ? AND ts % 3600 >= 300", (month,))
    status["server"] = M.fmt_ts(now)


def server_summary(c: sqlite3.Connection, days: int, now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    lo = int(now - days * 86400)
    rows = c.execute("SELECT * FROM srv WHERE ts >= ? ORDER BY ts", (lo,)).fetchall()
    out: dict[str, Any] = {"days": days, "samples": len(rows), "last_read": status["server"], "error": status["server_error"],
                           "configured": bool(cfg("REBOBINA_SERVER_URL"))}
    if not rows:
        return out
    last = rows[-1]
    pct = [100 * r["mem_used"] / r["mem_total"] for r in rows if r["mem_used"] and r["mem_total"]]
    cpus = [r["cpu"] for r in rows if r["cpu"] is not None]
    # Serie para la gráfica: como mucho 90 puntos (media y pico de cada tramo)
    nb = min(90, len(rows))
    span = max(1, (rows[-1]["ts"] - rows[0]["ts"]) / nb)
    series = [{"t": 0, "mem": [], "cpu": []} for _ in range(nb)]
    for r in rows:
        b = series[min(nb - 1, int((r["ts"] - rows[0]["ts"]) / span))]
        if r["mem_used"] and r["mem_total"]:
            b["mem"].append(100 * r["mem_used"] / r["mem_total"])
        if r["cpu"] is not None:
            b["cpu"].append(r["cpu"])
        b["t"] = b["t"] or r["ts"]
    series = [{"t": local(b["t"]).strftime("%d/%m %H:%M"), "mem": round(statistics.mean(b["mem"]), 1) if b["mem"] else None,
               "mem_max": round(max(b["mem"]), 1) if b["mem"] else None, "cpu": round(statistics.mean(b["cpu"]), 1) if b["cpu"] else None}
              for b in series if b["t"]]
    hours: list[list[float]] = [[] for _ in range(24)]
    for r in rows:
        if r["mem_used"] and r["mem_total"]:
            hours[local(r["ts"]).hour].append(100 * r["mem_used"] / r["mem_total"])
    peak = max(rows, key=lambda r: (r["mem_used"] or 0))
    n = len(rows)
    cts = c.execute("SELECT name, SUM(mem) AS s, MAX(mem) AS mx, AVG(cpu) AS cpu, COUNT(*) AS k FROM srv_ct WHERE ts >= ? GROUP BY name "
                    "ORDER BY s DESC LIMIT 15", (lo,)).fetchall()
    procs = c.execute("SELECT name, SUM(mem) AS s, MAX(mem) AS mx FROM srv_proc WHERE ts >= ? GROUP BY name ORDER BY s DESC LIMIT 12", (lo,)).fetchall()
    now_ct = c.execute("SELECT name, mem, cpu FROM srv_ct WHERE ts=? ORDER BY mem DESC LIMIT 10", (last["ts"],)).fetchall()
    now_proc = c.execute("SELECT name, mem FROM srv_proc WHERE ts=? ORDER BY mem DESC LIMIT 10", (last["ts"],)).fetchall()
    disks = []
    for (label,) in c.execute("SELECT DISTINCT label FROM srv_disk WHERE ts >= ?", (lo,)).fetchall():
        first = c.execute("SELECT used, total FROM srv_disk WHERE label=? AND ts >= ? ORDER BY ts LIMIT 1", (label, lo)).fetchone()
        now_d = c.execute("SELECT used, total FROM srv_disk WHERE label=? ORDER BY ts DESC LIMIT 1", (label,)).fetchone()
        disks.append({"label": label, "used": now_d["used"], "total": now_d["total"], "change": (now_d["used"] or 0) - (first["used"] or 0)})
    temps = [r["temp"] for r in rows if r["temp"] is not None]
    return {**out,
            "mem_total": last["mem_total"], "mem_now": last["mem_used"], "mem_avg_pct": round(statistics.mean(pct), 1) if pct else None,
            "mem_max_pct": round(max(pct), 1) if pct else None, "mem_peak_at": local(peak["ts"]).strftime("%Y-%m-%d %H:%M"),
            "cpu_avg": round(statistics.mean(cpus), 1) if cpus else None, "cpu_max": round(max(cpus), 1) if cpus else None,
            "swap_now": last["swap_used"], "temp_max": max(temps) if temps else None, "temp_now": last["temp"],
            "uptime": last["uptime"], "load_now": last["load1"],
            "series": series, "hours": [round(statistics.mean(h), 1) if h else 0 for h in hours],
            "containers": [{"name": r["name"], "avg": int(r["s"] / n), "max": r["mx"], "cpu": round(r["cpu"] or 0, 1),
                            "up_pct": round(100 * r["k"] / n)} for r in cts],
            "processes": [{"name": r["name"], "avg": int(r["s"] / n), "max": r["mx"]} for r in procs],
            "now": {"containers": [dict(r) for r in now_ct], "processes": [dict(r) for r in now_proc]},
            "disks": disks}


@router.get("/api/server")
def server_status(days: int = 7, x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    M.require_admin(x_auth_user, x_auth_admin)
    if days not in (1, 7, 30, 365):
        raise HTTPException(400, "Elige 1, 7, 30 o 365 días")
    with M.db() as c:
        return server_summary(c, days)


def zones_for(name: str, admin: bool) -> dict[str, bool]:
    """Qué pestañas ve cada uno (Música, Juegos y Sueño las ven todos)."""
    owner = cfg("REBOBINA_TASKS_USER").lower()
    return {"tasks": bool(cfg("REBOBINA_TASKS_URL") and owner and owner == name),
            "server": bool(admin and cfg("REBOBINA_SERVER_URL"))}

