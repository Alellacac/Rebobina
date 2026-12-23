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

import asyncio
import csv
import hmac
import io
import json
import os
import re
import shutil
import sqlite3
import statistics
import tempfile
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, Body, Header, HTTPException, Request

import importlib


class _Main:
    """main importa este módulo al final; se lee main cuando se usa, así se puede importar en cualquier orden."""
    def __getattr__(self, name: str) -> Any:
        return getattr(importlib.import_module(f"{__package__}.main"), name)


M = _Main()

router = APIRouter()
MAX_UPLOAD = 800 * 1024 * 1024         # la copia de Mi Fitness lleva el pulso de cada minuto de años
TASKS_EVERY, SERVER_EVERY = 300, 300          # s entre lecturas
KEEP_DAYS = 400                               # lo del servidor se guarda algo más de un año

SCHEMA = """
CREATE TABLE IF NOT EXISTS sleep (user_id INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,
  deep INTEGER, light INTEGER, rem INTEGER, awake INTEGER, score INTEGER, source TEXT NOT NULL,
  PRIMARY KEY (user_id, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS steps (user_id INTEGER NOT NULL, day TEXT NOT NULL, steps INTEGER NOT NULL, meters INTEGER,
  PRIMARY KEY (user_id, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rhr (user_id INTEGER NOT NULL, day TEXT NOT NULL, bpm INTEGER NOT NULL, PRIMARY KEY (user_id, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS health (user_id INTEGER NOT NULL, day TEXT NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL,
  PRIMARY KEY (user_id, day, metric)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS workouts (user_id INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER, sport TEXT NOT NULL,
  secs INTEGER, meters REAL, kcal REAL, avg_hr INTEGER, max_hr INTEGER, PRIMARY KEY (user_id, start)) WITHOUT ROWID;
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
MI_STATE = {2: "deep", 3: "light", 4: "rem", 5: "awake"}       # «state» de cada tramo de sueño en Mi Fitness


class Found:
    """Lo que sale de un archivo: noches, pasos, pulso, entrenos… por día."""
    def __init__(self) -> None:
        self.sleeps: list[dict] = []
        self.steps: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])   # día → [pasos, metros]
        self.rhr: dict[str, int] = {}
        self.keys: Counter = Counter()
        # Mi Fitness apunta los pasos de cada aparato (reloj y móvil) por separado: sumarlos contaría dos veces el
        # mismo paseo. Se suma por aparato y cada día se queda el que más trae (como hace la app).
        self.dev: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0.0, [0] * 24, 0.0])  # (día, aparato) → pasos, metros, por hora, kcal
        self.seen: set[tuple[str, str, int]] = set()                                       # filas repetidas
        self.hr: dict[str, list[float]] = defaultdict(lambda: [0.0, 0, 999, 0])            # día → suma, n, mín, máx
        self.spo2: dict[str, list[float]] = defaultdict(list)
        self.stress: dict[str, list[float]] = defaultdict(list)
        self.daily: dict[str, dict[str, float]] = defaultdict(dict)                       # día → peso, grasa, vo2…
        self.hours: dict[str, list[int]] = {}
        self.kcal: dict[str, float] = {}
        self.workouts: list[dict] = []

    def finish(self) -> None:
        best: dict[str, list] = {}
        for (d, _), v in self.dev.items():
            if v[0] > best.get(d, [0])[0]:
                best[d] = v
            if v[3] > self.kcal.get(d, 0):
                self.kcal[d] = v[3]
        for d, v in best.items():
            if v[0] > self.steps[d][0]:
                self.steps[d] = [v[0], v[1]]
                self.hours[d] = v[2]
        self.dev.clear(); self.seen.clear()

    def metrics(self) -> dict[str, dict[str, float]]:
        """Día → {métrica: valor}, para guardar en la tabla health."""
        out: dict[str, dict[str, float]] = defaultdict(dict)
        for d, (s, n, lo, hi) in self.hr.items():
            if n:
                out[d].update(hr_avg=round(s / n), hr_min=lo, hr_max=hi)
        for d, v in self.spo2.items():
            out[d].update(spo2=round(statistics.mean(v), 1), spo2_min=min(v))
        for d, v in self.stress.items():
            out[d]["stress"] = round(statistics.mean(v))
        for d, v in self.kcal.items():
            if v:
                out[d]["kcal"] = round(v)
        for d, h in self.hours.items():
            out[d].update({f"h{i:02d}": n for i, n in enumerate(h) if n})
        for d, v in self.daily.items():
            out[d].update(v)
        return out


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


def day_of(ts: int) -> str:
    return local(ts).date().isoformat()


def session(start: int | None, end: int | None, stages: dict[str, float | None], score: Any, source: str) -> dict | None:
    if not start or not end or end <= start or not 20 * 60 <= end - start <= 20 * 3600:
        return None
    total = (end - start) / 60
    st = {k: v for k, v in stages.items() if v is not None and v >= 0}
    # Las fases pueden venir en segundos o en minutos: si suman mucho más que la noche, eran segundos
    if st and sum(st.values()) > total * 1.5:
        st = {k: v / 60 for k, v in st.items()}
    if st and not any(st.values()):
        st = {}                                   # todo ceros: en Mi Fitness es «sin dato», no «cero minutos»
    sc = num(score)
    return {"start": start, "end": end, **{k: round(st[k]) if k in st else None for k in STAGE_KEYS},
            "score": round(sc) if sc is not None and 0 < sc <= 100 else None, "source": source}


def from_json(obj: Any, source: str, f: Found) -> None:
    """Un registro de sueño en JSON (Mi Fitness y parecidos): busca inicio, fin y fases por el nombre de la clave."""
    if isinstance(obj, list):
        for o in obj:
            from_json(o, source, f)
        return
    if not isinstance(obj, dict):
        return
    low = {str(k).lower(): v for k, v in obj.items()}
    pick = lambda *names: next((low[n] for n in names if n in low), None)  # noqa: E731
    start = epoch(pick("bedtime", "bed_time", "sleep_start", "start_time", "starttime", "start", "begin", "gobedtime"))
    end = epoch(pick("wake_up_time", "wakeup_time", "wake_time", "sleep_end", "end_time", "endtime", "end", "waketime", "leavebedtime"))
    stages: dict[str, float | None] = {}
    for k, words in STAGE_KEYS.items():
        stages[k] = next((num(v) for kk, v in low.items() if any(w in kk for w in words) and
                          ("dur" in kk or "time" in kk or "min" in kk) and not isinstance(v, (dict, list))), None)
    items = low.get("items")
    if start and end and isinstance(items, list) and not any(stages.values()):
        m: dict[str, float] = defaultdict(float)     # sin totales: se suman los tramos
        for it in items:
            if isinstance(it, dict) and MI_STATE.get(int(num(it.get("state")) or 0)):
                a, b = epoch(it.get("start_time")), epoch(it.get("end_time"))
                if a and b and b > a:
                    m[MI_STATE[int(num(it["state"]))]] += (b - a) / 60
        stages = {k: m.get(k, 0.0) for k in STAGE_KEYS} if m else stages
    s = session(start, end, stages, pick("sleep_score", "score", "sleepscore"), source)
    if s:
        f.sleeps.append(s)
    for k, v in low.items():                 # un informe del día lleva sus noches y siestas dentro (segment_details)
        if k != "items" and isinstance(v, (list, dict)):
            from_json(v, source, f)


MI_KEYS = {"steps", "calories", "resting_heart_rate", "heart_rate", "single_heart_rate", "spo2", "single_spo2", "stress",
           "single_stress", "weight", "vo2_max"}


def mi_row(key: str, t: Any, value: str, f: Found, only_sleep: bool, sid: str = "") -> None:
    key = key.strip().lower()
    f.keys[key] += 1
    if "sleep" not in key and (only_sleep or key not in MI_KEYS):
        return
    try:
        v = json.loads(value)
    except (ValueError, TypeError):
        return
    if "sleep" in key:
        from_json(v, "mifitness", f)
        return
    if not isinstance(v, dict):
        return
    ts = epoch(v.get("time")) or epoch(v.get("date_time")) or epoch(t)
    if not ts:
        return
    day = day_of(ts)
    if key in ("steps", "calories"):            # cada fila es un minuto (o un rato) de un aparato: se suman
        if (key, sid, ts) in f.seen:
            return
        f.seen.add((key, sid, ts))
        d = f.dev[(day, sid)]
        if key == "steps":
            n = num(v.get("steps")) or 0
            if 0 < n < 50_000:
                d[0] += n
                d[1] += num(v.get("distance")) or 0
                d[2][local(ts).hour] += int(n)
        else:
            k = num(v.get("calories")) or 0
            if 0 < k < 5_000:
                d[3] += k
    elif key == "resting_heart_rate":
        bpm = num(v.get("bpm"))
        if bpm and 25 <= bpm <= 150:
            f.rhr[day] = round(bpm)
    elif key in ("heart_rate", "single_heart_rate"):
        bpm = num(v.get("bpm"))
        if bpm and 20 <= bpm <= 250:
            h = f.hr[day]
            h[0] += bpm; h[1] += 1; h[2] = min(h[2], bpm); h[3] = max(h[3], bpm)
    elif key in ("spo2", "single_spo2"):
        x = num(v.get("spo2"))
        if x and 50 <= x <= 100:
            f.spo2[day].append(x)
    elif key in ("stress", "single_stress"):
        x = num(v.get("stress"))                  # shortcut: campo «stress» (1-100) supuesto, sin copia real que lo confirme
        if x and 0 < x <= 100:
            f.stress[day].append(x)
    elif key == "weight":
        kg, fat = num(v.get("weight")), num(v.get("body_fat_rate"))
        if kg and 20 <= kg <= 300:
            f.daily[day]["weight"] = round(kg, 1)
            if fat and 2 <= fat <= 70:
                f.daily[day]["fat"] = round(fat, 1)
    elif key == "vo2_max":
        x = num(v.get("vo2_max"))
        if x and 10 <= x <= 95:
            f.daily[day]["vo2"] = round(x)


SPORTS = {"outdoor_running": "Correr", "indoor_running": "Cinta", "trail_running": "Trail", "outdoor_walking": "Caminar",
          "indoor_walking": "Caminar (dentro)", "hiking": "Senderismo", "mountaineering": "Montaña", "outdoor_riding": "Bici",
          "indoor_riding": "Bici estática", "pool_swimming": "Natación", "open_water_swimming": "Aguas abiertas",
          "free_training": "Entreno libre", "dumbbell_training": "Pesas", "strength_training": "Fuerza", "hiit": "HIIT",
          "yoga": "Yoga", "pilates": "Pilates", "elliptical": "Elíptica", "rowing_machine": "Remo", "rope_skipping": "Comba",
          "basketball": "Baloncesto", "football": "Fútbol", "soccer": "Fútbol", "badminton": "Bádminton", "tennis": "Tenis",
          "table_tennis": "Ping-pong", "padel": "Pádel", "climbing": "Escalada", "dance": "Baile", "stretching": "Estiramientos"}


def sport_name(key: str) -> str:
    k = key.strip().lower()
    return SPORTS.get(k) or k.replace("_", " ").capitalize() or "Otro"


def mi_sport(key: str, t: Any, value: str, f: Found) -> None:
    """Una fila de sport_record: un entreno con su inicio, fin, duración (s), distancia (m), kcal y pulso."""
    try:
        v = json.loads(value)
    except (ValueError, TypeError):
        return
    if not isinstance(v, dict):
        return
    start = epoch(v.get("start_time")) or epoch(t)
    end = epoch(v.get("end_time"))
    secs = num(v.get("duration")) or ((end - start) if start and end else 0)
    if not start or not 60 <= secs <= 24 * 3600:
        return
    f.workouts.append({"start": start, "end": end or start + int(secs), "sport": sport_name(key), "secs": int(secs),
                       "meters": num(v.get("distance")), "kcal": num(v.get("calories")),
                       "avg_hr": num(v.get("avg_hrm")), "max_hr": num(v.get("max_hrm"))})


def rows_of(text: io.TextIOBase):
    """Filas de un CSV. Algunas copias de Mi Fitness llevan cada línea entera entre comillas: se quitan."""
    for i, row in enumerate(csv.reader(text)):
        if len(row) == 1 and "," in row[0]:
            row = next(csv.reader([row[0]]), [])
        yield [h.strip().lstrip("\ufeff") for h in row] if i == 0 else row


def from_csv(text: io.TextIOBase, f: Found, only_sleep: bool = False, sport: bool = False) -> None:
    rows = rows_of(text)
    head = next(rows, [])
    cols = {c.lower(): i for i, c in enumerate(head) if c}
    if "key" in cols and "value" in cols:    # exportación de Mi Fitness: una fila por dato, el valor en JSON
        ik, iv, it, isd = cols["key"], cols["value"], cols.get("time"), cols.get("sid")
        get = lambda r, i: r[i] if i is not None and i < len(r) else None  # noqa: E731
        for r in rows:
            if len(r) > max(ik, iv):
                if sport:
                    mi_sport(r[ik], get(r, it), r[iv], f)
                else:
                    mi_row(r[ik], get(r, it), r[iv], f, only_sleep, get(r, isd) or "")
        return
    col = lambda *names: next((cols[c] for c in cols for n in names if n in c), None)  # noqa: E731
    cs, ce = col("inicio", "start", "bedtime", "acost"), col("fin", "end", "wake", "despert")
    if cs is None or ce is None:
        return
    st = {k: col(*({"deep": ("profund", "deep"), "light": ("liger", "light"), "rem": ("rem",), "awake": ("despierto", "awake")}[k]))
          for k in STAGE_KEYS}
    sc = col("puntu", "score", "nota")
    get = lambda r, i: r[i] if i is not None and i < len(r) else None  # noqa: E731
    for r in rows:
        s = session(epoch(get(r, cs)), epoch(get(r, ce)), {k: num(get(r, i)) for k, i in st.items()}, get(r, sc), "csv")
        if s:
            f.sleeps.append(s)


HC_STAGE = {1: "awake", 3: "awake", 7: "awake", 4: "light", 5: "deep", 6: "rem"}


def from_sqlite(path: str, f: Found) -> None:
    """Copia de Health Connect (Android): sesiones de sueño, sus fases y los pasos."""
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        cols = lambda t: [r[1] for r in c.execute(f'PRAGMA table_info("{t}")')]  # noqa: E731
        steps = next((n for n in names if "steps_record" in n.lower()), None)
        if steps and {"count", "start_time"} <= set(cols(steps)):
            for n, st in c.execute(f'SELECT count, start_time FROM "{steps}"'):
                ts = epoch(st)
                if ts and n:
                    f.steps[day_of(ts)][0] += n
        sess = next((n for n in names if "sleep_session" in n.lower()), None)
        if not sess or not {"start_time", "end_time"} <= set(cols(sess)):
            return
        stages: list[tuple[int, int, int]] = []
        stab = next((n for n in names if "sleep_stage" in n.lower()), None)
        if stab:
            tcol = cols(stab)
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
                f.sleeps.append(s)
    finally:
        c.close()


def text_of(raw) -> io.TextIOWrapper:
    return io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")


def parse_file(path: str, name: str, password: str, f: Found) -> None:
    with open(path, "rb") as fh:
        magic = fh.read(16)
    if magic[:2] == b"PK":
        import pyzipper   # lee también los ZIP cifrados con AES (así manda Xiaomi su copia)
        try:
            z = pyzipper.AESZipFile(path)
        except zipfile.BadZipFile:
            raise HTTPException(400, "Ese ZIP no se puede abrir. ¿Se descargó entero?") from None
        with z:
            infos = z.infolist()
            if any(i.flag_bits & 0x1 for i in infos):
                if not password:
                    raise HTTPException(400, "Ese ZIP tiene contraseña: escríbela (viene en el correo de Xiaomi) y vuelve a subirlo.")
                z.setpassword(password.encode())
            for info in infos:
                low = info.filename.lower()
                try:
                    if low.endswith(".csv"):
                        with z.open(info) as raw:   # el resumen diario («aggregated») repetiría los pasos: de ahí solo el sueño
                            from_csv(text_of(raw), f, only_sleep="aggregat" in low, sport="sport_record" in low)
                    elif low.endswith((".db", ".sqlite")):
                        with tempfile.NamedTemporaryFile(suffix=".db", dir=tmp_dir()) as t, z.open(info) as raw:
                            shutil.copyfileobj(raw, t); t.flush()
                            from_sqlite(t.name, f)
                    elif low.endswith(".json"):
                        with z.open(info) as raw:
                            from_json(json.load(raw), "json", f)
                except RuntimeError as exc:
                    if "password" in str(exc).lower():
                        raise HTTPException(400, "La contraseña del ZIP no es esa. Cópiala tal cual del correo de Xiaomi.") from None
                    raise
                except ValueError:
                    continue
    elif magic == b"SQLite format 3\x00":
        from_sqlite(path, f)
    elif name.lower().endswith(".json") or magic.lstrip()[:1] in (b"{", b"["):
        try:
            with open(path, "rb") as fh:
                from_json(json.load(fh), "json", f)
        except ValueError:
            raise HTTPException(400, "Ese JSON no se puede leer") from None
    else:
        with open(path, "rb") as raw:
            from_csv(text_of(raw), f, sport="sport_record" in name.lower())
    f.finish()


def tmp_dir() -> str:
    d = os.path.join(M.DATA_DIR, "tmp")          # en la carpeta de datos (el disco grande), no dentro del contenedor
    os.makedirs(d, exist_ok=True)
    return d


async def save_upload(request: Request, t: Any) -> None:
    """Lo que manda el navegador, por trozos, a un archivo temporal (que se borra al acabar)."""
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_UPLOAD:
            raise HTTPException(413, f"El archivo pasa de {MAX_UPLOAD // 2**20} MB")
        t.write(chunk)
    t.flush()
    if not size:
        raise HTTPException(400, "El archivo está vacío")


def parse_upload(name: str, data: bytes, password: str = "") -> Found:
    """Para los tests y para quien tenga el archivo en memoria."""
    f = Found()
    with tempfile.NamedTemporaryFile(dir=tmp_dir()) as t:
        t.write(data); t.flush()
        parse_file(t.name, name, password, f)
    return f


def merge_sleep(c: sqlite3.Connection, uid: int, found: list[dict]) -> tuple[int, int]:
    """Guarda sin duplicar: una sesión que se solapa más de la mitad con otra ya guardada es la misma noche. Gana la que
    trae fases (si las dos las traen, la nueva)."""
    added = repeated = 0
    for s in sorted(found, key=lambda s: s["start"]):
        old = c.execute("SELECT start, end, deep, score FROM sleep WHERE user_id=? AND start < ? AND end > ?", (uid, s["end"], s["start"])).fetchall()
        same = [o for o in old if min(o["end"], s["end"]) - max(o["start"], s["start"]) > 0.5 * min(o["end"] - o["start"], s["end"] - s["start"])]
        if same:
            if s["deep"] is None and any(o["deep"] is not None for o in same):
                repeated += 1
                continue
            s["score"] = s["score"] or next((o["score"] for o in same if o["score"]), None)     # Health Connect no trae la nota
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
                       x_file_name: str | None = Header(default=None), x_zip_password: str | None = Header(default=None)) -> dict[str, Any]:
    """Sube el archivo tal cual (la copia de Mi Fitness puede pesar cientos de MB): se escribe por trozos en la carpeta de
    datos, se lee y se borra."""
    name = M.who(x_auth_user, x_auth_admin)
    f = Found()
    with tempfile.NamedTemporaryFile(dir=tmp_dir()) as t:
        await save_upload(request, t)
        # el navegador manda nombre y contraseña con encodeURIComponent (las cabeceras solo llevan ASCII)
        await asyncio.to_thread(parse_file, t.name, unquote(x_file_name or ""), unquote(x_zip_password or ""), f)
    if not f.sleeps and not f.steps and not f.rhr and not f.workouts and not f.metrics():
        seen = ", ".join(k for k, _ in f.keys.most_common(8))
        raise HTTPException(400, "No he encontrado noches ni pasos en ese archivo." + (f" Trae datos de: {seen}." if seen else
                                 " Sirven la copia de Mi Fitness (el ZIP del correo), la de Health Connect o un CSV con columnas inicio y fin."))
    with M.db() as c:
        uid = M.user_id(c, name)
        added, repeated = merge_sleep(c, uid, f.sleeps)
        for d, (n, meters) in f.steps.items():
            if n:
                c.execute("INSERT OR REPLACE INTO steps VALUES (?,?,?,?)", (uid, d, int(n), int(meters)))
        for d, bpm in f.rhr.items():
            c.execute("INSERT OR REPLACE INTO rhr VALUES (?,?,?)", (uid, d, bpm))
        mets = f.metrics()
        for d, m in mets.items():
            if any(k.startswith("h") and k[1:].isdigit() for k in m):    # la copia nueva manda: fuera las horas viejas del día
                c.execute("DELETE FROM health WHERE user_id=? AND day=? AND metric GLOB 'h[0-9][0-9]'", (uid, d))
            c.executemany("INSERT OR REPLACE INTO health VALUES (?,?,?,?)", [(uid, d, k, v) for k, v in m.items()])
        new_w = 0
        for w in f.workouts:
            new_w += c.execute("INSERT OR IGNORE INTO workouts VALUES (?,?,?,?,?,?,?,?,?)",
                               (uid, w["start"], w["end"], w["sport"], w["secs"], w["meters"], w["kcal"], w["avg_hr"], w["max_hr"])).rowcount
    days = sum(1 for v in f.steps.values() if v[0])
    hr_days = sum(1 for m in mets.values() if "hr_avg" in m)
    parts = [f"{added} noches nuevas" + (f" ({repeated} ya estaban)" if repeated else "") if added or repeated else "",
             f"pasos de {days} días" if days else "", f"pulso de {hr_days} días" if hr_days else "",
             f"pulso en reposo de {len(f.rhr)} días" if f.rhr else "",
             f"{new_w} entrenos nuevos" if new_w else "", f"{len(f.workouts) - new_w} entrenos que ya estaban" if len(f.workouts) > new_w else ""]
    msg = "Listo: " + ", ".join(p for p in parts if p) + "."
    return {"added": added, "repeated": repeated, "step_days": days, "rhr_days": len(f.rhr), "hr_days": hr_days,
            "workouts": new_w, "message": msg}


@router.post("/internal/watch")
def watch_push(body: dict[str, Any] = Body(...), authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """Sueño, pulso y pasos que manda otro servicio propio (p. ej. una app del móvil que lee Health Connect), con el token
    interno. Mandar lo mismo otra vez no duplica nada. El formato está en docs/fuentes.md."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not M.INTERNAL_TOKEN or not hmac.compare_digest(token.encode(), M.INTERNAL_TOKEN.encode()):
        raise HTTPException(403, "Token interno inválido")
    name, nights, days = str(body.get("user") or "").strip().lower(), body.get("nights") or [], body.get("days") or {}
    if not M.NAME_RE.fullmatch(name):
        raise HTTPException(400, "Falta de quién es")
    if not isinstance(nights, list) or not isinstance(days, dict) or len(nights) > 300 or len(days) > 60:
        raise HTTPException(400, "Demasiadas noches o días")
    found = [s for n in nights if isinstance(n, dict) and
             (s := session(epoch(n.get("start")), epoch(n.get("end")), {k: num(n.get(k)) for k in STAGE_KEYS}, n.get("score"), "healthconnect"))]
    limits = {"hr_avg": (20, 250), "hr_min": (20, 250), "hr_max": (20, 250), "rhr": (25, 150), "steps": (1, 150_000)}
    clean: list[tuple[str, dict[str, int]]] = []
    for d, m in days.items():
        try:
            day = date.fromisoformat(d).isoformat()
        except ValueError:
            raise HTTPException(400, f"Día no válido: {d[:20]}") from None
        if isinstance(m, dict):
            clean.append((day, {k: round(v) for k, (a, b) in limits.items() if (v := num(m.get(k))) is not None and a <= v <= b}))
    with M.db() as c:
        uid = M.user_id(c, name)
        added, _ = merge_sleep(c, uid, found)
        for day, m in clean:
            if "rhr" in m:
                c.execute("INSERT OR REPLACE INTO rhr VALUES (?,?,?)", (uid, day, m["rhr"]))
            if "steps" in m:       # nunca baja: si el móvil pierde un permiso, el día no vuelve a cero
                c.execute("INSERT INTO steps VALUES (?,?,?,0) ON CONFLICT(user_id, day) DO UPDATE SET steps=MAX(steps, excluded.steps)", (uid, day, m["steps"]))
            for k, how in (("hr_avg", "excluded.value"), ("hr_min", "MIN(value, excluded.value)"), ("hr_max", "MAX(value, excluded.value)")):
                if k in m:
                    c.execute(f"INSERT INTO health VALUES (?,?,?,?) ON CONFLICT(user_id, day, metric) DO UPDATE SET value={how}", (uid, day, k, m[k]))
        M.kv_set(c, f"watch:{uid}", str(int(time.time())))
    return {"nights": len(found), "added": added, "hr_days": sum("hr_avg" in m for _, m in clean)}


@router.delete("/api/sleep")
def sleep_delete(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with M.db() as c:
        uid = M.user_id(c, name)
        n = c.execute("DELETE FROM sleep WHERE user_id=?", (uid,)).rowcount
        d = c.execute("DELETE FROM steps WHERE user_id=?", (uid,)).rowcount
        for t in ("rhr", "health", "workouts"):
            c.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
        auto = M.kv_get(c, f"watch:{uid}")
    return {"ok": True, "message": f"Borradas {n} noches y los pasos de {d} días."
            + (" Tu móvil volverá a mandar los últimos 30 días: quítale el permiso si no quieres." if auto else "")}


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
            "calendar": {n["day"]: round(n["min"]) for n in days}, "since": days[0]["day"]}


def steps_summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any] | None:
    rows = [dict(r) for r in c.execute("SELECT day, steps, meters FROM steps WHERE user_id=? AND steps > 0 ORDER BY day", (uid,))
            if year == "all" or r["day"][:4] == year]
    hr = [r["bpm"] for r in c.execute("SELECT day, bpm FROM rhr WHERE user_id=? ORDER BY day", (uid,)) if year == "all" or r["day"][:4] == year]
    if not rows and not hr:
        return None
    out: dict[str, Any] = {"rhr": round(statistics.mean(hr)) if hr else None,
                           "rhr_change": (round(statistics.mean(hr[-30:]) - statistics.mean(hr[:30])) if len(hr) >= 60 else None)}
    if not rows:
        return out
    n = [r["steps"] for r in rows]
    months, mc, wd, wc = [0] * 12, [0] * 12, [0] * 7, [0] * 7
    streak = best = 0
    prev = None
    for r in rows:
        d = datetime.fromisoformat(r["day"])
        months[d.month - 1] += r["steps"]; mc[d.month - 1] += 1
        wd[d.weekday()] += r["steps"]; wc[d.weekday()] += 1
        ok = r["steps"] >= 10_000
        streak = (streak + 1 if prev and (d - prev).days == 1 and streak else 1) if ok else 0
        best = max(best, streak)
        prev = d
    top = max(rows, key=lambda r: r["steps"])
    far = max(rows, key=lambda r: r["meters"] or 0)
    days = {r["day"] for r in rows}
    hours, hdays = [0] * 24, set()
    kcal = []
    for r in c.execute("SELECT day, metric, value FROM health WHERE user_id=? AND (metric GLOB 'h[0-9][0-9]' OR metric='kcal')", (uid,)):
        if r["day"] in days:
            if r["metric"] == "kcal":
                kcal.append(r["value"])
            else:
                hours[int(r["metric"][1:])] += r["value"]; hdays.add(r["day"])
    out.update(hours=[round(h / len(hdays)) for h in hours] if hdays else None,
               kcal_avg=round(statistics.mean(kcal)) if kcal else None, kcal_total=round(sum(kcal)) if kcal else None,
               far={"day": far["day"], "km": round((far["meters"] or 0) / 1000, 1)} if far["meters"] else None,
               lazy=sum(x < 3000 for x in n))
    return {**out, "days": len(rows), "total": sum(n), "avg": round(statistics.mean(n)), "km": round(sum(r["meters"] or 0 for r in rows) / 1000),
            "best": {"day": top["day"], "steps": top["steps"]}, "pct_10k": round(100 * sum(x >= 10_000 for x in n) / len(n)), "best_streak": best,
            "months": [round(m / k) if k else 0 for m, k in zip(months, mc)] if year != "all" else None,
            "weekdays": [round(m / k) if k else 0 for m, k in zip(wd, wc)],
            "last": [{"day": r["day"], "steps": r["steps"]} for r in rows[-30:]], "since": rows[0]["day"],
            "calendar": {r["day"]: r["steps"] for r in rows}}


def by_month(pairs: list[tuple[str, float]], how=statistics.mean) -> list[float | None]:
    m: dict[int, list[float]] = defaultdict(list)
    for d, v in pairs:
        m[int(d[5:7]) - 1].append(v)
    return [round(how(m[i]), 1) if m[i] else None for i in range(12)]


def body_summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any]:
    """Pulso, oxígeno, estrés, peso y VO2 máx por día (lo que guarda la tabla health)."""
    got: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for r in c.execute("SELECT day, metric, value FROM health WHERE user_id=? AND metric NOT GLOB 'h[0-9][0-9]' AND metric != 'kcal' "
                       "ORDER BY day", (uid,)):
        if year == "all" or r["day"][:4] == year:
            got[r["metric"]].append((r["day"], r["value"]))
    rhr = [(r["day"], r["bpm"]) for r in c.execute("SELECT day, bpm FROM rhr WHERE user_id=? ORDER BY day", (uid,))
           if year == "all" or r["day"][:4] == year]
    vals = lambda k: [v for _, v in got[k]]  # noqa: E731
    out: dict[str, Any] = {}
    if got["hr_avg"] or rhr:
        top = max(got["hr_max"], key=lambda x: x[1], default=None)
        out["heart"] = {"avg": round(statistics.mean(vals("hr_avg"))) if got["hr_avg"] else None,
                        "max": {"day": top[0], "bpm": round(top[1])} if top else None,
                        "low": round(min(vals("hr_min"))) if got["hr_min"] else None,
                        "rhr": round(statistics.mean(v for _, v in rhr)) if rhr else None,
                        "rhr_best": min(rhr, key=lambda x: x[1]) if rhr else None,
                        "rhr_months": by_month(rhr) if year != "all" and rhr else None,
                        "months": by_month(got["hr_avg"]) if year != "all" and got["hr_avg"] else None,
                        "days": len(got["hr_avg"])}
    if got["spo2"]:
        out["spo2"] = {"avg": round(statistics.mean(vals("spo2")), 1), "min": min(vals("spo2_min") or vals("spo2")),
                       "low_days": sum(v < 95 for v in vals("spo2")), "days": len(got["spo2"])}
    if got["stress"]:
        out["stress"] = {"avg": round(statistics.mean(vals("stress"))), "months": by_month(got["stress"]) if year != "all" else None,
                         "calm": min(got["stress"], key=lambda x: x[1])[0], "tense": max(got["stress"], key=lambda x: x[1])[0]}
    if got["weight"]:
        w = got["weight"]
        out["weight"] = {"first": w[0], "last": w[-1], "change": round(w[-1][1] - w[0][1], 1), "min": min(vals("weight")),
                         "max": max(vals("weight")), "months": by_month(w) if year != "all" else None, "n": len(w),
                         "fat": got["fat"][-1][1] if got["fat"] else None}
    if got["vo2"]:
        out["vo2"] = {"last": got["vo2"][-1][1], "first": got["vo2"][0][1], "best": max(vals("vo2"))}
    return out


def workouts_summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any] | None:
    rows = [dict(r) for r in c.execute("SELECT * FROM workouts WHERE user_id=? ORDER BY start", (uid,)) if in_year(r["start"], year)]
    if not rows:
        return None
    sports: dict[str, dict[str, float]] = {}
    months, hours = [0] * 12, [0] * 24
    for r in rows:
        sp = sports.setdefault(r["sport"], {"n": 0, "min": 0.0, "km": 0.0})
        sp["n"] += 1; sp["min"] += r["secs"] / 60; sp["km"] += (r["meters"] or 0) / 1000
        d = local(r["start"])
        months[d.month - 1] += 1; hours[d.hour] += 1
    longest = max(rows, key=lambda r: r["secs"])
    far = max(rows, key=lambda r: r["meters"] or 0)
    weeks = Counter(local(r["start"]).strftime("%G-%V") for r in rows)
    cal: Counter = Counter()
    for r in rows:
        cal[day_of(r["start"])] += round(r["secs"] / 60)
    return {"n": len(rows), "hours": round(sum(r["secs"] for r in rows) / 3600, 1),
            "km": round(sum(r["meters"] or 0 for r in rows) / 1000, 1), "kcal": round(sum(r["kcal"] or 0 for r in rows)),
            "sports": sorted(({"name": k, "n": v["n"], "min": round(v["min"]), "km": round(v["km"], 1)} for k, v in sports.items()),
                             key=lambda x: -x["min"]),
            "longest": {"sport": longest["sport"], "min": round(longest["secs"] / 60), "day": day_of(longest["start"])},
            "far": {"sport": far["sport"], "km": round(far["meters"] / 1000, 1), "day": day_of(far["start"])} if far["meters"] else None,
            "max_hr": max((r["max_hr"] or 0 for r in rows), default=0) or None,
            "per_week": round(len(rows) / max(1, len(weeks)), 1), "best_week": max(weeks.values()),
            "months": months if year != "all" else None, "clock": hours, "calendar": dict(cal),
            "recent": [{"day": day_of(r["start"]), "sport": r["sport"], "min": round(r["secs"] / 60),
                        "km": round((r["meters"] or 0) / 1000, 1) or None, "kcal": round(r["kcal"]) if r["kcal"] else None}
                       for r in rows[-8:][::-1]]}


@router.get("/api/sleep")
def sleep_status(year: str = "all", user: str | None = None, x_auth_user: str | None = Header(default=None),
                 x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin, user)
    check_year(year)
    with M.db() as c:
        uid = M.user_id(c, name)
        out = sleep_summary(c, uid, year)
        out["steps"] = steps_summary(c, uid, year)
        out.update(body_summary(c, uid, year))
        out["workouts"] = workouts_summary(c, uid, year)
        sy = {r[0][:4] for r in c.execute("SELECT day FROM steps WHERE user_id=? UNION SELECT day FROM health WHERE user_id=? "
                                          "UNION SELECT day FROM rhr WHERE user_id=?", (uid, uid, uid))}
        sy |= {str(local(r[0]).year) for r in c.execute("SELECT start FROM workouts WHERE user_id=?", (uid,))}
        out["years"] = sorted(set(out["years"]) | sy, reverse=True)
        out["auto"] = M.fmt_ts(int(M.kv_get(c, f"watch:{uid}") or 0) or None)
        return out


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
            "busiest": {"day": busy[0], "n": busy[1]}, "calendar": dict(per_day),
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
    per_day: dict[str, list[float]] = defaultdict(list)       # RAM media de cada día, con todo lo guardado
    for r in c.execute("SELECT ts, mem_used, mem_total FROM srv WHERE mem_used AND mem_total"):
        per_day[local(r["ts"]).date().isoformat()].append(100 * r["mem_used"] / r["mem_total"])
    return {**out, "calendar": {d: round(statistics.mean(v), 1) for d, v in per_day.items()},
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

