// Rebobina: tu año en música. Rutas relativas (api/…) para que funcione también dentro de una subcarpeta.

// ---- Leer archivos de historial (Spotify y otras apps) → [{ts, ms, track, artist, album, uri}] ----
const pick = (o, ...keys) => { for (const k of keys) if (o[k] !== undefined && o[k] !== null && o[k] !== "") return o[k]; };
function toPlays(json, choice = "auto") {
  const list = Array.isArray(json) ? json : Object.values(json || {}).find(Array.isArray) || [];
  const first = list.find((o) => o && typeof o === "object") || {};
  let source = choice, rows;
  if ("ms_played" in first && "ts" in first) {               // Spotify, historial ampliado
    rows = list.map((o) => ({ ts: o.ts, ms: o.ms_played, track: o.master_metadata_track_name,
      artist: o.master_metadata_album_artist_name, album: o.master_metadata_album_album_name, uri: o.spotify_track_uri || undefined }));
    if (choice === "auto") source = "spotify";
  } else if ("msPlayed" in first && "endTime" in first) {    // Spotify, historial básico (hora UTC sin zona)
    rows = list.map((o) => ({ ts: String(o.endTime).replace(" ", "T") + "Z", ms: o.msPlayed, track: o.trackName, artist: o.artistName }));
    if (choice === "auto") source = "spotify";
  } else {                                                   // Cualquier otra app: nombres de campo habituales
    rows = list.map((o) => {
      let ms = Number(pick(o, "ms", "ms_played", "msPlayed", "duration_ms", "durationMs", "playDuration", "duration", "length") || 0);
      if (ms > 0 && ms < 36000) ms *= 1000;                  // vino en segundos
      const artists = pick(o, "artists", "Artists");
      return { ts: pick(o, "ts", "timestamp", "playedAt", "played_at", "date", "time", "listenedAt", "datePlayed"), ms,
        track: pick(o, "track", "title", "trackName", "name", "Name", "song"),
        artist: pick(o, "artist", "artistName", "albumArtist", "AlbumArtist") || (Array.isArray(artists) ? artists[0] : artists),
        album: pick(o, "album", "albumName", "Album") };
    });
    if (choice === "auto") source = "offline";
  }
  return { source, plays: rows.filter((r) => r.track) };
}

// El ZIP de Spotify tal cual: se leen solo los historiales de música (ni pódcasts ni vídeo), sin librerías
const WANTED = (n) => /\.json$/i.test(n) && /Streaming_?History(_Audio|_music|\d)/i.test(n) && !/podcast|video/i.test(n);
async function unzip(buf) {
  const dv = new DataView(buf); let eocd = -1;
  for (let i = buf.byteLength - 22; i >= Math.max(0, buf.byteLength - 65557); i--) if (dv.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
  if (eocd < 0) throw new Error("Ese archivo no es un ZIP válido. ¿Se descargó entero?");
  const out = [], dec = new TextDecoder();
  for (let k = 0, p = dv.getUint32(eocd + 16, true), n = dv.getUint16(eocd + 10, true); k < n; k++) {
    const method = dv.getUint16(p + 10, true), size = dv.getUint32(p + 20, true), nl = dv.getUint16(p + 28, true);
    const off = dv.getUint32(p + 42, true), name = dec.decode(new Uint8Array(buf, p + 46, nl));
    p += 46 + nl + dv.getUint16(p + 30, true) + dv.getUint16(p + 32, true);
    if (!WANTED(name)) continue;
    const data = new Uint8Array(buf, off + 30 + dv.getUint16(off + 26, true) + dv.getUint16(off + 28, true), size);
    out.push({ name: name.split("/").pop(), text: async () => {
      if (method === 0) return dec.decode(data);
      if (method !== 8) throw new Error(`«${name}» viene comprimido de una forma que no sé leer. Descomprime el ZIP y sube los .json.`);
      return new Response(new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).text();
    } });
  }
  return out;
}
if (typeof module !== "undefined") module.exports = { toPlays, unzip, WANTED };

if (typeof document !== "undefined") {
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nf = (n) => Number(n || 0).toLocaleString("es-ES");
const pl = (n, a, b) => `${nf(n)} ${n === 1 ? a : b}`;
const MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];
const SRC = { jellyfin: "Jellyfin", spotify: "Spotify", offline: "Sin conexión" };
const day = (d, opt = { day: "numeric", month: "long" }) => new Date(d.slice(0, 10) + "T12:00").toLocaleDateString("es-ES", opt);
const LONG = { day: "numeric", month: "long", year: "numeric" };
const when = (d) => new Date(d.replace(" ", "T")).toLocaleString("es-ES", { dateStyle: "medium", timeStyle: "short" });
const img = (kind, id, cls = "art") => id ? `<img class="${cls}" loading="lazy" alt="" src="api/art/${kind}/${id}">` : `<span class="${cls}"></span>`;
let me = null, files = [], lastWrap = null;
const sel = { year: String(new Date().getFullYear()), source: "all", user: "" };

// Sin carátula: se queda el degradado. Se pone un píxel transparente (sin src, Chromium pinta el icono de imagen rota)
const BLANK = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
document.addEventListener("error", (e) => { if (e.target.tagName === "IMG" && e.target.src !== BLANK) e.target.src = BLANK; }, true);

async function api(path, opts = {}) {
  const r = await fetch("api" + path, {
    method: opts.method || "GET", credentials: "same-origin",
    headers: opts.json ? { "Content-Type": "application/json" } : opts.headers || {},
    body: opts.json ? JSON.stringify(opts.json) : opts.body,
  });
  if (r.status === 401) { location.href = "login.html"; throw new Error("Inicia sesión"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || "El servidor no responde. Prueba en un rato y, si sigue, avisa al admin.");
  return data;
}
function toast(msg, err = false) {
  const t = $("toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : "");
  clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.add("hidden"), 5000);
}
const run = (fn) => (...a) => fn(...a).catch((e) => toast(e.message, true));
const segOn = (box, v) => box.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.s === v));
const userQ = () => (sel.user ? `&user=${encodeURIComponent(sel.user)}` : "");
const bars = (values, labels, hi = values.indexOf(Math.max(...values)), title = (v) => `${nf(v)} min`) => {
  const max = Math.max(1, ...values);
  return values.map((v, i) => `<div class="${i === hi && v ? "hi" : ""}" title="${esc(labels[i])}: ${title(v)}"><i style="height:${(v / max) * 100}%"></i><span>${esc(labels[i])}</span></div>`).join("");
};

// ---- Mapa de días (como el de GitHub): un bloque por mes; con «Todo», los últimos 12 meses ----
// cal: {AAAA-MM-DD: valor}. Los 4 tonos van por cuartiles de los días con algo (un día récord no apaga el resto).
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const MES3 = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
function heat(id, cal, { fmt = (v) => nf(v), color = "var(--lime)", what = "días con algo", year = sel.year, bestLabel = "el mejor" } = {}) {
  cal = cal || {};
  const today = new Date(), all = year === "all" || !/^\d{4}$/.test(year);
  const first = all ? new Date(today.getFullYear(), today.getMonth() - 11, 1) : new Date(+year, 0, 1);
  const vals = Object.entries(cal).filter(([k, v]) => v > 0 && k >= iso(first) && k <= iso(today)).map(([, v]) => v).sort((a, b) => a - b);
  const q = [0.25, 0.5, 0.75].map((p) => vals[Math.floor(p * (vals.length - 1))] ?? 0);
  const lvl = (v) => (v > 0 ? 1 + q.filter((t) => v > t).length : 0);
  let html = "", streak = 0, best = 0, top = null;
  for (let m = 0; m < 12; m++) {
    const d0 = new Date(first.getFullYear(), first.getMonth() + m, 1), cells = [];
    for (let i = 0; i < (d0.getDay() + 6) % 7; i++) cells.push("<i class='x'></i>");
    for (const d = new Date(d0); d.getMonth() === d0.getMonth(); d.setDate(d.getDate() + 1)) {
      const k = iso(d), v = cal[k] || 0, fut = d > today;
      if (!fut) { streak = v > 0 ? streak + 1 : 0; best = Math.max(best, streak); if (v > 0 && (!top || v > top[1])) top = [k, v]; }
      cells.push(`<i class="${fut ? "f" : "l" + lvl(v)}" data-d="${k}" data-t="${esc(day(k, LONG))}: ${v ? esc(fmt(v)) : "nada"}" title="${esc(day(k, LONG))}: ${v ? esc(fmt(v)) : "nada"}"></i>`);
    }
    html += `<div class="hm"><b>${MES3[d0.getMonth()]}${!all || d0.getMonth() ? "" : ` ${String(d0.getFullYear()).slice(2)}`}</b><div class="hg">${cells.join("")}</div></div>`;
  }
  const box = $(id); box.style.setProperty("--hc", color);
  box.innerHTML = `<p class="heat-sum"><b>${nf(vals.length)}</b> ${what} ${all ? "en los últimos 12 meses" : `en ${year}`}${best > 1 ? ` · racha de <b>${nf(best)}</b> días` : ""}${top ? ` · ${bestLabel}, ${day(top[0])}: <b>${esc(fmt(top[1]))}</b>` : ""}</p>
    <div class="heat">${html}</div>
    <div class="heat-foot"><span class="heat-info muted small">Toca un día para ver su dato.</span>
    <span class="cal-legend"><span class="muted small">Menos</span><i class="l0"></i><i class="l1"></i><i class="l2"></i><i class="l3"></i><i class="l4"></i><span class="muted small">Más</span></span></div>`;
}
document.addEventListener("click", (e) => { const c = e.target.closest(".heat i[data-t]"); if (!c) return;
  const box = c.closest(".heatbox"); box.querySelector(".heat-info").textContent = c.dataset.t;
  box.querySelectorAll(".heat i.sel").forEach((x) => x.classList.remove("sel")); c.classList.add("sel");
  if (box.id === "dHeat") return openDay(c.dataset.d);
  if (!sel.user) box.querySelector(".heat-info").insertAdjacentHTML("beforeend", ` <button class="btn small" data-day="${c.dataset.d}">Ver ese día</button>`); });

// ---- Secciones ----
function show(tab) {
  const zone = { recent: "wrap", fuentes: "wrap" }[tab] || tab;   // Historial y Fuentes van dentro de Música
  const digital = ["youtube", "pc", "taller", "servidor"].includes(zone);         // van juntas en «Digital»
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("on", b.dataset.tab === (digital ? "youtube" : zone)));
  $("digitalNav").classList.toggle("hidden", !digital);
  document.querySelectorAll("#digitalNav button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
  document.querySelectorAll("#musicNav button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
  $("musicNav").classList.toggle("hidden", zone !== "wrap");
  $("adminTab").classList.toggle("on", tab === "admin");
  document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("hidden", p.id !== "tab-" + tab));
  document.body.dataset.zone = zone;
  yearCard();
  if (location.hash && location.hash.slice(1) !== tab && !(tab === "dia" && location.hash.startsWith("#dia"))) history.replaceState(null, "", location.pathname + location.search);
  ({ dia: () => loadDay(), youtube: loadYt, wrap: loadWrap, juegos: loadGames, sueno: loadSleep, lugares: loadPlaces, pc: loadPc, taller: loadTasks, servidor: loadServer, recent: loadRecent, fuentes: loadSources, admin: () => { loadAdmin(); loadSettings(); loadUsers(); } })[tab]?.();
}
document.addEventListener("click", (e) => { const b = e.target.closest(".tab, #musicNav button, #digitalNav button, #adminTab"); if (b) show(b.dataset.tab); });

// ---- Tu año ----
// Todo tu año en una sola historia: la del año elegido; en enero, si no eliges otro, la del que acaba de terminar
const storyYear = () => { const n = new Date(), y = n.getFullYear(); return /^\d{4}$/.test(sel.year) && +sel.year !== y ? sel.year : String(n.getMonth() ? y : y - 1); };
function yearCard() {
  $("ysTitle").textContent = `Tu ${storyYear()}, en una sola historia`;
  $("yearStory").classList.toggle("hidden", !["dia", "wrap"].includes(document.body.dataset.zone || "wrap") || !!sel.user);   // siempre es la tuya
}
document.addEventListener("click", run(async (e) => {
  const b = e.target.closest("[data-year-story]"); if (!b || b.disabled) return;
  b.disabled = true;
  try {
    const d = await api(`/story?year=${storyYear()}${b.dataset.yearStory ? "&share=1" : ""}`);
    if (!d.since.length) return toast(`De ${d.year} aún no hay nada guardado. Conecta algo en Música › Fuentes.`);
    await window.Stories.openYear(d, me.user);
  } finally { b.disabled = false; }
}));

const loadWrap = run(async () => {
  yearCard();
  // cada zona tiene sus años: si vienes de un año que aquí no existe, se pasa al más reciente
  if (![...$("year").options].some((o) => o.value === sel.year)) sel.year = $("year").options[0]?.value || sel.year;
  $("year").value = sel.year;
  const w = lastWrap = await api(`/wrap?year=${sel.year}&source=${sel.source}${userQ()}`);
  const empty = !w.plays, all = sel.year === "all";
  $("empty").classList.toggle("hidden", !empty);
  $("wrapBody").classList.toggle("hidden", empty);
  $("emptyLink").textContent = me.jellyfin_users.length ? `Tu usuario de Jellyfin: ${me.jellyfin_users.join(", ")}.`
    : "Aún no hay ningún usuario de Jellyfin enlazado contigo. Si se llama distinto que aquí, pide al admin que lo enlace.";
  if (empty) return;
  // Portada
  $("coverKicker").textContent = all ? "Toda tu música" : `Tu ${sel.year} en música`;
  $("minutes").textContent = nf(w.minutes);
  $("coverSub").textContent = (w.top_artists[0] ? `Con ${w.top_artists[0].artist} a la cabeza. ` : "")
    + (w.minutes >= 1440 ? `Son ${nf((w.minutes / 1440).toFixed(1))} días enteros de música.` : `Son ${pl(Math.round(w.minutes / 60), "hora", "horas")} de música.`);
  const pics = [...w.top_tracks.map((t) => ["t", t.id]), ...w.top_albums.map((a) => ["t", a.id]), ...w.top_artists.map((a) => ["a", a.id])];
  $("collage").innerHTML = Array.from({ length: 16 }, (_, i) => { const p = pics[i % Math.max(1, pics.length)]; return `<i style="${p ? `background-image:url('api/art/${p[0]}/${p[1]}')` : ""}"></i>`; }).join("");
  $("playlistBtn").classList.toggle("hidden", !!sel.user);
  // Oyente y números
  $("listener").classList.toggle("hidden", !w.listener);
  if (w.listener) { $("lEmoji").textContent = w.listener.emoji; $("lType").textContent = w.listener.type; $("lWhy").textContent = w.listener.why; }
  const tiles = [[nf(w.plays), "escuchas"], [nf(w.tracks_count), "canciones distintas"], [nf(w.artists_count), "artistas"],
    [nf(w.days_count), "días con música"], [w.streak?.days ? pl(w.streak.days, "día", "días") : "—", "tu racha más larga"],
    [all ? "—" : nf(w.discoveries.artists), all ? "artistas nuevos (elige un año)" : "artistas nuevos para ti"]];
  $("tiles").innerHTML = tiles.map(([b, s]) => `<div class="tile"><b>${esc(b)}</b><span>${esc(s)}</span></div>`).join("");
  // Tops
  const row = (kind, id, name, sub, n) => `<li><button data-kind="${kind}" data-id="${id}">${img(kind === "artist" ? "a" : "t", id)}
    <span><b>${esc(name)}</b>${sub ? `<span class="sub">${esc(sub)}</span>` : ""}</span><span class="n">${n}</span></button></li>`;
  $("topTracks").innerHTML = w.top_tracks.map((t) => row("track", t.id, t.track, t.artist, `${nf(t.plays)} veces`)).join("");
  $("topArtists").innerHTML = w.top_artists.map((a) => row("artist", a.id, a.artist, `${pl(a.plays, "escucha", "escuchas")}`, `${nf(a.minutes)} min`)).join("");
  $("topAlbums").innerHTML = w.top_albums.slice(0, 6).map((a) => `<button class="album" data-kind="album" data-id="${a.id}">${img("t", a.id)}
    <b>${esc(a.album)}</b><span>${esc(a.artist)}</span></button>`).join("")
    || "<p class='muted'>Sin datos de álbum.</p>";
  // Gustos
  $("genresCard").classList.toggle("hidden", !w.genres.length);
  $("genres").innerHTML = w.genres.map((g) => `<span title="${nf(g.minutes)} min">${esc(g.genre)}</span>`).join("");
  $("decadesCard").classList.toggle("hidden", !w.decades.length);
  $("decades").innerHTML = bars(w.decades.map((d) => d.minutes), w.decades.map((d) => `${String(d.decade).slice(2)}s`));
  $("tasteRow").classList.toggle("hidden", !w.genres.length && !w.decades.length);
  heat("cal", w.calendar, { fmt: (v) => `${nf(v)} min`, what: "días con música" });
  $("months").innerHTML = bars(w.months, "EFMAMJJASOND".split(""));
  $("hours").innerHTML = bars(w.hours, w.hours.map((_, i) => (i % 6 ? "" : String(i))), undefined, (v) => pl(v, "escucha", "escuchas"));
  // Momentos
  const mo = [];
  if (w.top_day) mo.push([day(w.top_day.day), `tu día con más música: ${nf(w.top_day.minutes)} minutos`]);
  if (w.streak?.days > 1) mo.push([pl(w.streak.days, "día seguido", "días seguidos"), `del ${day(w.streak.from)} al ${day(w.streak.to)}`]);
  if (w.repeat) mo.push([`«${w.repeat.track}» ×${w.repeat.plays}`, `el ${day(w.repeat.day)}, en bucle`]);
  if (w.first) mo.push([w.first.track, `lo primero que sonó${all ? "" : " este año"} (${day(w.first.when)}), de ${w.first.artist}`]);
  if (w.discoveries?.top_new_artist) mo.push([w.discoveries.top_new_artist.artist, `tu gran descubrimiento: ${nf(w.discoveries.top_new_artist.minutes)} min`]);
  $("moments").innerHTML = mo.map(([b, s]) => `<div class="moment"><b>${esc(b)}</b><span>${esc(s)}</span></div>`).join("");
  // Fuentes
  const tot = Object.values(w.sources).reduce((a, b) => a + b, 0) || 1;
  $("srcBar").innerHTML = Object.entries(w.sources).map(([s, v]) => `<i class="s-${s}" style="width:${(v / tot) * 100}%"></i>`).join("");
  $("srcLegend").innerHTML = Object.entries(w.sources).map(([s, v]) => `<li><i class="s-${s}"></i>${SRC[s] || s}: ${nf(v)} min</li>`).join("");
  $("undated").textContent = all && w.undated_plays
    ? `Incluye ${nf(w.undated_plays)} escuchas de Jellyfin de antes de instalar esta app: se sabe que existieron, pero no cuándo, así que no cuentan en ningún año.` : "";
  loadOtd();
});
// ---- Juegos (Steam): misma idea que Música, en horas ----
const hrs = (m) => nf(Math.round(m / 6) / 10);
const loadGames = run(async () => {
  const g = await api(`/steam?year=${sel.year}${userQ()}`), ok = g.connected && g.since;
  if (fillYears($("gyear"), g.years, loadGames)) return;
  renderSteam(g); $("gamesBody").classList.toggle("hidden", !ok);
  if (!ok) return;
  $("gKicker").textContent = sel.year === "all" ? "Desde que conectaste Steam" : `Tu ${sel.year} en juegos`;
  $("gHours").textContent = hrs(g.minutes);
  $("gSince").textContent = `Cuenta desde el ${day(g.since, LONG)}, cuando se conectó Steam${g.persona ? ` (${g.persona})` : ""}.` + (g.error ? ` ⚠️ ${g.error}` : "");
  const t1 = g.top[0], tiles = [[nf(g.games_count), g.games_count === 1 ? "juego" : "juegos"], [nf(g.days_played), g.days_played === 1 ? "día jugando" : "días jugando"]];
  if (t1) tiles.push([`${hrs(t1.minutes)} h`, `en ${t1.name}`]);
  if (g.best_week) tiles.push([`${hrs(g.best_week.minutes)} h`, `en tu mejor semana (la ${g.best_week.week}.ª)`]);
  if (g.best_day) tiles.push([`${hrs(g.best_day.minutes)} h`, `el ${day(g.best_day.day, LONG)}`]);
  if (g.days_played) tiles.push([`${hrs(g.minutes / g.days_played)} h`, "de media el día que juegas"]);
  $("gTiles").innerHTML = tiles.map(([b, s]) => `<div class="tile"><b>${esc(b)}</b><span>${esc(s)}</span></div>`).join("");
  heat("gHeat", g.calendar, { fmt: (v) => `${hrs(v)} h`, color: "var(--sand)", what: "días jugando" });
  $("gWeeks").closest(".card").classList.toggle("hidden", !g.weeks); $("gMonths").closest(".card").classList.toggle("hidden", !g.months);
  if (g.weeks) $("gWeeks").innerHTML = bars(g.weeks.map((m) => Math.round(m / 6) / 10), g.weeks.map((_, i) => (i % 4 ? "" : String(i + 1))), undefined, (v) => `${nf(v)} h`);
  if (g.months) $("gMonths").innerHTML = bars(g.months.map((m) => Math.round(m / 6) / 10), ["E", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"], undefined, (v) => `${nf(v)} h`);
  // Carátulas verticales de la biblioteca de Steam, guardadas por el servidor: api/art/g/<appid>
  const mx = g.top[0]?.minutes || 1;
  $("gTop").innerHTML = g.top.map((t) => `<li><span class="poster">${img("g", t.appid, "pimg")}</span><b>${esc(t.name)}</b>
    <span class="sub">${hrs(t.minutes)} h</span><i class="pbar"><u style="width:${(100 * t.minutes) / mx}%"></u></i></li>`).join("")
    || "<li class='muted'>Aún no hay horas nuevas: vuelve mañana.</li>";
  $("gShelf").innerHTML = g.top.slice(0, 5).map((t) => img("g", t.appid, "pimg")).join("");
});
$("gyear").addEventListener("change", (e) => { sel.year = e.target.value; loadGames(); });
const loadOtd = run(async () => {
  const o = await api(`/onthisday?${userQ()}`);
  $("otdCard").classList.toggle("hidden", !o.years.length);
  $("otd").innerHTML = o.years.map((y) => `<div><p><span class="yr">${y.year}</span> · ${nf(y.minutes)} min un día como hoy</p>
    <ol class="rank">${y.tracks.map((t) => `<li><button data-kind="track" data-id="${t.id}">${img("t", t.id)}<span><b>${esc(t.track)}</b>
    <span class="sub">${esc(t.artist)}</span></span><span class="n">${pl(t.plays, "vez", "veces")}</span></button></li>`).join("")}</ol></div>`).join("");
});
$("storiesBtn").addEventListener("click", () => window.Stories.open(lastWrap, sel.year, sel.user || me.user));
$("year").addEventListener("change", (e) => { sel.year = e.target.value; loadWrap(); });
$("userSel").addEventListener("change", (e) => { sel.user = e.target.value; loadWrap(); });
$("source").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; sel.source = b.dataset.s; segOn($("source"), sel.source); loadWrap(); });

// ---- Ficha de canción o artista ----
document.addEventListener("click", run(async (e) => {
  const b = e.target.closest("button[data-kind]"); if (!b) return;
  const { kind, id } = b.dataset, d = await api(`/detail?kind=${kind}&id=${id}&year=${sel.year}&source=${sel.source}${userQ()}`);
  const s = $("sheet"); s.classList.toggle("artist", kind === "artist");
  $("sheetImg").src = `api/art/${kind === "artist" ? "a" : "t"}/${id}`;
  $("sheetKind").textContent = { artist: "Artista", album: "Álbum", track: "Canción" }[kind];
  $("sheetName").textContent = d.name; $("sheetSub").textContent = kind === "artist" ? "" : d.artist;
  const yl = sel.year === "all" ? "de siempre" : `de ${sel.year}`;
  $("sheetTiles").innerHTML = [[d.rank ? `#${d.rank}` : "—", `en tu top ${yl}`], [nf(d.plays), "escuchas"], [nf(d.minutes), "minutos"]]
    .map(([v, l]) => `<div class="tile"><b>${v}</b><span>${l}</span></div>`).join("")
    + (d.first ? `<p class="muted small" style="grid-column:1/-1">Primera vez: ${when(d.first)} · última: ${when(d.last)}</p>` : "");
  $("sheetMonths").innerHTML = bars(d.months, "EFMAMJJASOND".split(""));
  $("sheetTracksBox").classList.toggle("hidden", !d.tracks.length);
  $("sheetTracks").innerHTML = d.tracks.map((t) => `<li><button data-kind="track" data-id="${t.id}">${img("t", t.id)}<span><b>${esc(t.track)}</b></span>
    <span class="n">${pl(t.plays, "vez", "veces")}</span></button></li>`).join("");
  if (!s.open) s.showModal();
}));
$("sheetClose").addEventListener("click", () => $("sheet").close());

// ---- Ver todos (canciones, artistas o álbumes) ----
let allItems = [], allKind = "";
const ALL = { tracks: ["track", "Tus canciones"], artists: ["artist", "Tus artistas"], albums: ["album", "Tus álbumes"] };
function renderAll() {
  const q = $("allSearch").value.trim().toLocaleLowerCase("es");
  const [kind] = ALL[allKind];
  const rows = allItems.map((x, i) => [i + 1, x]).filter(([, x]) => !q
    || [x.track, x.artist, x.album].some((v) => (v || "").toLocaleLowerCase("es").includes(q)));
  $("allList").classList.toggle("round", kind === "artist");
  $("allList").innerHTML = rows.slice(0, 300).map(([i, x]) => `<li><button data-rank="${i}" data-kind="${kind}" data-id="${x.id}">
    ${img(kind === "artist" ? "a" : "t", x.id)}<span><b>${esc(x.track || x.album || x.artist)}</b>${kind !== "artist" ? `<span class="sub">${esc(x.artist)}</span>` : ""}</span>
    <span class="n">${kind === "artist" ? `${nf(x.minutes)} min` : pl(x.plays, "vez", "veces")}</span></button></li>`).join("")
    || "<li class='muted'>Nada con ese nombre.</li>";
}
document.addEventListener("click", run(async (e) => {
  const b = e.target.closest("[data-all]"); if (!b) return;
  allKind = b.dataset.all; allItems = [];
  $("allKicker").textContent = sel.year === "all" ? "De siempre" : `En ${sel.year}`;
  $("allTitle").textContent = ALL[allKind][1]; $("allSearch").value = "";
  $("allList").innerHTML = "<li class='muted'>Cargando…</li>";
  $("allDialog").showModal();
  allItems = (await api(`/top/${allKind}?year=${sel.year}&source=${sel.source}${userQ()}`)).items;
  $("allKicker").textContent += ` · ${nf(allItems.length)}`;
  renderAll();
}));
$("allSearch").addEventListener("input", renderAll);
$("allClose").addEventListener("click", () => $("allDialog").close());
for (const d of [$("sheet"), $("plDialog"), $("allDialog")]) d.addEventListener("click", (e) => { if (e.target === d) d.close(); });

// ---- Playlist «Tu top del año» ----
$("playlistBtn").addEventListener("click", () => {
  const yl = sel.year === "all" ? "de siempre" : `de ${sel.year}`;
  $("plTitle").textContent = `＋ Tu top ${yl} como playlist`;
  $("plText").textContent = `Tus 50 canciones más escuchadas ${yl}, en el mismo orden que «Tus canciones». Si ya la habías creado, se rehace con lo último.`;
  $("plMsg").textContent = me.spotify.connected ? "" : "Para crearla en Spotify, primero conecta tu cuenta en Música › Fuentes.";
  $("plSpotify").disabled = !me.spotify.connected; $("plJellyfin").disabled = !me.jellyfin_users.length;
  $("plDialog").showModal();
});
$("plClose").addEventListener("click", () => $("plDialog").close());
$("plCsv").addEventListener("click", run(async () => {
  const items = (await api(`/top/tracks?year=${sel.year}&source=all`)).items.slice(0, 50);
  const q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const csv = "\ufeffpuesto,canción,artista,escuchas,minutos\n" + items.map((t, i) => [i + 1, q(t.track), q(t.artist), t.plays, t.minutes].join(",")).join("\n") + "\n";
  const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(new Blob([csv], { type: "text/csv" })),
    download: `rebobina-top-${sel.year === "all" ? "siempre" : sel.year}.csv` });
  a.click(); URL.revokeObjectURL(a.href);
}));
for (const target of ["jellyfin", "spotify"]) {
  $(target === "jellyfin" ? "plJellyfin" : "plSpotify").addEventListener("click", run(async (e) => {
    e.target.disabled = true; $("plMsg").textContent = "Creando la lista…";
    try {
      const r = await api("/playlist", { method: "POST", json: { year: sel.year, target } });
      $("plMsg").innerHTML = `Lista «${esc(r.name)}» lista: ${r.tracks} de ${r.of} canciones. <a href="${esc(r.url)}" target="_blank" rel="noopener">Abrir en ${target === "jellyfin" ? "Jellyfin" : "Spotify"}</a>`;
    } catch (err) { $("plMsg").textContent = err.message; } finally { e.target.disabled = false; }
  }));
}

// ---- Historial ----
const loadRecent = run(async () => {
  const r = await api(`/recent?${userQ()}`);
  $("hist").innerHTML = r.plays.map((p) => `<li>${img("t", p.id)}
    <div><b>${esc(p.track)}${p.n > 1 ? ` ×${p.n}` : ""}</b><span class="sub"><i class="dot s-${p.source}" title="${SRC[p.source]}"></i> ${esc(p.artist)}${p.album ? " · " + esc(p.album) : ""}</span></div>
    <time>${new Date(p.ts.replace(" ", "T")).toLocaleString("es-ES", { dateStyle: "short", timeStyle: "short" })}</time></li>`).join("")
    || "<li class='muted'>Nada todavía.</li>";
  return r;
});

// ---- Fuentes: Spotify, importar, exportar ----
function renderSpotify(sp) {
  me.spotify = sp;
  $("spBox").classList.toggle("hidden", !sp.ready);
  // Sin app de Spotify (hace falta Premium) va ListenBrainz, gratis
  const lb = sp.lb;
  $("lbBox").classList.toggle("hidden", sp.ready && !lb);
  $("lbState").innerHTML = lb ? `Conectado a ListenBrainz como <b>${esc(lb.user)}</b>. Cada 15 minutos se apunta lo que escuches en Spotify`
    + (lb.last_poll ? ` (última lectura: ${when(lb.last_poll)}).` : ".")
    : "<b>Gratis y sin Premium:</b> ListenBrainz apunta lo que escuchas en Spotify y esta app lo lee de ahí. Se configura una vez, en 2 minutos:";
  $("lbError").classList.toggle("hidden", !lb?.error); $("lbError").textContent = lb?.error || "";
  for (const id of ["lbSteps", "lbForm"]) $(id).classList.toggle("hidden", !!lb);
  $("lbActions").classList.toggle("hidden", !lb);
  $("spState").innerHTML = sp.connected ? `Conectado como <b>${esc(sp.name)}</b>. Cada 15 minutos se apuntan tus últimas canciones.`
    : "Conecta tu cuenta y la app apuntará sola lo que escuches en Spotify a partir de ahora.";
  $("spError").classList.toggle("hidden", !sp.error); $("spError").textContent = sp.error || "";
  $("spConnect").classList.toggle("hidden", sp.connected);
  $("spPoll").classList.toggle("hidden", !sp.connected); $("spDisconnect").classList.toggle("hidden", !sp.connected);
  const li = (dot, name, text, warn) => `<li><i class="dot ${dot}"></i><div><b>${name}</b><span class="sub ${warn ? "warn" : ""}">${text}</span></div><span></span></li>`;
  $("coverage").innerHTML = [
    li("s-jellyfin", "Jellyfin", me.last_sync ? `Al día: se lee solo cada ${me.poll_minutes} min (última vez ${when(me.last_sync)}).` : "Aún no se ha leído."),
    li("s-spotify", "Spotify · archivo", sp.file_until ? `Del ${day(sp.file_from, LONG)} al <b>${day(sp.file_until, LONG)}</b>.`
      : sp.requested_at ? `Pedido el ${day(sp.requested_at)}: cuando llegue el correo, sube el ZIP.` : "Aún no lo has subido."),
    li("s-spotify", "Spotify · en directo", sp.connected || lb ? `Desde el ${when(sp.connected ? sp.live_since : lb.since)}`
      + (lb && !sp.connected ? " (por ListenBrainz)" : "") + (sp.live_last ? `; lo último, ${when(sp.live_last)}.` : ".")
      : "Sin conectar.", false),
    ...(sp.gap ? [li("", "⚠️ Te falta un trozo", `Entre el ${when(sp.file_until)} y el ${when(sp.live_since || lb.since)} no hay nada de Spotify. Pide tus datos otra vez y súbelos cuando lleguen.`, true)] : []),
  ].join("");
}
function renderSteam(st) {
  $("stState").textContent = st.connected ? `Conectado como ${st.persona || "tu cuenta"}. Última lectura: ${st.last_poll ? when(st.last_poll) : "aún ninguna"}. Se lee una vez al día.`
    + (st.since && st.minutes ? "" : " El primer día solo sirve de punto de partida: mañana empiezan a contar tus horas.")
    : "Conecta tu cuenta y Rebobina apuntará cada día las horas de tus juegos.";
  $("stError").textContent = st.error || ""; $("stError").classList.toggle("hidden", !st.error);
  $("stForm").classList.toggle("hidden", st.connected); $("stActions").classList.toggle("hidden", !st.connected);
}
$("stConnect").addEventListener("submit", run(async (e) => {
  e.preventDefault();
  await api("/steam", { method: "POST", json: { steam: $("stId").value, api_key: $("stKey").value } }); loadGames();
  $("stKey").value = ""; toast("Steam conectado. Las horas por mes empiezan a contar desde hoy.");
}));
$("stOff").addEventListener("click", run(async () => {
  if (!confirm("¿Desconectar Steam? Las horas ya apuntadas se quedan.")) return;
  toast((await api("/steam", { method: "DELETE" })).message); loadGames();
}));
$("pwForm").addEventListener("submit", run(async (e) => {
  e.preventDefault();
  const r = await api("/auth/password", { method: "POST", json: { old: $("pwOld").value, new: $("pwNew").value } });
  toast(r.message); setTimeout(() => { location.href = "login.html"; }, 1500);
}));
const loadSources = run(async () => {
  const r = await loadRecent();
  renderSpotify(me.spotify);
  $("accountCard").classList.toggle("hidden", me.auth !== "local");
  $("imported").innerHTML = ["spotify", "offline"].map((s) => `<li><i class="dot s-${s}"></i><div><b>${SRC[s]}${s === "spotify" ? " (archivo)" : ""}</b>
    <span class="sub">${nf(r.imported[s] || 0)} escuchas importadas</span></div>
    ${r.imported[s] ? `<button class="btn small danger" data-del="${s}">Borrar</button>` : ""}</li>`).join("");
});
$("spConnect").addEventListener("click", run(async () => { location.href = (await api("/spotify/login")).url; }));
$("spPoll").addEventListener("click", run(async () => { renderSpotify(await api("/spotify/poll", { method: "POST" })); toast("Leído"); }));
$("spDisconnect").addEventListener("click", run(async () => {
  if (!confirm("¿Desconectar tu Spotify? Tus escuchas ya guardadas se quedan; solo dejan de apuntarse las nuevas.")) return;
  renderSpotify(await api("/spotify/disconnect", { method: "POST" }));
}));
$("lbForm").addEventListener("submit", run(async (e) => {
  e.preventDefault();
  renderSpotify(await api("/listenbrainz", { method: "POST", json: { user: $("lbUser").value.trim() } }));
  toast("Guardado. En un momento aparecerán tus escuchas de Spotify.");
  setTimeout(loadSources, 4000);
}));
$("lbPoll").addEventListener("click", run(async () => { renderSpotify(await api("/spotify/poll", { method: "POST" })); toast("Leído"); }));
$("lbOff").addEventListener("click", run(async () => {
  if (!confirm("¿Quitar ListenBrainz? Tus escuchas ya guardadas se quedan; solo dejan de apuntarse las nuevas.")) return;
  renderSpotify(await api("/listenbrainz", { method: "POST", json: { user: "" } }));
}));
$("spRequest").addEventListener("click", run(async () => {
  window.open("https://www.spotify.com/account/privacy/", "_blank", "noopener");
  renderSpotify(await api("/spotify/requested", { method: "POST" }));
}));
$("imported").addEventListener("click", run(async (e) => {
  const s = e.target.closest("[data-del]")?.dataset.del; if (!s) return;
  if ((prompt(`Se borrarán todas tus escuchas importadas de ${SRC[s]} (no se puede deshacer). Escribe BORRAR para seguir:`) || "").trim().toUpperCase() !== "BORRAR") return;
  const r = await api(`/import/${s}`, { method: "DELETE" });
  toast(`Borradas ${nf(r.deleted)} escuchas`); await refreshMe(); loadSources();
}));

let impChoice = "auto";
$("impSource").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) segOn($("impSource"), impChoice = b.dataset.s); });
const setFiles = (list) => {
  files = [...list].filter((f) => /\.(json|zip)$/i.test(f.name));
  $("dropText").textContent = files.length ? files.map((f) => f.name).join(", ") : "Toca para elegir el ZIP o los .json";
  $("importBtn").disabled = !files.length;
};
$("file").addEventListener("change", (e) => setFiles(e.target.files));
$("drop").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("file").click(); } });
$("drop").addEventListener("dragover", (e) => { e.preventDefault(); $("drop").classList.add("over"); });
$("drop").addEventListener("dragleave", () => $("drop").classList.remove("over"));
$("drop").addEventListener("drop", (e) => { e.preventDefault(); $("drop").classList.remove("over"); setFiles(e.dataTransfer.files); });
$("importBtn").addEventListener("click", run(async () => {
  $("importBtn").disabled = true; $("prog").classList.remove("hidden");
  const tot = { added: 0, repeated: 0, skipped: 0 };
  try {
    const parts = [];
    for (const f of files) {
      if (/\.zip$/i.test(f.name)) {
        const inside = await unzip(await f.arrayBuffer());
        if (!inside.length) throw new Error(`En «${f.name}» no hay historial de música. ¿Es el ZIP de «Historial de reproducción ampliado»?`);
        parts.push(...inside);
      } else parts.push({ name: f.name, text: () => f.text() });
    }
    for (const f of parts) {
      let parsed;
      try { parsed = toPlays(JSON.parse(await f.text()), impChoice); }
      catch (e) { throw new Error(e.message.includes("comprimido") ? e.message : `«${f.name}» no es un JSON válido. ¿Es el archivo correcto?`); }
      if (!parsed.plays.length) continue;
      for (let i = 0; i < parsed.plays.length; i += 2000) {
        const r = await api("/import", { method: "POST", json: { source: parsed.source, plays: parsed.plays.slice(i, i + 2000) } });
        for (const k in tot) tot[k] += r[k];
        $("progBar").style.width = `${Math.min(100, ((i + 2000) / parsed.plays.length) * 100)}%`;
        $("progText").textContent = `${f.name}: ${nf(Math.min(i + 2000, parsed.plays.length))} de ${nf(parsed.plays.length)}`;
      }
    }
    if (!tot.added && !tot.repeated && !tot.skipped) throw new Error("No he encontrado canciones en esos archivos.");
    toast(`Listo: ${nf(tot.added)} escuchas nuevas, ${nf(tot.repeated)} ya estaban y ${nf(tot.skipped)} descartadas (menos de 30 s o sin fecha).`);
    setFiles([]); await refreshMe(); loadSources();
  } finally { $("importBtn").disabled = !files.length; $("prog").classList.add("hidden"); }
}));

// ---- Aviso anual (solo si hay un servicio de avisos configurado: NOTIFY_URL) ----
$("nDay").innerHTML = Array.from({ length: 31 }, (_, i) => `<option value="${String(i + 1).padStart(2, "0")}">${i + 1}</option>`).join("");
$("nMonth").innerHTML = MESES.map((m, i) => `<option value="${String(i + 1).padStart(2, "0")}">${m}</option>`).join("");
$("nTime").innerHTML = Array.from({ length: 48 }, (_, i) => { const t = `${String(i >> 1).padStart(2, "0")}:${i % 2 ? "30" : "00"}`; return `<option>${t}</option>`; }).join("");
function renderNotice(n) {
  $("noticeCard").classList.toggle("hidden", !n.available);
  $("noticeNoBot").classList.toggle("hidden", n.linked);
  [$("nMonth").value, $("nDay").value] = n.day.split("-");
  $("nTime").value = n.time; $("nOn").checked = n.enabled;
}
$("nSave").addEventListener("click", run(async () => {
  me = await api("/settings", { method: "POST", json: { day: `${$("nMonth").value}-${$("nDay").value}`, time: $("nTime").value, enabled: $("nOn").checked } });
  renderNotice(me.notice);
  toast($("nOn").checked ? `Te avisaremos el ${+$("nDay").value} de ${MESES[+$("nMonth").value - 1]} a las ${$("nTime").value}` : "Aviso anual desactivado");
}));

// ---- Exportar (formato del historial ampliado de Spotify: lo leen Rebobina y casi cualquier app) ----
$("exportBtn").addEventListener("click", run(async () => {
  const data = await api(`/export?year=${sel.year}`);
  if (!data.length) return toast("No hay escuchas con fecha en ese año", true);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
  a.download = `Streaming_History_rebobina_${sel.year}.json`; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  toast(`Descargadas ${nf(data.length)} escuchas de ${sel.year === "all" ? "todos los años" : sel.year}`);
}));

// ---- Admin ----
const loadAdmin = run(async () => {
  const a = await api("/admin/jellyfin");
  $("adminNoKey").classList.toggle("hidden", a.ready);
  const s = a.status;
  $("adminStatus").textContent = (s.error ? `⚠️ ${s.error}` : s.running ? "Sincronizando…"
    : s.last_sync ? `Última lectura de Jellyfin: ${s.last_sync}. Se lee sola cada ${a.poll_minutes} minutos.` : "Aún no se ha leído Jellyfin.")
    + ` · Base de datos: ${nf(a.plays)} escuchas en ${nf(a.db_kb)} KB.`
    // ≈250 B por entrada (texto + índice), medido en la base de datos de un Jellyfin 12.4
    + (s.log_entries ? ` · Registro de actividad de Jellyfin: ${nf(s.log_entries)} entradas (${s.log_entries * 250 < 1048576 ? "menos de 1 MB" : `unos ${nf(Math.round(s.log_entries * 250 / 1048576))} MB`}).` : "");
  $("jfUsers").innerHTML = a.users.map((u) => `<div class="jfrow"><b>${esc(u.jf_name)}</b>
    <input value="${esc(u.owner)}" aria-label="Usuario del servidor para ${esc(u.jf_name)}" data-id="${esc(u.jf_id)}">
    <button class="btn small" data-save="${esc(u.jf_id)}">Guardar</button></div>`).join("") || "<p class='muted'>Sin usuarios todavía.</p>";
});
$("jfUsers").addEventListener("click", run(async (e) => {
  const id = e.target.closest("[data-save]")?.dataset.save; if (!id) return;
  const owner = $("jfUsers").querySelector(`input[data-id="${CSS.escape(id)}"]`).value;
  await api(`/admin/jellyfin/${encodeURIComponent(id)}`, { method: "POST", json: { owner } });
  toast("Guardado"); refreshMe();
}));
const loadSettings = run(async () => {
  const r = await api("/admin/settings");
  for (const [k, v] of Object.entries(r.settings)) {
    const el = $("cfg_" + k); el.disabled = v.fixed; el.value = v.value || "";
    el.placeholder = v.fixed ? "Fijado en el servidor" : v.value === null && v.set ? "Guardada ✓ (escribe otra para cambiarla)" : el.dataset.ph || el.placeholder;
    el.dataset.ph ||= el.placeholder;
  }
  if (!r.settings.REBOBINA_PUBLIC_URL.set && !r.settings.REBOBINA_PUBLIC_URL.fixed) $("cfg_REBOBINA_PUBLIC_URL").value = location.href.replace(/[?#].*$/, "").replace(/\/(index\.html)?$/, "");
  $("redirectUri").textContent = r.redirect_uri.startsWith("http") ? r.redirect_uri : "(primero guarda la dirección de Rebobina)";
});
$("setForm").addEventListener("submit", run(async (e) => {
  e.preventDefault();
  const json = {};
  e.target.querySelectorAll("input[id^=cfg_]").forEach((el) => { if (!el.disabled && el.value.trim()) json[el.id.slice(4)] = el.value.trim(); });
  const r = await api("/admin/settings", { method: "POST", json });
  toast(r.message); $("welcome").classList.add("hidden"); loadSettings(); refreshMe(); setTimeout(loadAdmin, 3000);
}));
const loadUsers = run(async () => {
  const r = await api("/admin/users");
  $("usersHelp").textContent = r.mode === "trusted" ? "Las cuentas y las contraseñas las lleva tu servidor. Aquí solo eliges quién más es admin (los admins de tu servidor ya lo son)."
    : "Cada persona entra con su usuario y su contraseña. Los admins ven esta pestaña y los resúmenes de los demás.";
  $("userForm").classList.toggle("hidden", r.mode === "trusted");
  $("usersList").innerHTML = r.users.map((u) => { const viaServer = r.mode === "trusted" && u.name === me.user && me.admin && !u.admin;
    return `<div class="urow"><div><b>${esc(u.name)}</b>${u.admin ? " · admin" : viaServer ? " · admin (por tu servidor)" : ""}
    <span class="sub">${nf(u.plays)} escuchas${u.jellyfin ? ` · Jellyfin: ${esc(u.jellyfin)}` : ""}${r.mode === "local" && !u.has_pw ? " · sin contraseña (no puede entrar)" : ""}</span></div>
    ${viaServer ? "<span></span>" : `<button class="btn small" data-adm="${esc(u.name)}" data-v="${u.admin ? 0 : 1}">${u.admin ? "Quitar admin" : "Hacer admin"}</button>`}
    ${u.name === me.user ? "<span></span>" : `<button class="btn small danger" data-deluser="${esc(u.name)}">Borrar</button>`}</div>`; }).join("");
});
$("usersList").addEventListener("click", run(async (e) => {
  const adm = e.target.closest("[data-adm]"), del = e.target.closest("[data-deluser]");
  if (adm) { await api("/admin/users", { method: "POST", json: { user: adm.dataset.adm, admin: adm.dataset.v === "1" } }); toast("Guardado"); }
  if (del) {
    const n = del.dataset.deluser;
    if (prompt(`Se borran la cuenta de «${n}» y TODAS sus escuchas. No se puede deshacer. Escribe BORRAR para seguir.`) !== "BORRAR") return;
    await api(`/admin/users/${encodeURIComponent(n)}`, { method: "DELETE" }); toast("Borrado");
  }
  loadUsers();
}));
$("userForm").addEventListener("submit", run(async (e) => {
  e.preventDefault();
  await api("/admin/users", { method: "POST", json: { user: $("nuName").value, password: $("nuPw").value } });
  e.target.reset(); toast("Guardado: ya puede entrar con esa contraseña"); loadUsers();
}));
$("logoutBtn").addEventListener("click", run(async () => { await api("/auth/logout", { method: "POST" }); location.href = "login.html"; }));
$("syncBtn").addEventListener("click", run(async () => {
  await api("/admin/sync", { method: "POST" }); toast("Leyendo Jellyfin… en unos segundos verás lo nuevo.");
  setTimeout(loadAdmin, 4000);
}));

// ---- Zonas: sueño, taller y servidor (misma idea que Música: portada, cifras, gráficas e historias) ----
const zdata = {};
const tiles = (box, list) => { $(box).innerHTML = list.filter(Boolean).map(([b, t]) => `<div class="tile"><b>${esc(b)}</b><span>${esc(t)}</span></div>`).join(""); };
const hm = (m) => { m = Math.round(m); const h = Math.floor(m / 60), r = m % 60; return h ? `${h} h${r ? ` ${r} min` : ""}` : `${r} min`; };
const gb = (b) => `${nf(Math.round((b / 2 ** 30) * 10) / 10)} GB`;
const meters = (list, fmt, sub = () => "") => { const mx = Math.max(1, ...list.map((x) => x.v));
  return list.map((x) => `<div class="meter"><div class="mt"><b>${esc(x.name)}</b><span>${fmt(x.v)}</span></div><i><u style="width:${(100 * x.v) / mx}%"></u></i>${sub(x) ? `<span class="sub">${esc(sub(x))}</span>` : ""}</div>`).join("")
    || "<p class='muted small'>Sin datos todavía.</p>"; };
// Rellena el selector con los años de la zona. Si el año elegido no está, pasa al más reciente y vuelve a cargar
// (devuelve true): así lo que se ve siempre es del año que pone el selector.
function fillYears(el, years, reload) {
  const all = [...new Set([String(new Date().getFullYear()), ...(years || [])])].sort().reverse();
  el.innerHTML = all.map((y) => `<option value="${y}">${y}</option>`).join("") + `<option value="all">Todo</option>`;
  const want = all.includes(sel.year) || sel.year === "all" ? sel.year : all[0];
  el.value = want;
  if (want === sel.year) return false;
  sel.year = want; reload(); return true;
}
const MES1 = ["E", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"], DIAS = ["L", "M", "X", "J", "V", "S", "D"];

const loadSleep = run(async () => {
  const s = await api(`/sleep?year=${sel.year}${userQ()}`); zdata.sleep = s; if (fillYears($("syear"), s.years, loadSleep)) return;
  const own = me.auth !== "local";      // con otro servicio propio delante, el móvil puede mandarlo solo (/internal/watch)
  $("sleepAuto").classList.toggle("hidden", !s.auto && !own);
  $("sleepAuto").textContent = s.auto ? `Tu sueño, tu pulso y tus pasos llegan solos desde el móvil. Último envío: ${when(s.auto)}.`
    : own ? "También pueden llegar solos desde el móvil, y aún no ha llegado nada. En la app Camino a Mordor, pulsa «Dar permiso» y luego «Enviar ahora»." : "";
  const ok = s.nights > 0, p = s.steps; $("sleepDel").classList.toggle("hidden", !s.years.length);
  const has = { sueno: ok, pasos: !!p?.days, corazon: !!(s.heart || s.spo2 || s.stress), entrenos: !!s.workouts, cuerpo: !!(s.weight || s.vo2), subir: true };
  healthPart(has);
  renderHealthExtra(s);
  if (p?.days) {
    $("pKicker").textContent = sel.year === "all" ? "Todos tus pasos" : `Tu ${sel.year} andando`;
    $("pAvg").textContent = nf(p.avg);
    $("pSub").textContent = `${nf(p.total)} pasos y ${nf(p.km)} km en ${pl(p.days, "día", "días")}, desde el ${day(p.since, LONG)}.`;
    tiles("pTiles", [[nf(p.best.steps), `tu récord (${day(p.best.day, LONG)})`], [`${p.pct_10k} %`, "días de 10.000 pasos o más"],
      [pl(p.best_streak, "día", "días"), "tu mejor racha de 10.000"], p.far && [`${nf(p.far.km)} km`, `lo más lejos en un día (${day(p.far.day, LONG)})`],
      p.kcal_avg && [`${nf(p.kcal_avg)} kcal`, "quemadas al día de media"], [pl(p.lazy, "día", "días"), "de menos de 3.000 pasos"]]);
    heat("pHeat", p.calendar, { fmt: (v) => `${nf(v)} pasos`, color: "#1ed760", what: "días andando" });
    $("pHoursCard").classList.toggle("hidden", !p.hours);
    if (p.hours) $("pHours").innerHTML = bars(p.hours, p.hours.map((_, i) => (i % 3 ? "" : String(i))), undefined, (v) => `${nf(v)} pasos`);
    $("pLast").innerHTML = bars(p.last.map((d) => d.steps), p.last.map((d, i) => (i % 5 ? "" : d.day.slice(8))), -1, (v) => `${nf(v)} pasos`);
    $("pLast").querySelectorAll("div").forEach((d, i) => d.classList.toggle("good", p.last[i].steps >= 10000));
    $("pMonthsCard").classList.toggle("hidden", !p.months);
    if (p.months) $("pMonths").innerHTML = bars(p.months, MES1, undefined, (v) => `${nf(v)} pasos`);
    $("pWeek").innerHTML = bars(p.weekdays, DIAS, undefined, (v) => `${nf(v)} pasos`);
  }
  if (!ok) return;
  $("sKicker").textContent = sel.year === "all" ? "Todas tus noches" : `Tu ${sel.year} durmiendo`;
  $("sAvg").textContent = hm(s.avg_min);
  $("sSub").textContent = `${pl(s.nights, "noche", "noches")} apuntadas desde el ${day(s.since, LONG)}. Te acuestas hacia las ${s.bedtime} y te levantas a las ${s.wake}.`;
  tiles("sTiles", [[`${s.good_pct} %`, "noches de 7 horas o más"], [pl(s.best_streak, "noche", "noches"), "tu mejor racha de 7 h o más"],
    [hm(s.longest.min), `la noche más larga (${day(s.longest.day)})`], [hm(s.shortest.min), `la más corta (${day(s.shortest.day)})`],
    s.weekend_diff !== null && [`${s.weekend_diff >= 0 ? "+" : "−"}${hm(Math.abs(s.weekend_diff))}`, "el fin de semana frente a entre semana"],
    [`± ${hm(s.bed_spread)}`, "lo que varía tu hora de acostarte"], s.score && [`${s.score}`, "de puntuación media del reloj"],
    s.naps && [pl(s.naps, "siesta", "siestas"), "apuntadas"]]);
  heat("sHeat", s.calendar, { fmt: hm, color: "#b49bff", what: "noches apuntadas", bestLabel: "la más larga" });
  const st = s.stages; $("sStagesCard").classList.toggle("hidden", !st);
  if (st) {
    const N = { deep: ["Profundo", "#4100f5"], light: ["Ligero", "#7c5cff"], rem: ["REM", "#f573a0"], awake: ["Despierto", "#ffc864"] };
    $("sStages").innerHTML = Object.entries(st).map(([k, v]) => `<i style="flex:${v || 0.001};background:${N[k][1]}" title="${N[k][0]}: ${v} %"></i>`).join("");
    $("sStagesLeg").innerHTML = Object.entries(st).map(([k, v]) => `<li><i style="background:${N[k][1]}"></i>${N[k][0]}: ${v} %</li>`).join("");
  }
  const H = (m) => Math.round(m / 6) / 10, hs = (v) => `${nf(v)} h`;
  $("sLast").innerHTML = bars(s.last.map((n) => H(n.min)), s.last.map((n, i) => (i % 5 ? "" : n.day.slice(8))), -1, hs);
  $("sLast").querySelectorAll("div").forEach((d, i) => d.classList.toggle("good", s.last[i].min >= 420));
  $("sMonthsCard").classList.toggle("hidden", !s.months);
  if (s.months) $("sMonths").innerHTML = bars(s.months.map(H), MES1, undefined, hs);
  $("sWeek").innerHTML = bars(s.weekdays.map(H), DIAS, undefined, hs);
  $("sBed").innerHTML = bars(s.bed_hist, s.bed_hist.map((_, i) => String((18 + i) % 24)), undefined, (v) => pl(v, "noche", "noches"));
});
// Salud va por apartados, como Música: solo se ven los que tienen datos (y siempre «Subir datos»)
let healthSel = "";
function healthPart(has, want = healthSel) {
  const part = has[want] ? want : Object.keys(has).find((k) => has[k]);
  healthSel = want || healthSel;
  $("healthNav").querySelectorAll("button").forEach((b) => { b.classList.toggle("hidden", !has[b.dataset.part]); b.classList.toggle("on", b.dataset.part === part); });
  document.querySelectorAll("#tab-sueno [data-part]:not(button)").forEach((el) => el.classList.toggle("hidden", el.dataset.part !== part));
  $("healthNav").classList.toggle("hidden", Object.values(has).filter(Boolean).length < 2);
}
$("healthNav").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  healthSel = b.dataset.part; const s = zdata.sleep; if (!s) return;
  healthPart({ sueno: s.nights > 0, pasos: !!s.steps?.days, corazon: !!(s.heart || s.spo2 || s.stress), entrenos: !!s.workouts, cuerpo: !!(s.weight || s.vo2), subir: true });
});
const months0 = (list) => list.map((v) => v || 0);
function renderHealthExtra(s) {
  const yr = sel.year === "all" ? "" : ` en ${sel.year}`;
  const h = s.heart, o = s.spo2, st = s.stress;
  if (h || o || st) {
    $("hKicker").textContent = sel.year === "all" ? "Tu corazón, desde el principio" : `Tu corazón en ${sel.year}`;
    const big = h?.rhr ?? h?.avg;
    $("hBig").textContent = big ? `${big} ppm` : o ? `${nf(o.avg)} %` : `${st.avg}`;
    $("hBigSub").textContent = big ? (h.rhr ? "de pulso en reposo" : "de pulso medio") : o ? "de oxígeno en sangre" : "de estrés medio";
    $("hSub").textContent = h?.days ? `Pulso medido ${pl(h.days, "día", "días")}${yr}.` : "";
    tiles("hTiles", [h?.avg && [`${h.avg} ppm`, "pulso medio del día"], h?.max && [`${h.max.bpm} ppm`, `tu pico (${day(h.max.day, LONG)})`],
      h?.low && [`${h.low} ppm`, "el pulso más bajo"], h?.rhr_best && [`${h.rhr_best[1]} ppm`, `tu mejor pulso en reposo (${day(h.rhr_best[0], LONG)})`],
      o && [`${nf(o.avg)} %`, "de oxígeno de media"], o && [`${nf(o.min)} %`, "el oxígeno más bajo"], o && [pl(o.low_days, "día", "días"), "con el oxígeno por debajo del 95 %"],
      st && [`${st.avg}`, "de estrés medio (de 1 a 100)"], st && [day(st.calm), "tu día más tranquilo"]]);
    $("hRhrCard").classList.toggle("hidden", !h?.rhr_months);
    if (h?.rhr_months) $("hRhr").innerHTML = bars(months0(h.rhr_months), MES1, undefined, (v) => `${nf(v)} ppm`);
    $("hStressCard").classList.toggle("hidden", !st?.months);
    if (st?.months) $("hStress").innerHTML = bars(months0(st.months), MES1, undefined, (v) => nf(v));
  }
  const w = s.workouts;
  if (w) {
    $("wKicker").textContent = sel.year === "all" ? "Todos tus entrenos" : `Tu ${sel.year} entrenando`;
    $("wN").textContent = nf(w.n);
    $("wSub").textContent = `${nf(w.hours)} h` + (w.km ? `, ${nf(w.km)} km` : "") + (w.kcal ? ` y ${nf(w.kcal)} kcal` : "") + ".";
    tiles("wTiles", [[nf(w.per_week), "entrenos por semana (las que entrenas)"], [pl(w.best_week, "entreno", "entrenos"), "en tu mejor semana"],
      [hm(w.longest.min), `el más largo: ${w.longest.sport} (${day(w.longest.day, LONG)})`],
      w.far && [`${nf(w.far.km)} km`, `lo más lejos: ${w.far.sport} (${day(w.far.day, LONG)})`], w.max_hr && [`${w.max_hr} ppm`, "tu pulso más alto entrenando"]]);
    heat("wHeat", w.calendar, { fmt: hm, color: "#7cf0b8", what: "días entrenando" });
    $("wSports").innerHTML = meters(w.sports.map((x) => ({ name: x.name, v: x.min, x })), (v) => hm(v),
      (m) => `${pl(m.x.n, "vez", "veces")}${m.x.km ? ` · ${nf(m.x.km)} km` : ""}`);
    $("wMonthsCard").classList.toggle("hidden", !w.months);
    if (w.months) $("wMonths").innerHTML = bars(w.months, MES1, undefined, (v) => pl(v, "entreno", "entrenos"));
    $("wClock").innerHTML = bars(w.clock, w.clock.map((_, i) => (i % 3 ? "" : String(i))), undefined, (v) => pl(v, "entreno", "entrenos"));
    $("wRecent").innerHTML = w.recent.map((r) => `<li><span class="st">${esc(r.sport)}</span><div><b>${hm(r.min)}${r.km ? ` · ${nf(r.km)} km` : ""}${r.kcal ? ` · ${nf(r.kcal)} kcal` : ""}</b>
      <span class="sub">${day(r.day, LONG)}</span></div></li>`).join("");
  }
  const b = s.weight, v = s.vo2;
  if (b || v) {
    $("bKicker").textContent = sel.year === "all" ? "Tu cuerpo, desde el principio" : `Tu cuerpo en ${sel.year}`;
    $("bBig").textContent = b ? `${nf(b.last[1])} kg` : `${v.last}`;
    $("bBigSub").textContent = b ? "en tu último peso" : "de VO2 máx";
    $("bSub").textContent = b ? `${b.change > 0 ? "+" : b.change < 0 ? "−" : ""}${nf(Math.abs(b.change))} kg desde el ${day(b.first[0], LONG)} (${pl(b.n, "pesada", "pesadas")}).` : "";
    tiles("bTiles", [b && [`${nf(b.min)} kg`, "tu peso más bajo"], b && [`${nf(b.max)} kg`, "el más alto"], b?.fat && [`${nf(b.fat)} %`, "de grasa en la última pesada"],
      v && [`${v.last}`, "de VO2 máx ahora"], v && v.last !== v.first && [`${v.last > v.first ? "+" : "−"}${Math.abs(v.last - v.first)}`, "de VO2 máx desde el principio"],
      v && [`${v.best}`, "tu mejor VO2 máx"]]);
    $("bMonthsCard").classList.toggle("hidden", !b?.months);
    if (b?.months) $("bMonths").innerHTML = bars(months0(b.months), MES1, undefined, (x) => `${nf(x)} kg`);
  }
}
// Zona de subir archivos: elegirlos o soltarlos encima, uno detrás de otro
function dropZone(id, path, reload, headers = () => ({})) {
  const box = $(id + "Drop"), file = $(id + "File"), t = $(id + "DropText"), label = t.textContent;
  const send = run(async (list) => {
    const msgs = [];
    try {
      for (const f of list) {
        t.textContent = `Subiendo y leyendo ${f.name}… (una copia grande tarda un minuto)`;
        msgs.push((await api(path, { method: "POST", body: f, headers: { "X-File-Name": encodeURIComponent(f.name), ...headers() } })).message);
      }
    } finally { t.textContent = label; }
    if (msgs.length) { toast(msgs.join(" ")); reload(); }
  });
  file.addEventListener("change", () => { const f = [...file.files]; file.value = ""; send(f); });
  box.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); file.click(); } });
  box.addEventListener("dragover", (e) => { e.preventDefault(); box.classList.add("over"); });
  box.addEventListener("dragleave", () => box.classList.remove("over"));
  box.addEventListener("drop", (e) => { e.preventDefault(); box.classList.remove("over"); send([...e.dataTransfer.files]); });
}
const delBtn = (id, path, ask, reload) => $(id).addEventListener("click", run(async () => {
  if (!confirm(ask)) return;
  toast((await api(path, { method: "DELETE" })).message); reload();
}));
dropZone("sleep", "/sleep/import", () => loadSleep(), () => ({ "X-Zip-Password": encodeURIComponent($("zipPw").value) }));
delBtn("sleepDel", "/sleep", "¿Borrar todas tus noches? Las puedes volver a subir cuando quieras.", () => loadSleep());

// ---- Lugares (solo los tuyos: aquí no hay selector de persona) ----
const country = (cc) => { try { return new Intl.DisplayNames("es", { type: "region" }).of(cc); } catch { return cc; } };
let coast = null, plView = "near";
const loadPlaces = run(async () => {
  const p = await api(`/places?year=${sel.year}`); zdata.places = p; if (fillYears($("lyear"), p.years, loadPlaces)) return;
  $("placesOff").classList.toggle("hidden", p.days > 0); $("placesBody").classList.toggle("hidden", !p.days);
  $("placesDel").classList.toggle("hidden", !p.years.length);
  if (!p.days) return;
  p.country_names = p.countries.map(country);
  $("plKicker").textContent = sel.year === "all" ? "Todo lo que te has movido" : `Tu ${sel.year} en movimiento`;
  $("plKm").textContent = nf(p.km);
  $("plSub").textContent = `${pl(p.cities_count, "ciudad", "ciudades")} en ${pl(p.countries.length, "país", "países")}.` + (p.km_ground < p.km ? ` Sin contar aviones, ${nf(p.km_ground)} km.` : "");
  tiles("plTiles", [[nf(p.cities_count), "ciudades y pueblos"], [nf(p.countries.length), p.country_names.slice(0, 4).join(", ") || "países"],
    p.new_cities.length && [nf(p.new_cities.length), `que no habías pisado: ${p.new_cities.slice(0, 3).join(", ")}`],
    p.far && [`${nf(p.far.km)} km`, `lo más lejos de casa: ${p.far.city || "sin ciudad cerca"}, el ${day(p.far.day, LONG)}`],
    p.best && [`${nf(p.best.km)} km`, `tu día con más, el ${day(p.best.day, LONG)}`], [nf(p.cells.length), "casillas de 1 km pisadas"]]);
  heat("plHeat", p.calendar, { fmt: (v) => `${nf(v)} km`, color: "#7cc7ff", what: "días en movimiento", bestLabel: "el que más" });
  $("plCities").innerHTML = meters(p.cities.slice(0, 12).map((c) => ({ name: c.name, v: c.days, c })), (v) => pl(v, "día", "días"), (x) => (x.c.cc === p.countries[0] ? "" : country(x.c.cc)));
  $("plModes").innerHTML = meters(p.modes.map((m) => ({ name: m.mode, v: m.km, m })), (v) => `${nf(v)} km`, (x) => `${pl(x.m.n, "trayecto", "trayectos")} · ${nf(x.m.hours)} h`);
  $("plMonthsCard").classList.toggle("hidden", !p.months);
  if (p.months) $("plMonths").innerHTML = bars(p.months, MES1, undefined, (v) => `${nf(v)} km`);
  $("plSpots").innerHTML = p.places.map((s, i) => `<li><div><b>${esc(s.name || `Sitio en ${s.city || "el campo"}`)}</b><span class="sub">${pl(s.n, "visita", "visitas")} · ${nf(s.hours)} h${s.name && s.city ? ` · ${esc(s.city)}` : ""}</span></div>
    <a class="btn small" target="_blank" rel="noopener noreferrer" href="https://www.openstreetmap.org/?mlat=${s.lat}&mlon=${s.lon}#map=17/${s.lat}/${s.lon}">Ver</a>
    <button class="btn small" data-spot="${i}">${s.name ? "Cambiar" : "Nombrar"}</button></li>`).join("");
  coast ||= await fetch("mapa.json").then((r) => r.json()).then(({ transform: { scale: [sx, sy], translate: [tx, ty] }, arcs }) =>
    arcs.map((a) => { let x = 0, y = 0; return a.map(([dx, dy]) => [(x += dx) * sx + tx, (y += dy) * sy + ty]); }));
  drawMap();
});
// Fronteras y costas (Natural Earth) con tus casillas encima. Se dibuja aquí: ningún servidor de mapas ve dónde has estado.
function drawMap() {
  const p = zdata.places, box = $("plMap"), W = box.clientWidth; if (!p?.cells || !coast || !W) return;
  const H = Math.round(Math.min(W * 0.75, 560)), near = plView === "near" && p.home;
  let la0, la1, lo0, lo1;
  if (near) [la0, la1, lo0, lo1] = [p.home[0] - 0.6, p.home[0] + 0.6, p.home[1] - 0.6, p.home[1] + 0.6];
  else { la0 = lo0 = 1e9; la1 = lo1 = -1e9; for (const [a, o] of p.cells) { la0 = Math.min(la0, a); la1 = Math.max(la1, a); lo0 = Math.min(lo0, o); lo1 = Math.max(lo1, o); } }
  const cla = (la0 + la1) / 2, clo = (lo0 + lo1) / 2, f = Math.max(0.2, Math.cos((cla * Math.PI) / 180));
  const k = Math.min(W / (Math.max(lo1 - lo0, 0.3) * f), H / Math.max(la1 - la0, 0.3)) * (near ? 1 : 0.86);   // píxeles por grado
  const X = (o) => +(W / 2 + (o - clo) * f * k).toFixed(1), Y = (a) => +(H / 2 - (a - cla) * k).toFixed(1);
  const inside = (o, a) => X(o) > -W && X(o) < 2 * W && Y(a) > -H && Y(a) < 2 * H;
  const lines = coast.filter((a) => a.some(([o, l]) => inside(o, l))).map((a) => "M" + a.map(([o, l]) => `${X(o)} ${Y(l)}`).join("L")).join("");
  const ns = p.cells.map((c) => c[2]).sort((a, b) => a - b), q = [0.6, 0.9].map((x) => ns[Math.floor(x * (ns.length - 1))]);
  const dots = ["", "", ""];
  for (const [a, o, n] of p.cells) if (inside(o, a)) dots[q.filter((x) => n > x).length] += `M${X(o)} ${Y(a)}h0`;
  const r = Math.max(3.5, Math.min(12, k * 0.01)), used = [], fs = W < 500 ? 12 : 13;
  const labels = p.cities.map((c) => {                       // las ciudades con más días; se salta la que pisaría a otra
    const x = X(c.lon), y = Y(c.lat) - r - 5, w = c.name.length * fs * 0.32 + 5;
    if (used.length >= 14 || x - w < 2 || x + w > W - 2 || y < fs || y > H - 4 || used.some(([ux, uy, uw]) => Math.abs(ux - x) < uw + w && Math.abs(uy - y) < fs + 3)) return "";
    used.push([x, y, w]); return `<text x="${x}" y="${y}">${esc(c.name)}</text>`;
  }).join("");
  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" aria-hidden="true"><path class="ln" d="${lines}"/>
    ${dots.map((d, i) => `<path class="d${i}" stroke-width="${r.toFixed(1)}" d="${d}"/>`).join("")}<g font-size="${fs}">${labels}</g></svg>`;
}
$("plView").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; plView = b.dataset.s; segOn($("plView"), plView); drawMap(); });
new ResizeObserver(() => { if ($("plMap").firstChild?.getAttribute?.("width") !== String($("plMap").clientWidth)) drawMap(); }).observe($("plMap"));
$("plSpots").addEventListener("click", run(async (e) => {
  const b = e.target.closest("[data-spot]"); if (!b) return;
  const s = zdata.places.places[b.dataset.spot], name = prompt("¿Cómo se llama este sitio? (vacío: quitar el nombre)", s.name || "");
  if (name === null) return;
  toast((await api("/places/name", { method: "POST", json: { lat: s.lat, lon: s.lon, name } })).message); loadPlaces();
}));
$("lyear").addEventListener("change", (e) => { sel.year = e.target.value; loadPlaces(); });
dropZone("places", "/places/import", () => loadPlaces());
delBtn("placesDel", "/places", "¿Borrar todos tus lugares? Los puedes volver a subir cuando quieras; los nombres que has puesto se pierden.", () => loadPlaces());

// ---- PC (horas por programa) ----
const loadPc = run(async () => {
  const c = await api(`/pc?year=${sel.year}`); zdata.pc = c; if (fillYears($("cyear"), c.years, loadPc)) return;
  $("pcOff").classList.toggle("hidden", c.days > 0); $("pcBody").classList.toggle("hidden", !c.days);
  $("pcDel").classList.toggle("hidden", !c.years.length);
  if (!c.days) return;
  $("cKicker").textContent = sel.year === "all" ? "Todo tu tiempo delante del PC" : `Tu ${sel.year} delante del PC`;
  $("cHours").textContent = nf(Math.round(c.minutes / 60));
  $("cSub").textContent = `${c.apps[0] ? `Con ${c.apps[0].name} a la cabeza. ` : ""}${pl(c.days, "día", "días")} con datos, desde el ${day(c.since, LONG)}.`;
  tiles("cTiles", [[hm(c.avg_min), "al día, de media"], [nf(c.apps_count), "programas distintos"], [hm(c.best.min), `tu día más largo, el ${day(c.best.day, LONG)}`]]);
  $("cApps").innerHTML = meters(c.apps.map((a) => ({ name: a.name, v: a.min, a })), hm, (x) => pl(x.a.days, "día", "días"));
  heat("cHeat", c.calendar, { fmt: hm, color: "#c7a6ff", what: "días con el PC", bestLabel: "el más largo" });
  const h = (v) => `${nf(v)} h`;
  $("cHoursBars").innerHTML = bars(c.hours, c.hours.map((_, i) => (i % 6 ? "" : String(i))), undefined, h);
  $("cWeek").innerHTML = bars(c.weekdays, DIAS, undefined, (v) => `${h(v)} de media`);
  $("cMonthsCard").classList.toggle("hidden", !c.months);
  if (c.months) $("cMonths").innerHTML = bars(c.months, MES1, undefined, h);
});
$("cyear").addEventListener("change", (e) => { sel.year = e.target.value; loadPc(); });
dropZone("pc", "/pc/import", () => loadPc());
delBtn("pcDel", "/pc", "¿Borrar tus horas de PC? Las puedes volver a subir cuando quieras.", () => loadPc());

// ---- YouTube (qué abriste, no cuánto viste) ----
const vids = (v) => pl(v, "vídeo", "vídeos");
const ytLink = (id) => `href="https://www.youtube.com/watch?v=${encodeURIComponent(id)}" target="_blank" rel="noopener noreferrer"`;
const loadYt = run(async () => {
  const y = await api(`/youtube?year=${sel.year}`); zdata.youtube = y; if (fillYears($("yyear"), y.years, loadYt)) return;
  $("ytOff").classList.toggle("hidden", y.days > 0); $("ytBody").classList.toggle("hidden", !y.days);
  $("ytDel").classList.toggle("hidden", !y.years.length);
  if (!y.days) return;
  const top = y.channels[0];
  $("yKicker").textContent = sel.year === "all" ? "Todo lo que has abierto en YouTube" : `Tu ${sel.year} en YouTube`;
  $("yViews").textContent = nf(y.views); $("yUnit").textContent = y.views === 1 ? "vídeo" : "vídeos";
  $("ySub").textContent = `${top ? `Con ${top.name} a la cabeza. ` : ""}Del ${day(y.since, LONG)} al ${day(y.until, LONG)}.`;
  tiles("yTiles", [[nf(y.channels_count), "canales distintos"], [nf(y.per_day), "vídeos cada día que entras"], [pl(y.best_streak, "día", "días"), "tu racha más larga"],
    [vids(y.best.n), `tu día con más, el ${day(y.best.day, LONG)}`], [`${y.night_pct} %`, "de madrugada, entre las 0 y las 6"]]);
  $("yChannels").innerHTML = meters(y.channels.map((c) => ({ name: c.name, v: c.days, c })), (v) => pl(v, "día", "días"), (x) => vids(x.c.n));
  heat("yHeat", y.calendar, { fmt: vids, color: "#ff8080", what: "días con vídeos", bestLabel: "el que más" });
  $("yHours").innerHTML = bars(y.hours, y.hours.map((_, i) => (i % 6 ? "" : String(i))), undefined, vids);
  $("yWeek").innerHTML = bars(y.weekdays, DIAS, undefined, vids);
  $("yMonthsCard").classList.toggle("hidden", !y.months);
  if (y.months) $("yMonths").innerHTML = bars(y.months, MES1, undefined, vids);
  $("yRepCard").classList.toggle("hidden", !y.repeats.length);
  $("yRepeats").innerHTML = y.repeats.map((v) => `<li><div><b>${esc(v.title)}</b><span class="sub">${esc(v.channel)}</span></div><span class="n">${pl(v.n, "vez", "veces")}</span>
    <a class="btn small" ${ytLink(v.vid)}>Ver</a></li>`).join("");
});
$("yyear").addEventListener("change", (e) => { sel.year = e.target.value; loadYt(); });
dropZone("yt", "/youtube/import", () => loadYt());
delBtn("ytDel", "/youtube", "¿Borrar tu historial de YouTube de aquí? El de Google no se toca y lo puedes volver a subir.", () => loadYt());

// ---- Tu día entero ----
let dayAt = iso(new Date()), dayCal = "", dayView = null;
const KIND = { sueno: "🌙", musica: "🎧", juegos: "🎮", lugares: "📍", entreno: "🏃", pc: "⌨️", youtube: "▶️", taller: "🛠️", fotos: "📷" };
const shift = (d, fn) => { const x = new Date(d + "T12:00"); fn(x); return iso(x); };
function openDay(d) { dayAt = d; show("dia"); scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }); }
function dayRow(i) {
  const open = i.list?.length || i.photos;
  const list = (i.list || []).map((x) => `<li><time>${x.t}</time><span><b>${x.yt ? `<a ${ytLink(x.yt)}>${esc(x.b)}</a>` : esc(x.b)}</b>${x.s ? `<span class="sub">${esc(x.s)}</span>` : ""}</span></li>`).join("");
  const pics = (i.photos || []).map((p, n) => `<button class="ph${n > 11 ? " hidden" : ""}" data-photo="${esc(p.id)}" aria-label="${p.video ? "Vídeo" : "Foto"} de las ${p.t}"><img loading="lazy" alt="" src="api/photo/${esc(p.id)}">${p.video ? "<i>▶</i>" : ""}</button>`).join("");
  const arts = i.kind === "juegos" ? img(i.art[0], i.art[1], "pimg") : i.art ? `<span class="arts">${i.art.map(([k, id]) => img(k, id)).join("")}</span>` : "";
  return `<li data-kind="${i.kind}"><span class="ico" aria-hidden="true">${KIND[i.kind]}</span><div>
    ${i.t ? `<time>${i.t}${i.t2 && i.t2 !== i.t ? ` a ${i.t2}` : ""}</time>` : ""}<b>${esc(i.title)}</b>${i.sub ? `<span class="sub">${esc(i.sub)}</span>` : ""}${arts}
    ${pics ? `<div class="phs">${pics}</div>${i.photos.length > 12 ? `<button class="btn small" data-allph>Ver las ${i.photos.length}</button>` : ""}` : ""}
    ${list && open ? `<details><summary>▸ Ver ${i.list.length === 1 ? "cuál" : `los detalles (${nf(i.list.length)})`}</summary><ul class="tl2">${list}</ul></details>` : ""}</div></li>`;
}
const drawLine = (items) => { $("dLine").innerHTML = items.map(dayRow).join("") || "<li class='none muted'>No hay nada con hora ese día.</li>"; };
const loadDay = run(async () => {
  const at = dayAt, today = iso(new Date()), d = await api(`/day?date=${at}`);
  if (at !== dayAt) return;                                        // ya se ha elegido otro día
  dayView = d; history.replaceState(null, "", `#dia=${at}`);
  $("dDate").value = at; $("dDate").max = today; $("dNext").disabled = at >= today;
  const y = +today.slice(0, 4) - +at.slice(0, 4), same = at.slice(5) === today.slice(5);
  $("dKicker").textContent = at === today ? "Hoy" : same && y > 0 ? `Hoy hace ${pl(y, "año", "años")}` : at === shift(today, (x) => x.setDate(x.getDate() - 1)) ? "Ayer" : "Ese día";
  $("dBig").textContent = day(at, { weekday: "long", ...LONG });
  const empty = !d.items.length && !d.allday.length && !d.tiles.length;
  $("dSub").textContent = empty ? "De este día no hay nada guardado. Lo de hoy va llegando a lo largo del día; de los días antiguos sale lo que hayas subido." : "";
  $("dOthers").innerHTML = d.others.length ? `<span>Este mismo día en</span>${d.others.map((o) => `<button class="btn light" data-day="${o}">${o.slice(0, 4)}</button>`).join("")}` : "";
  tiles("dTiles", d.tiles);
  $("dAllCard").classList.toggle("hidden", !d.allday.length); $("dAll").innerHTML = d.allday.map(dayRow).join("");
  drawLine(d.items);
  loadDayCal(dayCal || at.slice(0, 4));
  $("dPhotoMsg").classList.add("hidden");
  if (!d.photos) return;
  const say = (t) => { $("dPhotoMsg").textContent = t; $("dPhotoMsg").classList.toggle("hidden", !t); };
  say("Buscando tus fotos de ese día…");
  try {
    const p = await api(`/day/photos?date=${at}`); if (dayView !== d) return;
    drawLine([...d.items, ...p.items].sort((a, b) => a.at - b.at));
    if (empty && p.items.length) $("dSub").textContent = "";
    say(p.more ? "Hay más fotos: aquí salen las 250 primeras del día." : "");
  } catch (e) { if (dayView === d) say(e.message); }
});
const loadDayCal = run(async (y) => {
  const c = await api(`/day/calendar?year=${y}`), all = [...new Set([String(new Date().getFullYear()), y, ...c.years])].sort().reverse();
  dayCal = y; $("dyear").innerHTML = all.map((v) => `<option>${v}</option>`).join(""); $("dyear").value = y;
  heat("dHeat", c.calendar, { fmt: (v) => pl(v, "zona", "zonas"), color: "#ff9ecb", what: "días con algo", year: y, bestLabel: "el más completo" });
  $("dHeat").querySelector(`[data-d="${dayAt}"]`)?.classList.add("sel");
});
$("dyear").addEventListener("change", (e) => loadDayCal(e.target.value));
$("dDate").addEventListener("change", (e) => { if (e.target.value) { dayAt = e.target.value; dayCal = ""; loadDay(); } });
$("dPrev").addEventListener("click", () => { dayAt = shift(dayAt, (x) => x.setDate(x.getDate() - 1)); loadDay(); });
$("dNext").addEventListener("click", () => { dayAt = shift(dayAt, (x) => x.setDate(x.getDate() + 1)); loadDay(); });
$("dYear").addEventListener("click", () => { dayAt = shift(iso(new Date()), (x) => { const m = x.getMonth(); x.setFullYear(x.getFullYear() - 1); if (x.getMonth() !== m) x.setDate(0); }); dayCal = ""; loadDay(); });
document.addEventListener("click", (e) => {
  const d = e.target.closest("[data-day]"); if (d) return openDay(d.dataset.day);
  const a = e.target.closest("[data-allph]"); if (a) { a.previousElementSibling.querySelectorAll(".hidden").forEach((x) => x.classList.remove("hidden")); return a.remove(); }
  const p = e.target.closest("[data-photo]"); if (!p) return;
  $("photoBig").src = `api/photo/${p.dataset.photo}?big=1`; $("photoBig").alt = p.getAttribute("aria-label"); $("photoDialog").showModal();
});
$("photoClose").addEventListener("click", () => $("photoDialog").close());
$("photoDialog").addEventListener("click", (e) => { if (e.target === $("photoDialog")) $("photoDialog").close(); });
addEventListener("hashchange", () => { const m = location.hash.match(/^#dia=(\d{4}-\d\d-\d\d)$/); if (m && m[1] !== dayView?.day) openDay(m[1]); });
$("memTime").innerHTML = $("nTime").innerHTML;
$("memSave").addEventListener("click", run(async () => toast((await api("/day/notice", { method: "POST", json: { enabled: $("memOn").checked, time: $("memTime").value } })).message)));

const STATE = { hecho: "Hechos", fallido: "Fallidos", cancelado: "Cancelados", pendiente: "Pendientes", en_marcha: "En marcha" };
const loadTasks = run(async () => {
  const t = await api(`/tasks?year=${sel.year}`); zdata.tasks = t; if (fillYears($("tyear"), t.years, loadTasks)) return;
  $("tasksOff").classList.toggle("hidden", t.total > 0); $("tasksBody").classList.toggle("hidden", !t.total);
  $("tasksErr").textContent = t.error ? `Última lectura con error: ${t.error}` : t.last_read ? `Última lectura: ${when(t.last_read)}` : "";
  if (!t.total) return;
  $("tKicker").textContent = sel.year === "all" ? "Todo lo que le has pedido al taller" : `Tu ${sel.year} en el taller`;
  $("tTotal").textContent = nf(t.total);
  $("tSub").textContent = `${nf(t.work_hours)} h trabajando por ti` + (t.pc_hours ? ` y ${nf(t.pc_hours)} h con el PC encendido (${pl(t.pc_days, "día", "días")}).` : ".");
  tiles("tTiles", [[`${t.ok_pct} %`, "salen bien a la primera"], t.avg_min !== null && [hm(t.avg_min), "tarda de media un encargo"],
    t.longest && [hm(t.longest.min), `el más largo: «${t.longest.text.slice(0, 60)}»`], [pl(t.busiest.n, "encargo", "encargos"), `el ${day(t.busiest.day, LONG)}, tu día con más`],
    ...Object.entries(t.dests).map(([d, n]) => [nf(n), `al ${d === "pc" ? "PC" : d}`])]);
  heat("tHeat", t.calendar, { fmt: (v) => pl(v, "encargo", "encargos"), color: "var(--orange)", what: "días con encargos", bestLabel: "el que más" });
  $("tKinds").innerHTML = meters(t.kinds.map(([name, v]) => ({ name, v })), (v) => nf(v));
  $("tStates").innerHTML = meters(Object.entries(t.states).map(([k, v]) => ({ name: STATE[k] || k, v })), (v) => nf(v));
  $("tMonthsCard").classList.toggle("hidden", !t.months);
  if (t.months) $("tMonths").innerHTML = bars(t.months, MES1, undefined, (v) => pl(v, "encargo", "encargos"));
  $("tHours").innerHTML = bars(t.hours, t.hours.map((_, i) => (i % 6 ? "" : String(i))), undefined, (v) => pl(v, "encargo", "encargos"));
  $("tPcCard").classList.toggle("hidden", !t.pc_months);
  if (t.pc_months) $("tPc").innerHTML = bars(t.pc_months, MES1, undefined, (v) => `${nf(v)} h`);
  $("tRecent").innerHTML = t.recent.map((r) => `<li><span class="st st-${esc(r.state)}">${esc(STATE[r.state]?.replace(/s$/, "") || r.state)}</span>
    <div><b>${esc(r.text)}</b><span class="sub">${esc(r.kind)} · ${r.dest === "pc" ? "PC" : esc(r.dest)} · ${when(r.day)}</span></div></li>`).join("");
});
$("tyear").addEventListener("change", (e) => { sel.year = e.target.value; loadTasks(); });
$("syear").addEventListener("change", (e) => { sel.year = e.target.value; loadSleep(); });

let srvDays = "7";
const loadServer = run(async () => {
  const v = await api(`/server?days=${srvDays}`); zdata.server = v;
  $("srvOff").classList.toggle("hidden", v.samples > 0); $("srvBody").classList.toggle("hidden", !v.samples);
  $("srvErr").textContent = v.error ? `Última lectura con error: ${v.error}` : "";
  if (!v.samples) return;
  const per = { 1: "las últimas 24 horas", 7: "los últimos 7 días", 30: "los últimos 30 días", 365: "el último año" }[srvDays];
  $("vKicker").textContent = `Tu servidor en ${per}`;
  $("vMem").textContent = `${nf(v.mem_avg_pct)} %`;
  $("vSub").textContent = `De ${gb(v.mem_total)}. Ahora usa ${gb(v.mem_now)}. ${pl(v.samples, "lectura", "lecturas")}, una cada 5 minutos.`;
  const up = v.uptime ? (v.uptime >= 86400 ? pl(Math.floor(v.uptime / 86400), "día", "días") : hm(v.uptime / 60)) : null;
  tiles("vTiles", [[`${nf(v.mem_max_pct)} %`, `pico de RAM (${when(v.mem_peak_at)})`], v.cpu_avg !== null && [`${nf(v.cpu_avg)} %`, `CPU de media (pico ${nf(v.cpu_max)} %)`],
    v.temp_max !== null && [`${nf(Math.round(v.temp_max))} °C`, `la temperatura más alta (ahora ${nf(Math.round(v.temp_now || 0))} °C)`],
    up && [up, "encendido sin reiniciar"], v.swap_now !== null && [gb(v.swap_now), "de swap en uso"], v.load_now !== null && [nf(v.load_now), "de carga ahora (1 min)"]]);
  heat("vHeat", v.calendar, { fmt: (x) => `${nf(x)} % de RAM`, color: "var(--mint)", what: "días con lecturas", year: "all", bestLabel: "el más cargado" });
  $("vSeries").innerHTML = bars(v.series.map((p) => p.mem || 0), v.series.map((p, i) => (i % Math.ceil(v.series.length / 6) ? "" : p.t.split(" ")[srvDays === "1" ? 1 : 0])), undefined, (x) => `${nf(x)} %`);
  $("vSeries").querySelectorAll("div").forEach((d, i) => (d.title = `${v.series[i].t}: ${nf(v.series[i].mem)} % (pico ${nf(v.series[i].mem_max)} %), CPU ${nf(v.series[i].cpu)} %`));
  $("vSeriesNote").textContent = "Cada barra es la media de un tramo; pasa el dedo o el ratón por encima para ver el pico.";
  $("vHours").innerHTML = bars(v.hours, v.hours.map((_, i) => (i % 6 ? "" : String(i))), undefined, (x) => `${nf(x)} %`);
  $("vCts").innerHTML = meters(v.containers.map((c) => ({ name: c.name, v: c.avg, c })), gb, (x) => `pico ${gb(x.c.max)} · CPU ${nf(x.c.cpu)} %${x.c.up_pct < 95 ? ` · encendido el ${x.c.up_pct} % del tiempo` : ""}`);
  $("vProcs").innerHTML = meters(v.processes.map((p) => ({ name: p.name, v: p.avg, p })), gb, (x) => `pico ${gb(x.p.max)}`);
  $("vNow").innerHTML = meters(v.now.processes.map((p) => ({ name: p.name, v: p.mem })), gb);
  $("vDisks").innerHTML = v.disks.map((d) => { const pc = Math.round((100 * d.used) / d.total);
    return `<div class="meter"><div class="mt"><b>${esc(d.label)}</b><span>${gb(d.used)} de ${gb(d.total)}</span></div><i class="${pc >= 90 ? "warn" : ""}"><u style="width:${pc}%"></u></i>
      <span class="sub">${pc} % lleno · ${d.change >= 0 ? "+" : "−"}${gb(Math.abs(d.change))} en ${per}</span></div>`; }).join("");
});
$("srvDays").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; srvDays = b.dataset.s; segOn($("srvDays"), srvDays); loadServer(); });

document.addEventListener("click", run(async (e) => {
  const b = e.target.closest("[data-story]"); if (!b) return;
  const k = b.dataset.story, who = ["places", "pc", "youtube"].includes(k) ? me.user : sel.user || me.user;
  if (k === "games") zdata.games = await api(`/steam?year=${sel.year}${userQ()}`);
  window.Stories.openZone(k, zdata[k], k === "server" ? srvDays : sel.year, who);
}));

// ---- Arranque ----
async function refreshMe() {
  me = await api("/me");
  $("who").textContent = me.user + (me.admin ? " · admin" : "");
  $("logoutBtn").classList.toggle("hidden", me.auth !== "local");
  $("pollMin").textContent = me.poll_minutes;
  $("adminTab").classList.toggle("hidden", !me.admin);
  $("tallerTab").classList.toggle("hidden", !me.zones?.tasks);
  $("servidorTab").classList.toggle("hidden", !me.zones?.server);
  const years = [...new Set([String(new Date().getFullYear()), ...me.years])].sort().reverse();
  $("year").innerHTML = years.map((y) => `<option value="${y}">${y}</option>`).join("") + `<option value="all">Todo</option>`;
  $("year").value = sel.year;
  $("userBox").classList.toggle("hidden", !me.admin);
  $("userSel").innerHTML = `<option value="">Yo (${esc(me.user)})</option>` +
    me.users.filter((u) => u !== me.user).map((u) => `<option value="${esc(u)}">${esc(u)}</option>`).join("");
  $("userSel").value = sel.user;
  renderNotice(me.notice);
  const m = me.memory; $("memCard").classList.toggle("hidden", !m.available); $("memNoBot").classList.toggle("hidden", m.linked);
  $("memOn").checked = m.enabled; $("memTime").value = m.time;
}
run(async () => {
  await refreshMe();
  const want = location.hash.match(/^#dia(?:=(\d{4}-\d\d-\d\d))?$/);       // el enlace del aviso «hoy hace un año»
  if (want) { dayAt = want[1] || dayAt; return show("dia"); }
  const at = location.hash.slice(1);       // enlaces a una sección: #youtube, #sueno…
  if (at !== "fuentes" && document.querySelector(`[data-tab="${CSS.escape(at)}"]:not(.hidden)`)) return show(at);
  const back = new URLSearchParams(location.search).get("spotify");
  if (back || location.hash === "#fuentes") {
    history.replaceState(null, "", location.pathname);
    show("fuentes");
    if (back) toast({ ok: "¡Spotify conectado! En un momento aparecen tus últimas canciones.", cancelado: "Has cancelado la conexión con Spotify.",
      caducado: "El enlace de Spotify caducó o era de otra sesión. Vuelve a pulsar «Conectar Spotify».",
      error: "Spotify no ha aceptado la conexión. Si sigue, pide al admin que te añada en su app de Spotify." }[back] || "", back !== "ok");
  } else if (me.admin && !me.jellyfin_ready && !me.spotify.ready && !me.years.length) {
    $("welcome").classList.remove("hidden"); show("admin");       // primera vez: a configurar
  } else loadWrap();
})();
}

// ---- Fondo animado ----
(function background() {
  const c = typeof document !== "undefined" && document.getElementById("bg");
  if (!c || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const ctx = c.getContext("2d");
  let w, h, nodes, mouse = { x: -999, y: -999 };
  const dpr = Math.min(2, devicePixelRatio || 1);
  function resize() {
    w = c.width = innerWidth * dpr; h = c.height = innerHeight * dpr;
    const n = Math.min(70, Math.floor((innerWidth * innerHeight) / 18000));
    nodes = Array.from({ length: n }, () => ({ x: Math.random() * w, y: Math.random() * h, vx: (Math.random() - .5) * .3 * dpr, vy: (Math.random() - .5) * .3 * dpr }));
  }
  resize();
  addEventListener("resize", resize);
  addEventListener("pointermove", (e) => { mouse = { x: e.clientX * dpr, y: e.clientY * dpr }; });
  (function draw() {
    if (!document.hidden) {
      ctx.clearRect(0, 0, w, h);
      const max = 140 * dpr;
      for (const a of nodes) {
        a.x += a.vx; a.y += a.vy;
        if (a.x < 0 || a.x > w) a.vx *= -1;
        if (a.y < 0 || a.y > h) a.vy *= -1;
      }
      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j], d = Math.hypot(a.x - b.x, a.y - b.y);
          if (d < max) { ctx.strokeStyle = `rgba(124,92,255,${(1 - d / max) * 0.35})`; ctx.lineWidth = dpr; ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke(); }
        }
        const dm = Math.hypot(a.x - mouse.x, a.y - mouse.y);
        if (dm < max * 1.4) { ctx.strokeStyle = `rgba(34,211,238,${(1 - dm / (max * 1.4)) * 0.5})`; ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(mouse.x, mouse.y); ctx.stroke(); }
        ctx.fillStyle = "rgba(199,210,254,.7)"; ctx.beginPath(); ctx.arc(a.x, a.y, 1.6 * dpr, 0, 6.283); ctx.fill();
      }
    }
    requestAnimationFrame(draw);
  })();
})();
