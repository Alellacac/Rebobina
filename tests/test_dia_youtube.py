"""Tu día entero, YouTube y lo que llega solo del reloj."""
import io
import json
import time
import zipfile
from datetime import datetime

import httpx
import pytest

from test_lugares_pc import ANDROID, up
from test_zonas import H, ts, wr  # noqa: F401

TOKEN = "t" * 40


def view(title, vid, at, ch="Canal Uno", **k):
    sub = {"subtitles": [{"name": ch, "url": "https://www.youtube.com/channel/x"}]} if ch else {}
    return {"header": "YouTube", "title": title, "titleUrl": f"https://www.youtube.com/watch?v={vid}", "time": at, "products": ["YouTube"], **sub, **k}


def push(c, body, token=TOKEN):
    return c.post("/internal/watch", json=body, headers={"Authorization": f"Bearer {token}"})


def day(c, d, user="lola"):
    r = c.get(f"/api/day?date={d}", headers=H(user))
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------------------------------------- YouTube ---
def test_youtube_cuenta_lo_que_es_y_no_duplica(wr):  # noqa: F811
    m, c = wr
    rows = [view("Has visto Pan casero", "aaaaaaaaaaa", "2025-03-01T23:30:00.000Z"),          # ya es día 2 en Madrid
            view("Has visto Pan casero", "aaaaaaaaaaa", "2025-03-03T10:00:00.000Z"),
            view("Has visto Un corto", "bbbbbbbbbbb", "2025-03-03T11:00:00Z", "Canal Dos"),
            view("Has visto https://www.youtube.com/watch?v=ccccccccccc", "ccccccccccc", "2025-03-04T11:00:00Z", None),
            view("Has visto Compra", "ddddddddddd", "2025-03-04T11:00:00Z", details=[{"name": "From Google Ads"}]),
            view("Has visto Canción", "eeeeeeeeeee", "2025-03-04T11:00:00Z", header="YouTube Music"),
            {"header": "YouTube", "title": "Has buscado pan", "titleUrl": "https://www.youtube.com/results?search_query=pan", "time": "2025-03-04T11:00:00Z"},
            {"title": "sin nada"}]
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("Takeout/YouTube y YouTube Music/historial/watch-history.json", json.dumps(rows))
        z.writestr("Takeout/YouTube y YouTube Music/historial/search-history.json", json.dumps(rows[6:7]))
    r = up(c, "/api/youtube/import", b.getvalue(), name="takeout.zip").json()
    assert r["added"] == 4 and "1 de YouTube Music ni 1 anuncio" in r["message"]
    assert up(c, "/api/youtube/import", rows).json() == {"added": 0, "repeated": 4, "message": "Listo: 0 vídeos nuevos y 4 que ya estaban. Sin contar 1 de YouTube Music ni 1 anuncio."}
    y = c.get("/api/youtube?year=2025", headers=H("lola")).json()
    assert y["views"] == 4 and y["videos"] == 3 and y["channels_count"] == 2 and y["best_streak"] == 3
    assert y["calendar"] == {"2025-03-02": 1, "2025-03-03": 2, "2025-03-04": 1} and y["night_pct"] == 25
    assert y["channels"][0] == {"name": "Canal Uno", "days": 2, "n": 2}
    assert y["repeats"] == [{"vid": "aaaaaaaaaaa", "title": "Pan casero", "channel": "Canal Uno", "n": 2}]
    assert c.get("/api/youtube?user=lola", headers=H("jefa", True)).json() == {"years": [], "days": 0}, "ni el admin"
    c.delete("/api/youtube", headers=H("lola"))
    assert c.get("/api/youtube", headers=H("lola")).json()["days"] == 0


def test_youtube_quita_lo_de_delante_en_cualquier_idioma(wr):  # noqa: F811
    m, _ = wr
    s = m.youtube.strip_prefix
    assert s([f"Hai guardato {i} cose" for i in range(30)])[3] == "3 cose"
    assert s([f"Watched {i} cosas" for i in range(30)] + ["Otra cosa"])[-1] == "Otra cosa"
    assert s([f"{i} sin prefijo" for i in range(30)])[2] == "2 sin prefijo"
    assert s(["Watched Pan"]) == ["Pan"]


@pytest.mark.parametrize("body,says", [(b"<html><body>historial</body></html>", "HTML"), (b"[]", "No he encontrado"), (b"{{{", "")])
def test_youtube_explica_que_falla(wr, body, says):  # noqa: F811
    r = up(wr[1], "/api/youtube/import", body)
    assert r.status_code == 400 and says in r.json()["detail"]
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("Takeout/watch-history.html", "<html>")
    assert "JSON" in up(wr[1], "/api/youtube/import", b.getvalue()).json()["detail"]


def test_youtube_cien_mil_vistas(wr):  # noqa: F811
    m, c = wr
    rows = [view(f"Watched Vídeo {i % 30000}", f"v{i % 30000:010d}", datetime.fromtimestamp(1_600_000_000 + i * 1500).strftime("%Y-%m-%dT%H:%M:%SZ"), f"Canal {i % 900}")
            for i in range(100_000)]
    t = time.time()
    assert up(c, "/api/youtube/import", rows).json()["added"] == 100_000
    assert time.time() - t < 60
    t = time.time()
    assert c.get("/api/youtube?year=all", headers=H("lola")).json()["views"] == 100_000
    d = day(c, "2021-05-05")
    assert time.time() - t < 5 and sum(len(i["list"]) for i in d["items"]) > 40


# ----------------------------------------------------------------------------------------------------- reloj y móvil ---
def test_lo_del_reloj_entra_solo_con_el_token(wr):  # noqa: F811
    m, c = wr
    night = {"start": ts("2025-03-01T23:30"), "end": ts("2025-03-02T07:30"), "deep": 90, "light": 250, "rem": 100, "awake": 40}
    body = {"user": "Lola", "nights": [night], "days": {"2025-03-02": {"hr_avg": 70, "hr_min": 48, "hr_max": 140, "rhr": 55, "steps": 8000}}}
    assert push(c, body).status_code == 403, "sin token configurado no entra nadie"
    m.INTERNAL_TOKEN = TOKEN
    assert push(c, body, "otro").status_code == 403 and push(c, body, "").status_code == 403
    assert push(c, body).json() == {"nights": 1, "added": 1, "hr_days": 1}
    body["days"]["2025-03-02"] = {"steps": 10, "hr_avg": 9999, "hr_min": 60}
    assert push(c, body).json()["added"] == 0, "cada hora llega lo mismo"
    s = c.get("/api/sleep?year=2025", headers=H("lola")).json()
    assert s["nights"] == 1 and s["auto"]
    d = day(c, "2025-03-02")
    assert ["8 h", "durmiendo"] in d["tiles"] and ["8.000", "pasos"] in d["tiles"], "los pasos no bajan"
    assert ["55 ppm", "en reposo (de 48 a 140)"] in d["tiles"]
    for bad in ({**body, "user": "../x"}, {**body, "days": {"ayer": {}}}, {**body, "nights": [{}] * 301}, {**body, "nights": "x"}):
        assert push(c, bad).status_code == 400
    assert push(c, {"user": "lola", "nights": [{"start": "x"}, 3, {"start": night["end"], "end": night["start"]}], "days": {"2025-03-02": 4}}).json()["nights"] == 0
    assert "30 días" in c.delete("/api/sleep", headers=H("lola")).json()["message"]


def test_lo_del_reloj_no_borra_la_nota_de_mi_fitness(wr):  # noqa: F811
    m, c = wr
    m.INTERNAL_TOKEN = TOKEN
    a, b = ts("2025-03-01T23:30"), ts("2025-03-02T07:30")
    with m.db() as con:
        uid = m.user_id(con, "lola")
        m.zonas.merge_sleep(con, uid, [m.zonas.session(a, b, dict.fromkeys(m.zonas.STAGE_KEYS), 88, "mifitness")])
    push(c, {"user": "lola", "nights": [{"start": a + 60, "end": b, "deep": 90, "light": 250, "rem": 100, "awake": 40}]})
    with m.db() as con:
        assert [tuple(r) for r in con.execute("SELECT score, deep FROM sleep")] == [(88, 90)]


# ------------------------------------------------------------------------------------------------------ el día entero ---
def test_tu_dia_junta_todas_las_zonas_y_es_solo_tuyo(wr):  # noqa: F811
    m, c = wr
    m.INTERNAL_TOKEN = TOKEN
    up(c, "/api/places/import", ANDROID)
    up(c, "/api/youtube/import", [view("Has visto Pan", "aaaaaaaaaaa", "2025-03-02T20:00:00Z"), view("Has visto Pez", "bbbbbbbbbbb", "2025-03-02T20:10:00Z")])
    push(c, {"user": "lola", "nights": [{"start": ts("2025-03-02T00:30"), "end": ts("2025-03-02T08:00")}], "days": {}})
    with m.db() as con:
        uid = m.user_id(con, "lola")
        con.execute("INSERT INTO tracks(id,track,artist,album) VALUES (1,'Sol','Grupo','Disco')")
        for t in ("2025-03-02T10:03", "2025-03-02T10:06", "2025-03-02T19:03"):
            con.execute("INSERT INTO plays(user_id,ts,track_id,ms,n,src) VALUES (?,?,1,180000,1,1)", (uid, ts(t)))
        con.executemany("INSERT INTO steam VALUES (?,?,?,?,?)", [(uid, "2025-03-01", 7, "Juego", 100), (uid, "2025-03-02", 7, "Juego", 190)])
        con.execute("INSERT INTO pc_apps VALUES (?,'2025-03-02','pc','Editor',7200)", (uid,))
    d = day(c, "2025-03-02")
    assert [i["kind"] for i in d["items"]] == ["lugares", "sueno", "lugares", "musica", "lugares", "musica", "youtube"]
    music = [i for i in d["items"] if i["kind"] == "musica"]
    assert music[0]["title"] == "2 canciones" and music[0]["t"] == "10:00" and music[0]["t2"] == "10:06"
    assert [i["kind"] for i in d["allday"]] == ["juegos", "pc"] and d["allday"][0]["sub"] == "1 h 30 min"
    assert d["items"][0]["sub"] == "Barcelona, desde el día anterior" and d["items"][0]["title"] == "Casa"
    assert day(c, "2026-03-02")["others"] == ["2025-03-02"]
    cal = c.get("/api/day/calendar?year=2025", headers=H("lola")).json()
    assert cal["years"] == ["2026", "2025"] and cal["calendar"]["2025-03-02"] == 6
    x = c.get("/api/day?date=2025-03-02&user=lola", headers=H("jefa", True)).json()
    assert not x["items"] and not x["allday"] and not x["tiles"] and not x["photos"]
    for bad in ("2025-02-30", "hoy", "1200-01-01"):
        assert c.get(f"/api/day?date={bad}", headers=H("lola")).status_code == 400


def test_los_dias_de_cambio_de_hora_y_el_29_de_febrero(wr):  # noqa: F811
    m, c = wr
    from datetime import date
    assert [(b - a) // 3600 for a, b in (m.dia.bounds(date(2025, 3, 30)), m.dia.bounds(date(2025, 10, 26)))] == [23, 25]
    assert day(c, "2024-02-29")["others"] == []


def test_fotos_de_immich_solo_para_su_duena(wr, monkeypatch):  # noqa: F811
    m, c = wr
    pid = "0a1b2c3d-0a1b-4a1b-8a1b-0a1b2c3d4e5f"
    asked = []

    def immich(method, url, headers, timeout, **kw):
        asked.append((url, headers["x-api-key"], kw))
        if url.endswith("/metadata"):
            return httpx.Response(200, json={"assets": {"nextPage": None, "items": [
                {"id": pid, "type": "IMAGE", "fileCreatedAt": "2025-03-02T10:00:00.000Z"}, {"id": pid, "type": "VIDEO", "fileCreatedAt": "2025-03-02T10:05:00.000Z"}]}})
        return httpx.Response(200, content=b"img", headers={"content-type": "image/webp"})
    monkeypatch.setattr(m.dia.httpx, "request", immich)
    assert c.get("/api/day/photos?date=2025-03-02", headers=H("lola")).status_code == 403, "sin configurar"
    for k, v in (("URL", "http://fotos:2283/"), ("KEY", "clave"), ("USER", "Lola")):
        monkeypatch.setenv(f"REBOBINA_IMMICH_{k}", v)
    assert day(c, "2025-03-02")["photos"] and not day(c, "2025-03-02", "ana")["photos"]
    p = c.get("/api/day/photos?date=2025-03-02", headers=H("lola")).json()
    assert p["items"][0]["title"] == "2 fotos" and p["items"][0]["t"] == "11:00" and p["items"][0]["photos"][1]["video"]
    assert asked[0][2]["json"]["takenAfter"] == "2025-03-02T00:00:00+01:00" and asked[0][2]["json"]["visibility"] == "timeline"
    assert c.get(f"/api/photo/{pid}", headers=H("lola")).content == b"img"
    n = len(asked)
    assert c.get(f"/api/photo/{pid}", headers=H("jefa", True)).status_code == 403
    assert c.get("/api/photo/..%2F..%2Fusers", headers=H("lola")).status_code == 404 and len(asked) == n
    monkeypatch.setattr(m.dia.httpx, "request", lambda *a, **k: httpx.Response(401))
    assert "asset.read" in c.get("/api/day/photos?date=2025-03-02", headers=H("lola")).json()["detail"]


def test_hoy_hace_un_ano_avisa_sin_contar_lo_intimo(wr, monkeypatch):  # noqa: F811
    m, c = wr
    up(c, "/api/places/import", ANDROID)
    up(c, "/api/youtube/import", [view("Has visto Secreto", "aaaaaaaaaaa", "2025-03-02T20:00:00Z")])
    calls = []

    def fake(method, path, **kw):
        calls.append((path, kw))
        return {"users": ["lola", "ana"]} if path == "/internal/scheduled" else {"ok": True}
    monkeypatch.setattr(m, "notify_call", fake)
    assert m.dia.notify_tick(datetime(2026, 3, 2, 9, 0, tzinfo=m.TZ)) == ["lola"], "quien no tiene nada ese día no recibe nada"
    msg = calls[-1][1]["json"]
    assert msg["title"] == "🕰️ Hoy hace un año" and msg["url"].endswith("/#dia=2025-03-02")
    assert not any(x in msg["body"] for x in ("Secreto", "París", "Barcelona", "Casa"))
    assert c.post("/api/day/notice", json={"enabled": True, "time": "9"}, headers=H("lola")).status_code == 400
    assert "09:00" in c.post("/api/day/notice", json={"enabled": True, "time": "09:00"}, headers=H("lola")).json()["message"]


def test_lo_leido_de_steam_de_madrugada_es_de_la_vispera(wr):  # noqa: F811
    m, c = wr
    with m.db() as con:
        uid = m.user_id(con, "lola")
        con.executemany("INSERT INTO steam VALUES (?,?,7,'Juego',?)", [(uid, "2025-01-01", 100), (uid, "2025-01-05", 160), (uid, "2025-01-06", 200)])
        con.execute("DELETE FROM kv WHERE k='steam_v2'")
    for _ in range(2):                                          # la corrección se hace una sola vez
        m.init_db()
        with m.db() as con:
            assert [(g["day"], g["minutes"]) for g in m.steam_days(con, uid)] == [("2025-01-04", 60), ("2025-01-05", 40)]
