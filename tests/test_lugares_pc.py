"""Lugares (Google Maps) y PC (ActivityWatch): leer los archivos, no contar doble y que cada uno vea solo lo suyo."""
import io
import json
import zipfile

from test_zonas import H, wr  # noqa: F401

BCN, HOSPI, PARIS = (41.3870, 2.1700), (41.3600, 2.1000), (48.8566, 2.3522)
deg = lambda p: f"{p[0]}°, {p[1]}°"  # noqa: E731


def visit(a, b, p, kind="UNKNOWN", level=0):
    return {"startTime": a, "endTime": b, "visit": {"hierarchyLevel": level, "topCandidate": {
        "placeId": "x", "semanticType": kind, "placeLocation": {"latLng": deg(p)}}}}


def trip(a, b, p, q, m, mode):
    return {"startTime": a, "endTime": b, "activity": {"start": {"latLng": deg(p)}, "end": {"latLng": deg(q)},
                                                       "distanceMeters": m, "topCandidate": {"type": mode}}}


ANDROID = {"semanticSegments": [
    visit("2025-03-01T20:00:00.000+01:00", "2025-03-02T09:00:00.000+01:00", BCN, "HOME"),
    {"startTime": "2025-03-02T09:00:00.000+01:00", "endTime": "2025-03-02T11:00:00.000+01:00",
     "timelinePath": [{"point": deg(HOSPI), "time": "2025-03-02T10:00:00.000+01:00"}]},
    trip("2025-03-02T09:00:00.000+01:00", "2025-03-02T11:00:00.000+01:00", BCN, PARIS, 830000.0, "FLYING"),
    visit("2025-03-02T11:00:00.000+01:00", "2025-03-02T18:00:00.000+01:00", PARIS),
    visit("2025-03-02T12:00:00.000+01:00", "2025-03-02T13:00:00.000+01:00", PARIS, level=1),
    trip("2026-01-05T09:00:00.000+01:00", "2026-01-05T09:30:00.000+01:00", BCN, HOSPI, 2500, "WALKING"),
    visit("2026-01-05T09:30:00.000+01:00", "2026-01-05T10:30:00.000+01:00", HOSPI),
], "rawSignals": [{"position": {"LatLng": "1°, 1°"}}], "userLocationProfile": {}}


def up(wr, url, body, user="lola", name="f.json"):  # noqa: F811
    body = body if isinstance(body, bytes) else json.dumps(body).encode()
    return wr.post(url, content=body, headers={**H(user), "X-File-Name": name})


def test_lugares_android_resumen_y_privacidad(wr):  # noqa: F811
    m, wr = wr
    for _ in range(2):                                         # subirlo dos veces no duplica
        assert up(wr, "/api/places/import", ANDROID).status_code == 200
    d = wr.get("/api/places?year=2025", headers=H("lola")).json()
    assert d["years"] == ["2026", "2025"] and d["days"] == 2
    assert d["km"] == 830 and d["km_ground"] == 0 and d["modes"][0]["mode"] == "En avión"
    assert {c["name"] for c in d["cities"]} == {"Barcelona", "París"} and set(d["countries"]) == {"ES", "FR"}
    assert next(c for c in d["cities"] if c["name"] == "Barcelona")["days"] == 2      # la noche cuenta los dos días
    assert 820 < d["far"]["km"] < 840 and d["far"]["city"] == "París"
    home = next(p for p in d["places"] if p["name"] == "Casa")
    assert home["hours"] == 13 and next(p for p in d["places"] if p["city"] == "París")["n"] == 1
    d26 = wr.get("/api/places?year=2026", headers=H("lola")).json()
    assert len(d26["new_cities"]) == 1 and "Barcelona" not in d26["new_cities"] and d26["km"] == 2
    # Ni el admin ve los de otra persona
    a = wr.get("/api/places?user=lola", headers={**H("jefa"), "X-Auth-Admin": "1"}).json()
    assert a["days"] == 0
    # Poner nombre a un sitio propio (y solo a uno propio)
    spot = {"lat": home["lat"], "lon": home["lon"], "name": "El nido"}
    assert wr.post("/api/places/name", json=spot, headers=H("lola")).status_code == 200
    assert wr.post("/api/places/name", json=spot, headers=H("jefa")).status_code == 404
    assert "El nido" in [p["name"] for p in wr.get("/api/places", headers=H("lola")).json()["places"]]
    wr.delete("/api/places", headers=H("lola"))
    assert wr.get("/api/places", headers=H("lola")).json()["days"] == 0


def test_lugares_iphone_y_takeout_antiguo_en_zip(wr):  # noqa: F811
    m, wr = wr
    iphone = [{"startTime": "2024-06-01T10:00:00+02:00", "endTime": "2024-06-01T12:00:00+02:00",
               "visit": {"hierarchyLevel": "0", "topCandidate": {"semanticType": "Home", "placeLocation": "geo:41.387000,2.170000"}}},
              {"startTime": "2024-06-01T12:00:00+02:00", "endTime": "2024-06-01T12:30:00+02:00",
               "activity": {"start": "geo:41.387,2.17", "end": "geo:41.36,2.10", "distanceMeters": "6200.5",
                            "topCandidate": {"type": "in subway"}}}]
    assert up(wr, "/api/places/import", iphone).status_code == 200
    d = wr.get("/api/places", headers=H("lola")).json()
    assert d["places"][0]["name"] == "Casa" and d["modes"] == [{"mode": "En metro", "km": 6, "hours": 0, "n": 1}]
    old = {"timelineObjects": [{"placeVisit": {"location": {"latitudeE7": 488566000, "longitudeE7": 23522000, "name": "Café Lune"},
           "duration": {"startTimestamp": "2019-05-01T10:00:00.123Z", "endTimestamp": "2019-05-01T11:00:00Z"}}}]}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Takeout/2019/2019_MAY.json", json.dumps(old))
    assert up(wr, "/api/places/import", buf.getvalue(), name="t.zip").status_code == 200
    d = wr.get("/api/places?year=2019", headers=H("lola")).json()
    assert d["places"][0]["name"] == "Café Lune" and d["cities"][0]["name"] == "París"
    for bad in (b"hola", b"{}", b'{"semanticSegments": [{"startTime": 3, "visit": "x"}, 7', b"PK\x03\x04roto"):
        assert up(wr, "/api/places/import", bad).status_code == 400
    assert up(wr, "/api/places/import", b"").status_code == 400


def test_lector_por_trozos_no_pierde_nada():
    from app.lugares import elements
    evs = [{"n": i, "t": "events\": [ñ]" * 40} for i in range(9000)]      # varios MB: los objetos caen entre trozos
    doc = json.dumps({"buckets": {"a": {"type": "x", "events": evs}, "b": {"type": "y", "events": evs[:5]}}}, ensure_ascii=False)
    got = list(elements(io.StringIO(doc), "events"))
    assert [o["n"] for _, o in got] == [*range(9000), *range(5)]
    assert '"y"' in got[-1][0] and '"x"' in got[0][0]


def ev(ts, secs, **data):
    return {"id": 1, "timestamp": ts, "duration": secs, "data": data}


def test_pc_solo_el_rato_en_que_estabas_y_sin_titulos(wr):  # noqa: F811
    m, wr = wr
    aw = {"buckets": {
        "aw-watcher-afk_TORRE": {"id": "a", "type": "afkstatus", "hostname": "TORRE", "data": {}, "events": [
            ev("2026-02-03T10:30:00+00:00", 1800, status="afk"), ev("2026-02-03T09:00:00+00:00", 5400, status="not-afk")]},
        "aw-watcher-window_TORRE": {"id": "w", "type": "currentwindow", "hostname": "TORRE", "data": {}, "events": [
            ev("2026-02-03T10:00:00+00:00", 3600, app="blender.exe", title="SECRETO.blend"),     # media hora ausente
            ev("2026-02-03T09:30:00+00:00", 1800, app="firefox.exe", title="SECRETO"),
            ev("2026-02-03T09:15:00+00:00", 600, app="LockApp.exe", title="")], "last_updated": None},
        "aw-watcher-web": {"id": "u", "type": "web.tab.current", "hostname": "unknown", "events": [ev("2026-02-03T09:00:00+00:00", 60, url="https://SECRETO")]}}}
    for _ in range(2):
        assert up(wr, "/api/pc/import", aw).status_code == 200
    r = wr.get("/api/pc?year=2026", headers=H("lola"))
    d = r.json()
    assert d["minutes"] == 60 and {a["name"]: a["min"] for a in d["apps"]} == {"Blender": 30, "Firefox": 30}
    assert sum(d["hours"]) in (0, 1, 2) and d["calendar"] == {"2026-02-03": 60}
    with m.db() as c:
        assert "SECRETO" not in "\n".join(c.iterdump())
    assert wr.get("/api/pc", headers=H("jefa")).json()["days"] == 0
    assert up(wr, "/api/pc/import", {"buckets": {}}).status_code == 400
    wr.delete("/api/pc", headers=H("lola"))
    assert wr.get("/api/pc", headers=H("lola")).json()["days"] == 0


def test_borrar_una_cuenta_borra_tambien_lo_de_todas_las_zonas(wr):  # noqa: F811
    import inspect
    m, _ = wr
    code = inspect.getsource(m.admin_user_delete)
    with m.db() as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if any(k[1] == "user_id" for k in c.execute(f"PRAGMA table_info({r[0]})"))]
    listed = {"jf_users", *m.lugares.TABLES, *m.pc.TABLES, *m.youtube.TABLES}      # con un Jellyfin enlazado no deja borrar
    assert "geo_visits" in tables
    assert [t for t in tables if t not in listed and f'"{t}"' not in code] == []
