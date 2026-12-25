"""Tu año en una sola historia: que cada cifra cuadre, que lo privado no salga en la de compartir y que no se invente nada."""
import json
import re
from datetime import date, timedelta

from test_zonas import H, ts, wr  # noqa: F401

D0 = date(2025, 3, 1)
dd = lambda i: (D0 + timedelta(days=i)).isoformat()  # noqa: E731


def seed(m, name="lola"):
    """60 días seguidos: 10 min de música, 30 min de juego un día sí y otro no… y el día 40, todo a lo grande."""
    with m.db() as c:
        u = m.user_id(c, name)
        a, b = m.track_id(c, "Marea", "Los Faros", "Uno"), m.track_id(c, "Norte", "Brújula", "Dos")
        total = {620: 0, 570: 0}
        for app in total:
            c.execute("INSERT INTO steam VALUES (?,?,?,?,0)", (u, dd(-1), app, f"Juego {app}"))      # punto de partida
        for i in range(60):
            big = i == 40
            for k in range(10 if big else 2 if i % 2 else 1):
                m.add_play(c, u, ts(f"{dd(i)}T18:{k:02d}"), 1, b if dd(i)[5:7] == "04" else a, 1, 600_000)
            c.execute("INSERT INTO steps VALUES (?,?,?,?)", (u, dd(i), 40_000 if big else 10_000, 0))
            if i % 2 or big:
                app = 620 if dd(i)[5:7] == "04" else 570
                total[app] += 300 if big else 30
                c.execute("INSERT INTO steam VALUES (?,?,?,?,?)", (u, dd(i), app, f"Juego {app}", total[app]))
            c.execute("INSERT INTO sleep VALUES (?,?,?,NULL,NULL,NULL,NULL,NULL,'x')", (u, ts(f"{dd(i)}T00:00"), ts(f"{dd(i)}T0{3 if big else 8}:00")))
        c.execute("INSERT INTO yt_videos (user_id, vid, title, channel) VALUES (?,?,?,?)", (u, "aaaaaaaaaaa", "Título secreto", "Canal Secreto"))
        c.execute("INSERT INTO yt_views (user_id, ts, vid, day, hour) VALUES (?,?,?,?,?)", (u, ts(f"{dd(1)}T10:00"), "aaaaaaaaaaa", dd(1), 10))
        c.execute("INSERT INTO pc_apps VALUES (?,?,'pc',?,?)", (u, dd(1), "Programa Secreto", 7200))
        c.execute("INSERT INTO pc_hours VALUES (?,?,'pc',?,?)", (u, dd(1), 10, 3600))
    return u


def get(c, year="2025", share=False, user="lola", admin=False):
    r = c.get(f"/api/story?year={year}" + ("&share=1" if share else ""), headers=H(user, admin))
    assert r.status_code == 200, r.text
    return r.json()


def test_historia_cruza_y_cuadra(wr):  # noqa: F811
    m, c = wr
    seed(m)
    s = get(c)
    # Abril: 15 días impares desde el 1 de abril (i=31) hasta el 29 (i=59) de 30 min, y el 10 de abril (i=40) 300 min
    p = s["games"]["peak"]
    assert p["month"] == 4 and p["minutes"] == 15 * 30 + 300 and p["game"] == "Juego 620" and p["game_minutes"] == p["minutes"]
    assert p["song"]["track"] == "Norte" and p["song"]["plays"] == c.get("/api/wrap?year=2025", headers=H("lola")).json()["top_tracks"][0]["plays"]
    assert s["months"] == [{"month": 3, "artist": "Los Faros"}, {"month": 4, "artist": "Brújula"}]
    # El día raro: cinco zonas a la vez, y lo normal es la mediana
    assert s["odd"]["day"] == dd(40)
    why = {w["zone"]: (w["value"], w["usual"]) for w in s["odd"]["why"]}
    assert why == {"Música": ("1 h 40 min", "20 min"), "Juegos": ("5 h", "30 min"), "Pasos": ("40.000 pasos", "10.000 pasos"), "Sueño": ("3 h", "8 h")}
    # El camino: 59 días de 10.000 pasos y uno de 40.000, a 0,75 m
    r = s["steps"]["road"]
    assert s["steps"]["total"] == 630_000 and r["km"] == 472 and r["place"] == "La Cima de los Vientos" and r["left"] == 737 - 472
    # Los días de juego (impares) suena el doble
    assert {"text": "13 min más de música", "sub": "los días que también juegas"} in s["links"]
    hours = dict(s["hours"])                               # una hora menos de sueño: la noche del cambio de hora
    assert hours["Juegos"] == round((30 * 30 + 300) / 60, 1) and hours["Durmiendo"] == 59 * 8 + 3 - 1 and hours["PC"] == 2
    assert s["pc"]["app"]["name"] == "Programa Secreto" and s["youtube"]["channel"]["name"] == "Canal Secreto"
    assert {x["zone"]: x["days"] for x in s["since"]} == {"Música": 60, "Juegos": 31, "Pasos": 60, "Sueño": 60, "YouTube": 1, "PC": 1}


def test_la_de_compartir_no_lleva_lugares_ni_salud(wr, monkeypatch):  # noqa: F811
    m, c = wr
    seed(m)
    boom = lambda *a: (_ for _ in ()).throw(AssertionError("no se tiene que leer"))  # noqa: E731
    for mod, fn in ((m.lugares, "summary"), (m.zonas, "sleep_summary")):
        monkeypatch.setattr(mod, fn, boom)
    s = get(c, share=True)
    assert s["sleep"] is s["steps"] is s["places"] is None and s["share"] is True
    text = json.dumps(s, ensure_ascii=False)
    assert not re.search(r"Secreto|[Pp]asos?\b|[Ss]ueño|Durmiendo|Viajes|Mordor|Hobbiton", text), text
    assert {w["zone"] for w in s["odd"]["why"]} == {"Música", "Juegos"}
    assert max(s["calendar"].values()) <= 4, "el mapa de días tampoco cuenta las zonas privadas"


def test_solo_la_ve_su_dueno(wr):  # noqa: F811
    m, c = wr
    seed(m)
    assert get(c, user="jefa", admin=True)["since"] == []
    assert c.get("/api/story?year=2025&user=lola", headers=H("jefa", True)).json()["since"] == [], "ni pidiéndola como admin"
    assert c.get("/api/story?year=2025").status_code == 401
    assert all(c.get(f"/api/story?year={y}", headers=H("lola")).status_code in (400, 422) for y in ("all", "0000", "9999", "x", ""))


def test_con_poco_no_se_inventa_nada(wr):  # noqa: F811
    m, c = wr
    empty = get(c)
    assert empty["since"] == [] and empty["odd"] is None and empty["links"] == [] and empty["games"] is None and empty["hours"] == []
    with m.db() as k:
        u = m.user_id(k, "lola")
        for i in range(5):
            m.add_play(k, u, ts(f"{dd(i)}T18:00"), 1, m.track_id(k, "Marea", "Los Faros", ""), 1, 600_000 * (1 + 20 * (i == 3)))
    s = get(c)
    assert s["odd"] is None and s["links"] == [], "con cinco días no hay un «normal»"
    assert s["music"]["minutes"] == 250 and s["since"] == [{"zone": "Música", "day": dd(0), "days": 5}]


def test_lo_que_llega_de_golpe_no_es_un_dia_raro(wr):  # noqa: F811
    m, c = wr
    u = seed(m)
    with m.db() as k:                      # 200 h que Steam suelta en un día
        k.execute("INSERT INTO steam VALUES (?,?,?,?,?)", (u, dd(20), 99, "Prestado", 12_000))
    assert get(c)["odd"]["day"] == dd(40)


def test_horas_del_servidor_solo_para_admins(wr, monkeypatch):  # noqa: F811
    m, c = wr
    monkeypatch.setenv("REBOBINA_SERVER_URL", "http://x")
    with m.db() as k:
        for i in range(24):                # dos horas de lecturas, una cada 5 minutos
            k.execute("INSERT INTO srv (ts) VALUES (?)", (ts("2025-03-01T10:00") + i * 300,))
    assert get(c, admin=True)["server"] == {"hours": 2, "since": "2025-03-01"}
    assert get(c)["server"] is None
