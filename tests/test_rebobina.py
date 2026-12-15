"""Rebobina. Las respuestas de Jellyfin imitan las de un Jellyfin 12.4 real (ver el informe
2026-12-10_30): el contador sube al EMPEZAR, el registro guarda inicio y fin, y lo subido sin conexión
(/UserPlayedItems?datePlayed=) sube el contador y la fecha, pero no deja nada en el registro."""
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

import httpx
import pytest

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Casi todos los tests van en el modo «detrás de tu servidor»: el usuario y el admin los pone el servidor en cabeceras
H = lambda u, a=False: {"X-Auth-User": u, "X-Auth-Admin": "true" if a else "false"}  # noqa: E731
ANA, S1, S2 = "aaaaaaaaaaaa4aaaaaaaaaaaaaaaaaa1", "bbbbbbbbbbbb4bbbbbbbbbbbbbbbbbb2", "cccccccccccc4cccccccccccccccccc3"


@pytest.fixture()
def wr(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("REBOBINA_POLL", "false")
    monkeypatch.setenv("JELLYFIN_API_KEY", "x")
    monkeypatch.setenv("NOTIFY_URL", "")
    monkeypatch.setenv("JELLYFIN_URL", "http://jellyfin:8096")
    monkeypatch.setenv("REBOBINA_TRUSTED_HEADER", "X-Auth-User")
    monkeypatch.setenv("REBOBINA_TRUSTED_ADMIN_HEADER", "X-Auth-Admin")
    monkeypatch.setenv("TZ", "Europe/Madrid")
    for m in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
        sys.modules.pop(m)
    m = importlib.import_module("app.main")
    from fastapi.testclient import TestClient
    with TestClient(m.app) as c:
        yield m, c


class FakeJellyfin:
    def __init__(self):
        self.counts = {}       # item → (PlayCount, LastPlayedDate)
        self.log = []          # entradas del registro de actividad

    def song(self, item, name):
        pc, last = self.counts.get(item, (0, None))
        ud = {"PlaybackPositionTicks": 0, "PlayCount": pc, "Played": pc > 0, "ItemId": item}
        if last:
            ud["LastPlayedDate"] = last
        return {"Name": name, "Id": item, "RunTimeTicks": 1_800_000_000, "Artists": ["Grupo"], "Album": "Disco", "UserData": ud}

    def play(self, item, start, secs):      # una app reproduce (online): contador al empezar, registro inicio y fin
        pc, _ = self.counts.get(item, (0, None))
        self.counts[item] = (pc + 1, start)
        self.log.append({"Date": start, "Type": "AudioPlayback", "ItemId": item, "UserId": ANA})
        end = datetime.fromtimestamp(datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp() + secs, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.1234567Z")
        self.log.append({"Date": end, "Type": "AudioPlaybackStopped", "ItemId": item, "UserId": ANA})

    def offline(self, item, date):          # la app sube algo escuchado sin red
        pc, _ = self.counts.get(item, (0, None))
        self.counts[item] = (pc + 1, date)

    def __call__(self, path, **p):
        if path == "/Users":
            return [{"Name": "Ana", "Id": ANA}]
        if path == "/Items":
            items = [self.song(S1, "Canción 1"), self.song(S2, "Canción 2")]
            items = [i for i in items if i["Id"] in p["Ids"].split(",")] if "Ids" in p else [i for i in items if i["UserData"]["PlayCount"]]
            return {"Items": items, "TotalRecordCount": len(items)}
        if path == "/System/ActivityLog/Entries":
            log = [dict(e, Id=e.get("Id", n)) for n, e in enumerate(self.log)]     # como el real: cada entrada, su Id
            return {"Items": list(reversed(log)), "TotalRecordCount": len(log)}
        raise AssertionError(path)


def test_jellyfin_registro_mas_contador(wr, monkeypatch):
    m, c = wr
    jf = FakeJellyfin()
    monkeypatch.setattr(m, "jf_get", jf)
    t = lambda: int(m.time.time())  # noqa: E731
    jf.counts[S1] = (4, "2025-06-01T10:00:00.0000000Z")          # de antes de instalar la app
    jf.play(S2, "2026-12-10T18:00:00.0000000Z", 5)               # salto: también cuenta (empezó)
    jf.play(S2, "2026-12-10T18:01:00.0000000Z", 170)             # escucha de verdad
    monkeypatch.setattr(m.time, "time", lambda: datetime(2026, 12, 10, 20, tzinfo=timezone.utc).timestamp())
    m.sync_jellyfin()
    w = c.get("/api/wrap?year=all", headers=H("ana")).json()
    assert w["plays"] == 6 and w["undated_plays"] == 3, "S1: la última con fecha, 3 sin fecha · S2: 2 (el salto, 5 s)"
    w = c.get("/api/wrap?year=2026", headers=H("ana")).json()
    assert w["plays"] == 2 and w["top_tracks"][0].items() >= {"track": "Canción 2", "artist": "Grupo", "plays": 2, "minutes": 3}.items()
    m.sync_jellyfin()
    assert c.get("/api/wrap?year=all", headers=H("ana")).json()["plays"] == 6, "releer no duplica"
    # Una hora después: una escucha online y dos sin conexión del 1 de diciembre que el móvil sube ahora
    monkeypatch.setattr(m.time, "time", lambda: datetime(2026, 12, 10, 21, tzinfo=timezone.utc).timestamp())
    jf.play(S1, "2026-12-10T20:30:00.0000000Z", 100)
    jf.offline(S2, "2026-12-01T20:00:00Z")
    jf.offline(S2, "2026-12-01T20:05:00Z")
    m.sync_jellyfin()
    w = c.get("/api/wrap?year=2026", headers=H("ana")).json()
    assert w["plays"] == 5 and w["sources"] == {"jellyfin": 11}, w      # 5 s + 170 s + 100 s + 2×180 s = 10,6 min
    assert w["top_day"]["day"] == "2026-12-01" and w["hours"][21] == 3, "2 sin conexión (21:05) + 1 online (21:30), hora de Madrid; las de sin conexión, con su fecha (hora de Madrid)"
    assert c.get("/api/wrap", headers=H("pepe")).json()["plays"] == 0, "cada uno ve solo lo suyo"
    assert c.get("/api/wrap?user=ana", headers=H("pepe")).status_code == 403
    assert c.get("/api/wrap?user=ana&year=2026", headers=H("admin", True)).json()["plays"] == 5


def test_admin_reasigna_usuario_de_jellyfin(wr, monkeypatch):
    m, c = wr
    jf = FakeJellyfin()
    jf.offline(S1, "2026-01-01T10:00:00Z")
    monkeypatch.setattr(m, "jf_get", jf)
    m.sync_jellyfin()
    assert c.post(f"/api/admin/jellyfin/{ANA}", headers=H("ana"), json={"owner": "ana2"}).status_code == 403
    assert c.post(f"/api/admin/jellyfin/{ANA}", headers=H("adm", True), json={"owner": "ana2"}).json()["ok"]
    assert c.get("/api/wrap?year=all", headers=H("ana2")).json()["plays"] == 1, "las ya guardadas se mueven también"
    assert c.get("/api/wrap?year=all", headers=H("ana")).json()["plays"] == 0


def test_importar_spotify_sin_duplicar_exportar_y_borrar(wr):
    m, c = wr
    plays = [{"ts": "2026-03-01T20:00:00Z", "ms": 200_000, "track": "A", "artist": "X", "album": "Y"},
             {"ts": "2026-03-01T21:00:00Z", "ms": 5_000, "track": "B", "artist": "X"},          # < 30 s: no cuenta
             {"ts": "basura", "ms": 200_000, "track": "C"}]
    r = c.post("/api/import", headers=H("ana"), json={"source": "spotify", "plays": plays}).json()
    assert r == {"added": 1, "repeated": 0, "skipped": 2}
    assert c.post("/api/import", headers=H("ana"), json={"source": "spotify", "plays": plays}).json()["repeated"] == 1
    assert c.post("/api/import", headers=H("ana"), json={"source": "jellyfin", "plays": plays}).status_code == 400
    w = c.get("/api/wrap?year=2026&source=spotify", headers=H("ana")).json()
    assert w["plays"] == 1 and w["top_artists"][0].items() >= {"artist": "X", "plays": 1, "minutes": 3}.items() and w["sources"] == {"spotify": 3}
    ex = c.get("/api/export?year=2026", headers=H("ana")).json()
    assert ex == [{"ts": "2026-03-01T20:00:00Z", "ms_played": 200000, "master_metadata_track_name": "A",
                   "master_metadata_album_artist_name": "X", "master_metadata_album_album_name": "Y", "platform": "spotify"}]
    assert c.delete("/api/import/spotify", headers=H("ana")).json()["deleted"] == 1


def test_ocupa_poco(wr):
    """100 000 escuchas de 2000 canciones: menos de 5 MB (antes, con el texto en cada fila, ~20 MB)."""
    m, c = wr
    with m.db() as db:
        uid = m.user_id(db, "ana")
        tids = [m.track_id(db, f"Canción con un título normal {i}", f"Artista {i % 300}", f"Álbum {i % 500}") for i in range(2000)]
        db.executemany("INSERT INTO plays VALUES (?,?,?,?,?,?)",
                       [(uid, 1_767_225_600 + i * 300, 1, tids[i % 2000], 1, 180_000 + i % 60_000) for i in range(100_000)])
    with m.db() as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert os.path.getsize(m.DB_PATH) < 5 * 1024 * 1024
    assert c.get("/api/wrap?year=2026", headers=H("ana")).json()["plays"] == 100_000


def test_aviso_anual_el_dia_elegido(wr, monkeypatch):
    m, c = wr
    calls, saved = [], {"day": "12-01"}      # el día lo guarda notify-service (se cambia aquí o en /apps/notify/)

    def fake(method, path, **kw):
        calls.append((method, path, kw))
        if path == "/internal/scheduled":
            return {"users": ["ana"] if kw["params"]["date"] == saved["day"] else []}
        if path.startswith("/internal/prefs"):
            if method == "POST":
                saved.update(day=kw["json"]["days"]["music.wrapped"])
            return {"linked": True, "events": [{"id": "music.wrapped", "enabled": True, "time": "20:00", "day": saved["day"]}]}
        return {}
    monkeypatch.setattr(m, "notify_call", fake)
    c.post("/api/import", headers=H("ana"), json={"source": "spotify", "plays": [
        {"ts": "2026-05-01T20:00:00Z", "ms": 200_000, "track": "A", "artist": "X"}]})
    tz = m.TZ
    assert m.notify_tick(datetime(2026, 11, 30, 20, 0, tzinfo=tz)) == [], "aún no es su día (1 de diciembre)"
    assert m.notify_tick(datetime(2026, 12, 1, 20, 0, tzinfo=tz)) == ["ana"]
    sent = [k["json"] for _, p, k in calls if p == "/internal/notify"][0]
    assert sent["event"] == "music.wrapped" and "2026" in sent["title"] and "X" in sent["body"]
    assert m.notify_tick(datetime(2026, 12, 1, 20, 0, tzinfo=tz)) == [], "una sola vez al año"
    r = c.post("/api/settings", headers=H("ana"), json={"day": "01-06", "time": "21:30", "enabled": True})
    assert r.status_code == 200 and r.json()["notice"]["day"] == "01-06"
    assert saved["day"] == "01-06", "el día se guarda en notify-service, no solo en la app"
    with m.db() as db:      # un día elegido antes en la app (copia antigua) pasa una vez a notify-service
        db.execute("UPDATE users SET wrap_day='03-15' WHERE name='ana'")
    saved["day"] = "12-01"
    assert c.get("/api/me", headers=H("ana")).json()["notice"]["day"] == "03-15" == saved["day"]
    with m.db() as db:
        assert db.execute("SELECT wrap_day FROM users WHERE name='ana'").fetchone()[0] == "12-01", "solo se pasa una vez"
    assert c.post("/api/settings", headers=H("ana"), json={"day": "02-31"}).status_code == 400
    assert m.wrap_year(datetime(2027, 1, 6, tzinfo=tz)) == 2026, "en enero se avisa del año anterior"


def test_fechas(wr):
    m, _ = wr
    assert m.local(m.to_epoch("2026-12-31T23:30:00.1234567Z")).strftime("%Y-%m-%d %H:%M") == "2027-01-01 00:30"
    assert m.to_epoch("2024-01-02T10:00Z") == m.to_epoch(1704189600000) == 1704189600 and m.to_epoch("x") is None


def test_cabecera_de_jellyfin_nueva():
    """Jellyfin 12 contesta 401 a «X-Emby-Token»; solo vale «Authorization: MediaBrowser Token=…»."""
    code = (ROOT / "app" / "main.py").read_text()
    assert "X-Emby-Token\"" not in code and "MediaBrowser Token=" in code


@pytest.mark.skipif(not shutil.which("node"), reason="sin node")
def test_el_navegador_reconoce_los_formatos():
    js = ROOT / "web" / "app.js"
    code = f"""const {{toPlays}} = require({json.dumps(str(js))});
    const a = toPlays([{{ts:"2026-01-01T10:00:00Z", ms_played:90000, master_metadata_track_name:"T",
      master_metadata_album_artist_name:"A", master_metadata_album_album_name:"D"}}, {{ts:"x", ms_played:1, master_metadata_track_name:null}}]);
    const b = toPlays([{{endTime:"2024-01-02 10:00", msPlayed:90000, trackName:"T", artistName:"A"}}]);
    const c = toPlays({{listens:[{{title:"T", artists:["A"], timestamp:1767225600, duration:180}}]}});
    console.log(JSON.stringify([a, b, c]));"""
    a, b, c = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
    assert a["source"] == "spotify" and len(a["plays"]) == 1 and a["plays"][0]["album"] == "D"
    assert b["source"] == "spotify" and b["plays"][0]["ts"] == "2024-01-02T10:00Z"
    assert c["source"] == "offline" and c["plays"][0] == {"ts": 1767225600, "ms": 180000, "track": "T", "artist": "A"}


def test_migra_la_primera_version(tmp_path, monkeypatch):
    """Si ya se instaló la primera versión: lo importado se conserva; lo de Jellyfin se vuelve a leer."""
    import sqlite3
    old = sqlite3.connect(tmp_path / "rebobina.db")
    old.executescript("""CREATE TABLE plays (id INTEGER PRIMARY KEY, user TEXT, source TEXT, ts TEXT, n INTEGER, ms INTEGER,
      track TEXT, artist TEXT, album TEXT, item_id TEXT);
      CREATE TABLE jf_users (jf_id TEXT PRIMARY KEY, jf_name TEXT, owner TEXT, synced INTEGER);
      INSERT INTO plays VALUES (1,'ana','spotify','2026-03-01 21:00:00',1,200000,'A','X','Y','');
      INSERT INTO plays VALUES (2,'ana','jellyfin','2026-03-02 21:00:00',2,180000,'B','X','Y','i1');""")
    old.commit(); old.close()
    monkeypatch.setenv("DATA_DIR", str(tmp_path)); monkeypatch.setenv("REBOBINA_POLL", "false")
    for m in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
        sys.modules.pop(m)
    m = importlib.import_module("app.main")
    m.init_db()
    w = m.summary("ana", "2026")
    assert w["plays"] == 1 and w["sources"] == {"spotify": 3} and w["first"]["when"] == "2026-03-01 21:00"


def sp_item(name, played_at, artist="Rosalía", sid="sp1"):
    return {"played_at": played_at, "track": {"type": "track", "id": sid, "name": name, "duration_ms": 200_000,
            "artists": [{"name": artist, "id": "ar1"}], "album": {"name": "Motomami", "release_date": "2022-03-18",
            "images": [{"url": "https://i.scdn.co/640"}, {"url": "https://i.scdn.co/300"}]}}}


def test_spotify_conectar_en_directo_y_el_archivo_manda(wr, monkeypatch):
    m, c = wr
    monkeypatch.setattr(m.spotify, "ready", lambda: True)
    monkeypatch.setattr(m.spotify, "exchange", lambda code: {"access_token": "a", "refresh_token": "r", "expires_in": 3600})
    monkeypatch.setattr(m.spotify, "call", lambda acc, method, path, **kw: {"id": "ana_sp", "display_name": "Ana"})
    got = []
    monkeypatch.setattr(m.spotify, "recently_played", lambda acc, after: got.append(after) or [
        sp_item("Saoko", "2026-12-09T10:00:00.000Z"), sp_item("Candy", "2026-12-10T10:00:00.000Z", sid="sp2")])
    url = c.get("/api/spotify/login", headers=H("ana")).json()["url"]
    state = url.split("state=")[1]
    r = c.get(f"/api/spotify/callback?code=x&state={state}", headers=H("pepe"), follow_redirects=False)
    assert "caducado" in r.headers["location"], "el enlace solo vale para quien lo pidió"
    state = c.get("/api/spotify/login", headers=H("ana")).json()["url"].split("state=")[1]
    r = c.get(f"/api/spotify/callback?code=x&state={state}", headers=H("ana"), follow_redirects=False)
    assert r.status_code == 303 and "spotify=ok" in r.headers["location"]
    m.poll_spotify()
    w = c.get("/api/wrap?year=2026&source=spotify", headers=H("ana")).json()
    assert w["plays"] == 2 and w["top_tracks"][0]["art"] == "sp" and w["decades"] == [{"decade": 2020, "minutes": 7}]
    assert got[0] == 0 and m.poll_spotify() == 0, "la 1.ª vez sin cursor; releer no duplica"
    sp = c.get("/api/me", headers=H("ana")).json()["spotify"]
    assert sp["connected"] and sp["name"] == "Ana" and sp["live_last"] == "2026-12-10 11:00" and sp["gap"] is False
    # Llega el archivo de Spotify hasta el día 9 a las 12:00: manda él, se quita lo «en directo» que cubre
    c.post("/api/import", headers=H("ana"), json={"source": "spotify", "plays": [
        {"ts": "2026-12-09T12:00:00Z", "ms": 150_000, "track": "Saoko", "artist": "Rosalía", "album": "Motomami",
         "uri": "spotify:track:4Hff1IjRbLGeLgFgxvHflk"}]})
    w = c.get("/api/wrap?year=2026", headers=H("ana")).json()
    assert w["plays"] == 2 and w["minutes"] == 6, "Saoko del archivo (2,5 min) + Candy en directo (3,3 min)"
    sp = c.post("/api/spotify/requested", headers=H("ana")).json()
    assert sp["file_until"] == "2026-12-09 13:00" and sp["requested_at"]
    assert not c.post("/api/spotify/disconnect", headers=H("ana")).json()["connected"]
    assert c.get("/api/wrap?year=2026", headers=H("ana")).json()["plays"] == 2, "desconectar no borra escuchas"


def test_datos_nuevos_ficha_y_hace_un_ano(wr, monkeypatch):
    m, c = wr
    p = lambda ts, t, a="X": {"ts": ts, "ms": 240_000, "track": t, "artist": a, "album": "D"}  # noqa: E731
    c.post("/api/import", headers=H("ana"), json={"source": "spotify", "plays": [
        p("2025-12-10T10:00:00Z", "Vieja"),
        p("2026-03-01T10:00:00Z", "A"), p("2026-03-01T10:10:00Z", "A"), p("2026-03-01T10:20:00Z", "A"),
        p("2026-03-02T10:00:00Z", "B", "Nuevo"), p("2026-03-03T10:00:00Z", "A"), p("2026-03-05T10:00:00Z", "C")]})
    w = c.get("/api/wrap?year=2026", headers=H("ana")).json()
    assert w["streak"] == {"days": 3, "from": "2026-03-01", "to": "2026-03-03"}
    assert w["repeat"]["track"] == "A" and w["repeat"]["plays"] == 3 and w["repeat"]["day"] == "2026-03-01"
    assert w["discoveries"]["tracks"] == 3 and w["discoveries"]["artists"] == 1, "X ya sonaba en 2025; Nuevo no"
    assert w["discoveries"]["top_new_artist"]["artist"] == "Nuevo"
    assert w["listener"]["type"] == "Fiel" and w["calendar"]["2026-03-01"] == 12
    d = c.get(f"/api/detail?kind=artist&id={w['top_artists'][0]['id']}&year=2026", headers=H("ana")).json()
    assert d["rank"] == 1 and d["plays"] == 5 and d["tracks"][0] == {"track": "A", "plays": 4, "id": w["top_tracks"][0]["id"]}
    assert d["first"] == "2026-03-01 11:00" and d["months"][2] == 20
    assert c.get(f"/api/detail?kind=artist&id={w['top_artists'][0]['id']}", headers=H("pepe")).json()["plays"] == 0
    monkeypatch.setattr(m, "datetime", type("D", (m.datetime,), {"now": staticmethod(lambda tz=None: m.datetime(2026, 12, 10, 18, tzinfo=tz))}))
    o = c.get("/api/onthisday", headers=H("ana")).json()
    assert o["years"] == [{"year": 2025, "minutes": 4, "tracks": [{"id": o["years"][0]["tracks"][0]["id"], "track": "Vieja", "artist": "X", "plays": 1}]}]


def test_caratulas_de_jellyfin_en_cache(wr, monkeypatch):
    m, c = wr
    jf = FakeJellyfin()
    jf.play(S1, "2026-12-10T18:00:00.0000000Z", 170)
    monkeypatch.setattr(m, "jf_get", jf)
    m.sync_jellyfin()
    w = c.get("/api/wrap?year=all", headers=H("ana")).json()
    calls = []
    monkeypatch.setattr(m, "_download", lambda url, h=None: calls.append(url) or b"\xff\xd8jpg")
    r = c.get(f"/api/art/t/{w['top_tracks'][0]['id']}", headers=H("ana"))
    assert r.status_code == 200 and r.headers["x-art-source"] == "jf" and f"/Items/{S1}/Images/Primary" in calls[0]
    assert "max-age" in r.headers["cache-control"] and c.get("/api/me", headers=H("ana")).headers["cache-control"] == "no-store"
    c.get(f"/api/art/t/{w['top_tracks'][0]['id']}", headers=H("ana"))
    assert len(calls) == 1, "la segunda vez sale del disco"
    monkeypatch.setattr(m, "jf_find", lambda *a: None)
    with m.db() as db:
        tid = m.track_id(db, "Sin carátula", "Nadie", "")
    assert c.get(f"/api/art/t/{tid}", headers=H("ana")).status_code == 404
    assert c.get("/api/art/t/1", headers={}).status_code == 401


def test_playlist_en_jellyfin(wr, monkeypatch):
    m, c = wr
    jf = FakeJellyfin()
    jf.play(S1, "2026-12-10T18:00:00.0000000Z", 170)
    jf.play(S2, "2026-12-10T18:05:00.0000000Z", 170)
    jf.play(S2, "2026-12-10T18:10:00.0000000Z", 170)
    monkeypatch.setattr(m.time, "time", lambda: datetime(2026, 12, 10, 21, tzinfo=timezone.utc).timestamp())
    monkeypatch.setattr(m, "jf_get", jf)
    m.sync_jellyfin()
    sent = []

    class R:
        def json(self):
            return {"Id": f"pl{len(sent)}"}
    monkeypatch.setattr(m, "jf_req", lambda method, path, **kw: sent.append((method, path, kw.get("json"))) or R())
    r = c.post("/api/playlist", headers=H("ana"), json={"year": "2026", "target": "jellyfin"}).json()
    assert r["tracks"] == 2 and sent[0][2]["Ids"] == [S2, S1] and sent[0][2]["UserId"] == ANA and sent[0][2]["IsPublic"] is False
    c.post("/api/playlist", headers=H("ana"), json={"year": "2026", "target": "jellyfin"})
    assert sent[1] == ("DELETE", "/Items/pl1", None), "rehacerla borra la anterior"
    assert c.post("/api/playlist", headers=H("pepe"), json={"year": "2026", "target": "jellyfin"}).status_code == 400
    assert "conecta" in c.post("/api/playlist", headers=H("ana"), json={"year": "2026", "target": "spotify"}).json()["detail"]


@pytest.mark.skipif(not shutil.which("node"), reason="sin node")
def test_el_navegador_lee_el_zip_de_spotify_tal_cual(tmp_path):
    import zipfile
    z = tmp_path / "my_spotify_data.zip"
    song = [{"ts": "2026-01-01T10:00:00Z", "ms_played": 90000, "master_metadata_track_name": "Ñandú",
             "master_metadata_album_artist_name": "A", "spotify_track_uri": "spotify:track:abc"}]
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as f:
        f.writestr("Spotify Extended Streaming History/Streaming_History_Audio_2026.json", json.dumps(song))
        f.writestr("Spotify Extended Streaming History/Streaming_History_Video_2026.json", "[]")
        f.writestr("Spotify Extended Streaming History/ReadMeFirst_ExtendedStreamingHistory.pdf", "x")
        f.writestr("Spotify Account Data/StreamingHistory_podcast_0.json", "[]")
        f.writestr("Spotify Account Data/StreamingHistory_music_0.json", "[]", compress_type=zipfile.ZIP_STORED)
    js = ROOT / "web" / "app.js"
    code = f"""const {{toPlays, unzip}} = require({json.dumps(str(js))});
    const buf = require("fs").readFileSync({json.dumps(str(z))});
    unzip(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.length)).then(async (files) => {{
      const out = [];
      for (const f of files) out.push([f.name, toPlays(JSON.parse(await f.text()))]);
      console.log(JSON.stringify(out));
    }});"""
    out = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
    assert [n for n, _ in out] == ["Streaming_History_Audio_2026.json", "StreamingHistory_music_0.json"], "ni vídeo, ni pódcast, ni el PDF"
    assert out[0][1]["plays"][0]["track"] == "Ñandú" and out[0][1]["plays"][0]["uri"] == "spotify:track:abc"


def test_amcfy_solo_manda_terminado(wr, monkeypatch):
    """Lo visto en el registro real: Amcfy a veces solo manda «ha terminado» (sin «está reproduciendo», y sin subir el
    contador), y Jellyfin Web a veces manda el «ha terminado» dos veces."""
    m, c = wr
    jf = FakeJellyfin()
    stop = lambda item, t: jf.log.append({"Date": t, "Type": "AudioPlaybackStopped", "ItemId": item, "UserId": ANA})  # noqa: E731
    stop(S1, "2026-12-10T23:17:00.0000000Z")                       # primera de la sesión: no se sabe cuánto → entera
    stop(S2, "2026-12-10T23:19:00.0000000Z")                       # 2 min después de la anterior → 120 s
    stop(S2, "2026-12-10T23:19:01.0000000Z")                       # repetido: no cuenta
    jf.play(S1, "2026-12-10T23:20:00.0000000Z", 60)                # web: empieza y termina
    stop(S1, "2026-12-10T23:21:02.0000000Z")                       # y otra vez el mismo «terminado»
    jf.log.sort(key=lambda e: e["Date"])
    # Solo el «empieza» subió el contador de S1. S2 trae una subida antigua sin registro, y su LastPlayedDate es la del
    # «terminado» (Jellyfin la cambia): esa subida no debe pegarse a la escucha de las 23:19.
    jf.counts = {S1: (1, "2026-12-10T23:20:00Z"), S2: (1, "2026-12-10T23:19:01Z")}
    monkeypatch.setattr(m, "jf_get", jf)
    monkeypatch.setattr(m.time, "time", lambda: datetime(2026, 12, 11, 0, tzinfo=timezone.utc).timestamp())
    m.sync_jellyfin()
    r = c.get("/api/recent", headers=H("ana")).json()["plays"]
    assert [(p["track"], p["ts"][11:]) for p in r] == [("Canción 1", "00:20"), ("Canción 2", "00:19"), ("Canción 1", "00:17")]
    w = c.get("/api/wrap?year=2026", headers=H("ana")).json()
    assert (w["plays"], w["undated_plays"]) == (3, 1), "3 del registro; la subida antigua va aparte, sin fecha"
    assert sum(p["track"] == "Canción 2" for p in r) == 1


def test_listenbrainz_spotify_gratis(wr, monkeypatch):
    """Spotify sin Premium: ListenBrainz lee tu Spotify y la app lee ListenBrainz (de lo nuevo hacia atrás, por páginas)."""
    m, c = wr
    sp = lambda ts, name, ms=200_000: {"listened_at": ts, "track_metadata": {  # noqa: E731
        "track_name": name, "artist_name": "Grupo", "release_name": "Disco",
        "additional_info": {"music_service": "spotify.com", "duration_ms": ms, "spotify_id": f"https://open.spotify.com/track/{name}"}}}
    base = int(datetime(2026, 12, 10, 12, tzinfo=timezone.utc).timestamp())
    listens = [sp(base + 60, "a"), sp(base + 50, "b"), sp(base + 40, "corta", 10_000), sp(base + 30, "c"),
               {"listened_at": base + 20, "track_metadata": {"track_name": "navidrome", "artist_name": "X",
                                                             "additional_info": {"submission_client": "navidrome"}}}]
    calls = []

    def fake(path, **p):
        calls.append(p)
        if path == "/1/user/nadie/listen-count":
            raise LookupError(path)
        if path.endswith("/listen-count"):
            return {"payload": {"count": 5}}
        assert path == "/1/user/ana%20lb/listens"
        got = [x for x in listens if x["listened_at"] < p.get("max_ts", 10**12)][:p["count"]]
        return {"payload": {"listens": got}}

    monkeypatch.setattr(m, "lb_get", fake)
    monkeypatch.setattr(m, "LB_PAGE", 2)
    assert c.post("/api/listenbrainz", json={"user": "nadie"}, headers=H("ana")).status_code == 400
    r = c.post("/api/listenbrainz", json={"user": "ana lb"}, headers=H("ana"))
    assert r.status_code == 200 and r.json()["lb"]["user"] == "ana lb"
    for _ in range(100):        # al guardar se lee en segundo plano: se espera a que acabe
        with m.db() as db:
            if db.execute("SELECT last_poll FROM lb_accounts").fetchone()[0]:
                break
        time.sleep(0.05)
    m.poll_listenbrainz()
    plays = c.get("/api/recent", headers=H("ana")).json()["plays"]
    assert [p["track"] for p in plays] == ["a", "b", "c"], "sin la de 10 s ni la que no es de Spotify"
    assert {p["source"] for p in plays} == {"spotify"}
    calls.clear()
    assert m.poll_listenbrainz() == 0 and len(calls) == 1, "la 2.ª vez para en lo ya leído"

    monkeypatch.setattr(m, "lb_get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("caído")))
    m.poll_listenbrainz()
    st = c.get("/api/me", headers=H("ana")).json()["spotify"]["lb"]
    assert "no responde" in st["error"]
    assert c.post("/api/listenbrainz", json={"user": ""}, headers=H("ana")).json()["lb"] is None


def test_suma_spotify_y_jellyfin(wr):
    """La misma canción, artista o álbum escrito distinto en cada fuente cuenta como uno; el álbum usa la carátula
    de su canción más escuchada con imagen."""
    m, c = wr
    t0 = int(datetime(2026, 6, 1, 12, tzinfo=timezone.utc).timestamp())
    with m.db() as db:
        uid = m.user_id(db, "ana")
        jf = m.track_id(db, "Shiver", "Maroon 5", "Songs About Jane")
        db.execute("UPDATE tracks SET jf_album='alb1' WHERE id=?", (jf,))
        other = m.track_id(db, "Tangled", "Maroon 5", "Songs About Jane")
        rows = [(jf, 0, 3), (m.track_id(db, "Shiver - 2019 Remaster", "Maroon 5", "Songs About Jane (Deluxe Edition)"), 1, 2),
                (other, 1, 1),
                (m.track_id(db, "Get Lucky (Radio Edit) [feat. Pharrell Williams]", "Daft Punk, Pharrell Williams", "RAM"), 3, 1),
                (m.track_id(db, "Get Lucky", "Daft Punk", "Random Access Memories"), 0, 1),
                (m.track_id(db, "Katana", "Various Artists; Bill Kiley", "Katana Zero (OST)"), 0, 1),
                (m.track_id(db, "Chinatown", "Various Artists; ludoWic", "Katana Zero (OST)"), 0, 1),
                (m.track_id(db, "September", "Earth, Wind & Fire", "The Best"), 1, 1)]
        i = 0
        for tid, src, n in rows:
            for _ in range(n):
                i += 1
                m.add_play(db, uid, t0 + i * 600, src, tid, 1, 200_000)
    w = m.summary("ana", 2026)
    top = {(t["track"], t["artist"]): t["plays"] for t in w["top_tracks"]}
    assert top[("Shiver", "Maroon 5")] == 5, "3 de Jellyfin + 2 de Spotify con «- 2019 Remaster»"
    assert top[("Get Lucky", "Daft Punk")] == 2, "el nombre de Jellyfin manda; el «Radio Edit [feat…]» se junta"
    arts = {a["artist"]: a["plays"] for a in w["top_artists"]}
    assert arts["Maroon 5"] == 6 and arts["Daft Punk"] == 2 and arts["Earth, Wind & Fire"] == 1
    albs = {a["album"]: a for a in w["top_albums"]}
    assert albs["Songs About Jane"]["plays"] == 6 and albs["Songs About Jane"]["id"] == jf, "carátula de Shiver"
    assert albs["Katana Zero (OST)"]["plays"] == 2, "recopilatorio: no se parte por artista"
    assert len(c.get("/api/top/tracks?year=2026", headers=H("ana")).json()["items"]) == 6
    assert c.get("/api/top/nada", headers=H("ana")).status_code == 404


def test_identidad_cuentas_propias(tmp_path, monkeypatch):
    """Sin configurar nada: la 1.ª cuenta es admin; nadie puede ponerse X-Auth-User; login, sesión y salir."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path)); monkeypatch.setenv("REBOBINA_POLL", "false")
    monkeypatch.delenv("REBOBINA_TRUSTED_HEADER", raising=False)
    for name in [n for n in sys.modules if n == "app" or n.startswith("app.")]:
        sys.modules.pop(name)
    m = importlib.import_module("app.main")
    from fastapi.testclient import TestClient
    with TestClient(m.app) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/api/auth/state").json() == {"mode": "local", "needs_setup": True}
        assert c.get("/api/me").status_code == 401
        assert c.get("/api/me", headers={"X-Auth-User": "lola", "X-Auth-Admin": "true"}).status_code == 401
        assert c.get("/login.html").status_code == 200 and c.get("/").status_code == 200   # la web no lleva datos
        assert c.post("/api/auth/setup", json={"user": "Lola", "password": "corta"}).status_code == 400
        r = c.post("/api/auth/setup", json={"user": "Lola", "password": "una-clave-larga", "public_url": "http://nas:8080"})
        assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower()
        me = c.get("/api/me").json()
        assert me["user"] == "lola" and me["admin"] is True and me["auth"] == "local"
        assert c.post("/api/auth/setup", json={"user": "otro", "password": "una-clave-larga"}).status_code == 409
        assert c.get("/api/admin/settings").json()["redirect_uri"] == "http://nas:8080/api/spotify/callback"
        # el admin da de alta a otra persona; esa no es admin y no ve lo de admin
        assert c.post("/api/admin/users", json={"user": "ana", "password": "otra-clave-larga"}).status_code == 200
        assert c.post("/api/auth/logout").status_code == 200 and c.get("/api/me").status_code == 401
        assert c.post("/api/auth/login", json={"user": "ana", "password": "mala-mala"}).status_code == 401
        assert c.post("/api/auth/login", json={"user": "ana", "password": "otra-clave-larga"}).status_code == 200
        assert c.get("/api/me").json()["admin"] is False and c.get("/api/admin/users").status_code == 403
        assert c.get("/api/wrap?user=lola").status_code == 403
        # ajustes: los secretos no vuelven nunca
        c.post("/api/auth/login", json={"user": "lola", "password": "una-clave-larga"})
        c.post("/api/admin/settings", json={"SPOTIFY_CLIENT_ID": "abc", "SPOTIFY_CLIENT_SECRET": "s3cr3t"})
        st = c.get("/api/admin/settings").json()["settings"]
        assert st["SPOTIFY_CLIENT_SECRET"] == {"set": True, "fixed": False, "value": None} and st["SPOTIFY_CLIENT_ID"]["value"] == "abc"
        assert "s3cr3t" not in c.get("/api/admin/settings").text and m.spotify.ready()
        assert c.post("/api/admin/users", json={"user": "lola", "admin": False}).status_code == 400, "no te quitas el admin"


def test_identidad_detras_de_tu_servidor(tmp_path, monkeypatch):
    """Con REBOBINA_TRUSTED_HEADER el usuario y el admin vienen del servidor; sin login; admins extra desde la app."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path)); monkeypatch.setenv("REBOBINA_POLL", "false")
    monkeypatch.setenv("REBOBINA_TRUSTED_HEADER", "X-Auth-User"); monkeypatch.setenv("REBOBINA_TRUSTED_ADMIN_HEADER", "X-Auth-Admin")
    for name in [n for n in sys.modules if n == "app" or n.startswith("app.")]:
        sys.modules.pop(name)
    m = importlib.import_module("app.main")
    from fastapi.testclient import TestClient
    with TestClient(m.app) as c:
        assert c.get("/api/auth/state").json()["needs_setup"] is False
        assert c.get("/api/me").status_code == 401
        assert c.get("/api/me", headers={"X-Auth-User": "Pepe"}).json() | {} and \
            c.get("/api/me", headers={"X-Auth-User": "Pepe"}).json()["admin"] is False
        boss = {"X-Auth-User": "lola", "X-Auth-Admin": "true"}
        assert c.get("/api/me", headers=boss).json()["admin"] is True
        assert c.post("/api/auth/login", json={"user": "pepe", "password": "x" * 8}).status_code == 401
        assert c.post("/api/admin/users", headers=boss, json={"user": "pepe", "admin": True}).status_code == 200
        assert c.get("/api/me", headers={"X-Auth-User": "pepe"}).json()["admin"] is True


def test_steam_horas_por_mes(wr, monkeypatch):
    """Primer apunte = punto de partida; luego cada día cuenta la diferencia; un juego nuevo cuenta entero."""
    from datetime import datetime as dt
    m, c = wr
    totals = {"games": [{"appid": 1, "name": "Hades", "playtime_forever": 600}]}

    class R:
        def __init__(self, data, code=200):
            self.status_code, self._d = code, data
        def json(self):
            return self._d
        def raise_for_status(self):
            pass

    def fake(url, params=None, **kw):
        if "ResolveVanityURL" in url:
            return R({"response": {"success": 1, "steamid": "76561198000000000"}})
        if "GetPlayerSummaries" in url:
            return R({"response": {"players": [{"personaname": "Lola"}]}})
        return R({"response": totals})
    monkeypatch.setattr(m.httpx, "get", fake)
    assert c.post("/api/steam", headers=H("ana"), json={"steam": "x", "api_key": "short"}).status_code == 400
    r = c.post("/api/steam", headers=H("ana"), json={"steam": "https://steamcommunity.com/id/alex/", "api_key": "A" * 32}).json()
    assert r["connected"] and r["persona"] == "Lola" and r["minutes"] == 0, "el primer día no cuenta"
    assert "AAAA" not in c.get("/api/steam", headers=H("ana")).text, "la clave no vuelve"
    tz = m.TZ
    totals["games"] = [{"appid": 1, "name": "Hades", "playtime_forever": 720}, {"appid": 2, "name": "Balatro", "playtime_forever": 90}]
    m.poll_steam(now=dt(2099, 3, 2, 12, tzinfo=tz))
    m.poll_steam(now=dt(2099, 3, 2, 13, tzinfo=tz))       # mismo día: no vuelve a leer
    totals["games"][0]["playtime_forever"] = 780
    m.poll_steam(now=dt(2099, 4, 1, 12, tzinfo=tz))
    g = c.get("/api/steam?year=2099", headers=H("ana")).json()
    assert g["months"][2] == 210 and g["months"][3] == 60 and g["minutes"] == 270
    assert [t["name"] for t in g["top"]] == ["Hades", "Balatro"] and g["top"][0]["minutes"] == 180
    # 2 de marzo es la semana 9 (día 61); 1 de abril, la 13 (día 91)
    assert g["weeks"][8] == 210 and g["weeks"][12] == 60 and g["best_week"] == {"week": 9, "minutes": 210}
    assert g["days_played"] == 2 and g["best_day"] == {"day": "2099-03-02", "minutes": 210}
    assert g["calendar"] == {"2099-03-02": 210, "2099-04-01": 60}, "el mapa de días: minutos de cada día"
    assert c.get("/api/steam?year=all", headers=H("ana")).json()["weeks"] is None
    assert c.get("/api/steam", headers=H("pepe")).json()["connected"] is False


def test_sin_nada_del_servidor_original():
    """Este repositorio no lleva nada del servidor de donde salió (dominios, rutas internas, nombres de servicios)."""
    import re
    bad = re.compile(r"alellacac|ownserver|HDD_ROOT|(?<!steam)/apps/|wrapped-api|rebobina-api|actualizar\.sh|notify-service|tierlist", re.I)
    for f in ROOT.rglob("*"):
        if f.is_file() and not {".git", "data", "__pycache__", ".pytest_cache"} & set(f.parts) and f.suffix in {".py", ".js", ".html", ".css", ".md", ".yml", ".txt", ".example", ""}:
            if f.name in {"LICENSE"} or f == Path(__file__):
                continue
            for n, line in enumerate(f.read_text(errors="ignore").splitlines(), 1):
                line = line.replace("github.com/Alellacac/rebobina", "")   # dónde vive este repositorio
                assert not bad.search(line), f"{f.relative_to(ROOT)}:{n}: {line.strip()[:100]}"


def test_various_artists_no_es_un_artista(wr):
    m, c = wr
    plays = [{"ts": f"2026-03-0{i + 1}T20:00Z", "ms": 200000, "track": f"T{i}", "artist": "Various Artists", "album": "Recopilatorio"}
             for i in range(5)] + [{"ts": "2026-03-09T20:00Z", "ms": 200000, "track": "X", "artist": "Daft Punk", "album": "D"}]
    c.post("/api/import", headers=H("ana"), json={"source": "spotify", "plays": plays})
    w = c.get("/api/wrap?year=2026", headers=H("ana")).json()
    assert [a["artist"] for a in w["top_artists"]] == ["Daft Punk"] and w["plays"] == 6


def test_el_puesto_de_la_ficha_es_el_de_la_lista(wr, monkeypatch):
    """«Various Artists» no sale en «Tus artistas»: tampoco puede quitarle el n.º 1 a nadie en la ficha. Y una canción
    tiene el mismo puesto en la ficha que en su lista (por escuchas, no por minutos)."""
    m, c = wr
    base = int(datetime(2026, 6, 1, 12, tzinfo=timezone.utc).timestamp())
    plays = [{"ts": base + i * 600, "ms": 200000, "track": f"Recopilada {i}", "artist": "Various Artists", "album": "Éxitos"} for i in range(9)]
    plays += [{"ts": base + 9000 + i * 600, "ms": 180000, "track": "Corta", "artist": "Uno", "album": "A"} for i in range(5)]
    plays += [{"ts": base + 20000 + i * 600, "ms": 600000, "track": "Larga", "artist": "Dos", "album": "B"} for i in range(2)]
    assert c.post("/api/import", headers=H("ana"), json={"source": "spotify", "plays": plays}).json()["added"] == 16
    w = c.get("/api/wrap?year=2026&source=all", headers=H("ana")).json()
    top_a = w["top_artists"][0]
    assert top_a["artist"] == "Dos"
    assert c.get(f"/api/detail?kind=artist&id={top_a['id']}&year=2026", headers=H("ana")).json()["rank"] == 1
    corta = next(t for t in w["top_tracks"] if t["track"] == "Corta")
    assert w["top_tracks"][0]["track"] == "Corta"
    assert c.get(f"/api/detail?kind=track&id={corta['id']}&year=all", headers=H("ana")).json()["rank"] == 1
    assert c.get(f"/api/detail?kind=track&id={corta['id']}&year=all&source=jellyfin", headers=H("ana")).json()["rank"] is None
    top = m.top_for_playlist("ana", "all")
    assert [t["track"] for t in top][:2] == ["Corta", "Larga"], "la playlist sigue el orden de «Tus canciones»"


def test_caratulas_de_juego_como_tierlist(wr, monkeypatch):
    """La vertical de la biblioteca de Steam; si no hay, la cabecera. Se guarda y no se vuelve a pedir."""
    m, c = wr
    asked = []

    class Img:
        def __init__(self, ok):
            self.status_code = 200 if ok else 404
            self.headers = {"content-type": "image/jpeg" if ok else "text/html"}
            self.content = b"\xff\xd8\xff-jpeg" if ok else b"no"

    def fake(url, **kw):
        asked.append(url)
        return Img(url.endswith("/620/header.jpg") or url.endswith("/570/library_600x900.jpg"))
    monkeypatch.setattr(m.httpx, "get", fake)
    r = c.get("/api/art/g/570", headers=H("ana"))
    assert r.status_code == 200 and r.content.startswith(b"\xff\xd8\xff") and r.headers["X-Art-Source"] == "st"
    assert asked == ["https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/570/library_600x900.jpg"]
    assert c.get("/api/art/g/570", headers=H("ana")).status_code == 200 and len(asked) == 1, "sale de la caché"
    assert c.get("/api/art/g/620", headers=H("ana")).status_code == 200 and asked[-1].endswith("/620/header.jpg"), "sin vertical, la cabecera"
    assert c.get("/api/art/g/1", headers=H("ana")).status_code == 404, "sin ninguna: 404 (y se reintenta en una semana)"
    assert c.get("/api/art/g/0", headers=H("ana")).status_code == 404 and c.get("/api/art/x/5", headers=H("ana")).status_code == 404
