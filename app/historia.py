"""Tu año en una sola historia: cruza todas las zonas de una persona. Solo la ve ella, ni los admins.

No guarda nada: sale de las tablas de las otras zonas al pedirla. Con share=1 (la versión para compartir) lugares y
salud no se leen siquiera, y de YouTube, el PC y el servidor salen cifras, nunca nombres.
"""
from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Header, HTTPException

from . import lugares, pc, youtube, zonas
from .dia import dur, plural
from .zonas import M, check_year, local

router = APIRouter()
MIN_DAYS = 14                 # con menos días no se sabe qué es «lo normal»
MIN_GROUP = 10                # días a cada lado para comparar «cuando sí» y «cuando no»
STEP_KM = 0.00075             # zancada media, para los días que llegan sin distancia
# km a pie desde Hobbiton (los del «Walking to Mordor Challenge»)
ROAD = [(0, "Hobbiton"), (115, "Los Gamos"), (217, "Bree"), (386, "La Cima de los Vientos"), (737, "Rivendel"), (1284, "Puertas de Moria"),
        (1481, "Lothlórien"), (2107, "Saltos del Rauros"), (2360, "Ciénaga de los Muertos"), (2640, "Minas Morgul"), (2675, "Cirith Ungol"),
        (2863, "Monte del Destino")]
FMT = {"Música": dur, "Juegos": dur, "PC": dur, "Sueño": dur, "Pasos": lambda v: plural(v, "paso", "pasos"),
       "Viajes": lambda v: f"{M.fmt_n(round(v))} km", "YouTube": lambda v: plural(v, "vídeo", "vídeos"), "Taller": lambda v: plural(v, "encargo", "encargos")}


def odd_day(cals: dict[str, dict[str, float]], today: str) -> dict[str, Any] | None:
    """El día que más se salió de lo tuyo: suma, por zona, cuántas veces dobló tu día normal (la mediana). En el sueño
    también cuenta dormir mucho menos."""
    score: Counter = Counter()
    why: dict[str, list] = defaultdict(list)
    for zone, cal in cals.items():
        # Más de 24 h en un día es un apunte atrasado que llegó de golpe, no un día raro
        days = {d: v for d, v in cal.items() if v > 0 and d != today and not (FMT[zone] is dur and v > 1440)}
        if len(days) < MIN_DAYS:
            continue
        usual = statistics.median(days.values())
        for d, v in days.items():
            x = math.log2(v / usual)
            x = min(3, abs(x) if zone == "Sueño" else x)
            if x >= .58:                                      # vez y media
                score[d] += x
                why[d].append((x, {"zone": zone, "value": FMT[zone](v), "usual": FMT[zone](usual)}))
    if not score:
        return None
    best = max(score, key=lambda d: (score[d], d))
    return {"day": best, "why": [w for _, w in sorted(why[best], key=lambda w: -w[0])][:5]}


def compare(values: dict[str, float], yes: set[str]) -> float | None:
    """Media de los días de «yes» menos la del resto; None si hay pocos días o la diferencia es menor del 10 %."""
    a, b = [v for d, v in values.items() if d in yes], [v for d, v in values.items() if d not in yes]
    if min(len(a), len(b)) < MIN_GROUP:
        return None
    ma, mb = statistics.mean(a), statistics.mean(b)
    return ma - mb if abs(ma - mb) >= .1 * mb else None


def road(km: float) -> dict[str, Any]:
    km = round(km)
    i = max(n for n, (k, _) in enumerate(ROAD) if k <= km)
    nxt = ROAD[i + 1] if i + 1 < len(ROAD) else None
    return {"km": km, "total": ROAD[-1][0], "place": ROAD[i][1], "next": nxt[1] if nxt else None, "left": nxt[0] - km if nxt else 0,
            "stops": [k for k, _ in ROAD]}


def story(name: str, admin: bool, year: str, share: bool) -> dict[str, Any]:
    today = datetime.now(M.TZ).date().isoformat()
    music = M.summary(name, year)
    zones = zonas.zones_for(name, admin)
    out: dict[str, Any] = {"year": year, "share": share}
    cals: dict[str, dict[str, float]] = {"Música": music["calendar"]}
    hours = {"Música": music["minutes"] / 60}
    out["music"] = {k: music[k] for k in ("minutes", "plays", "days_count", "artists_count", "top_artists", "top_tracks")} if music["plays"] else None

    # Qué sonó cada mes: el artista por minutos y la canción por veces, igual que en Música
    rows = M.rows_for(name, year)
    keys = M.Keys(rows)
    art_ms, songs, shown, night = defaultdict(Counter), defaultdict(Counter), {}, set()
    for r in rows:
        d = local(r["ts"])
        ak, tk = keys.artist(r["artist"]), keys.track(r)
        if r["artist"] and ak not in M._VARIOUS:
            art_ms[d.month][ak] += r["ms"]
        songs[d.month][tk] += r["n"]
        shown.setdefault(ak, r["artist"])
        if tk not in shown or r["jf"] and not shown[tk]["jf"]:
            shown[tk] = {"track": r["track"], "artist": r["artist"], "id": r["track_id"], "jf": r["jf"]}
        if d.hour < 5:
            night.add(d.date().isoformat())
    out["months"] = [{"month": m, "artist": shown[art_ms[m].most_common(1)[0][0]]} for m in range(1, 13) if art_ms[m]]

    with M.db() as c:
        uid = M.user_id(c, name)
        g = M.steam_summary(c, uid, year)
        out["games"] = None
        if g["minutes"]:
            cals["Juegos"] = g["calendar"]
            hours["Juegos"] = g["minutes"] / 60
            peak = g["months"].index(max(g["months"])) + 1
            by_game: Counter = Counter()
            names = {}
            for r in M.steam_days(c, uid):
                if r["day"][:7] == f"{year}-{peak:02d}":
                    by_game[r["appid"]] += r["minutes"]
                    names[r["appid"]] = r["name"]
            appid, mins = by_game.most_common(1)[0]
            out["games"] = {**{k: g[k] for k in ("minutes", "top", "games_count", "days_played")},
                            "peak": {"month": peak, "minutes": g["months"][peak - 1], "game": names[appid], "appid": appid, "game_minutes": mins, "song": {**shown[songs[peak].most_common(1)[0][0]], "plays": songs[peak].most_common(1)[0][1]} if songs[peak] else None}}

        p = pc.summary(c, uid, year)
        out["pc"] = None
        if p["days"]:
            cals["PC"] = p["calendar"]
            hours["PC"] = p["minutes"] / 60
            out["pc"] = {"minutes": p["minutes"], "avg_min": p["avg_min"], "days": p["days"], "app": None if share else p["apps"][0]}

        y = youtube.summary(c, uid, year)
        out["youtube"] = None
        if y["days"]:
            cals["YouTube"] = y["calendar"]
            out["youtube"] = {"views": y["views"], "channels_count": y["channels_count"], "channel": None if share or not y["channels"] else y["channels"][0]}

        out["tasks"] = out["server"] = None
        if zones["tasks"]:
            t = zonas.tasks_summary(c, uid, year)
            if t["total"]:
                cals["Taller"] = t["calendar"]
                hours["Taller"] = t["work_hours"]
                out["tasks"] = {"total": t["total"], "done": t["states"].get("hecho", 0), "work_hours": t["work_hours"], "kind": t["kinds"][0][0]}
        if zones["server"]:
            n, first = c.execute("SELECT COUNT(DISTINCT ts/3600), MIN(ts) FROM srv WHERE ts>=? AND ts<?", M.year_bounds(int(year))).fetchone()
            if n:
                out["server"] = {"hours": n, "since": local(first).date().isoformat()}

        links = []
        played = set(cals.get("Juegos", {}))
        # Solo desde que se apuntan las dos cosas: antes de conectar Steam no se sabe si jugaste
        since = lambda cal, first: {d: v for d, v in cal.items() if first and d >= first and d != today}  # noqa: E731
        if (x := compare(since(music["calendar"], g["since"]), played)) is not None:
            links.append({"text": f"{dur(abs(x))} {'más' if x > 0 else 'menos'} de música", "sub": "los días que también juegas"})

        out["steps"] = out["sleep"] = out["places"] = None
        if not share:
            sl = zonas.sleep_summary(c, uid, year)
            if sl["nights"]:
                cals["Sueño"] = sl["calendar"]
                hours["Durmiendo"] = sl["total_min"] / 60
                out["sleep"] = {k: sl[k] for k in ("nights", "avg_min", "bedtime", "longest", "shortest")}
                heard = list(music["calendar"])
                if heard and (x := compare({d: v for d, v in sl["calendar"].items() if min(heard) <= d <= max(heard)}, night)) is not None:
                    links.append({"text": f"{dur(abs(x))} {'más' if x > 0 else 'menos'} de sueño", "sub": "con música pasada la medianoche"})
            walk = c.execute("SELECT day, steps, meters FROM steps WHERE user_id=? AND steps>0 AND substr(day,1,4)=? ORDER BY day", (uid, year)).fetchall()
            if walk:
                cals["Pasos"] = {r["day"]: r["steps"] for r in walk}
                out["steps"] = {"total": sum(r["steps"] for r in walk), "days": len(walk),
                                "road": road(sum(r["meters"] / 1000 if r["meters"] else r["steps"] * STEP_KM for r in walk))}
                if (x := compare(since(cals["Pasos"], g["since"]), played)) is not None:
                    links.append({"text": f"{plural(abs(x), 'paso', 'pasos')} {'más' if x > 0 else 'menos'}", "sub": "los días que juegas"})
            pl = lugares.summary(c, uid, year)
            if pl["days"]:
                cals["Viajes"] = pl["calendar"]
                out["places"] = {k: pl[k] for k in ("km", "cities_count", "far")}

    cals = {z: cal for z, cal in cals.items() if cal}
    out["links"] = links
    out["odd"] = odd_day(cals, today)
    out["hours"] = [[k, round(v, 1)] for k, v in sorted(hours.items(), key=lambda x: -x[1]) if v >= .1]
    out["calendar"] = dict(Counter(d for cal in cals.values() for d, v in cal.items() if v > 0))
    out["since"] = [{"zone": z, "day": min(cal), "days": len(cal)} for z, cal in sorted(cals.items(), key=lambda x: min(x[1]))]
    return out


@router.get("/api/story")
def story_status(year: str, share: bool = False, x_auth_user: str | None = Header(default=None), x_auth_admin: str | None = Header(default=None)) -> dict[str, Any]:
    # Sin «user»: junta lo que ni el admin puede ver de otra persona
    name = M.who(x_auth_user, x_auth_admin)
    check_year(year)
    if year == "all" or not 2000 <= int(year) <= date.today().year + 1:
        raise HTTPException(400, "Elige un año")
    return story(name, x_auth_admin == "true", year, share)
