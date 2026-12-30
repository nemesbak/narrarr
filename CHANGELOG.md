# Cambios

## 1.4.0 — 2026-12-30

- **Capítulos automáticos**: a los audiolibros de un solo archivo que vienen sin marcas se les ponen. Se buscan los silencios largos, se transcribe lo que dice el narrador justo después («Capítulo siete», «Siete. Título») y se añaden las marcas sin recodificar el audio. Todo en local y sin tarjeta gráfica, con [tinyasr](https://github.com/dkaraush/tinyasr) (Apache 2.0). Si la numeración no es clara, el archivo no se toca.

## 1.3.0 — 2026-11-29

- Los libros incompletos se descartan en vez de importarse a medias.
- Opción de unir los capítulos en un único M4B.
- Clave de acceso para el panel.
- Aprobar peticiones desde Telegram.
- Sagas y pestaña *Descubrir*.

## 1.2.0 — 2026-11-28

- Peticiones de usuarios (al estilo de Seerr) con permisos, límites y aprobación automática o manual.

## 1.1.1 — 2026-11-22

- Arreglo: en Emby los audiolibros de un solo archivo salían sin portada (Emby no usa el `cover.jpg` de la carpeta). Ahora Narrarr se la sube tras importar, sin tocar el audio.

## 1.1.0 — 2026-11-22

- **Autor desde Audible**: en *Añadir* y en la ficha, el autor es un enlace a todo su catálogo en castellano, con «Añadir los que faltan» y «Vigilar novedades».
- **Seguimiento en la ficha**: Añadido → Buscado → Descargando (con %) → Importado, actualizado cada 5 s.
- Arreglo: qBittorrent 5.x responde JSON con `failure_count` y se tomaba como error; ahora se interpreta bien y los torrents que ya existen se adoptan.
- Búsquedas más listas: se quitan «nº 02/03», la serie entre paréntesis y similares; si no hay resultados se prueba con el final del título («Las Dos Torres»).
- Emparejamiento más estricto (≥60 % de palabras del título): «Fuego y sangre» ya no casa con «Juego de Tronos».
- Los traductores e ilustradores de Audible ya no aparecen como autores.
- Las carpetas nuevas se nombran con el título limpio.

## v1.0.0 — 2026-11-22

Primera versión.

- Interfaz web completa en castellano (Biblioteca, Añadir, Autores, Deseados, Actividad, Ajustes, Sistema), tema oscuro y claro.
- Metadatos de Audible España (narrador, serie, duración, sinopsis, portada) con Google Books de respaldo.
- Búsqueda en Prowlarr (categorías 3030 y 3000) con puntuación que prioriza el castellano y explica cada motivo.
- Envío a qBittorrent con categoría propia y seguimiento de la cola.
- Importación con hardlink (o copia si no hay mismo sistema de archivos), sin mover: el seedeo sigue intacto.
- `cover.jpg` y `metadata.json` para Jellyfin, Emby y Audiobookshelf.
- Escaneo de la biblioteca existente con duración y portada.
- Vigilancia de autores y planificador con freno anti-baneo para trackers privados.
- Avisos por Telegram y refresco de Jellyfin/Emby al importar.
- Plantilla de Unraid e imagen multi-arquitectura (amd64 y arm64).
