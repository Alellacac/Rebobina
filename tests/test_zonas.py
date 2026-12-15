"""Zonas nuevas: sueño (importar), encargos y servidor (leídos de una dirección)."""
import io
import json
import sqlite3
import zipfile
from datetime import datetime

import pytest

from test_rebobina import H, wr  # noqa: F401  (la misma app de prueba)


def ts(s):
    from zoneinfo import ZoneInfo
    return int(datetime.fromisoformat(s).replace(tzinfo=ZoneInfo("Europe/Madrid")).timestamp())


def up(c, data, name="sueno.csv", user="ana"):
    return c.post("/api/sleep/import", headers={**H(user), "X-File-Name": name}, content=data)


def test_sueno_csv_propio_y_medias(wr):
    m, c = wr
    csv = "inicio,fin,profundo,ligero,rem,despierto\n" \
          "2099-03-01 23:30,2099-03-02 07:30,90,250,100,40\n" \
          "2099-03-03 00:30,2099-03-03 06:30,,,,\n" \
          "2099-03-03 15:00,2099-03-03 15:40,,,,\n"          # siesta
    r = up(c, csv.encode()).json()
    assert r["added"] == 3
    s = c.get("/api/sleep?year=2099", headers=H("ana")).json()
    assert s["nights"] == 2 and s["naps"] == 1
    assert s["avg_min"] == 420 and s["bedtime"] == "00:00", "23:30 y 00:30 hacen de media las 00:00, no las 12:00"
    assert s["wake"] == "07:00" and s["good_pct"] == 50 and s["longest"] == {"day": "2099-03-02", "min": 480}
    assert s["stages"] == {"deep": 19, "light": 52, "rem": 21, "awake": 8}
    assert s["months"][2] == 420
    assert s["calendar"] == {"2099-03-02": 480, "2099-03-03": 360}, "el mapa de días va por el día del despertar, sin siestas"
    assert up(c, csv.encode()).json()["added"] == 0, "subirlo dos veces no duplica"
    assert c.get("/api/sleep", headers=H("pepe")).json()["nights"] == 0


def test_sueno_mi_fitness_zip_y_segundos(wr):
    m, c = wr
    val = {"bedtime": ts("2099-04-01T23:00"), "wake_up_time": ts("2099-04-02T07:00"), "sleep_deep_duration": 5400,
           "sleep_light_duration": 18000, "sleep_rem_duration": 4800, "sleep_awake_duration": 600, "sleep_score": 81}
    rows = "Uid,Sid,Key,Time,Value,UpdateTime\n" + f'1,x,sleep,{val["bedtime"]},"{json.dumps(val).replace(chr(34), chr(34) * 2)}",0\n' \
        + '1,x,steps,0,"{""steps"": 10}",0\n'
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("2099_MiFitness_hlth_center_aggregated_fitness_data.csv", rows)
    assert up(c, z.getvalue(), "export.zip").json()["added"] == 1
    s = c.get("/api/sleep?year=2099", headers=H("ana")).json()
    assert s["avg_min"] == 480 and s["score"] == 81
    assert s["stages"]["deep"] == 19, "las fases venían en segundos y se pasan a minutos"


def test_sueno_health_connect_y_errores(wr, tmp_path):
    m, c = wr
    db = tmp_path / "hc.db"
    k = sqlite3.connect(db)
    k.execute("CREATE TABLE sleep_session_record_table (row_id INTEGER, start_time INTEGER, end_time INTEGER)")
    k.execute("CREATE TABLE sleep_stages_table (parent_key INTEGER, stage_start_time INTEGER, stage_end_time INTEGER, stage_type INTEGER)")
    a, b = ts("2099-05-01T22:00") * 1000, ts("2099-05-02T06:00") * 1000
    k.execute("INSERT INTO sleep_session_record_table VALUES (1, ?, ?)", (a, b))
    k.execute("INSERT INTO sleep_stages_table VALUES (1, ?, ?, 5)", (a, a + 3600_000))
    k.execute("INSERT INTO sleep_stages_table VALUES (1, ?, ?, 4)", (a + 3600_000, b))
    k.commit(); k.close()
    assert up(c, db.read_bytes(), "health.db").json()["added"] == 1
    s = c.get("/api/sleep?year=2099", headers=H("ana")).json()
    assert s["stages"]["deep"] == 12 and s["bedtime"] == "22:00"
    assert up(c, b"hola,adios\n1,2\n").status_code == 400
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("a.csv", "x")
    raw = bytearray(z.getvalue())
    raw[6] |= 1                                                # marca «con contraseña» en la cabecera local
    raw[raw.rfind(b"PK\x01\x02") + 8] |= 1                     # y en el directorio central
    assert "contraseña" in up(c, bytes(raw), "x.zip").json()["detail"]


class R:
    def __init__(self, d):
        self.d = d

    def json(self):
        return self.d

    def raise_for_status(self):
        pass


def test_encargos_y_horas_del_pc(wr, monkeypatch):
    m, c = wr
    z = m.zonas
    monkeypatch.setenv("REBOBINA_TASKS_URL", "http://taller/internal/rebobina")
    monkeypatch.setenv("REBOBINA_TASKS_USER", "Ana")
    jobs = [{"id": 1, "created": ts("2099-06-01T10:00"), "started": ts("2099-06-01T10:01"), "finished": ts("2099-06-01T10:31"),
             "dest": "pc", "text": "Haz un montaje de vídeo con los clips de ayer", "state": "hecho"},
            {"id": 2, "created": ts("2099-06-01T22:00"), "dest": "servidor", "text": "Dime la versión de Windows", "state": "fallido"},
            {"id": 3, "created": ts("2099-07-02T09:00"), "dest": "pc", "text": "Una presentación de PowerPoint del TFG", "state": "pendiente"}]
    seen = {}
    monkeypatch.setattr(z.httpx, "get", lambda url, headers=None, **k: seen.update(h=headers) or R({"jobs": jobs, "pc": {"awake": True}}))
    monkeypatch.setenv("REBOBINA_TASKS_TOKEN", "tok")
    z.poll_tasks(ts("2099-06-01T12:00"))
    z.poll_tasks(ts("2099-06-01T12:05"))
    assert seen["h"]["X-Internal-Token"] == "tok"
    s = c.get("/api/tasks?year=2099", headers=H("ana")).json()
    assert s["total"] == 3 and s["states"] == {"hecho": 1, "fallido": 1, "pendiente": 1} and s["ok_pct"] == 50
    assert dict(s["kinds"]) == {"Vídeo": 1, "Sistema": 1, "Presentación": 1}
    assert s["avg_min"] == 30 and s["months"][5] == 2 and s["busiest"] == {"day": "2099-06-01", "n": 2}
    assert s["pc_hours"] == pytest.approx(10 / 60, abs=0.05)
    assert s["calendar"] == {"2099-06-01": 2, "2099-07-02": 1}
    assert c.get("/api/tasks", headers=H("pepe", True)).status_code == 403, "ni un admin ve los encargos de otro"
    assert c.get("/api/me", headers=H("ana")).json()["zones"]["tasks"] is True


def test_servidor_medias_y_quien_gasta(wr, monkeypatch):
    m, c = wr
    z = m.zonas
    monkeypatch.setenv("REBOBINA_SERVER_URL", "http://monitor/api/snapshot")
    snap = lambda used, cpu: {"memory": {"total": 16 * 2**30, "used": used * 2**30}, "cpu": {"percent": cpu, "load": [1.5, 1, 1]},  # noqa: E731
                              "swap": {"used": 0}, "uptime_seconds": 3600, "temps": [{"current": 50}],
                              "processes": [{"name": "java", "mem": 3 * 2**30}, {"name": "php-fpm", "mem": 2**29}, {"name": "php-fpm", "mem": 2**29}],
                              "containers": [{"name": "minecraft-server", "mem_bytes": 3 * 2**30, "cpu_percent": 20, "state": "running"},
                                             {"name": "parado", "mem_bytes": None, "state": "exited"}],
                              "disks": [{"label": "HDD", "used": 100, "total": 1000}]}
    now = ts("2099-08-01T12:00")
    for i, (u, cp) in enumerate([(8, 10), (12, 30)]):
        monkeypatch.setattr(z.httpx, "get", lambda url, headers=None, _s=snap(u, cp), **k: R(_s))
        z.poll_server(now + i * 300)
    r = c.get("/api/server?days=1", headers=H("ana"))
    assert r.status_code == 403
    assert c.get("/api/server?days=1", headers=H("ana", True)).status_code == 200
    with m.db() as k:
        s = z.server_summary(k, 1, now + 600)
    assert s["mem_avg_pct"] == 62.5 and s["mem_max_pct"] == 75 and s["cpu_avg"] == 20
    assert s["processes"][0]["name"] == "java" and s["processes"][1] == {"name": "php-fpm", "avg": 2**30, "max": 2**30}
    assert [x["name"] for x in s["containers"]] == ["minecraft-server"]
    assert s["disks"] == [{"label": "HDD", "used": 100, "total": 1000, "change": 0}]
    assert s["calendar"] == {"2099-08-01": 62.5}, "RAM media de cada día"


def test_copia_real_de_mi_fitness_cifrada(wr):
    """Como la manda Xiaomi: ZIP con AES y contraseña, CSV con Key/Time/Value (algunas líneas entre comillas enteras),
    la noche con sus tramos (state 2 profundo, 3 ligero, 4 REM, 5 despierto), pasos minuto a minuto y el resumen diario
    (que repite la noche y los pasos y no debe contar doble)."""
    import pyzipper
    m, c = wr
    a, b = ts("2099-09-01T23:30"), ts("2099-09-02T07:30")
    items = [{"start_time": a, "end_time": a + 3600, "state": 2}, {"start_time": a + 3600, "end_time": b - 3600, "state": 3},
             {"start_time": b - 3600, "end_time": b - 600, "state": 4}, {"start_time": b - 600, "end_time": b, "state": 5}]
    night = {"bedtime": a, "wake_up_time": b, "items": items, "sleep_score": 77, "timezone": 4}
    q = lambda d: json.dumps(d).replace('"', '""')  # noqa: E731
    lines = ["Uid,Sid,Key,Time,Value,UpdateTime", f'1,9,watch_night_sleep,{a},"{q(night)}",0',
             f'1,9,steps,{a - 7200},"{q({"time": a - 7200, "steps": 1200, "distance": 900})}",0',
             f'1,9,steps,{a - 3600},"{q({"time": a - 3600, "steps": 800, "distance": 600})}",0',
             f'1,9,heart_rate,{a},"{q({"time": a, "bpm": 60})}",0',
             f'1,9,resting_heart_rate,{b},"{q({"date_time": b, "bpm": 54})}",0']
    lines[2] = '"' + lines[2].replace('"', '""') + '"'           # una línea entera entre comillas, como en algunas copias
    agg = "Uid,Sid,Tag,Key,Time,Value,UpdateTime\n" + \
        f'1,9,daily_report,sleep,{a},"{q({"segment_details": [night], "total_duration": 480})}",0\n' + \
        f'1,9,daily_report,steps,{a},"{q({"steps": 2000})}",0\n'
    z = io.BytesIO()
    with pyzipper.AESZipFile(z, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as f:
        f.setpassword(b"Clave123")
        f.writestr("20991211_123_MiFitness_hlth_center_fitness_data.csv", "\n".join(lines) + "\n")
        f.writestr("20991211_123_MiFitness_hlth_center_aggregated_fitness_data.csv", agg)
        f.writestr("20991211_123_MiFitness_hlth_center_sport_record.csv", "x")
    raw = z.getvalue()
    assert "contraseña" in up(c, raw, "copia.zip").json()["detail"]
    bad = c.post("/api/sleep/import", headers={**H("ana"), "X-File-Name": "copia.zip", "X-Zip-Password": "otra"}, content=raw)
    assert bad.status_code == 400 and "no es esa" in bad.json()["detail"]
    r = c.post("/api/sleep/import", headers={**H("ana"), "X-File-Name": "copia.zip", "X-Zip-Password": "Clave123"}, content=raw).json()
    assert r["added"] == 1 and r["step_days"] == 1 and r["rhr_days"] == 1, r
    s = c.get("/api/sleep?year=2099", headers=H("ana")).json()
    assert s["nights"] == 1 and s["avg_min"] == 480 and s["score"] == 77 and s["bedtime"] == "23:30"
    assert s["stages"] == {"deep": 12, "light": 75, "rem": 10, "awake": 2}
    assert s["steps"]["total"] == 2000 and s["steps"]["km"] == 2 and s["steps"]["rhr"] == 54, "el resumen diario no cuenta doble"
    assert c.get("/api/sleep?year=2099", headers=H("pepe")).json()["steps"] is None


def test_mi_fitness_reloj_y_movil_no_cuentan_doble_y_cada_ano_lo_suyo(wr):
    """El reloj (sid 9) y el móvil (sid 5) apuntan el mismo paseo: el día se queda con el aparato que más trae, no con la
    suma. Una fila repetida no suma dos veces. Pulso, oxígeno, peso y entrenos salen por año sin mezclarse."""
    m, c = wr
    q = lambda d: json.dumps(d).replace('"', '""')  # noqa: E731
    a, old = ts("2098-08-24T10:00"), ts("2097-08-24T10:00")
    row = lambda sid, key, t, v: f'1,{sid},{key},{t},"{q(v)}",0'  # noqa: E731
    lines = ["Uid,Sid,Key,Time,Value,UpdateTime",
             row(9, "steps", a, {"time": a, "steps": 30000, "distance": 21000}),
             row(9, "steps", a, {"time": a, "steps": 30000, "distance": 21000}),          # repetida
             row(9, "steps", a + 3600, {"time": a + 3600, "steps": 2000, "distance": 1500}),
             row(5, "steps", a, {"time": a, "steps": 31000, "distance": 22000}),          # el móvil, el mismo paseo
             row(9, "calories", a, {"time": a, "calories": 900}),
             row(9, "heart_rate", a, {"time": a, "bpm": 70}), row(9, "heart_rate", a + 60, {"time": a + 60, "bpm": 150}),
             row(9, "spo2", a, {"time": a, "spo2": 97}), row(9, "weight", a, {"time": a, "weight": 72.5, "body_fat_rate": 18}),
             row(9, "vo2_max", a, {"time": a, "vo2_max": 44}),
             row(9, "steps", old, {"time": old, "steps": 20000, "distance": 14000})]   # otro año
    sport = "Uid,Sid,Key,Time,Category,Value,UpdateTime\n" + \
        f'1,9,outdoor_running,{a},run,"{q({"start_time": a, "end_time": a + 1800, "duration": 1800, "distance": 5000, "calories": 400, "avg_hrm": 150, "max_hrm": 175})}",0\n'
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("x_MiFitness_hlth_center_fitness_data.csv", "\n".join(lines) + "\n")
        f.writestr("x_MiFitness_hlth_center_sport_record.csv", sport)
    r = up(c, z.getvalue(), "copia.zip").json()
    assert r["workouts"] == 1 and r["hr_days"] == 1, r
    s = c.get("/api/sleep?year=2098", headers=H("ana")).json()
    p = s["steps"]
    assert p["total"] == 32000 and p["best"] == {"day": "2098-08-24", "steps": 32000}, p
    assert p["hours"][10] == 30000 and p["hours"][11] == 2000 and p["kcal_avg"] == 900
    assert s["heart"]["avg"] == 110 and s["heart"]["max"]["bpm"] == 150 and s["spo2"]["avg"] == 97
    assert s["weight"]["last"][1] == 72.5 and s["vo2"]["last"] == 44
    w = s["workouts"]
    assert w["n"] == 1 and w["km"] == 5 and w["sports"][0]["name"] == "Correr" and w["max_hr"] == 175
    assert c.get("/api/sleep?year=2097", headers=H("ana")).json()["workouts"] is None
    assert c.get("/api/sleep?year=2097", headers=H("ana")).json()["steps"]["best"]["steps"] == 20000
    assert set(s["years"]) >= {"2098", "2097"}
    assert up(c, z.getvalue(), "copia.zip").json()["workouts"] == 0, "el mismo entreno no se repite"
