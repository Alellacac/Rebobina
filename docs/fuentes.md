# Rebobina · de dónde salen los datos y cómo se comprueba

Resumen anual de cada usuario con lo que escucha en **Jellyfin** (desde cualquier app: web, Amcfy, Finamp…), en
**Spotify** y en apps **sin conexión**. Datos en `./data/rebobina.db` (la carpeta que montas en `/data`).

Leyenda: ✅ probado aquí con un Jellyfin 12.4.0 real (imagen `jellyfin/jellyfin:latest` del 10-12-2026) ·
📖 leído en el código fuente oficial de Jellyfin (commit `8cee3f0`, 9-12-2026) · ⚠️ sin comprobar (fuente bloqueada o
sin documentación pública).

## 1. Jellyfin: dónde están los registros

| Registro | Qué guarda | Cómo se lee | Notas |
|---|---|---|---|
| **Contador por canción y usuario** (`UserData`) | `PlayCount` y `LastPlayedDate` | `GET /Items?userId=…&IncludeItemTypes=Audio&Recursive=true&Filters=IsPlayed&EnableUserData=true` | ✅ sube **al empezar** la canción (un salto a los 5 s también cuenta). 📖 `SessionManager.OnPlaybackStart`: `data.PlayCount++` |
| **Registro de actividad** (`ActivityLog`) | Una entrada `AudioPlayback` al empezar y otra `AudioPlaybackStopped` al terminar, con fecha exacta, `UserId` e `ItemId` | `GET /System/ActivityLog/Entries?minDate=…&hasUserId=true` (clave de admin) | ✅ inicio y fin al segundo → tiempo real escuchado. 📖 `PlaybackStartLogger`/`PlaybackStopLogger`. Se guarda **30 días** (`ActivityLogRetentionDays`) |
| **Escuchas sin conexión** subidas después | La app llama a `POST /UserPlayedItems/{id}?datePlayed=<fecha real>` | Se ve en el contador | ✅ `PlayCount` +1 por llamada y `LastPlayedDate` = la fecha que manda la app. ✅ **No** deja nada en el registro de actividad. 📖 `BaseItem.MarkPlayed` |
| Log de texto del servidor (`/config/log/log_*.log`) | «User X started playback of …» | Leer el archivo | 📖 existe, pero no se usa: rota y mezcla todo |

**Cómo lo junta la app (cada 10 min, `WRAPPED_POLL_MINUTES`):**
1. Lee el registro de actividad (con 6 h de solape) y saca **una escucha por cada canción que empieza**, aunque se
   salte (lo pidió el dueño). Cada app avisa a su manera (✅ visto en el registro real):
   - «está reproduciendo» + «ha terminado» (Jellyfin Web, Finamp) → hora del inicio y lo que sonó de verdad.
   - **solo «ha terminado»** (Amcfy casi siempre: manda el progreso pero no el inicio, y entonces Jellyfin **ni apunta
     el inicio ni sube el contador**) → hora del final; lo que sonó = el rato desde su aviso anterior (como mucho, la
     canción entera; si no hay aviso anterior, la canción entera).
   - «ha terminado» repetido (llega dos veces) → una sola escucha.
2. Lee los contadores. Lo que ha subido el contador **menos** los inicios del registro en ese rato = escuchas subidas
   sin conexión. Se guardan con la `LastPlayedDate` (si suben varias de la misma canción de golpe, todas con la fecha
   de la última) y con la duración de la canción. Ojo: Jellyfin también cambia la `LastPlayedDate` con cada «ha
   terminado», así que si esa fecha coincide con una escucha del registro no se usa (si no, se juntarían dos).
3. La primera vez lee **todo** el registro (las 30 000 entradas de tu servidor, en páginas de 1000) y lo que haya va
   con su hora; del resto del contador solo se conoce la última fecha → una escucha con esa fecha y las demás «sin
   fecha» (cuentan en «Todo», no en ningún año).

Prueba real (✅, 10-12-2026, Jellyfin 12.4): escucha de 35 s → 1 escucha de 35 s a su hora; salto de 3 s → 1 escucha
de 3 s; 2 escuchas sin conexión del 15-11 → 2 escuchas del 15-11; un cliente que se presenta como «Amcfy Music for
Android» y solo manda progreso + fin → en el registro solo sale «ha terminado», el contador no sube, y la app saca
las 2 escuchas con su hora; releer sin escuchar nada → no cambia.

**Cabecera de autenticación (✅):** Jellyfin 12.4 responde **401** a `X-Emby-Token`. Hay que usar
`Authorization: MediaBrowser Token="<clave>"` (vale también en 10.x). Arreglado en `rebobina-service` y en
`music-upload` (el escaneo automático tras aprobar música fallaba en silencio). Ojo: Rebobina usa `X-Emby-Authorization`
para iniciar sesión, y Jellyfin 12.4 responde 400 a eso (falta «App»): conviene cambiarla a `Authorization`.

## 2. Amcfy (revisado en su manual oficial, `amcfy.com/docs/en`, 10-12-2026)

Lo que dice el manual (📖, páginas «Listening Report», «Supported Servers», «Offline Mode» y «Connect Server»):

| Pregunta | Respuesta del manual |
|---|---|
| ¿Dónde guarda Amcfy lo que escuchas? | En su **Informe** («Listening Report»), y *«solo en tu dispositivo; no se sube a ningún servidor»*. |
| ¿Se puede exportar el Informe? | **No**: *«de momento se comparte con capturas; la exportación está prevista»*. |
| ¿Cuenta lo escuchado sin conexión? | Sí, **en su Informe local** (*«se guarda en la base de datos de caché y se sincroniza al volver la red»*). No dice que se lo mande a Jellyfin. |
| ¿Informa al servidor? | La tabla de estadísticas del servidor nombra **Navidrome, Emby, Plex y Subsonic (scrobble)**. **Jellyfin no sale.** En la ficha de Jellyfin no aparece «scrobble» ni «informar de la reproducción»; en la de Navidrome, sí. |
| ¿Cómo se escucha sin red? | Solo canciones **descargadas** antes desde Amcfy («Download»). El «modo sin conexión» solo guarda la lista de canciones, no el audio. |

**Lo que de verdad pasa (✅ prueba del dueño con Amcfy for Android 1.2.12, 10-12-2026):**
- **Con red, Amcfy sí informa a Jellyfin** (aunque el manual no lo diga): sale en «Dispositivos activos» y en
  Panel › Actividad («lexmusic ha terminado de reproducir …», dispositivo «Amcfy Music for Android»).
- Casi siempre deja **solo el «ha terminado»**, a veces también «está reproduciendo», y alguna vez el «terminado» dos
  veces. La app lo cuenta bien en los tres casos (apartado 1).
- **En modo sin conexión no se registra nada**: Amcfy no le pide nada a Jellyfin y no sube esas escuchas después.
  Solo quedan en su Informe, que no se puede exportar. No hay arreglo posible desde el servidor.

No hace falta tocar nada en Jellyfin: el registro de actividad ya guarda lo necesario y ocupa poco (apartado 7).

## 3. Spotify (revisado en developer.spotify.com y support.spotify.com, 10-12-2026)

### 3.1 Conectar la cuenta (en directo)
- Cada persona pulsa **Fuentes › Conectar Spotify**, acepta en Spotify y vuelve a la app. Desde ese momento, cada
  15 min la app pide sus **últimas 50 canciones** (`GET /me/player/recently-played`, permiso `user-read-recently-played`).
  50 canciones son más de 15 min de música, así que no se pierde nada mientras el servidor esté encendido.
- 📖 Esa llamada **no dice cuánto escuchaste** de cada canción ni incluye pódcasts: se apunta la duración de la canción.
  Spotify ya solo la incluye si sonó más de 30 s.
- 📖 Límites del modo «Personal» de Spotify (desde 2026): la app de Spotify la crea el admin (necesita **Premium**) y
  solo pueden usarla él y **5 personas más**, añadidas a mano en Dashboard › User Management. Al resto Spotify le
  responde 403: la app lo explica en Fuentes.
- Configuración (admin, una vez): developer.spotify.com › Dashboard › Create app · Redirect URI
  `${REBOBINA_PUBLIC_URL}/api/spotify/callback` · API «Web API». Client ID y Client Secret se ponen en
  Admin › Ajustes. La clave se queda en el servidor; el navegador
  nunca la ve. El enlace de «Conectar» caduca a los 10 min y solo vale para quien lo pidió.
- ⚠️ No se ha podido probar con una cuenta real (no hay cuenta de Spotify aquí). Está probado con respuestas que imitan
  la documentación oficial; si al conectar algo falla, Fuentes enseña el aviso y el log de `rebobina-service` el motivo.

### 3.1 bis Sin Premium: ListenBrainz (gratis) — revisado el 11-12-2026
Cómo se conecta Spotify **sin que nadie tenga Premium**. Lo revisado en las fuentes oficiales:

| Opción | ¿Gratis y sin Premium? | Problema |
|---|---|---|
| App propia de Spotify (3.1) | ❌ | 📖 developer.spotify.com › Access tiers: *«The app owner needs Spotify Premium»*. Las 5 personas añadidas pueden ser gratuitas. |
| **Last.fm** (conectar Spotify en Ajustes › Aplicaciones) | ❌ para leerlo | 📖 last.fm/api/tos: *«If you wish to access and use the API and Last.fm Data, other than for scrobbling, then you are required to have an active Pro account»* (de pago, desde el 1-12-2026). Además prohíbe guardar una copia permanente (tope de 50 MB) y exige aprobar por escrito las páginas públicas. |
| **ListenBrainz** (MetaBrainz, sin ánimo de lucro) | ✅ | Escuchas **públicas**; servicio con caídas y colas de horas en 2026 (hilo «ListenBrainz current status» de community.metabrainz.org). |
| Libre.fm, multi-scrobbler, Maloja | ❌ | No leen Spotify, o necesitan una app propia de Spotify (→ Premium). |

- 📖 Código de ListenBrainz (`listens_importer/spotify.py`): usa su propia app de Spotify y pide
  `recently-played` (50 canciones) de cada usuario; no comprueba Premium. Su web: Premium solo para **reproducir** en
  ListenBrainz, no para «Record listening history».
- 📖 API: `GET https://api.listenbrainz.org/1/user/<usuario>/listens?max_ts=…&count=1000`, sin clave. Cada escucha trae
  `listened_at`, `track_name`, `artist_name`, `release_name` y en `additional_info`: `music_service` = `spotify.com`,
  `duration_ms` y `spotify_id`. MetaBrainz bloquea los User-Agent genéricos: la app manda el suyo.
- **En la app:** Fuentes › Spotify enseña 3 pasos con botones (abrir ListenBrainz, conectar Spotify, escribir tu
  usuario). Al guardar comprueba que el usuario existe. Cada 15 min lee lo nuevo, de lo más reciente hacia atrás hasta
  lo ya leído, y guarda solo lo que viene de Spotify (lo de Jellyfin ya se lee directo) y de más de 30 s, como
  «Spotify en directo». Si subes el archivo de Spotify, manda el archivo (como en 3.1).
- ✅ Probado contra la API real con un usuario público: 140 escuchas de 3 días en 1,8 s; su historial entero (39 269
  escuchas) en menos de 1 min y ≈1,9 MB; releer → 0 nuevas; usuario inexistente → aviso claro.
- ⚠️ No probado: conectar una cuenta de Spotify gratuita a ListenBrainz (hace falta tu cuenta). Lo escuchado en
  Spotify sin conexión puede no llegar (Spotify solo da las 50 últimas); el archivo de Spotify sí lo trae.

### 3.2 Tu historial completo (archivo)
- 📖 **No hay ninguna API para pedir tus datos**: ninguna app puede pedirlos por ti. Por eso la app abre la página
  (**spotify.com/account/privacy**) y apunta el día que la pediste. Ahí marcas **«Historial de reproducción ampliado»**
  y confirmas el correo. Llega un ZIP (hasta 30 días).
- El ZIP se sube **tal cual** en Fuentes: el navegador lo abre (✅ probado con un ZIP como el de Spotify), coge solo
  `Streaming_History_Audio_*.json` y `StreamingHistory_music_*.json` y descarta vídeo, pódcasts y el PDF.
- Campos (📖 «Understanding your data»): `ts` (fin, UTC), `ms_played`, `master_metadata_track_name`,
  `master_metadata_album_artist_name`, `master_metadata_album_album_name`, `spotify_track_uri`, `offline`… Lo
  escuchado sin conexión en Spotify ya viene dentro.
- **Archivo y directo juntos:** el archivo manda (trae el tiempo real escuchado). Al subirlo se quita lo «en directo»
  del periodo que cubre, y el directo ya no apunta nada anterior al final del archivo. Así no se cuenta nada dos veces.
- **Hasta qué día llega cada fuente:** Fuentes enseña Jellyfin (última lectura), Spotify archivo (del… al…) y Spotify en
  directo (desde…). Si entre el final del archivo y el día en que conectaste hay un hueco, lo avisa.

## 4. Carátulas, fotos y datos

- Carátulas y fotos: primero Jellyfin (✅ `/Items/{álbum}/Images/Primary`, probado con una carátula incrustada en el
  MP3); si la canción no está en Jellyfin, se busca por nombre; si no, Spotify (si alguien lo conectó). Se guardan en
  `./data/art` (≈30 KB cada una, solo las que se ven) y el navegador las guarda 30 días.
  📖 Normas de Spotify: sus imágenes no se recortan ni llevan nada encima, y se dice que son de Spotify.
- Carátulas de juegos: la vertical de la biblioteca de Steam (`library_600x900.jpg`) y, si el juego no tiene, su
  cabecera (`header.jpg`), del CDN público de Steam (`STEAM_CDN`), sin clave. Las pide el servidor (`api/art/g/<appid>`)
  y se guardan en `./data/art` como las demás. ✅ Probado con un Steam simulado (test); ⚠️ la descarga real desde el
  CDN no se ha podido probar desde el entorno de desarrollo (bloqueado); son las direcciones públicas de la
  tienda de Steam.
- **Mapa de días** (como el de GitHub) en cada zona: un bloque por mes, 4 tonos por cuartiles de los días con algo
  (así un día récord no apaga el resto). Con «Todo», los últimos 12 meses. Música: minutos; Juegos: horas; Salud:
  horas de sueño (por el día del despertar), pasos y minutos de entreno; Taller: encargos; Servidor: % de RAM medio de
  cada día con todo lo guardado. Se toca un día para ver su dato. Va también en las historias de cada zona.
- Géneros y décadas: ✅ de las etiquetas de cada canción en Jellyfin (`Genres`, `ProductionYear`). 📖 Spotify quitó los
  géneros de su API en 2026; de Spotify solo sale el año del disco.
- Descubrimientos (canciones y artistas que escuchas por primera vez ese año), racha de días seguidos, canción más
  repetida en un día, tipo de oyente (Fiel, Maratoniano, Búho nocturno, Madrugador, Explorador, Ecléctico o Melómano,
  con el porqué), calendario del año, «hace un año» y ficha de cada canción y artista.
- **Playlist «Tu top de AAAA»** con tus 50 más escuchadas: en Jellyfin ✅ (probado: sale en Playlists del usuario, privada;
  rehacerla borra la anterior) o en Spotify (📖 `POST /me/playlists` + `/playlists/{id}/items`, permiso
  `playlist-modify-private`; ⚠️ sin probar con cuenta real).

### Spotify + Jellyfin: la misma canción suma
Cada fuente escribe distinto lo mismo («Shiver» en Jellyfin, «Shiver - 2019 Remaster» en Spotify; «Daft Punk» y
«Daft Punk, Pharrell Williams»). Lo guardado no se toca: al contar (`Keys` en `rebobina-service`) se agrupa por una
clave normalizada:
- **Canción:** el nombre sin mayúsculas, acentos ni coletillas («- 2019 Remaster», «(feat. …)», «[Radio Edit]»,
  «(Deluxe Edition)»…) más el artista principal. Los «Remix» siguen siendo canciones aparte.
- **Artista principal:** «A, B» / «A feat. B» / «A; B» cuentan como A solo si A también aparece suelto en tus
  escuchas; así «Earth, Wind & Fire» sigue entero.
- **Álbum:** nombre normalizado + artista principal, salvo «Various Artists» (recopilatorios: solo el nombre).
- Se enseña la variante con carátula de Jellyfin y, si empatan, el nombre más limpio. La carátula de un álbum es la
  de su canción más escuchada con imagen. Un artista sin foto usa la carátula de uno de sus discos.
- «Ver todos» (hasta 500, con buscador) y la ficha de álbum usan las mismas claves. ✅ 100 000 escuchas: ≈1,3 s.

## 5. Cómo se exporta y se hacen historias

- **Historias** («Ver tus historias» en cada zona): hasta 17 de 1080×1920 al estilo de Rebobina: colores planos, letra
  Archivo, formas que giran, carátulas reales (también las de tus juegos) y tu año día a día. Se ven animadas; se toca a los lados para cambiar y se mantiene para
  pausar. «Compartir esta», «Todas (PNG)» y **«🎬 Vídeo»** (todas seguidas, 3,5 s cada una; MP4 si el navegador sabe
  —Safari, Chrome nuevo— o WebM). En el móvil se abre el menú de compartir (Instagram, WhatsApp…).
- **Para Rebobina**: Fuentes › «Descargar mis escuchas (.json)» → formato de historial ampliado de Spotify. En
  Rebobina: tarjeta **amcfy › Subir un archivo**.

## 6. Aviso anual

Opcional: solo si `NOTIFY_URL` apunta a un servicio de avisos compatible (`/internal/prefs`, `/internal/scheduled` y
`/internal/notify` con la cabecera `X-Internal-Token`). Sin él, la tarjeta del aviso no sale. En diciembre resume el
año en curso; en otro mes, el anterior. Una vez al año.

## 7. Espacio y logs

- Cada escucha son 6 enteros; el texto de cada canción se guarda una vez. ✅ 100 000 escuchas = 2,5 MB, resumen en 0,5 s.
- Logs: `docker compose logs rebobina` («Jellyfin: N escuchas nuevas» o el error y qué
  hacer). Admin de la app: última lectura, escuchas guardadas y tamaño de la base de datos.
- **Registro de actividad de Jellyfin:** ≈250 bytes por entrada (texto + índice, medido en la base de datos de
  Jellyfin 12.4) → 30 000 entradas son unos **7-8 MB**. Se deja como está. El admin de la app enseña
  cuántas entradas hay y su tamaño aproximado. La app copia cada escucha a su propia base de datos, así que aunque
  Jellyfin borre las antiguas no se pierde nada.
- Si Rebobina va a estar parado más de 30 días, sube «Días de retención del registro de actividad» en
  Jellyfin › Panel › Registro (si no, de ese hueco solo quedan los contadores).

## 8. Sueño, encargos y servidor

### Salud (pestaña Salud, cada uno lo suyo)

Se sube un archivo; Rebobina lo lee aquí y guarda las noches (inicio, fin, fases y puntuación), un valor por día de
cada medida y los entrenos. Una noche que se
solapa más de la mitad con otra ya guardada es la misma: se queda la que trae fases. Lo que dura menos de 3 horas y
empieza entre las 9 y las 20 h cuenta como siesta. La noche es del día en que te despiertas.

- **Mi Fitness (Xiaomi)** (revisado el 12-12-2026 con la documentación de dos proyectos que la leen,
  xiaomi-health-exporter y open-health-sync): account.xiaomi.com › Privacidad › Gestionar tus datos › Mi Fitness ›
  Descargar una copia. Xiaomi manda un correo con un enlace (dura 7 días; puede tardar hasta 15 días laborables) y una
  contraseña; el enlace da un ZIP cifrado con AES (Windows no lo abre solo). Se sube tal cual con la contraseña.
  Dentro van CSV `<fecha>_<cuenta>_MiFitness_<tabla>.csv` con columnas `Key`, `Time` y `Value` (JSON); algunas
  copias meten cada línea entre comillas. Se usan:
  - `sleep`, `watch_night_sleep`, `watch_daytime_sleep`: `bedtime`, `wake_up_time`, `sleep_score` y las fases, ya
    sumadas o en `items` (`start_time`, `end_time`, `state`: 2 profundo, 3 ligero, 4 REM, 5 despierto). El informe
    del día las lleva en `segment_details`.
  - `steps` y `calories`: una fila por minuto con `steps` y `distance` (m) o `calories` (kcal); se suman por día y
    por hora. Cada aparato (columna `Sid`: el reloj, el móvil…) apunta los suyos: **no se suman entre aparatos**, cada
    día se queda con el que más trae (si no, un paseo con el reloj y el móvil cuenta doble). Una fila repetida (mismo
    aparato y minuto) cuenta una vez. El archivo `aggregated` repite los totales y por eso de él solo se toma el sueño.
  - `resting_heart_rate`: `bpm` por día. `heart_rate`/`single_heart_rate`: `bpm` (media, mínimo y máximo del día).
  - `spo2`: `spo2` (%). `weight`: `weight` (kg) y `body_fat_rate` (%). `vo2_max`: `vo2_max`.
  - `stress`: se lee el campo `stress` (1-100). **Supuesto**: ningún documento lo confirma.
  - `sport_record` (otro CSV): una fila por entreno; `Key` es el deporte (`outdoor_running`, `pool_swimming`…) y
    `Value` trae `start_time`, `end_time`, `duration` (s), `distance` (m), `calories`, `avg_hrm` y `max_hrm`.
  La copia solo trae lo que Mi Fitness ya ha subido a la nube. **Probado con copias de prueba con esa forma; aún no
  con una real.**
- **Health Connect (Android)**: la copia exportada (ZIP con una base de datos SQLite). Se busca una tabla con
  `sleep_session` en el nombre y columnas `start_time` y `end_time`, y otra con `sleep_stage` para las fases (tipos
  de Health Connect: 4 ligero, 5 profundo, 6 REM, 1/3/7 despierto). **Sin probar con una copia real.**
- **CSV propio**: columnas `inicio` y `fin` (o `start`/`end`) y, si las tienes, `profundo`, `ligero`, `rem` y
  `despierto` en minutos.
- Un ZIP con contraseña no se puede abrir: descomprímelo y sube los archivos de dentro.

### Lugares (pestaña Lugares, solo los ve su dueño)

Se sube la cronología de Google Maps (JSON o ZIP) y se lee por trozos, así que da igual que pese cientos de MB. Formas
que se entienden (revisadas el 22-12-2026 en el código de Dawarich, que las importa):

- **Android** (`Timeline.json`): `semanticSegments` con `visit`, `activity` y `timelinePath`; coordenadas `"41.6°, -4.7°"`.
- **iPhone** (`location-history.json`): una lista con lo mismo; coordenadas `"geo:41.6,-4.7"` y números entre comillas.
- **Takeout antiguo**: `timelineObjects` con `placeVisit` y `activitySegment` (coordenadas E7). Trae nombres de sitios.

Qué se guarda: visitas (redondeadas a unos 100 m, con casa o trabajo si Google lo dice), trayectos (medio, metros y
duración) y casillas de 0,01° (cerca de 1 km) por día. El recorrido exacto se descarta. Subir otra copia sustituye los
días que trae. Las visitas dentro de otra (`hierarchyLevel` mayor que 0) no cuentan.

- La ciudad es la población más cercana a menos de 30 km, dando ventaja a las grandes: cerca de un límite puede fallar.
- Los kilómetros son los que calcula Google. Un día de ciudad es un día con alguna visita allí (una noche cuenta los dos).
- Ciudad «nueva»: la primera visita de tu copia cae en ese año (el primer año con datos no se cuenta).
- No se consulta nada fuera. Solo si pulsas «Ver» en un sitio se abre OpenStreetMap con sus coordenadas.

**Probado con copias de prueba con esas formas; aún no con una real.**

### PC (pestaña PC, cada uno lo suyo)

ActivityWatch › Raw Data › Export all buckets as JSON (formato revisado el 22-12-2026 en el código de aw-server y
aw-server-rust). Se usan los `currentwindow` (programa y rato) y los `afkstatus`: solo cuenta lo que coincide con
`not-afk` en el mismo equipo. Dos ventanas a la vez no suman doble. Se guardan segundos por día y programa, y por día y
hora; los títulos y las webs se descartan. La pantalla de bloqueo no cuenta. Subir otra copia sustituye los días que trae.
**Probado con copias de prueba con esa forma; aún no con una real.**

### Encargos (REBOBINA_TASKS_URL, REBOBINA_TASKS_TOKEN, REBOBINA_TASKS_USER)

Cada 5 minutos se lee la dirección. El token va en `Authorization: Bearer` y en `X-Internal-Token`. Respuesta:

```json
{"jobs": [{"id": 1, "created": 1765400000, "started": 1765400010, "finished": 1765401800,
           "dest": "pc", "text": "Edita el vídeo de ayer", "state": "hecho"}],
 "pc": {"awake": true}}
```

Fechas en segundos (o milisegundos). `state`: `hecho`, `fallido`, `cancelado`, `pendiente` o `en_marcha`. El tipo
(Vídeo, Presentación, Código…) sale de palabras del texto, o de `kind` si lo mandas. Las horas encendido se cuentan
con `pc.awake` en cada lectura (5 minutos cada una). Los encargos son de `REBOBINA_TASKS_USER` y solo los ve esa persona.

### Servidor (REBOBINA_SERVER_URL, REBOBINA_SERVER_TOKEN)

Cada 5 minutos se lee la dirección (mismo token). Se usa esto de la respuesta (lo que falte se queda vacío):

```json
{"memory": {"total": 17179869184, "used": 8589934592}, "swap": {"used": 0},
 "cpu": {"percent": 12.5, "load": [0.8, 0.7, 0.6]}, "uptime_seconds": 86400, "temps": [{"current": 48}],
 "processes": [{"name": "java", "mem": 2147483648}],
 "containers": [{"name": "jellyfin", "mem_bytes": 1073741824, "cpu_percent": 3.1, "state": "running"}],
 "disks": [{"label": "HDD", "used": 1000000000000, "total": 4000000000000}]}
```

Los procesos con el mismo nombre se suman (los 30 `php-fpm` cuentan como uno). Se guarda un año: el último mes con
todas las lecturas y lo anterior con una por hora. Medias y picos salen de esas lecturas, así que un pico de menos de
5 minutos puede no verse.

## Tu día, YouTube y datos que llegan solos (23-12-2026)

**YouTube** (Google Takeout, `watch-history.json`; solo lo ve su dueño):
- Cada entrada trae `title`, `titleUrl`, `time` y, si el vídeo sigue existiendo, el canal en `subtitles`. **No dice cuánto
  rato se vio**, así que no se calculan horas. Se descartan los anuncios (llevan `details`) y YouTube Music.
- Google escribe «Has visto» delante de cada título en el idioma de la cuenta: se quita lo que repite casi todo el archivo.
- ✅ 100 000 vistas inventadas entran sin duplicarse. ⚠️ Sin comprobar con una exportación real.

**Fotos de Immich en «Tu día»**: `POST /api/search/metadata` por fechas y `GET /api/assets/{id}/thumbnail`. 📖 Según el
cliente oficial `@immich/sdk` 4.0.1. Solo la cronología: ni lo archivado ni la carpeta con candado. Las ve solo
`REBOBINA_IMMICH_USER`; la clave no sale del servidor y aquí no se guarda ninguna foto.

**Sueño, pulso y pasos desde otro programa tuyo**: `POST /internal/watch` con `Authorization: Bearer
${SERVICES_INTERNAL_TOKEN}`. Sin esa variable, la puerta está cerrada. No la publiques en Internet: es para tu red interna.

```json
{"user": "lola",
 "nights": [{"start": 1767222600, "end": 1767251400, "deep": 90, "light": 250, "rem": 100, "awake": 40}],
 "days": {"2026-01-01": {"hr_avg": 68, "hr_min": 47, "hr_max": 138, "rhr": 55, "steps": 8123}}}
```

`start` y `end` en segundos Unix; las fases, en minutos y opcionales. Mandar lo mismo otra vez no duplica, y los pasos de
un día nunca bajan. Hasta 300 noches y 60 días por envío.

## Todo tu año en una sola historia (25-12-2026)

`GET /api/story?year=2026` junta las zonas de quien la pide (de nadie más, ni como admin). No guarda nada nuevo.

- **Con `share=1`** no se leen lugares, sueño, pulso ni pasos, y salen solo cifras de YouTube, el PC y el servidor (ni
  canales, ni programas, ni contenedores). Lo cruzado (el día raro, el mapa de días) también se calcula sin ellos.
- **El mes que más jugaste**: el de más horas de Steam; la canción es la que más veces sonó ese mes.
- **Tu día más raro**: en cada zona, lo normal es la mediana de tus días con algo. Suma, por zona, cuántas veces lo dobló
  ese día (desde vez y media, con tope de 8 veces); en el sueño también cuenta dormir mucho menos. Hacen falta 14 días en la
  zona, y no cuentan hoy ni los días de más de 24 h, que son apuntes atrasados.
- **Cosas que van juntas**: medias de los días que juegas frente al resto (o de las noches con música después de las 0:00).
  Hacen falta 10 días de cada y un 10 % de diferencia. Que vayan juntas no dice que una cause la otra.
- **Hacia Mordor**: tus pasos del año en km (la distancia del reloj o, si no la da, 0,75 m por paso) sobre las etapas del
  «Walking to Mordor Challenge». Empieza de cero cada año.
- **Horas del servidor**: horas con alguna lectura guardada; se guardan 400 días.
