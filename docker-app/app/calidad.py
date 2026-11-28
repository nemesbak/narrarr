"""Calidad de lo que entra en la biblioteca.

- Que no entren libros a medias: la duración descargada se compara con la de Audible; si se queda corta,
  el lanzamiento se rechaza (no se vuelve a coger) y el libro vuelve a buscarse.
- Unir los libros que vienen por partes (mp3 sueltos, CD1/CD2…) en un solo M4B con capítulos, portada
  y metadatos, que es como mejor lo llevan Emby, Jellyfin y las apps de audiolibros.
"""
import asyncio
import logging
import os
import shutil
import subprocess
import tempfile

from . import config, db, library, notify

log = logging.getLogger("narrarr.calidad")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS rechazados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    libro_id INTEGER, titulo_release TEXT, motivo TEXT, fecha TEXT
);
CREATE INDEX IF NOT EXISTS ix_rechazados_libro ON rechazados(libro_id);
"""
EXT_COPIA = {".m4a", ".m4b", ".mp4", ".aac"}
_uniendo: set[int] = set()
_cola = asyncio.Semaphore(1)
_TAREAS: set = set()


def iniciar() -> None:
    db.conexion().executescript(ESQUEMA)


# ---------------- duración ----------------

def duracion_total(rutas: list[str]) -> float:
    """Segundos sumando todos los archivos (0 si no se pudo leer ninguno)."""
    return sum(library.info_audio(r)["duracion"] for r in rutas)


def comprobar_duracion(libro: dict, rutas: list[str]) -> str | None:
    """Devuelve el motivo si el libro está claramente incompleto; None si está bien o no se puede saber."""
    esperado = libro.get("duracion_min") or 0
    if not config.obtener("comprobar_duracion") or esperado < 20:
        return None
    real = duracion_total(rutas) / 60
    if real <= 0:
        return None  # no se puede medir: mejor dejarlo pasar que rechazar a ciegas
    minimo = esperado * max(10, min(100, config.obtener("tolerancia_duracion") or 85)) / 100
    if real < minimo:
        return f"Está incompleto: dura {int(real)} min y la edición de Audible dura {int(esperado)} min"
    return None


def rechazar_lanzamiento(libro_id: int, titulo_release: str, motivo: str) -> None:
    db.insertar("rechazados", {"libro_id": libro_id, "titulo_release": titulo_release, "motivo": motivo, "fecha": db.ahora()})


def rechazados(libro_id: int) -> set[str]:
    return {f["titulo_release"] for f in db.consultar("SELECT titulo_release FROM rechazados WHERE libro_id=?", (libro_id,))}


# ---------------- unir en M4B ----------------

def _ff_escapar(v) -> str:
    return "".join("\\" + c if c in "=;#\\\n" else c for c in str(v or ""))


def _nombre_capitulo(ruta: str, n: int) -> str:
    base = os.path.splitext(os.path.basename(ruta))[0]
    t = library.info_audio(ruta).get("titulo")
    if t and len(t) < 80:
        return t
    limpio = base.lstrip("0123456789 -._")
    return limpio if 2 < len(limpio) < 80 else f"Capítulo {n}"


def _unir(libro: dict) -> str:
    """Trabajo pesado (en un hilo). Devuelve un resumen o lanza excepción."""
    carpeta = libro.get("ruta")
    if not carpeta or not os.path.isdir(carpeta):
        raise FileNotFoundError("La carpeta del libro no existe")
    partes = library.archivos_audio(carpeta)
    if len(partes) < 2:
        return "ya está en un solo archivo"
    if not shutil.which("ffmpeg"):
        raise RuntimeError("Falta ffmpeg en el contenedor")
    duraciones = [library.info_audio(p)["duracion"] for p in partes]
    total = sum(duraciones)
    copia = all(os.path.splitext(p)[1].lower() in EXT_COPIA for p in partes)
    with tempfile.TemporaryDirectory(dir=carpeta, prefix=".narrarr-") as tmp:
        lista = os.path.join(tmp, "lista.txt")
        with open(lista, "w", encoding="utf-8") as fh:
            for p in partes:
                fh.write("file '" + p.replace("'", "'\\''") + "'\n")
        meta = os.path.join(tmp, "meta.txt")
        with open(meta, "w", encoding="utf-8") as fh:
            fh.write(";FFMETADATA1\n")
            fh.write(f"title={_ff_escapar(libro.get('titulo'))}\nalbum={_ff_escapar(libro.get('titulo'))}\n")
            fh.write(f"artist={_ff_escapar(libro.get('autor'))}\nalbum_artist={_ff_escapar(libro.get('autor'))}\n")
            fh.write(f"composer={_ff_escapar(libro.get('narrador'))}\ngenre=Audiobook\n")
            if libro.get("anio"):
                fh.write(f"date={libro['anio']}\n")
            if libro.get("sinopsis"):
                fh.write(f"comment={_ff_escapar(libro['sinopsis'][:1500])}\n")
            t = 0.0
            for i, (p, d) in enumerate(zip(partes, duraciones), 1):
                if d <= 0:
                    continue
                fh.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(t * 1000)}\nEND={int((t + d) * 1000)}\n"
                         f"title={_ff_escapar(_nombre_capitulo(p, i))}\n")
                t += d
        salida = os.path.join(tmp, "libro.m4b")
        portada = os.path.join(carpeta, "cover.jpg")
        cmd = ["nice", "-n", "15", "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-f", "concat", "-safe", "0", "-i", lista, "-i", meta]
        if os.path.isfile(portada):
            cmd += ["-i", portada, "-map", "0:a", "-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
        else:
            cmd += ["-map", "0:a"]
        cmd += ["-map_metadata", "1", "-map_chapters", "1"]
        cmd += ["-c:a", "copy"] if copia else ["-c:a", "aac", "-b:a", f"{config.obtener('m4b_kbps') or 96}k", "-ac", "2"]
        cmd += ["-movflags", "+faststart", "-f", "mp4", salida]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=6 * 3600)
        if r.returncode != 0 or not os.path.isfile(salida):
            raise RuntimeError("ffmpeg falló: " + (r.stderr or "")[-400:])
        dur = library.info_audio(salida)["duracion"]
        if total > 0 and dur < total * 0.98:
            raise RuntimeError(f"el M4B salió más corto ({int(dur / 60)} de {int(total / 60)} min); se dejan las partes")
        final = os.path.join(carpeta, library.sanear(libro.get("titulo") or "Audiolibro") + ".m4b")
        os.replace(salida, final)
    for p in partes:  # son enlaces a la descarga (que sigue sembrando) o copias: se pueden quitar
        if os.path.realpath(p) != os.path.realpath(final):
            try:
                os.remove(p)
            except OSError:
                pass
    for raiz, dirs, archivos in os.walk(carpeta, topdown=False):  # subcarpetas CD1/CD2 vacías
        if raiz != carpeta and not dirs and not archivos:
            os.rmdir(raiz)
    return f"{len(partes)} partes unidas en un M4B de {int(total / 60)} min" + (" (sin recodificar)" if copia else "")


async def unir(libro_id: int) -> str:
    if libro_id in _uniendo:
        return "ya se está uniendo"
    _uniendo.add(libro_id)
    try:
        async with _cola:
            libro = db.uno("SELECT * FROM libros WHERE id=?", (libro_id,))
            if not libro:
                return "el libro ya no existe"
            try:
                res = await asyncio.to_thread(_unir, libro)
            except Exception as e:  # noqa: BLE001
                db.historial("fallo", f"No se pudo unir «{libro['titulo']}» en M4B: {e}", libro_id)
                log.warning("Unir M4B %s: %s", libro["titulo"], e)
                return f"error: {e}"
            if "unidas" in res:
                db.actualizar("libros", libro_id, {"tamano": await asyncio.to_thread(library.tamano_carpeta, libro["ruta"]),
                                                   "actualizado": db.ahora()})
                db.historial("importado", f"«{libro['titulo']}»: {res}", libro_id)
                for s in ("emby", "jellyfin"):
                    await notify.refrescar(s)
            return res
    finally:
        _uniendo.discard(libro_id)


def unir_en_segundo_plano(libro_id: int) -> None:
    if not config.obtener("unir_m4b"):
        return
    try:
        t = asyncio.get_running_loop().create_task(unir(libro_id))
        _TAREAS.add(t)
        t.add_done_callback(_TAREAS.discard)
    except RuntimeError:
        pass


def uniendo() -> list[int]:
    return sorted(_uniendo)
