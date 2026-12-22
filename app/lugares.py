"""Lugares: tu cronología de Google Maps, leída aquí. Cada uno sube la suya y solo la ve esa persona (ni los admins).

No se pregunta nada a nadie de fuera: las poblaciones y el mapa van dentro (app/geo). De la cronología se guardan las
visitas (dónde, cuándo y si es casa o trabajo), los trayectos (cómo y cuántos metros) y las casillas de ~1 km por las que
pasaste cada día; ni direcciones ni el recorrido exacto. Los formatos están en docs/fuentes.md.
"""
from __future__ import annotations

import asyncio
import gzip
import io
import json
import math
import re
import sqlite3
import tempfile
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from fastapi import APIRouter, Body, Header, HTTPException, Request

from .zonas import M, check_year, save_upload, tmp_dir

router = APIRouter()
TABLES = ("geo_visits", "geo_trips", "geo_cells", "geo_names")
SCHEMA = """
CREATE TABLE IF NOT EXISTS geo_visits (user_id INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL, day TEXT NOT NULL,
  lat REAL NOT NULL, lon REAL NOT NULL, kind TEXT, city TEXT, cc TEXT, PRIMARY KEY (user_id, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS geo_trips (user_id INTEGER NOT NULL, start INTEGER NOT NULL, day TEXT NOT NULL, mode TEXT NOT NULL,
  meters INTEGER NOT NULL, secs INTEGER NOT NULL, PRIMARY KEY (user_id, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS geo_cells (user_id INTEGER NOT NULL, day TEXT NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL,
  PRIMARY KEY (user_id, day, lat, lon)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS geo_names (user_id INTEGER NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL, name TEXT NOT NULL,
  PRIMARY KEY (user_id, lat, lon)) WITHOUT ROWID;
"""
MODES = {  # lo que pone Google → cómo se enseña
    "Andando": ("WALKING", "ON_FOOT", "HIKING"), "Corriendo": ("RUNNING",), "En bici": ("CYCLING", "ON_BICYCLE"),
    "En coche": ("IN_PASSENGER_VEHICLE", "IN_VEHICLE", "IN_CAR", "DRIVING", "IN_TAXI"), "En moto": ("MOTORCYCLING",),
    "En bus": ("IN_BUS",), "En metro": ("IN_SUBWAY",), "En tranvía": ("IN_TRAM",), "En tren": ("IN_TRAIN",),
    "En barco": ("IN_FERRY", "BOATING", "SAILING"), "En avión": ("FLYING",)}
MODE = {g: name for name, gs in MODES.items() for g in gs}


def init(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)


# ======================================================================================= leer JSON enorme por trozos ===
def elements(fh: io.TextIOBase, keys: str) -> Iterator[tuple[str, dict]]:
    """Los objetos de cada lista «clave»: [...] del archivo, de uno en uno, con el texto que iba antes de la lista. Un
    archivo entero en memoria ocupa varias veces su tamaño (hay cronologías de cientos de MB)."""
    dec, mark = json.JSONDecoder(), re.compile(rf'"(?:{keys})"\s*:\s*\[')
    buf = fh.read(1 << 20).lstrip("\ufeff \r\n\t")
    if buf.startswith("["):                      # el archivo es la lista (cronología del iPhone)
        head, pos = "", 1
    else:
        head, pos = None, 0
    while True:
        if head is None:
            m = mark.search(buf, pos)
            if not m:
                more = fh.read(1 << 20)
                if not more:
                    return
                buf, pos = buf[max(pos, len(buf) - 4096):] + more, 0
                continue
            head, pos = buf[max(pos, m.start() - 4096):m.start()], m.end()
        while pos < len(buf) and buf[pos] in " \r\n\t,":
            pos += 1
        if buf[pos:pos + 1] == "]":
            head, pos = None, pos + 1
            continue
        try:
            obj, pos = dec.raw_decode(buf, pos)
        except ValueError:                       # objeto a medias: falta texto
            more = fh.read(1 << 20)
            if not more or len(buf) - pos > 64 << 20:
                return
            buf, pos = buf[pos:] + more, 0
            continue
        if isinstance(obj, dict):
            yield head, obj


def texts(path: str) -> Iterator[io.TextIOBase]:
    """Los .json de un ZIP, o el propio archivo."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                if i.filename.lower().endswith(".json"):
                    if i.flag_bits & 1:
                        raise HTTPException(400, "Ese ZIP tiene contraseña: descomprímelo y sube el .json.")
                    with z.open(i) as raw:
                        yield io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
    else:
        with open(path, encoding="utf-8", errors="replace") as fh:
            yield fh


# =============================================================================================== qué población es ===
def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(min(1, math.sqrt(h)))


class Cities:
    """La población de cada punto. Pesa el tamaño: a 3 km del centro de una ciudad grande estás en ella, no en el
    pueblo de al lado. Se carga al importar y se suelta al acabar."""
    def __init__(self) -> None:
        self.grid: dict[tuple[int, int], list] = defaultdict(list)
        self.seen: dict[tuple[float, float], tuple[str | None, str | None]] = {}
        with gzip.open(Path(__file__).parent / "geo" / "ciudades.tsv.gz", "rt", encoding="utf-8") as fh:
            for line in fh:
                name, cc, la, lo, pop = line.rstrip("\n").split("\t")
                self.grid[math.floor(float(la)), math.floor(float(lo))].append((float(la), float(lo), name, cc, int(pop)))

    def at(self, lat: float, lon: float) -> tuple[str | None, str | None]:
        key = (round(lat, 3), round(lon, 3))
        if key not in self.seen:
            best, out = 1e9, (None, None)
            for i in range(-1, 2):
                for j in range(-1, 2):
                    for la, lo, name, cc, pop in self.grid.get((math.floor(lat) + i, math.floor(lon) + j), ()):
                        d = km((lat, lon), (la, lo))
                        score = d / max(1, (pop / 20_000) ** 0.3)
                        if d <= 30 and score < best:
                            best, out = score, (name, cc)
            self.seen[key] = out
        return self.seen[key]


# ================================================================================================= leer la cronología ===
def coords(v: Any) -> tuple[float, float] | None:
    """«41.38°, 2.17°» (Android), «geo:41.38,2.17» (iPhone) o {latitudeE7, longitudeE7} (Takeout antiguo)."""
    if isinstance(v, dict):
        if "latLng" in v:
            return coords(v["latLng"])
        try:
            la, lo = v["latitudeE7"] / 1e7, v["longitudeE7"] / 1e7
        except (KeyError, TypeError):
            return None
    else:
        n = re.findall(r"-?\d+(?:\.\d+)?", str(v or ""))
        if len(n) < 2:
            return None
        la, lo = float(n[0]), float(n[1])
    return (la, lo) if -90 <= la <= 90 and -180 <= lo <= 180 and (la or lo) else None


def when(v: Any) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    # Con su propia hora local si la trae (de viaje, el día es el de allí); si viene en UTC, la de tu zona
    return d.astimezone(M.TZ) if d.tzinfo is None or str(v).endswith("Z") else d


def number(v: Any) -> float:
    try:
        return max(0.0, float(v))
    except (TypeError, ValueError):
        return 0.0


class Timeline:
    def __init__(self) -> None:
        self.visits: dict[int, tuple] = {}
        self.trips: dict[int, tuple] = {}
        self.cells: set[tuple[str, float, float]] = set()
        self.names: dict[tuple[float, float], str] = {}
        self.days: set[str] = set()

    def cell(self, day: str, p: tuple[float, float] | None) -> None:
        if p:
            self.cells.add((day, round(p[0], 2), round(p[1], 2)))

    def visit(self, a: datetime, b: datetime, p: tuple[float, float] | None, kind: str, name: str = "") -> None:
        if not p or b <= a:
            return
        day, spot = a.date().isoformat(), (round(p[0], 3), round(p[1], 3))      # unos 100 m
        kind = "casa" if kind.endswith("HOME") else "trabajo" if kind.endswith("WORK") else ""
        self.visits[int(a.timestamp())] = (int(b.timestamp()), day, *spot, kind)
        self.days.add(day)
        self.cell(day, p)
        if name:
            self.names[spot] = name[:80]

    def trip(self, a: datetime, b: datetime, meters: Any, mode: Any, *ends: tuple[float, float] | None) -> None:
        day, m = a.date().isoformat(), number(meters)
        if b <= a or not m:
            return
        g = re.sub(r"[ -]+", "_", str(mode or "").strip()).upper()
        self.trips[int(a.timestamp())] = (day, MODE.get(g, "Otros"), int(m), int((b - a).total_seconds()))
        self.days.add(day)
        for p in ends:
            self.cell(day, p)

    def add(self, o: dict) -> None:
        if "placeVisit" in o or "activitySegment" in o:                      # Takeout antiguo (Semantic Location History)
            s = o.get("placeVisit") or o.get("activitySegment") or {}
            a, b = (when((s.get("duration") or {}).get(k)) for k in ("startTimestamp", "endTimestamp"))
            if not a or not b:
                return
            if "placeVisit" in o:
                loc = s.get("location") or {}
                self.visit(a, b, coords(loc), str(loc.get("semanticType") or "").removeprefix("TYPE_"), str(loc.get("name") or ""))
            else:
                self.trip(a, b, s.get("distance"), s.get("activityType"), coords(s.get("startLocation")), coords(s.get("endLocation")))
            return
        a, b = when(o.get("startTime")), when(o.get("endTime"))
        if not a or not b:
            return
        if isinstance(v := o.get("visit"), dict):
            top = v.get("topCandidate") or {}
            if str(v.get("hierarchyLevel") or 0) == "0":                     # nivel 1: una tienda dentro del centro comercial
                self.visit(a, b, coords(top.get("placeLocation")), str(top.get("semanticType") or "").upper().replace(" ", "_"))
        elif isinstance(v := o.get("activity"), dict):
            self.trip(a, b, v.get("distanceMeters"), (v.get("topCandidate") or {}).get("type"), coords(v.get("start")), coords(v.get("end")))
        for p in o.get("timelinePath") or []:
            if isinstance(p, dict) and (pt := coords(p.get("point"))):
                t = when(p.get("time")) or a + timedelta(minutes=number(p.get("durationMinutesOffsetFromStartTime")))
                self.cell(t.date().isoformat(), pt)
                self.days.add(t.date().isoformat())


def parse(path: str) -> Timeline:
    t = Timeline()
    try:
        for fh in texts(path):
            for _, o in elements(fh, "semanticSegments|timelineObjects"):
                t.add(o)
    except (zipfile.BadZipFile, OSError, EOFError) as exc:
        raise HTTPException(400, "Ese ZIP está roto. Descárgalo otra vez.") from exc
    if not t.visits and not t.trips:
        raise HTTPException(400, "No he encontrado visitas ni trayectos. Sirve el archivo de la cronología de Google Maps "
                                 "(Timeline.json en Android, location-history.json en el iPhone).")
    return t


def save(name: str, t: Timeline) -> dict[str, Any]:
    cities = Cities()
    with M.db() as c:
        uid = M.user_id(c, name)
        for d in t.days:                         # la copia nueva manda: sustituye los días que trae y deja los demás
            for table in ("geo_visits", "geo_trips", "geo_cells"):
                c.execute(f"DELETE FROM {table} WHERE user_id=? AND day=?", (uid, d))
        c.executemany("INSERT OR REPLACE INTO geo_visits VALUES (?,?,?,?,?,?,?,?,?)",
                      [(uid, s, *v, *cities.at(v[2], v[3])) for s, v in t.visits.items()])
        c.executemany("INSERT OR REPLACE INTO geo_trips VALUES (?,?,?,?,?,?)", [(uid, s, *v) for s, v in t.trips.items()])
        c.executemany("INSERT OR IGNORE INTO geo_cells VALUES (?,?,?,?)", [(uid, *x) for x in t.cells])
        c.executemany("INSERT OR IGNORE INTO geo_names VALUES (?,?,?,?)", [(uid, *p, n) for p, n in t.names.items()])
    return {"days": len(t.days), "visits": len(t.visits), "trips": len(t.trips),
            "message": f"Listo: {len(t.days)} días, {len(t.visits)} visitas y {len(t.trips)} trayectos."}


@router.post("/api/places/import")
async def places_import(request: Request, x_auth_user: str | None = Header(default=None),
                        x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with tempfile.NamedTemporaryFile(dir=tmp_dir()) as t:
        await save_upload(request, t)
        return await asyncio.to_thread(lambda: save(name, parse(t.name)))


# ========================================================================================================== resumen ===
def summary(c: sqlite3.Connection, uid: int, year: str) -> dict[str, Any]:
    visits = [dict(r) for r in c.execute("SELECT * FROM geo_visits WHERE user_id=? ORDER BY start", (uid,))]
    trips = [dict(r) for r in c.execute("SELECT * FROM geo_trips WHERE user_id=? ORDER BY start", (uid,))]
    years = sorted({r["day"][:4] for r in (*visits, *trips)}, reverse=True)
    names = {(r["lat"], r["lon"]): r["name"] for r in c.execute("SELECT * FROM geo_names WHERE user_id=?", (uid,))}
    first: dict[tuple, str] = {}                 # la primera vez que pisaste cada población
    for v in visits:
        if v["city"]:
            first.setdefault((v["city"], v["cc"]), v["day"])
    inside = lambda r: year == "all" or r["day"][:4] == year  # noqa: E731
    visits, trips = [v for v in visits if inside(v)], [t for t in trips if inside(t)]
    out: dict[str, Any] = {"years": years, "days": len({r["day"] for r in (*visits, *trips)})}
    if not out["days"]:
        return out
    calendar: Counter = Counter()
    modes: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    months = [0.0] * 12
    for t in trips:
        calendar[t["day"]] += t["meters"] / 1000
        months[int(t["day"][5:7]) - 1] += t["meters"] / 1000
        m = modes[t["mode"]]
        m[0] += t["meters"]; m[1] += t["secs"]; m[2] += 1
    spots: dict[tuple, dict] = {}
    cities: dict[tuple, dict] = {}
    for v in visits:
        s = spots.setdefault((v["lat"], v["lon"]), {"lat": v["lat"], "lon": v["lon"], "city": v["city"], "kinds": Counter(), "n": 0, "min": 0})
        s["n"] += 1; s["min"] += (v["end"] - v["start"]) // 60; s["kinds"][v["kind"]] += 1
        if v["city"]:
            g = cities.setdefault((v["city"], v["cc"]), {"days": set(), "lat": [], "lon": []})
            last = min(datetime.fromtimestamp(v["end"], M.TZ).date(), date.fromisoformat(v["day"]) + timedelta(days=366))
            d = date.fromisoformat(v["day"])
            while d <= last:                     # una noche fuera cuenta los dos días
                g["days"].add(d.isoformat()); d += timedelta(days=1)
            g["lat"].append(v["lat"]); g["lon"].append(v["lon"])
    top = sorted(spots.values(), key=lambda s: -s["min"])
    home = next((s for s in top if s["kinds"]["casa"] * 2 > s["n"]), None)
    label = {"casa": "Casa", "trabajo": "Trabajo"}
    places = [{"lat": s["lat"], "lon": s["lon"], "city": s["city"], "n": s["n"], "hours": round(s["min"] / 60),
               "name": names.get((s["lat"], s["lon"])) or label.get(s["kinds"].most_common(1)[0][0])}
              for s in sorted(top, key=lambda s: -s["n"])[:12]]
    towns = sorted(({"name": k[0], "cc": k[1], "days": len(g["days"]), "first": first[k],
                     "lat": round(sum(g["lat"]) / len(g["lat"]), 3), "lon": round(sum(g["lon"]) / len(g["lon"]), 3)}
                    for k, g in cities.items()), key=lambda t: (-t["days"], t["name"]))
    far = max(((km((home["lat"], home["lon"]), (v["lat"], v["lon"])), v) for v in visits), key=lambda x: x[0], default=None) if home else None
    cells = c.execute("SELECT lat, lon, COUNT(*) n FROM geo_cells WHERE user_id=? AND (?='all' OR substr(day,1,4)=?) GROUP BY lat, lon",
                      (uid, year, year)).fetchall()
    best = max(calendar.items(), key=lambda x: x[1], default=None)
    return {**out, "km": round(sum(t["meters"] for t in trips) / 1000),
            "km_ground": round(sum(t["meters"] for t in trips if t["mode"] != "En avión") / 1000),
            "cities_count": len(towns), "countries": [cc for cc, _ in Counter(t["cc"] for t in towns for _ in range(t["days"])).most_common()],
            "new_cities": [t["name"] for t in towns if year != "all" and t["first"][:4] == year] if years and year != years[-1] else [],
            "cities": towns[:60], "places": places,
            "modes": [{"mode": k, "km": round(m / 1000), "hours": round(s / 3600), "n": n}
                      for k, (m, s, n) in sorted(modes.items(), key=lambda x: -x[1][0])],
            "far": {"km": round(far[0]), "city": far[1]["city"], "day": far[1]["day"]} if far and far[0] >= 1 else None,
            "best": {"day": best[0], "km": round(best[1])} if best else None,
            "home": [home["lat"], home["lon"]] if home else [top[0]["lat"], top[0]["lon"]] if top else None,
            "months": [round(m) for m in months] if year != "all" else None,
            "calendar": {d: round(v, 1) for d, v in calendar.items()},
            "cells": [[r["lat"], r["lon"], r["n"]] for r in cells]}


@router.get("/api/places")
def places_status(year: str = "all", x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    # Sin «user»: dónde has estado no lo ve ni el admin
    name = M.who(x_auth_user, x_auth_admin)
    check_year(year)
    with M.db() as c:
        return summary(c, M.user_id(c, name), year)


@router.post("/api/places/name")
def places_name(body: dict[str, Any] = Body(...), x_auth_user: str | None = Header(default=None),
                x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    """Google no pone el nombre de los sitios en el archivo: se lo pones tú. Vacío = quitarlo."""
    user = M.who(x_auth_user, x_auth_admin)
    p = coords(f"{body.get('lat')},{body.get('lon')}")
    text = str(body.get("name") or "").strip()[:80]
    if not p:
        raise HTTPException(400, "Falta el sitio")
    with M.db() as c:
        uid = M.user_id(c, user)
        key = (uid, round(p[0], 3), round(p[1], 3))
        if not c.execute("SELECT 1 FROM geo_visits WHERE user_id=? AND lat=? AND lon=?", key).fetchone():
            raise HTTPException(404, "No tienes ninguna visita a ese sitio")
        c.execute("DELETE FROM geo_names WHERE user_id=? AND lat=? AND lon=?", key)
        if text:
            c.execute("INSERT INTO geo_names VALUES (?,?,?,?)", (*key, text))
    return {"ok": True, "message": "Nombre guardado." if text else "Nombre quitado."}


@router.delete("/api/places")
def places_delete(x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    name = M.who(x_auth_user, x_auth_admin)
    with M.db() as c:
        uid = M.user_id(c, name)
        for t in TABLES:
            c.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    return {"ok": True, "message": "Borrados todos tus lugares."}
