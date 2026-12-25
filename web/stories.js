// Historias de Rebobina: 1080×1920, colores planos, letra Archivo y formas que se mueven (como Rebobina).
// Se ven animadas; se comparten como PNG (fotograma final) o como un vídeo con todas.
(() => {
const W = 1080, H = 1920, M = 90, MW = W - 2 * M, F = "Archivo, system-ui, sans-serif", DUR = 6000;
const P = {
  ink: { bg: "#000", fg: "#fff", ac: "#cdf564", a2: "#f573a0" },
  lime: { bg: "#cdf564", fg: "#000", ac: "#4100f5", a2: "#f573a0" },
  blue: { bg: "#4100f5", fg: "#fff", ac: "#f573a0", a2: "#cdf564" },
  pink: { bg: "#f573a0", fg: "#000", ac: "#4100f5", a2: "#cdf564" },
  orange: { bg: "#ff6437", fg: "#000", ac: "#fff", a2: "#4100f5" },
  navy: { bg: "#1e3264", fg: "#fff", ac: "#ffc864", a2: "#f573a0" },
  lilac: { bg: "#b49bff", fg: "#000", ac: "#1e3264", a2: "#cdf564" },
  sand: { bg: "#ffc864", fg: "#000", ac: "#ff6437", a2: "#4100f5" },
  mint: { bg: "#9cf0e1", fg: "#000", ac: "#4100f5", a2: "#ff6437" },
  green: { bg: "#1ed760", fg: "#000", ac: "#000", a2: "#fff" },
};
const SRC = { jellyfin: ["Jellyfin", "#aa5cc3"], spotify: ["Spotify", "#1ed760"], offline: ["Sin conexión", "#ffc864"] };
const MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];
const nf = (n) => Number(n || 0).toLocaleString("es-ES");
const pl = (n, a, b) => `${nf(n)} ${n === 1 ? a : b}`;
const ease = (v) => 1 - Math.pow(1 - Math.max(0, Math.min(1, v)), 3);
const reduce = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// ---- carátulas y fotos (mismo origen: el lienzo no queda «manchado» y se puede exportar) ----
const ART = new Map();
function art(kind, id) {
  if (!id) return Promise.resolve(null);
  const k = kind + id;
  if (!ART.has(k)) ART.set(k, fetch(`api/art/${kind}/${id}`, { credentials: "same-origin" }).then(async (r) => {
    if (!r.ok) return null;
    const src = r.headers.get("X-Art-Source"), img = new Image();
    img.src = URL.createObjectURL(await r.blob());
    await img.decode();
    return { img, src, tall: kind === "g" };
  }).catch(() => null));
  return ART.get(k);
}

// ---- mapa de días (el mismo que en la web): 12 meses del año elegido, o los últimos 12 con «Todo» ----
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
function calInfo(cal, year) {
  cal = cal || {}; const today = new Date(), all = !/^\d{4}$/.test(String(year));
  const first = all ? new Date(today.getFullYear(), today.getMonth() - 11, 1) : new Date(+year, 0, 1);
  const vals = Object.entries(cal).filter(([k, v]) => v > 0 && k >= iso(first) && k <= iso(today)).map(([, v]) => v).sort((a, b) => a - b);
  const q = [0.25, 0.5, 0.75].map((p) => vals[Math.floor(p * (vals.length - 1))] ?? 0);
  let streak = 0, best = 0;
  for (let d = new Date(first); d <= today && d.getFullYear() <= first.getFullYear() + 1; d.setDate(d.getDate() + 1)) {
    if (!all && d.getFullYear() !== first.getFullYear()) break;
    streak = (cal[iso(d)] || 0) > 0 ? streak + 1 : 0; best = Math.max(best, streak);
  }
  return { cal, first, today, days: vals.length, best, lvl: (v) => (v > 0 ? 1 + q.filter((t) => v > t).length : 0) };
}
const heatSlide = (cal, year, pal, what, extra = [], streak = true) => {
  const c = calInfo(cal, year); if (c.days < 3) return null;
  return { k: "dias", ...pal, art: null, els: [{ t: "kicker", text: /^\d{4}$/.test(String(year)) ? `Tu ${year}, día a día` : "Tus últimos 12 meses" },
    { t: "hero", text: pl(c.days, "día", "días") }, { t: "line", text: what + (streak && c.best > 1 ? ` Tu racha: ${pl(c.best, "día", "días")} seguidos.` : "") }, ...extra, { t: "heat", c }] };
};

// ---- qué historias salen ----
function build(w, year, who) {
  const S = [], add = (k, pal, artSpec, els) => S.push({ k, ...pal, art: artSpec, els });
  const yl = year === "all" ? "Desde siempre" : year;
  const a1 = w.top_artists[0], t1 = w.top_tracks[0], al = w.top_albums[0];
  const cov = (list, kind, fb) => (list?.length > 2 ? { collage: list.slice(0, 6).map((it) => [kind, it.id]), fallback: fb } : fb);
  add("intro", P.blue, cov(w.top_tracks, "t", "rings"), [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: yl === "Desde siempre" ? "Tu música" : yl, count: false },
    { t: "line", text: "Esto es lo que has escuchado en Jellyfin, Spotify y sin conexión. Todo junto." }]);
  add("minutos", P.lime, "eq", [{ t: "kicker", text: "Has escuchado" }, { t: "big", text: w.minutes, count: true }, { t: "hero", text: "minutos" },
    { t: "line", text: w.minutes >= 1440 ? `Son ${nf((w.minutes / 1440).toFixed(1))} días enteros de música.` : `Son ${pl(Math.round(w.minutes / 60), "hora", "horas")} de música.` }]);
  if (w.listener) add("oyente", P.pink, { emoji: w.listener.emoji }, [{ t: "kicker", text: "Tu tipo de oyente" }, { t: "hero", text: w.listener.type },
    { t: "line", text: w.listener.why }]);
  if (a1) add("artista", P.orange, { kind: "a", id: a1.id, round: true, fallback: "number1" }, [{ t: "kicker", text: "Tu artista del año" },
    { t: "hero", text: a1.artist }, { t: "line", text: `${nf(a1.minutes)} minutos · ${pl(a1.plays, "escucha", "escuchas")}` }]);
  if (w.top_artists.length > 2) add("artistas", P.navy, null, [{ t: "kicker", text: "Tus artistas" },
    { t: "list", items: w.top_artists.slice(0, 5).map((a) => ({ name: a.artist, sub: `${nf(a.minutes)} min`, kind: "a", id: a.id, round: true })) }]);
  if (t1) add("cancion", P.lilac, { kind: "t", id: t1.id, fallback: "vinyl" }, [{ t: "kicker", text: "Tu canción del año" },
    { t: "hero", text: t1.track }, { t: "line", text: t1.artist }, { t: "pill", text: `La pusiste ${pl(t1.plays, "vez", "veces")}` }]);
  if (w.top_tracks.length > 2) add("canciones", P.ink, null, [{ t: "kicker", text: "Tus canciones" },
    { t: "list", items: w.top_tracks.slice(0, 5).map((t) => ({ name: t.track, sub: t.artist, kind: "t", id: t.id })) }]);
  if (al) add("album", P.sand, { kind: "t", id: al.id, fallback: "vinyl" }, [{ t: "kicker", text: "El álbum que más sonó" },
    { t: "hero", text: al.album }, { t: "line", text: `${al.artist} · ${pl(al.plays, "escucha", "escuchas")}` }]);
  if (w.genres?.length) add("generos", P.mint, cov(w.top_artists, "a", "burst"), [{ t: "kicker", text: "Tu género" }, { t: "hero", text: w.genres[0].genre },
    { t: "chips", items: w.genres.slice(1, 6).map((g) => g.genre) }]);
  if (w.decades?.length > 1) {
    const top = w.decades.reduce((a, b) => (b.minutes > a.minutes ? b : a));
    add("decadas", P.blue, null, [{ t: "kicker", text: "Tu década favorita" }, { t: "hero", text: `Los ${String(top.decade).slice(2)}` },
      { t: "bars", values: w.decades.map((d) => d.minutes), labels: w.decades.map((d) => `${String(d.decade).slice(2)}s`), hi: w.decades.indexOf(top) }]);
  }
  const mx = Math.max(...w.months);
  if (mx > 0 && year !== "all") add("mes", P.pink, null, [{ t: "kicker", text: "Tu mes con más música" }, { t: "hero", text: MESES[w.months.indexOf(mx)] },
    { t: "line", text: `${nf(mx)} minutos` }, { t: "bars", values: w.months, labels: "EFMAMJJASOND".split(""), hi: w.months.indexOf(mx) }]);
  const hx = Math.max(...w.hours);
  if (hx > 0) {
    const hi = w.hours.indexOf(hx), part = hi < 6 ? "de madrugada" : hi < 13 ? "por la mañana" : hi < 21 ? "por la tarde" : "por la noche";
    add("hora", P.mint, null, [{ t: "kicker", text: "Lo tuyo es escuchar" }, { t: "hero", text: part }, { t: "line", text: `Tu hora punta: las ${hi}:00` },
      { t: "bars", values: w.hours, labels: w.hours.map((_, i) => (i % 6 ? "" : String(i))), hi }]);
  }
  if (w.top_day) {
    const d = new Date(w.top_day.day + "T12:00").toLocaleDateString("es-ES", { day: "numeric", month: "long" });
    add("dia", P.orange, "burst", [{ t: "kicker", text: "Tu día con más música" }, { t: "hero", text: d }, { t: "line", text: `${nf(w.top_day.minutes)} minutos ese día` },
      ...(w.streak?.days > 2 ? [{ t: "line", text: `Tu racha: ${pl(w.streak.days, "día", "días")} seguidos con música.` }] : []),
      ...(w.repeat ? [{ t: "line", text: `Un día pusiste «${w.repeat.track}» ${w.repeat.plays} veces.`, o: 0.8 }] : [])]);
  }
  if (w.discoveries?.artists) add("descubrimientos", P.lime, w.discoveries.top_new_artist?.id ? { kind: "a", id: w.discoveries.top_new_artist.id, round: true, fallback: "dots" } : "dots", [{ t: "kicker", text: "Este año descubriste" }, { t: "big", text: w.discoveries.artists, count: true },
    { t: "hero", text: w.discoveries.artists === 1 ? "artista nuevo" : "artistas nuevos" },
    ...(w.discoveries.top_new_artist ? [{ t: "line", text: `El que más te enganchó: ${w.discoveries.top_new_artist.artist}` }] : [])]);
  const stot = Object.values(w.sources).reduce((a, b) => a + b, 0) || 1, srcs = Object.fromEntries(Object.entries(w.sources).filter(([, v]) => v / stot >= 0.01));
  if (Object.keys(srcs).length > 1) add("fuentes", P.navy, null, [{ t: "kicker", text: "De dónde salió tu música" }, { t: "split", sources: srcs }]);
  const hs = heatSlide(w.calendar, year, P.lime, "con música."); if (hs) S.push(hs);
  add("resumen", P.ink, null, [{ t: "summary", w, year: yl }]);
  return S;
}

// ---- Historias de las otras zonas: mismas piezas, sus datos ----
const hm = (m) => { m = Math.round(m); const h = Math.floor(m / 60), r = m % 60; return h ? `${h} h${r ? ` ${r} min` : ""}` : `${r} min`; };
const hrs = (m) => nf(Math.round(m / 6) / 10);
const gb = (b) => `${nf(Math.round((b / 2 ** 30) * 10) / 10)} GB`;
const MES1 = "EFMAMJJASOND".split("");
const ZB = {
  games(g, year, who) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), yl = year === "all" ? "Desde siempre" : year, t1 = g.top[0];
    const gcov = g.top.length > 2 ? { collage: g.top.slice(0, g.top.length >= 6 ? 6 : 3).map((x) => ["g", x.appid]), fallback: "rings" } : "rings";
    add("intro", P.blue, gcov, [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: yl === "Desde siempre" ? "Juegos" : yl }, { t: "line", text: "Esto es lo que has jugado en Steam." }]);
    add("horas", P.lime, "eq", [{ t: "kicker", text: "Has jugado" }, { t: "big", text: Math.round(g.minutes / 60), count: true }, { t: "hero", text: "horas" },
      { t: "line", text: g.minutes >= 1440 ? `Son ${nf((g.minutes / 1440).toFixed(1))} días enteros jugando, en ${g.days_played} días distintos.` : `En ${g.days_played} días distintos.` }]);
    if (t1) add("juego", P.orange, { kind: "g", id: t1.appid, fallback: "number1" }, [{ t: "kicker", text: "Tu juego del año" }, { t: "hero", text: t1.name }, { t: "line", text: `${hrs(t1.minutes)} horas` }]);
    if (g.top.length > 2) add("juegos", P.navy, null, [{ t: "kicker", text: "Tus juegos" }, { t: "list", items: g.top.slice(0, 5).map((x) => ({ name: x.name, sub: `${hrs(x.minutes)} h`, kind: "g", id: x.appid })) }]);
    if (g.months && Math.max(...g.months) > 0) { const mx = Math.max(...g.months);
      add("mes", P.pink, null, [{ t: "kicker", text: "Tu mes con más juego" }, { t: "hero", text: MESES[g.months.indexOf(mx)] }, { t: "line", text: `${hrs(mx)} horas` },
        { t: "bars", values: g.months, labels: MES1, hi: g.months.indexOf(mx) }]); }
    const gh = heatSlide(g.calendar, year, P.sand, "jugando."); if (gh) S.push(gh);
    if (g.best_week) add("semana", P.mint, "burst", [{ t: "kicker", text: "Tu semana más jugona" }, { t: "hero", text: `La semana ${g.best_week.week}` }, { t: "line", text: `${hrs(g.best_week.minutes)} horas en siete días` }]);
    add("resumen", P.ink, null, [{ t: "kicker", text: `Juegos · ${yl}` }, { t: "big", text: `${hrs(g.minutes)} h` }, { t: "shelf", items: g.top.slice(0, 5).map((x) => ["g", x.appid]) }, { t: "cells", items: [["Juegos", nf(g.games_count), 1], ["Días jugando", nf(g.days_played), 1],
      ["Tu juego", t1?.name || "—"], ["Sus horas", t1 ? `${hrs(t1.minutes)} h` : "—", 1], ["Mejor semana", g.best_week ? `${hrs(g.best_week.minutes)} h` : "—", 1], ["Mejor día", g.best_day ? `${hrs(g.best_day.minutes)} h` : "—", 1]] }, { t: "heat", c: calInfo(g.calendar, year), mini: true }]);
    return S;
  },
  sleep(s, year, who) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), yl = year === "all" ? "Desde siempre" : year, p = s.steps;
    add("intro", P.lilac, "dots", [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: yl === "Desde siempre" ? "Salud" : yl },
      { t: "line", text: [s.nights && `${nf(s.nights)} noches`, p?.days && `${nf(p.days)} días de pasos`].filter(Boolean).join(" y ") + " apuntados por tu reloj." }]);
    if (s.nights) {
      add("media", P.navy, "rings", [{ t: "kicker", text: "Cada noche duermes" }, { t: "big", text: hm(s.avg_min) }, { t: "line", text: `En total, ${nf(Math.round(s.total_min / 60))} horas durmiendo.` }]);
      add("horario", P.blue, "burst", [{ t: "kicker", text: "Te acuestas hacia las" }, { t: "big", text: s.bedtime }, { t: "line", text: `y te levantas a las ${s.wake}.` },
        { t: "line", text: s.bed_spread <= 45 ? "Eres muy regular: casi siempre a la misma hora." : `Tu hora de acostarte cambia ± ${hm(s.bed_spread)}.`, o: 0.85 }]);
      add("buenas", P.lime, "eq", [{ t: "kicker", text: "Noches de 7 horas o más" }, { t: "big", text: `${s.good_pct} %` }, { t: "line", text: `Tu mejor racha: ${s.best_streak} noches seguidas.` }]);
      if (s.stages) add("fases", P.pink, null, [{ t: "kicker", text: "Cómo duermes" }, { t: "hero", text: `${s.stages.deep} % profundo` },
        { t: "bars", values: [s.stages.deep, s.stages.light, s.stages.rem, s.stages.awake], labels: ["Profundo", "Ligero", "REM", "Despierto"], hi: 0 }]);
      if (s.months && Math.max(...s.months) > 0) { const mx = Math.max(...s.months);
        add("mes", P.mint, null, [{ t: "kicker", text: "El mes que mejor dormiste" }, { t: "hero", text: MESES[s.months.indexOf(mx)] }, { t: "line", text: `${hm(mx)} de media` },
          { t: "bars", values: s.months, labels: MES1, hi: s.months.indexOf(mx) }]); }
      if (s.weekend_diff !== null && Math.abs(s.weekend_diff) >= 10) add("finde", P.orange, "number1", [{ t: "kicker", text: "El fin de semana" },
        { t: "hero", text: `${s.weekend_diff > 0 ? "+" : "−"}${hm(Math.abs(s.weekend_diff))}` }, { t: "line", text: s.weekend_diff > 0 ? "duermes más que entre semana." : "duermes menos que entre semana." }]);
    }
    if (p?.days) {
      add("pasos", P.sand, "eq", [{ t: "kicker", text: "Has andado" }, { t: "big", text: p.total, count: true }, { t: "hero", text: "pasos" },
        { t: "line", text: `${nf(p.km)} km: ${nf(p.avg)} pasos al día de media.` }]);
      add("record", P.orange, "number1", [{ t: "kicker", text: "Tu día con más pasos" }, { t: "big", text: nf(p.best.steps) },
        { t: "line", text: new Date(p.best.day + "T12:00").toLocaleDateString("es-ES", { day: "numeric", month: "long" }) }]);
      if (p.months && Math.max(...p.months) > 0) { const mx = Math.max(...p.months);
        add("pasosmes", P.green, null, [{ t: "kicker", text: "Tu mes más andarín" }, { t: "hero", text: MESES[p.months.indexOf(mx)] }, { t: "line", text: `${nf(mx)} pasos al día` },
          { t: "bars", values: p.months, labels: MES1, hi: p.months.indexOf(mx) }]); }
    }
    const w = s.workouts, h = s.heart, b = s.weight;
    if (w) add("entrenos", P.mint, "burst", [{ t: "kicker", text: "Has entrenado" }, { t: "big", text: w.n, count: true }, { t: "hero", text: "veces" },
      { t: "line", text: `${nf(w.hours)} horas${w.km ? ` y ${nf(w.km)} km` : ""}. Lo tuyo: ${w.sports[0].name.toLowerCase()}.` }]);
    if (w && w.sports.length > 1) add("deportes", P.navy, null, [{ t: "kicker", text: "Lo que más haces" },
      { t: "list", items: w.sports.slice(0, 5).map((x) => ({ name: x.name, sub: `${hm(x.min)} · ${x.n} veces` })) }]);
    if (h?.rhr) add("corazon", P.pink, "rings", [{ t: "kicker", text: "Tu pulso en reposo" }, { t: "big", text: `${h.rhr} ppm` },
      { t: "line", text: h.rhr_best ? `El mejor día bajó a ${h.rhr_best[1]} ppm.` : "de media." }]);
    if (b && b.change) add("peso", P.blue, "eq", [{ t: "kicker", text: "Tu peso" }, { t: "big", text: `${b.change > 0 ? "+" : "−"}${nf(Math.abs(b.change))} kg` },
      { t: "line", text: `Ahora, ${nf(b.last[1])} kg.` }]);
    const sh = heatSlide(s.nights ? s.calendar : p?.calendar, year, P.lilac, s.nights ? "con tu noche apuntada." : "andando."); if (sh) S.push(sh);
    const cells = [s.nights && ["Duermes", hm(s.avg_min), 1], s.nights && ["De 7 h o más", `${s.good_pct} %`, 1], s.nights && ["Te acuestas", s.bedtime, 1],
      w && ["Entrenos", nf(w.n), 1],
      p?.days && ["Pasos al día", nf(p.avg), 1], p?.days && ["Kilómetros", nf(p.km), 1], p?.rhr && ["Pulso en reposo", `${p.rhr} ppm`, 1],
      s.nights && ["Mejor racha", `${s.best_streak} noches`, 1], p?.days && ["Días de 10.000", `${p.pct_10k} %`, 1]].filter(Boolean).slice(0, 6);
    add("resumen", P.ink, null, [{ t: "kicker", text: `Salud · ${yl}` }, { t: "big", text: s.nights ? hm(s.avg_min) : p?.days ? nf(p.avg) : w ? nf(w.n) : "—" }, { t: "cells", items: cells },
      { t: "heat", c: calInfo(s.nights ? s.calendar : p?.calendar, year), mini: true }]);
    return S;
  },
  places(p, year, who) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), yl = year === "all" ? "Desde siempre" : year, m1 = p.modes[0];
    add("intro", P.blue, "rings", [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: year === "all" ? "Lugares" : yl }, { t: "line", text: "Esto es lo que te has movido." }]);
    add("km", P.sand, "vinyl", [{ t: "kicker", text: "Has recorrido" }, { t: "big", text: p.km, count: true }, { t: "hero", text: "kilómetros" }, { t: "line", text: m1 ? `Sobre todo ${m1.mode.toLowerCase()}: ${nf(m1.km)} km.` : "" }]);
    if (p.cities.length > 1) add("ciudades", P.lime, null, [{ t: "kicker", text: `${nf(p.cities_count)} ciudades y pueblos` }, { t: "list", items: p.cities.slice(0, 5).map((c) => ({ name: c.name, sub: c.days === 1 ? "1 día" : `${nf(c.days)} días` })) }]);
    if (p.new_cities.length) add("nuevas", P.pink, "burst", [{ t: "kicker", text: "Por primera vez" }, { t: "big", text: p.new_cities.length, count: true }, { t: "line", text: p.new_cities.slice(0, 5).join(", ") + "." }]);
    if (p.far) add("lejos", P.navy, "burst", [{ t: "kicker", text: "Lo más lejos de casa" }, { t: "hero", text: p.far.city || "En ruta" }, { t: "line", text: `A ${nf(p.far.km)} km en línea recta.` }]);
    const ph = heatSlide(p.calendar, year, P.mint, "en movimiento."); if (ph) S.push(ph);
    add("resumen", P.ink, null, [{ t: "kicker", text: `Lugares · ${yl}` }, { t: "big", text: nf(p.km) }, { t: "cells", items: [["Ciudades", nf(p.cities_count), 1], ["Países", nf(p.countries.length), 1],
      ["Lo más lejos", p.far ? `${nf(p.far.km)} km` : "—", 1], ["Te mueves", m1?.mode || "—"], ["Tu día con más", p.best ? `${nf(p.best.km)} km` : "—", 1], ["Nuevas", nf(p.new_cities.length), 1]] }, { t: "heat", c: calInfo(p.calendar, year), mini: true }]);
    return S;
  },
  pc(c, year, who) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), yl = year === "all" ? "Desde siempre" : year, a1 = c.apps[0];
    add("intro", P.lilac, "eq", [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: year === "all" ? "PC" : yl }, { t: "line", text: "Esto es lo que has hecho delante del PC." }]);
    add("horas", P.blue, "rings", [{ t: "kicker", text: "Le has dedicado" }, { t: "big", text: Math.round(c.minutes / 60), count: true }, { t: "hero", text: "horas" }, { t: "line", text: `${hm(c.avg_min)} al día, de media.` }]);
    if (a1) add("top", P.orange, "number1", [{ t: "kicker", text: "El que más usas" }, { t: "hero", text: a1.name }, { t: "line", text: `${hm(a1.min)} en ${nf(a1.days)} días.` }]);
    if (c.apps.length > 2) add("programas", P.lime, null, [{ t: "kicker", text: "Tus programas" }, { t: "list", items: c.apps.slice(0, 5).map((a) => ({ name: a.name, sub: hm(a.min) })) }]);
    const hi = c.hours.indexOf(Math.max(...c.hours));
    add("hora", P.navy, null, [{ t: "kicker", text: "Tu hora con más PC" }, { t: "hero", text: `Las ${hi}:00` }, { t: "bars", values: c.hours, labels: c.hours.map((_, i) => (i % 6 ? "" : String(i))), hi }]);
    const ch = heatSlide(c.calendar, year, P.sand, "delante del PC."); if (ch) S.push(ch);
    add("resumen", P.ink, null, [{ t: "kicker", text: `PC · ${yl}` }, { t: "big", text: `${nf(Math.round(c.minutes / 60))} h` }, { t: "cells", items: [["Al día", hm(c.avg_min), 1], ["Programas", nf(c.apps_count), 1],
      ["Lo que más", a1?.name || "—"], ["Tu hora", `${hi}:00`, 1], ["Tu día más largo", hm(c.best.min), 1], ["Días", nf(c.days), 1]] }, { t: "heat", c: calInfo(c.calendar, year), mini: true }]);
    return S;
  },
  youtube(y, year, who) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), yl = year === "all" ? "Desde siempre" : year, c1 = y.channels[0], r1 = y.repeats[0], hi = y.hours.indexOf(Math.max(...y.hours));
    add("intro", P.orange, "rings", [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: year === "all" ? "YouTube" : yl }, { t: "line", text: "Esto es lo que has abierto en YouTube." }]);
    add("total", P.lime, "eq", [{ t: "kicker", text: "Has abierto" }, { t: "big", text: y.views, count: true }, { t: "hero", text: y.views === 1 ? "vídeo" : "vídeos" }, { t: "line", text: `De ${pl(y.channels_count, "canal distinto", "canales distintos")}.` }]);
    if (c1) add("canal", P.navy, "number1", [{ t: "kicker", text: "Al que más vuelves" }, { t: "hero", text: c1.name }, { t: "line", text: `${pl(c1.days, "día", "días")} y ${pl(c1.n, "vídeo", "vídeos")}.` }]);
    if (y.channels.length > 2) add("canales", P.pink, null, [{ t: "kicker", text: "Tus canales" }, { t: "list", items: y.channels.slice(0, 5).map((c) => ({ name: c.name, sub: pl(c.days, "día", "días") })) }]);
    if (r1) add("repetido", P.sand, "vinyl", [{ t: "kicker", text: `Lo has puesto ${r1.n} veces` }, { t: "hero", text: r1.title }, { t: "line", text: r1.channel }]);
    add("hora", P.blue, null, [{ t: "kicker", text: "Tu hora de YouTube" }, { t: "hero", text: `Las ${hi}:00` }, { t: "bars", values: y.hours, labels: y.hours.map((_, i) => (i % 6 ? "" : String(i))), hi }]);
    const yh = heatSlide(y.calendar, year, P.mint, "con algún vídeo."); if (yh) S.push(yh);
    add("resumen", P.ink, null, [{ t: "kicker", text: `YouTube · ${yl}` }, { t: "big", text: nf(y.views) }, { t: "cells", items: [["Canales", nf(y.channels_count), 1], ["Días", nf(y.days), 1],
      ["Tu canal", c1?.name || "—"], ["Tu hora", `${hi}:00`, 1], ["Mejor racha", pl(y.best_streak, "día", "días"), 1], ["Tu día con más", nf(y.best.n), 1]] }, { t: "heat", c: calInfo(y.calendar, year), mini: true }]);
    return S;
  },
  tasks(t, year, who) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), yl = year === "all" ? "Desde siempre" : year, k1 = t.kinds[0];
    add("intro", P.orange, "rings", [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: yl === "Desde siempre" ? "Taller" : yl }, { t: "line", text: "Esto es lo que le has pedido a tu taller." }]);
    add("total", P.sand, "eq", [{ t: "kicker", text: "Le mandaste" }, { t: "big", text: t.total, count: true }, { t: "hero", text: "encargos" }, { t: "line", text: `${nf(t.work_hours)} horas trabajando por ti.` }]);
    if (k1) add("tipos", P.lime, null, [{ t: "kicker", text: "Lo que más le pides" }, { t: "hero", text: k1[0] }, { t: "list", items: t.kinds.slice(0, 4).map(([n, v]) => ({ name: n, sub: `${v} encargos` })) }]);
    add("exito", P.mint, "burst", [{ t: "kicker", text: "Salen bien a la primera" }, { t: "big", text: `${t.ok_pct} %` },
      ...(t.avg_min !== null ? [{ t: "line", text: `Tarda de media ${hm(t.avg_min)}.` }] : [])]);
    const hx = Math.max(...t.hours); if (hx > 0) { const hi = t.hours.indexOf(hx), part = hi < 6 ? "de madrugada" : hi < 13 ? "por la mañana" : hi < 21 ? "por la tarde" : "por la noche";
      add("hora", P.navy, null, [{ t: "kicker", text: "Le mandas trabajo" }, { t: "hero", text: part }, { t: "bars", values: t.hours, labels: t.hours.map((_, i) => (i % 6 ? "" : String(i))), hi }]); }
    const th = heatSlide(t.calendar, year, P.sand, "mandando encargos."); if (th) S.push(th);
    if (t.pc_hours) add("pc", P.blue, "vinyl", [{ t: "kicker", text: "Tu PC estuvo encendido" }, { t: "big", text: `${nf(t.pc_hours)} h` }, { t: "line", text: `en ${t.pc_days} días distintos.` }]);
    add("resumen", P.ink, null, [{ t: "kicker", text: `Taller · ${yl}` }, { t: "big", text: nf(t.total) }, { t: "cells", items: [["Hechos", nf(t.states.hecho || 0), 1], ["Bien a la primera", `${t.ok_pct} %`, 1],
      ["Lo que más", k1?.[0] || "—"], ["Horas de trabajo", `${nf(t.work_hours)} h`, 1], ["PC encendido", `${nf(t.pc_hours)} h`, 1], ["Tu día con más", `${t.busiest.n} encargos`, 1]] }, { t: "heat", c: calInfo(t.calendar, year), mini: true }]);
    return S;
  },
  // Todo tu año, cruzado (api/story). Con d.share, el servidor ya no manda lugares, salud ni nombres de YouTube, PC o servidor
  year(d, year, who) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), m = d.music, g = d.games, a1 = m?.top_artists[0], t1 = m?.top_tracks[0], st = d.steps, pl2 = d.places;
    const on = (x, opt = { day: "numeric", month: "long" }) => new Date(x + "T12:00").toLocaleDateString("es-ES", opt);
    const covers = [...(m?.top_tracks || []).slice(0, g ? 4 : 6).map((t) => ["t", t.id]), ...(g?.top || []).slice(0, m ? 2 : 6).map((x) => ["g", x.appid])];
    if (!d.since.length) return S;
    add("intro", P.blue, covers.length > 2 ? { collage: covers, fallback: "rings" } : "rings", [{ t: "kicker", text: `Hola, ${who}` }, { t: "big", text: year }, { t: "line", text: "Todo tu año, en una sola historia." }]);
    if (d.hours.length > 1) add("horas", P.lime, null, [{ t: "kicker", text: "Dónde se fue tu tiempo" }, { t: "list", items: d.hours.map(([n, v]) => ({ name: `${nf(v < 10 ? v : Math.round(v))} h`, sub: { "Música": "con música", Juegos: "jugando", PC: "con el PC", Durmiendo: "durmiendo", Taller: "de trabajo de tu taller" }[n] })) }]);
    if (a1) add("artista", P.orange, { kind: "a", id: a1.id, round: true, fallback: "number1" }, [{ t: "kicker", text: "La voz de tu año" }, { t: "hero", text: a1.artist },
      { t: "line", text: `${nf(a1.minutes)} minutos, de los ${nf(m.minutes)} que escuchaste.` }]);
    if (t1) add("cancion", P.lilac, { kind: "t", id: t1.id, fallback: "vinyl" }, [{ t: "kicker", text: "La canción" }, { t: "hero", text: t1.track }, { t: "line", text: t1.artist }, { t: "pill", text: `La pusiste ${pl(t1.plays, "vez", "veces")}` }]);
    if (d.months.length > 1) add("meses", P.navy, null, [{ t: "kicker", text: "El artista de cada mes" }, { t: "cells", items: d.months.map((x) => [MESES[x.month - 1], x.artist]) }]);
    if (g?.top.length) add("juego", P.sand, { kind: "g", id: g.top[0].appid, fallback: "number1" }, [{ t: "kicker", text: "Tu juego" }, { t: "hero", text: g.top[0].name }, { t: "line", text: `${hrs(g.top[0].minutes)} de tus ${hrs(g.minutes)} horas de juego.` }]);
    if (g?.peak.song) add("cruce", P.pink, null, [{ t: "kicker", text: "El mes que más jugaste" }, { t: "hero", text: MESES[g.peak.month - 1] }, { t: "line", text: `${hrs(g.peak.minutes)} horas de juego. Y mientras tanto, sonaba esto:` },
      { t: "list", plain: true, items: [{ name: g.peak.game, sub: `${hrs(g.peak.game_minutes)} h ese mes`, kind: "g", id: g.peak.appid }, { name: g.peak.song.track, sub: `${g.peak.song.artist}, ${pl(g.peak.song.plays, "vez", "veces")}`, kind: "t", id: g.peak.song.id }] }]);
    if (d.odd) add("raro", P.ink, null, [{ t: "kicker", text: "Tu día más raro" }, { t: "hero", text: on(d.odd.day) }, { t: "list", plain: true, items: d.odd.why.map((w) => ({ name: w.zone === "Sueño" ? `${w.value} de sueño` : w.zone === "Viajes" ? `${w.value} de viaje` : w.zone === "Música" ? `${w.value} de música` : w.zone === "Juegos" ? `${w.value} jugando` : w.zone === "PC" ? `${w.value} de PC` : w.value, sub: `Lo normal en ti: ${w.usual}` })) }]);
    if (d.links.length) add("costumbres", P.mint, "dots", [{ t: "kicker", text: "Cosas que van juntas" }, { t: "hero", text: d.links[0].text }, { t: "line", text: `${d.links[0].sub}.` },
      ...(d.links.length > 1 ? [{ t: "list", plain: true, items: d.links.slice(1).map((l) => ({ name: l.text, sub: l.sub })) }] : [])]);
    if (st) add("mordor", P.green, null, [{ t: "kicker", text: `${nf(st.total)} pasos hacia Mordor` }, { t: "hero", text: st.road.place }, { t: "line", text: `Saliendo de Hobbiton, tus ${nf(st.road.km)} km de ${year} te dejan aquí.` },
      { t: "road", r: st.road }, { t: "line", text: st.road.next ? `Siguiente parada: ${st.road.next}, a ${nf(st.road.left)} km.` : "Has llegado. Ya puedes soltarlo." }]);
    if (d.sleep) add("sueno", P.lilac, "dots", [{ t: "kicker", text: `Tus ${nf(d.sleep.nights)} noches` }, { t: "hero", text: `${hm(d.sleep.avg_min)} de media` }, { t: "line", text: `La más larga, ${hm(d.sleep.longest.min)}, el ${on(d.sleep.longest.day)}. La más corta, ${hm(d.sleep.shortest.min)}, el ${on(d.sleep.shortest.day)}.` }]);
    if (pl2) add("lugares", P.blue, "burst", [{ t: "kicker", text: "Has recorrido" }, { t: "big", text: pl2.km, count: true }, { t: "hero", text: "kilómetros" },
      { t: "line", text: [`${pl(pl2.cities_count, "ciudad o pueblo", "ciudades y pueblos")}.`, pl2.far && `Lo más lejos: ${pl2.far.city || "en ruta"}, a ${nf(pl2.far.km)} km de casa.`].filter(Boolean).join(" ") }]);
    if (d.youtube || d.pc) add("pantallas", P.orange, "eq", [{ t: "kicker", text: "Delante de la pantalla" }, ...(d.pc ? [{ t: "hero", text: `${nf(Math.round(d.pc.minutes / 60))} horas de PC` }] : [{ t: "hero", text: pl(d.youtube.views, "vídeo", "vídeos") }]),
      ...(d.pc?.app ? [{ t: "line", text: `Lo que más usas: ${d.pc.app.name}.` }] : []),
      ...(d.youtube ? [{ t: "line", text: `${pl(d.youtube.views, "vídeo", "vídeos")} de YouTube, de ${pl(d.youtube.channels_count, "canal", "canales")}.${d.youtube.channel ? ` Al que más vuelves: ${d.youtube.channel.name}.` : ""}` }] : [])]);
    if (d.tasks || d.server) add("casa", P.navy, "vinyl", [{ t: "kicker", text: "Mientras tanto, en casa" }, { t: "big", text: Math.round(d.tasks ? d.tasks.work_hours : d.server.hours), count: true }, { t: "hero", text: d.tasks ? "horas trabajó tu taller" : "horas despierto tu servidor" },
      ...(d.tasks ? [{ t: "line", text: `${pl(d.tasks.total, "encargo", "encargos")}. Lo que más le pides: ${d.tasks.kind.toLowerCase()}.` }] : []),
      ...(d.tasks && d.server ? [{ t: "line", text: `Tu servidor lleva ${nf(d.server.hours)} horas en vela desde el ${on(d.server.since)}.` }] : [])]);
    const h = heatSlide(d.calendar, year, P.lime, "con algo que recordar."); if (h) S.push(h);
    if (!d.share) add("desde", P.sand, null, [{ t: "kicker", text: "Desde cuándo se apunta cada cosa" }, { t: "cells", items: d.since.map((x) => [x.zone, on(x.day, { day: "numeric", month: "short" }), 1]) }, { t: "line", text: "Lo de antes de esa fecha no está contado." }]);
    add("resumen", P.ink, null, [{ t: "kicker", text: "Todo junto" }, { t: "big", text: year }, { t: "cells", items: [m && ["Música", `${nf(Math.round(m.minutes / 60))} h`, 1], a1 && ["Tu artista", a1.artist], g && ["Juegos", `${hrs(g.minutes)} h`, 1], g?.top.length && ["Tu juego", g.top[0].name],
      st && ["Hacia Mordor", `${nf(st.road.km)} km`, 1], pl2 && ["Recorrido", `${nf(pl2.km)} km`, 1], d.tasks && ["Encargos", nf(d.tasks.total), 1], d.pc && ["PC", `${nf(Math.round(d.pc.minutes / 60))} h`, 1], d.youtube && ["Vídeos", nf(d.youtube.views), 1]].filter(Boolean).slice(0, 8) },
      { t: "heat", c: calInfo(d.calendar, year), mini: true }]);
    return S;
  },
  server(v, days) {
    const S = [], add = (k, pal, art, els) => S.push({ k, ...pal, art, els }), per = { 1: "Hoy", 7: "Esta semana", 30: "Este mes", 365: "Este año" }[days], c1 = v.containers[0];
    add("intro", P.ink, "eq", [{ t: "kicker", text: per }, { t: "big", text: "Servidor" }, { t: "line", text: `${nf(v.samples)} lecturas, una cada 5 minutos.` }]);
    add("ram", P.mint, "rings", [{ t: "kicker", text: "RAM usada de media" }, { t: "big", text: `${nf(v.mem_avg_pct)} %` }, { t: "line", text: `de ${gb(v.mem_total)}. El pico: ${nf(v.mem_max_pct)} %.` }]);
    if (c1) add("top", P.orange, "number1", [{ t: "kicker", text: "El que más RAM gasta" }, { t: "hero", text: c1.name }, { t: "line", text: `${gb(c1.avg)} de media, ${gb(c1.max)} de pico` }]);
    if (v.containers.length > 2) add("contenedores", P.navy, null, [{ t: "kicker", text: "Contenedores" }, { t: "list", items: v.containers.slice(0, 5).map((x) => ({ name: x.name, sub: `${gb(x.avg)} de media` })) }]);
    if (v.processes.length > 2) add("procesos", P.lilac, null, [{ t: "kicker", text: "Procesos" }, { t: "list", items: v.processes.slice(0, 5).map((x) => ({ name: x.name, sub: `${gb(x.avg)} de media` })) }]);
    if (v.disks.length) add("discos", P.sand, null, [{ t: "kicker", text: "Discos" }, { t: "list", items: v.disks.map((d) => ({ name: d.label, sub: `${Math.round((100 * d.used) / d.total)} % lleno · ${gb(d.used)} de ${gb(d.total)}` })) }]);
    add("hora", P.pink, null, [{ t: "kicker", text: "RAM según la hora" }, { t: "hero", text: `Más a las ${v.hours.indexOf(Math.max(...v.hours))}:00` },
      { t: "bars", values: v.hours, labels: v.hours.map((_, i) => (i % 6 ? "" : String(i))), hi: v.hours.indexOf(Math.max(...v.hours)) }]);
    const vh = heatSlide(v.calendar, "all", P.mint, "con lecturas del servidor. Cuanto más intenso, más RAM usó ese día.", [], false); if (vh) S.push(vh);
    add("resumen", P.ink, null, [{ t: "kicker", text: `Servidor · ${per}` }, { t: "big", text: `${nf(v.mem_avg_pct)} %` }, { t: "cells", items: [["Pico de RAM", `${nf(v.mem_max_pct)} %`, 1],
      ["CPU de media", v.cpu_avg !== null ? `${nf(v.cpu_avg)} %` : "—", 1], ["Más gasta", c1?.name || "—"], ["Temperatura máx.", v.temp_max !== null ? `${Math.round(v.temp_max)} °C` : "—", 1],
      ["Lecturas", nf(v.samples), 1], ["RAM total", gb(v.mem_total), 1]] }, { t: "heat", c: calInfo(v.calendar, "all"), mini: true }]);
    return S;
  },
};

// ---- dibujo ----
const font = (x, wt, s, wide) => { x.font = `${wt} ${s}px ${F}`; try { x.fontStretch = wide ? "expanded" : "normal"; } catch { /* Safari antiguo */ } };
function fit(x, t, max) { t = String(t); if (x.measureText(t).width <= max) return t; while (t.length > 1 && x.measureText(t + "…").width > max) t = t.slice(0, -1); return t.trim() + "…"; }
// Encoge la letra hasta que quepa; solo pone «…» si ni con la mínima cabe. Las cifras nunca se cortan (mínima muy baja).
function shrink(x, t, max, wt, size, min, wide) { t = String(t); let s = size; for (; s > min; s -= 2) { font(x, wt, s, wide); if (x.measureText(t).width <= max) return [t, s]; } font(x, wt, min, wide); return [fit(x, t, max), min]; }
const num = (x, t, max, wt, size, wide) => shrink(x, t, max, wt, size, 12, wide);
function wrap(x, t, max, lines) {
  const w = String(t).split(/\s+/).map((v) => fit(x, v, max)), out = []; let line = "";   // una palabra que no cabe se corta, no se sale
  for (let i = 0; i < w.length; i++) {
    const test = line ? line + " " + w[i] : w[i];
    if (x.measureText(test).width > max && line) { out.push(line); line = w[i]; if (out.length === lines - 1) { line = w.slice(i).join(" "); break; } } else line = test;
  }
  out.push(fit(x, line, max)); return out;
}
function hero(x, t, max, big = 150, small = 72, maxL = 3) {
  for (let s = big; s >= small; s -= 6) { font(x, 900, s, 1); if (String(t).split(/\s+/).some((w) => x.measureText(w).width > max)) continue; const L = wrap(x, t, max, 9); if (L.length <= maxL) return { s, L }; }
  font(x, 900, small, 1); return { s: small, L: wrap(x, t, max, maxL) };
}
const star = (x, cx, cy, r, n, inner = 0.62, rot = 0) => {
  x.beginPath();
  for (let i = 0; i < n * 2; i++) { const a = rot + (Math.PI * i) / n, rr = i % 2 ? r * inner : r; x[i ? "lineTo" : "moveTo"](cx + Math.cos(a) * rr, cy + Math.sin(a) * rr); }
  x.closePath();
};
// Imagen de Spotify: entera y sin nada encima (lo piden sus normas); de Jellyfin, recortada al círculo si toca
function pic(x, a, cx, cy, r, round) {
  const { img, src, tall } = a, rw = tall ? (r * 2) / 3 : r; x.save(); x.beginPath();
  if (round && src !== "sp" && !tall) x.arc(cx, cy, r, 0, 7); else x.roundRect(cx - rw, cy - r, 2 * rw, 2 * r, src === "sp" ? 8 : Math.min(28, r * 0.16));
  x.clip(); const s = Math.max((2 * rw) / img.width, (2 * r) / img.height);
  x.drawImage(img, cx - (img.width * s) / 2, cy - (img.height * s) / 2, img.width * s, img.height * s); x.restore();
}
function credit(x, s, a, xx, yy) { if (a?.src !== "sp") return; font(x, 700, 28); x.fillStyle = s.fg; x.globalAlpha = 0.7; x.fillText("Imagen: Spotify", xx, yy); x.globalAlpha = 1; }

function drawArt(x, s, r, a, clock, imgs = {}) {
  const spec = s.art; if (!spec || r.h < 240) return;
  const { bg, fg, ac, a2 } = s, cx = W / 2, cy = r.y + r.h / 2, R = Math.min(r.h / 2, W / 2 - 40), rot = clock * 0.35;
  x.save(); x.beginPath(); x.rect(0, r.y, W, r.h); x.clip();
  const col = spec.collage?.map(([k, id]) => imgs[k + id]).filter(Boolean) || [];
  let kind = typeof spec === "string" ? spec : spec.emoji ? "emoji" : a ? "img" : col.length > 2 ? "collage" : spec.fallback;
  if (kind === "collage") {
    // Rejilla de carátulas sin nada encima (las de Spotify no se tapan); la estrella va detrás
    const n = col.length >= 6 ? 6 : col.length >= 4 ? 4 : 3, cols = n === 4 ? 2 : 3, rows = Math.ceil(n / cols), gap = 24;
    const ar = col[0].tall ? 1.5 : 1, sz = Math.min((MW - gap * (cols - 1)) / cols, (r.h - 60 - gap * (rows - 1)) / rows / ar), ch = sz * ar;
    const gw = cols * sz + (cols - 1) * gap, gh = rows * ch + (rows - 1) * gap, x0 = (W - gw) / 2, y0 = cy - gh / 2;
    x.fillStyle = a2; star(x, cx, cy, Math.max(gw, gh) * 0.62, 14, 0.78, rot); x.fill();
    col.slice(0, n).forEach((im, i) => pic(x, im, x0 + (i % cols) * (sz + gap) + sz / 2, y0 + Math.floor(i / cols) * (ch + gap) + ch / 2, ch / 2, false));
    x.restore(); if (col.some((im) => im.src === "sp")) credit(x, s, { src: "sp" }, x0, Math.min(y0 + gh + 44, r.y + r.h - 6)); return;
  }
  if (kind === "img") {
    const rr = a.tall ? Math.min(r.h / 2 - 20, 420) : Math.min(R * 0.9, 340);
    x.fillStyle = a2; star(x, cx + rr * 0.55, cy + rr * 0.15, rr * 0.95, 12, 0.7, rot); x.fill();
    pic(x, a, cx - rr * 0.12, cy, rr, spec.round); x.restore(); credit(x, s, a, cx - rr * 1.12, Math.min(cy + rr + 46, r.y + r.h - 6)); return;
  }
  if (kind === "emoji") {
    x.fillStyle = a2; star(x, cx, cy, R * 0.95, 14, 0.72, rot); x.fill();
    x.textAlign = "center"; x.textBaseline = "middle"; x.font = `${Math.round(R * 0.9)}px system-ui, "Apple Color Emoji", "Segoe UI Emoji", sans-serif`;
    x.fillText(spec.emoji, cx, cy + R * 0.05); x.textAlign = "left"; x.textBaseline = "alphabetic";
  } else if (kind === "eq") {
    const n = 13, bw = W / n;
    for (let i = 0; i < n; i++) {
      const t = (Math.sin(i * 1.7 + 1 + clock * 2.2) + Math.sin(i * 0.6 + clock * 1.3) * 0.8 + 2) / 3.8, hh = Math.max(40, r.h * (0.25 + 0.75 * t));
      x.fillStyle = i === 8 ? a2 : ac; x.beginPath(); x.roundRect(i * bw + bw * 0.14, r.y + r.h - hh, bw * 0.72, hh + 40, bw * 0.36); x.fill();
    }
  } else if (kind === "rings") {
    x.strokeStyle = ac; x.lineWidth = 10; const c0 = W * 0.72, c1 = cy + R * 0.25, base = Math.max(r.h, 520);
    for (let i = 0; i < 10; i++) { x.globalAlpha = 1 - i * 0.08; x.beginPath(); x.arc(c0, c1, base * (1 - ((i * 0.1 + clock * 0.04) % 1)), 0, 7); x.stroke(); }
    x.globalAlpha = 1; x.fillStyle = a2; x.beginPath(); x.arc(W * 0.22 + Math.sin(clock) * 20, r.y + Math.min(r.h * 0.4, 220), Math.min(R * 0.45, 150), 0, 7); x.fill();
  } else if (kind === "burst") {
    x.fillStyle = a2; x.beginPath(); x.arc(W * 0.3, cy + R * 0.15, R * 0.75, 0, 7); x.fill();
    x.fillStyle = ac; star(x, W * 0.64, cy, R * 0.95, 12, 0.62, rot); x.fill();
  } else if (kind === "dots") {
    const n = 7, gap = W / n, rad = gap * 0.32; let k = 0;
    for (let yy = r.y + gap / 2; yy < r.y + r.h; yy += gap) for (let i = 0; i < n; i++, k++) {
      const hot = (k + Math.floor(clock * 2)) % 11 === 4; x.fillStyle = hot ? a2 : ac;
      x.beginPath(); x.arc(gap / 2 + i * gap, yy, rad * (hot ? 1.25 : 1), 0, 7); x.fill();
    }
  } else if (kind === "vinyl") {
    const rr = Math.max(R * 0.98, 260), c0 = W * 0.62; x.fillStyle = "#0b0b0b"; x.beginPath(); x.arc(c0, cy, rr, 0, 7); x.fill();
    x.strokeStyle = "rgba(255,255,255,.13)"; x.lineWidth = 3; for (let i = 1; i < 9; i++) { x.beginPath(); x.arc(c0, cy, rr * (0.42 + i * 0.065), 0, 7); x.stroke(); }
    x.fillStyle = ac; x.beginPath(); x.arc(c0, cy, rr * 0.36, rot, rot + Math.PI); x.fill(); x.fillStyle = a2; x.beginPath(); x.arc(c0, cy, rr * 0.36, rot + Math.PI, rot + 2 * Math.PI); x.fill();
    x.fillStyle = bg; x.beginPath(); x.arc(c0, cy, rr * 0.05, 0, 7); x.fill();
  } else if (kind === "number1") {
    font(x, 900, Math.min(r.h * 1.05, 620), 1); x.textAlign = "center"; x.textBaseline = "middle"; x.lineWidth = 12; x.strokeStyle = ac;
    x.strokeText("#1", cx, cy + r.h * 0.04); x.textBaseline = "alphabetic"; x.textAlign = "left";
    x.fillStyle = a2; star(x, W * 0.82, r.y + Math.min(150, r.h * 0.3), Math.min(110, r.h * 0.25), 10, 0.62, rot); x.fill();
  }
  x.fillStyle = fg; x.restore();
}

// t: entrada (0 → 1); clock: segundos, para lo que gira. Los elementos entran escalonados.
function draw(x, s, t, clock, imgs) {
  x.textBaseline = "alphabetic"; x.fillStyle = s.bg; x.fillRect(0, 0, W, H);
  const ops = []; let h = 0;
  const block = (height, fn, gap = 0) => { ops.push([h, fn]); h += height + gap; };
  for (const e of s.els) {
    if (e.t === "kicker") { font(x, 700, 50); const L = wrap(x, e.text, MW, 2); block(L.length * 62, (y) => { font(x, 700, 50); L.forEach((l, i) => x.fillText(l, M, y + 48 + i * 62)); }, 26); }
    else if (e.t === "big") {
      const txt = e.count ? nf(e.text) : String(e.text); let fs = 360; do { font(x, 900, fs, 1); fs -= 8; } while (x.measureText(txt).width > MW && fs > 80); fs += 8;
      block(fs * 0.78, (y, k) => { font(x, 900, fs, 1); x.fillText(e.count ? nf(Math.round(e.text * ease(k * 1.4))) : txt, M - fs * 0.04, y + fs * 0.76); }, 28);
    } else if (e.t === "hero") { const { s: fs, L } = hero(x, e.text, MW); block(L.length * fs, (y) => { font(x, 900, fs, 1); L.forEach((l, i) => x.fillText(l, M, y + fs * 0.8 + i * fs)); }, 34); }
    else if (e.t === "line") { font(x, 600, 46); const L = wrap(x, e.text, MW, 3); block(L.length * 58, (y) => { font(x, 600, 46); x.globalAlpha *= e.o || 1; L.forEach((l, i) => x.fillText(l, M, y + 44 + i * 58)); }, 16); }
    else if (e.t === "pill") { font(x, 800, 42); const tw = Math.min(MW, x.measureText(e.text).width + 70); block(84, (y) => { x.beginPath(); x.roundRect(M, y + 6, tw, 76, 38); x.fill(); font(x, 800, 42); x.fillStyle = s.bg; const [pt] = shrink(x, e.text, tw - 70, 800, 42, 30); x.fillText(pt, M + 35, y + 58); }, 20); }
    else if (e.t === "chips") {
      font(x, 800, 40); const rows = [[]]; let wx = 0;
      for (const c of e.items) { const cw = Math.min(MW, x.measureText(c).width + 64); if (wx + cw > MW && rows.at(-1).length) { rows.push([]); wx = 0; } rows.at(-1).push([c, wx, cw]); wx += cw + 16; }
      block(rows.length * 92, (y) => rows.forEach((row, ri) => row.forEach(([c, cx, cw]) => {
        x.lineWidth = 4; x.strokeStyle = s.fg; x.beginPath(); x.roundRect(M + cx, y + ri * 92, cw, 76, 38); x.stroke(); font(x, 800, 40); x.fillText(fit(x, c, cw - 64), M + cx + 32, y + ri * 92 + 52);
      })), 10);
    } else if (e.t === "list") {
      const rowH = 196, n = e.items.length;
      block(n * rowH, (y, k) => e.items.forEach((it, i) => {
        const a = ease(k * 2 - i * 0.18); if (a <= 0) return; const yy = y + i * rowH + (1 - a) * 40; x.save(); x.globalAlpha *= a;
        const no = e.plain ? 0 : 110; if (no) { font(x, 900, 80, 1); x.fillStyle = s.ac; x.fillText(String(i + 1), M, yy + 110); }
        const im = imgs[it.kind + it.id], tx = M + no + (im ? 190 : 0), tw = W - M - tx;
        if (im) { pic(x, im, M + no + 80, yy + 84, 80, it.round); }
        x.fillStyle = s.fg; const [nm] = shrink(x, it.name, tw, 800, 58, 38); x.fillText(nm, tx, yy + 82);
        font(x, 500, 40); x.globalAlpha *= 0.75; x.fillText(fit(x, it.sub, tw), tx, yy + 136); x.restore();
      }), 10);
    } else if (e.t === "bars") {
      block(540, (y, k) => {
        const mx = Math.max(1, ...e.values), n = e.values.length, bw = MW / n, top = y + 10, bot = y + 460;
        e.values.forEach((v, i) => {
          const hh = Math.max(8, (bot - top) * (v / mx) * ease(k * 1.6 - i * 0.02)), bx = M + i * bw + bw * 0.12;
          x.fillStyle = i === e.hi ? s.ac : s.fg; x.globalAlpha = i === e.hi ? 1 : 0.22; x.beginPath(); x.roundRect(bx, bot - hh, bw * 0.76, hh, Math.min(16, bw * 0.3)); x.fill(); x.globalAlpha = 1;
          if (e.labels[i]) { x.fillStyle = s.fg; font(x, 700, n > 12 ? 34 : 40); x.textAlign = "center"; x.fillText(e.labels[i], bx + bw * 0.38, bot + 58); x.textAlign = "left"; }
        });
      }, 10);
    } else if (e.t === "split") {
      const ent = Object.entries(e.sources).sort((a, b) => b[1] - a[1]), tot = ent.reduce((a, [, v]) => a + v, 0) || 1;
      block(ent.length * 330, (y, k) => ent.forEach(([src, v], i) => {
        const [name, col] = SRC[src] || [src, s.ac], yy = y + i * 330, pc = Math.round((v / tot) * 100);
        font(x, 900, 190, 1); x.fillStyle = s.fg; x.fillText(`${Math.round(pc * ease(k * 1.5))} %`, M - 6, yy + 170);
        font(x, 800, 54); x.fillText(name, M, yy + 236);
        x.globalAlpha = 0.2; x.beginPath(); x.roundRect(M, yy + 262, MW, 26, 13); x.fill(); x.globalAlpha = 1;
        x.fillStyle = col; x.beginPath(); x.roundRect(M, yy + 262, Math.max(26, MW * (pc / 100) * ease(k * 1.5)), 26, 13); x.fill();
        x.fillStyle = s.fg; x.globalAlpha = 0.8; font(x, 600, 40); x.fillText(`${nf(v)} minutos`, M, yy + 320); x.globalAlpha = 1;
      }));
    } else if (e.t === "cells") {
      const cw = MW / 2 - 20, rows = Math.ceil(e.items.length / 2);
      block(rows * 190, (y) => e.items.forEach(([l, v, isNum], i) => {
        const xx = M + (i % 2) * (MW / 2 + 20), yy = y + Math.floor(i / 2) * 190 + 30;
        x.globalAlpha = 0.65; font(x, 800, 32); x.fillText(String(l).toUpperCase(), xx, yy); x.globalAlpha = 1;
        if (isNum) { const [vt] = num(x, v, cw, 900, 66, 1); x.fillText(vt, xx, yy + 82); return; }
        const [, fs] = shrink(x, v, cw, 900, 66, 46, 1), L = wrap(x, v, cw, 2); L.forEach((ln, j) => x.fillText(ln, xx, yy + 20 + fs * 0.9 + j * fs * 1.05));
      }), 10);
    } else if (e.t === "heat") {
      // El mapa de días: 4 × 3 meses (o 6 × 2 y sin nombres si va pequeño, en el resumen)
      const c = e.c, cols = e.mini ? 6 : 4, gm = e.mini ? 20 : 34, mw = (MW - gm * (cols - 1)) / cols, g = mw / 6, cell = g * 0.84, lab = e.mini ? 0 : 52, rowH = lab + 7 * g + (e.mini ? 16 : 30);
      const LV = [0.42, 0.62, 0.82, 1];
      block(rowH * (12 / cols), (y, k) => {
        for (let m = 0; m < 12; m++) {
          const d0 = new Date(c.first.getFullYear(), c.first.getMonth() + m, 1), bx = M + (m % cols) * (mw + gm), by = y + Math.floor(m / cols) * rowH, off = (d0.getDay() + 6) % 7;
          const a = ease(k * 1.8 - m * 0.06); if (a <= 0) continue;
          x.save(); x.globalAlpha *= a;
          if (!e.mini) { font(x, 800, 34); x.fillStyle = s.fg; x.globalAlpha *= 0.8; x.fillText(MESES[d0.getMonth()].slice(0, 3), bx, by + 36); x.globalAlpha /= 0.8; }
          for (const d = new Date(d0); d.getMonth() === d0.getMonth(); d.setDate(d.getDate() + 1)) {
            if (d > c.today) break;
            const i = off + d.getDate() - 1, l = c.lvl(c.cal[iso(d)] || 0);
            x.fillStyle = l ? s.ac : s.fg; const ga = x.globalAlpha; x.globalAlpha = ga * (l ? LV[l - 1] : 0.13);
            x.beginPath(); x.roundRect(bx + Math.floor(i / 7) * g, by + lab + (i % 7) * g, cell, cell, cell * 0.22); x.fill(); x.globalAlpha = ga;
          }
          x.restore();
        }
      }, 10);
    } else if (e.t === "road") {
      // El camino: lo andado, las paradas y dónde vas
      block(150, (y, k) => {
        const at = (km) => M + (MW * Math.min(km, e.r.total)) / e.r.total, yy = y + 70, me = at(e.r.km * ease(k * 1.4));
        x.globalAlpha *= 0.25; x.beginPath(); x.roundRect(M, yy - 9, MW, 18, 9); x.fill(); x.globalAlpha /= 0.25;
        x.beginPath(); x.roundRect(M, yy - 9, Math.max(18, me - M), 18, 9); x.fill();
        e.r.stops.forEach((km) => { x.fillStyle = s.bg; x.beginPath(); x.arc(at(km), yy, 13, 0, 7); x.fill(); x.lineWidth = 5; x.strokeStyle = s.fg; x.stroke(); });
        x.fillStyle = s.a2; x.beginPath(); x.arc(me, yy, 30, 0, 7); x.fill(); x.lineWidth = 8; x.strokeStyle = s.fg; x.stroke();
      }, 26);
    } else if (e.t === "shelf") {
      // Fila de carátulas verticales (juegos)
      const ims = e.items.map(([k, id]) => imgs[k + id]).filter(Boolean); if (!ims.length) continue;
      const pw = (MW - 4 * 20) / 5, ph = pw * 1.5;
      block(ph, (y, k) => ims.forEach((im, i) => { const a = ease(k * 2 - i * 0.12); if (a <= 0) return;
        x.save(); x.globalAlpha *= a; pic(x, im, M + pw / 2 + i * (pw + 20), y + ph / 2 + (1 - a) * 40, ph / 2, false); x.restore(); }), 34);
    } else if (e.t === "summary") {
      // Fila de fotos de tus 5 artistas, los minutos a todo el ancho (encogen, nunca se cortan) y las listas con miniatura
      const w = e.w, faces = w.top_artists.slice(0, 5).map((a) => imgs["a" + a.id]).filter(Boolean), off = faces.length ? 190 : 0, sp = Object.values(imgs).some((im) => im.src === "sp");
      block(off + 1110, (y) => {
        const lab = (t, xx, yy) => { x.globalAlpha = 0.65; x.fillStyle = s.fg; font(x, 800, 32); x.fillText(t.toUpperCase(), xx, yy); x.globalAlpha = 1; };
        const d = Math.min(160, (MW - 4 * 25) / 5);
        faces.forEach((im, i) => pic(x, im, M + d / 2 + i * (d + 25), y + d / 2, d / 2, true));
        const Y = y + off; lab(`Minutos · ${e.year}`, M, Y + 30);
        x.fillStyle = s.fg; const [mt, ms] = num(x, nf(w.minutes), MW, 900, 170, 1); x.fillText(mt, M - ms * 0.03, Y + 180);
        x.globalAlpha = 0.25; x.fillRect(M, Y + 230, MW, 4); x.globalAlpha = 1;
        const cw = MW / 2 - 20, col2 = (t, list, xx, kind, round) => { lab(t, xx, Y + 310); list.slice(0, 5).forEach((it, i) => {
          const yy = Y + 385 + i * 72, im = imgs[kind + it.id], tx = xx + 44 + (im ? 70 : 0);
          font(x, 900, 44, 1); x.fillStyle = s.ac; x.fillText(String(i + 1), xx, yy);
          if (im) pic(x, im, xx + 44 + 27, yy - 15, 27, round);
          x.fillStyle = s.fg; const [nm] = shrink(x, it.name, xx + cw - tx, 700, 42, 28); x.fillText(nm, tx, yy);
        }); };
        col2("Top artistas", w.top_artists.map((a) => ({ name: a.artist, id: a.id })), M, "a", true);
        col2("Top canciones", w.top_tracks.map((t) => ({ name: t.track, id: t.id })), M + MW / 2 + 20, "t", false);
        x.globalAlpha = 0.25; x.fillRect(M, Y + 740, MW, 4); x.globalAlpha = 1;
        const cells = [["Tipo de oyente", w.listener?.type || "—", 0], ["Escuchas", nf(w.plays), 1], ["Género top", w.genres?.[0]?.genre || "—", 0], ["Días con música", nf(w.days_count), 1]];
        cells.forEach(([l, v, isNum], i) => {
          const xx = M + (i % 2) * (MW / 2 + 20), yy = Y + 820 + Math.floor(i / 2) * 180; lab(l, xx, yy); x.fillStyle = s.fg;
          if (isNum) { const [vt] = num(x, v, cw, 900, 62, 1); x.fillText(vt, xx, yy + 76); return; }
          const [, fs] = shrink(x, v, cw, 900, 62, 46, 1), L = wrap(x, v, cw, 2); L.forEach((l, j) => x.fillText(l, xx, yy + 20 + fs * 0.9 + j * fs * 1.05));
        });
        if (sp) credit(x, s, { src: "sp" }, M, Y + 1100);
      });
    }
  }
  // El texto va abajo, como un póster; la ilustración llena el hueco de arriba
  const top = 250, bottom = H - 210, center = s.k === "resumen" || !s.art, y0 = center ? top + Math.max(0, bottom - top - h) / 2 : Math.max(top, bottom - h);
  if (!center) {
    const spec = s.art, a = spec && spec.kind ? imgs[spec.kind + spec.id] : null, k = ease(t * 1.3);
    x.save(); x.globalAlpha = k; x.translate(0, (1 - k) * -60); drawArt(x, s, { y: top - 40, h: y0 - top - 20 }, a, clock, imgs); x.restore();
  }
  ops.forEach(([o, fn], i) => {
    const k = ease(t * 1.8 - i * 0.14); if (k <= 0) return;
    x.save(); x.globalAlpha = k; x.fillStyle = s.fg; x.translate(0, (1 - k) * 50); fn(y0 + o, t); x.restore();
  });
  // Cabecera y marca
  font(x, 800, 32); x.fillStyle = s.fg; x.globalAlpha = 0.85; x.fillText(fit(x, s.lab, MW), M, 130); x.globalAlpha = 1;
  for (let i = 0; i < 4; i++) { const hh = 14 + ((i * 7 + 5) % 20); x.beginPath(); x.roundRect(M + i * 13, H - 82 - hh, 8, hh, 4); x.fill(); }
  font(x, 900, 36, 1); x.fillText("Rebobina", M + 66, H - 83);
}

// ---- visor ----
const $ = (id) => document.getElementById(id);
const V = { slides: [], i: 0, t0: 0, paused: false, raf: 0, imgs: {} };
const canvas = () => $("storyCanvas");

async function preload(slides) {
  const wanted = [];
  for (const s of slides) {
    if (s.art?.kind) wanted.push([s.art.kind, s.art.id]);
    if (s.art?.collage) wanted.push(...s.art.collage);
    for (const e of s.els) {
      if (e.t === "list") e.items.forEach((it) => wanted.push([it.kind, it.id]));
      if (e.t === "shelf") wanted.push(...e.items);
      if (e.t === "summary") { e.w.top_artists.slice(0, 5).forEach((a) => wanted.push(["a", a.id])); e.w.top_tracks.slice(0, 5).forEach((t) => wanted.push(["t", t.id])); }
    }
  }
  await Promise.all(wanted.map(async ([k, id]) => { const a = await art(k, id); if (a) V.imgs[k + id] = a; }));
}
function frame(now) {
  const s = V.slides[V.i]; if (!s) return;
  if (V.paused) V.t0 += now - (V.last || now);
  V.last = now;
  const el = now - V.t0, still = reduce();
  draw(canvas().getContext("2d"), s, still ? 1 : el / 900, still ? 0 : now / 1000, V.imgs);
  const bar = $("storyBars").children[V.i]?.firstChild; if (bar) bar.style.width = `${Math.min(100, (el / DUR) * 100)}%`;
  if (el >= DUR && V.i < V.slides.length - 1 && !still) go(V.i + 1);
  V.raf = requestAnimationFrame(frame);
}
function go(i) {
  V.i = Math.max(0, Math.min(V.slides.length - 1, i)); V.t0 = performance.now();
  [...$("storyBars").children].forEach((b, j) => { b.firstChild.style.width = j < V.i ? "100%" : "0"; });
  $("storyAll").classList.toggle("hidden", V.i !== V.slides.length - 1 && !reduce());
}
const videoLabel = () => (V.priv ? "🎬 Guardar vídeo" : "🎬 Vídeo");
async function open(w, year, who, slides, zone = "Música", priv = false) {
  // Con «priv» (lleva lugares y salud) los botones guardan en el aparato: no abren el menú de compartir
  V.priv = priv; $("storyShare").textContent = priv ? "Guardar esta" : "Compartir esta"; if (!$("storyVideo").disabled) $("storyVideo").textContent = videoLabel();
  V.slides = slides || build(w, year, who);
  V.slides.forEach((s) => (s.lab = [zone, year === "all" ? "Desde siempre" : /^\d{4}$/.test(year) ? year : null, who].filter(Boolean).join(" · ")));
  $("storyBars").innerHTML = V.slides.map(() => "<i><b></b></i>").join("");
  const c = canvas(); c.width = W; c.height = H;
  $("stories").classList.remove("hidden"); document.body.style.overflow = "hidden";
  await Promise.all([document.fonts.load(`900 80px Archivo`), document.fonts.load(`700 40px Archivo`), preload(V.slides)]).catch(() => {});
  go(0); cancelAnimationFrame(V.raf); V.raf = requestAnimationFrame(frame);
}
function close() { cancelAnimationFrame(V.raf); $("stories").classList.add("hidden"); document.body.style.overflow = ""; V.slides = []; }

function still(i) { const c = document.createElement("canvas"); c.width = W; c.height = H; draw(c.getContext("2d"), V.slides[i], 1, 0, V.imgs); return c; }
const blob = (c, type = "image/png") => new Promise((r) => c.toBlob(r, type));
async function share(files, title, priv = V.priv) {
  if (!priv && navigator.canShare?.({ files })) { try { await navigator.share({ files, title }); return; } catch (e) { if (e.name === "AbortError") return; } }
  for (const f of files) { const a = document.createElement("a"); a.href = URL.createObjectURL(f); a.download = f.name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 4000); }
}
async function shareOne() { const s = V.slides[V.i]; await share([new File([await blob(still(V.i))], `rebobina-${s.k}.png`, { type: "image/png" })], "Rebobina"); }
async function shareAll() {
  const files = []; for (let i = 0; i < V.slides.length; i++) files.push(new File([await blob(still(i))], `rebobina-${i + 1}-${V.slides[i].k}.png`, { type: "image/png" }));
  await share(files, "Rebobina");
}
// Vídeo: graba el lienzo mientras pasan todas las historias (3,5 s cada una). MP4 si el navegador sabe; si no, WebM.
async function video(onProgress) {
  const type = ["video/mp4;codecs=avc1", "video/mp4", "video/webm;codecs=vp9", "video/webm"].find((t) => window.MediaRecorder?.isTypeSupported(t));
  if (!type) throw new Error("Este navegador no sabe grabar vídeo. Prueba en Chrome o Safari actualizados.");
  const c = document.createElement("canvas"); c.width = W; c.height = H; const x = c.getContext("2d");
  const { slides, imgs, priv } = V;               // lo que se graba no cambia aunque se cierre o se abra otra historia
  const lock = await navigator.wakeLock?.request("screen").catch(() => null);   // un minuto largo: que no se apague la pantalla
  const rec = new MediaRecorder(c.captureStream(30), { mimeType: type, videoBitsPerSecond: 6_000_000 }), parts = [];
  rec.ondataavailable = (e) => e.data.size && parts.push(e.data);
  const done = new Promise((r) => (rec.onstop = r)); rec.start(500);
  const per = 3500; let t0 = performance.now(), left = 0;
  // Con la pestaña oculta el navegador deja de dibujar: se para la grabación y sigue al volver
  const seen = () => { if (document.hidden) { left = performance.now(); rec.pause(); } else if (left) { t0 += performance.now() - left; left = 0; rec.resume(); } };
  document.addEventListener("visibilitychange", seen);
  await new Promise((resolve) => {
    const step = (now) => {
      const el = now - t0, i = Math.floor(el / per);
      if (i >= slides.length) return resolve();
      draw(x, slides[Math.max(0, i)], ((el % per) / 900), now / 1000, imgs); onProgress?.(Math.max(0, i) + 1, slides.length);
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });
  document.removeEventListener("visibilitychange", seen); lock?.release(); rec.stop(); await done;
  const ext = type.startsWith("video/mp4") ? "mp4" : "webm";
  await share([new File([new Blob(parts, { type: type.split(";")[0] })], `rebobina.${ext}`, { type: type.split(";")[0] })], "Rebobina", priv);
}

if (typeof document !== "undefined" && $("stories")) {
  const stage = $("storyStage"); let held = 0, timer = 0;
  stage.addEventListener("pointerdown", (e) => { if (e.target.closest("button")) return; held = performance.now(); timer = setTimeout(() => (V.paused = true), 220); });
  stage.addEventListener("pointerup", (e) => {
    if (e.target.closest("button") || !held) return; clearTimeout(timer); const long = performance.now() - held > 220; held = 0; V.paused = false;
    if (long) return; const r = stage.getBoundingClientRect(); go(V.i + (e.clientX - r.left < r.width * 0.3 ? -1 : 1));
  });
  stage.addEventListener("pointercancel", () => { clearTimeout(timer); held = 0; V.paused = false; });
  $("storyClose").addEventListener("click", close);
  $("storyPrev").addEventListener("click", () => go(V.i - 1));
  $("storyNext").addEventListener("click", () => go(V.i + 1));
  $("storyShare").addEventListener("click", shareOne);
  $("storyAll").addEventListener("click", shareAll);
  $("storyVideo").addEventListener("click", async () => {
    const b = $("storyVideo"); b.disabled = true;
    try { await video((i, n) => (b.textContent = `Grabando ${i}/${n}…`)); } catch (e) { alert(e.message); } finally { b.disabled = false; b.textContent = videoLabel(); }
  });
  document.addEventListener("keydown", (e) => {
    if ($("stories").classList.contains("hidden")) return;
    if (e.key === "ArrowRight" || e.key === " ") { e.preventDefault(); go(V.i + 1); } if (e.key === "ArrowLeft") go(V.i - 1); if (e.key === "Escape") close();
  });
}
const ZONE = { games: "Juegos", sleep: "Salud", places: "Lugares", pc: "PC", youtube: "YouTube", tasks: "Taller", server: "Servidor" };
const openYear = (d, who) => open(null, d.year, who, ZB.year(d, d.year, who), d.share ? "Tu año" : "Tu año, solo para ti", !d.share);
const openZone = (kind, d, year, who) => d && open(null, year, who, ZB[kind](d, year, who), ZONE[kind]);
window.Stories = { open, openZone, openYear, zones: ZB, build, draw, art, stills: () => V.slides.map((_, i) => still(i).toDataURL("image/png")) };
})();
