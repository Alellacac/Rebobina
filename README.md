# Rebobina

Tu año en música, en tu casa. Junta lo que escuchas en **Jellyfin**, en **Spotify** (en directo, con tu archivo de
Spotify o gratis a través de **ListenBrainz**) y lo que escuchas **sin conexión**, y te enseña tu resumen: canciones,
artistas, álbumes, géneros, décadas, rachas, tu año día a día e historias 9:16 para compartir (imagen o vídeo).

Y lo mismo para más cosas, cada una con su botón grande en la portada y con sus historias:

- **Música**: lo de arriba.
- **Juegos**: tus horas de Steam por semana y mes, tus juegos y tus récords.
- **Salud**: lo que exporta tu reloj (la copia de Mi Fitness tal cual, Health Connect o un CSV): sueño (horas, a qué
  hora te acuestas, fases, rachas), pasos y pulso en reposo.
- **Tu día**: tocas una fecha y sale ese día entero, hora a hora: sueño, música, juegos, lugares, PC, vídeos y, si
  quieres, tus fotos de [Immich](https://immich.app). Con un aviso opcional de «hoy hace un año». Solo lo ves tú.
- **Todo tu año en una sola historia**: cruza las zonas (qué sonaba el mes que más jugaste, tu día más raro, hasta dónde
  llegarías andando hacia Mordor) y se guarda en vídeo. Hay una versión para compartir, sin lugares ni salud.
- **YouTube**: a qué canales vuelves más, a qué horas, rachas y vídeos que repites, del historial que exporta Google.
- **Lugares**: tu cronología de Google Maps: ciudades, kilómetros, cómo te mueves y tu año en un mapa. Solo la ves tú,
  ni siquiera el admin, y el mapa se dibuja en casa.
- **PC**: horas por programa, de lo que exporta [ActivityWatch](https://activitywatch.net/). Sin títulos de ventanas.
- **Taller**: si tienes un servicio que hace encargos por ti, cuántos, de qué tipo, cuánto tardan y cuántas horas
  estuvo encendido el equipo que los hace (solo lo ve su dueño).
- **Servidor** (solo admins): RAM, CPU, temperatura, los contenedores y procesos que más memoria gastan y cómo se
  llenan los discos, con un año de historial.

![Pestaña Música](docs/capturas/musica.jpg)

<details><summary>Más capturas: historias, móvil, Juegos, Salud, Lugares, PC, Taller y Servidor</summary>

![Historias 9:16 para compartir](docs/capturas/historias.jpg)
![En el móvil](docs/capturas/movil.jpg)
![Juegos](docs/capturas/juegos.jpg)
![Salud](docs/capturas/salud.jpg)
![Lugares](docs/capturas/lugares.jpg)
![PC](docs/capturas/pc.jpg)
![Taller](docs/capturas/taller.jpg)
![Servidor](docs/capturas/servidor.jpg)

</details>

Las capturas usan datos inventados. Dentro de la app, **❓ Guía** explica qué necesitas y cómo instalarla.

Tus datos se quedan en una carpeta tuya (`./data`): nada sale de tu máquina salvo las consultas a las fuentes que
conectes.

## Instalar

Necesitas Docker con `docker compose`. Nada más: ni `.env` ni comandos de configuración.

```bash
git clone https://github.com/Alellacac/rebobina.git && cd rebobina
docker compose up -d
```

Abre `http://localhost:8080` (o la IP del equipo). La primera vez te pide crear la **cuenta de admin**; después te
lleva a **Admin › Ajustes**, donde pones (si los usas) Jellyfin y Spotify, con los pasos para sacar cada clave. Cada
persona conecta lo suyo (ListenBrainz, Spotify, Steam o su archivo de Spotify) en **Fuentes**.

## Fuentes

| Fuente | Qué hace falta | Qué trae |
|---|---|---|
| Archivo de Spotify | Pedir «Historial de reproducción ampliado» en spotify.com › Privacidad (tarda hasta 30 días) y subir el ZIP tal cual | Todo tu historial, con cuánto escuchaste cada canción |
| ListenBrainz | Cuenta gratis en listenbrainz.org enlazada a Spotify; tu usuario en Fuentes | Lo que escuchas en Spotify desde ese día, sin Premium |
| Spotify en directo | Una app en developer.spotify.com (Premium; tú y 5 personas más) | Tus últimas canciones cada 15 minutos |
| Jellyfin | La dirección y una clave API (Admin › Ajustes) | Lo que escuchas en Jellyfin, también lo subido sin conexión |
| Steam | Tu SteamID y tu clave de la Web API (Fuentes) | Horas por mes y juegos del año, desde el día que lo conectas |
| Otras apps | Un JSON con fecha, canción y artista | Lo que sea |
| Salud | Subir el archivo de tu reloj en la pestaña Salud, o mandarlo solo desde otro programa tuyo (`docs/fuentes.md`) | Sueño, pasos y pulso |
| YouTube | Google Takeout con el historial en **JSON**, en la zona YouTube | Canales, horas, rachas y repetidos |
| Immich | Dirección, clave con `asset.read` y `asset.view` y de quién son las fotos (Admin › Ajustes) | Las fotos en «Tu día» de esa persona |
| Google Maps | Exportar la cronología en el móvil y subir el JSON en la pestaña Lugares | Ciudades, trayectos y mapa |
| ActivityWatch | Exportar todo a JSON y subirlo en la pestaña PC | Horas por programa |
| Encargos | Una dirección que devuelva tus encargos en JSON (Admin › Ajustes) | La pestaña Taller |
| Servidor | Una dirección que devuelva el estado del servidor en JSON (Admin › Ajustes) | La pestaña Servidor |

Cómo se calcula cada cosa y qué está probado: [docs/fuentes.md](docs/fuentes.md).

## Usuarios

- **Normal**: la primera cuenta es la del admin. El admin da de alta a los demás en **Admin › Usuarios** (usuario y
  contraseña) y puede hacer admin a quien quiera.
- **Detrás de tu servidor**: si ya tienes un servidor con login (Authelia, Authentik, un nginx con `auth_request`…), pon
  en `.env` la cabecera con el nombre de usuario (`REBOBINA_TRUSTED_HEADER`, p. ej. `Remote-User`) y, si la hay, la que
  marca a sus admins (`REBOBINA_TRUSTED_ADMIN_HEADER`, que debe valer `true`). Rebobina coge el usuario solo, sin
  pantalla de login, y los admins de tu servidor lo son también aquí (además de los que elijas en la app).
  Solo es seguro si nadie llega a Rebobina sin pasar por ese servidor.

**Jellyfin**: cada usuario de Jellyfin va solo al usuario de Rebobina que se llama igual (sin mirar mayúsculas). Si no
coinciden, el admin lo cambia en **Admin › Jellyfin**.

## Copias y actualizar

Haz copia de `./data` (SQLite, carátulas y tus ajustes). Para actualizar: `git pull && docker compose up -d --build`.

## Desarrollo

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
DATA_DIR=./data uvicorn app.main:app --reload --port 8080
```

## Licencia

Código: [Apache-2.0](LICENSE). Fuente Archivo: SIL Open Font License ([web/fonts/OFL.txt](web/fonts/OFL.txt)). Mapa y ciudades: Natural Earth
(dominio público) y GeoNames (CC BY 4.0), ver [app/geo/LEEME.md](app/geo/LEEME.md).
