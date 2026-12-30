"""Capítulos para los audiolibros que vienen en un solo archivo sin marcas.

El narrador casi siempre deja un silencio largo y dice «Capítulo siete» o «Siete. Título». Se buscan los silencios, se
transcriben solo los segundos que siguen a cada uno (tinyasr, en local y sin GPU) y, si sale una numeración creíble, se
escriben las marcas copiando el audio tal cual (sin recodificar). Si no está claro, el archivo no se toca.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import statistics
import subprocess
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from . import config, db, library, notify

log = logging.getLogger("narrarr.capitulos")

OIDO = os.environ.get("NARRARR_OIDO", "/opt/oido/oido")
EXT = {".mp3", ".m4a", ".m4b"}
ESQUEMA = "CREATE TABLE IF NOT EXISTS capitulos_vistos (ruta TEXT PRIMARY KEY, tamano INTEGER, resultado TEXT, fecha TEXT);"

_UNI = ("cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete "
        "dieciocho diecinueve veinte veintiuno veintidos veintitres veinticuatro veinticinco veintiseis veintisiete "
        "veintiocho veintinueve").split()
NUMEROS = {p: i for i, p in enumerate(_UNI) if i}
NUMEROS.update({"primero": 1, "segundo": 2, "tercero": 3, "diezocho": 18, "diezseis": 16, "diezsiete": 17, "diecinuebe": 19})
_DEC = {"treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60, "setenta": 70, "ochenta": 80, "noventa": 90}
NUMEROS.update(_DEC)
SUELTOS = {"prologo": "Prólogo", "epilogo": "Epílogo", "prefacio": "Prefacio", "introduccion": "Introducción",
           "agradecimientos": "Agradecimientos", "dedicatoria": "Dedicatoria", "nota del autor": "Nota del autor",
           "nota de la autora": "Nota de la autora", "glosario": "Glosario", "despedida": "Despedida"}


def _plano(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def _numero(palabras: list[str]) -> tuple[int, int]:
    """(número, cuántas palabras ocupa) al principio de la lista; (0, 0) si no empieza por un número."""
    if not palabras:
        return 0, 0
    p = palabras[0].strip(".,:;")
    if p.isdigit():
        return (int(p), 1) if 0 < int(p) < 300 else (0, 0)
    ciento = 0
    if p in ("cien", "ciento"):
        ciento = 100
        if len(palabras) < 2 or palabras[0][-1:] in ".,:":
            return 100, 1
        n, k = _numero(palabras[1:])
        return (100 + n, 1 + k) if 0 < n < 100 else (100, 1)
    if p in _DEC and len(palabras) > 2 and palabras[1] == "y":
        u = palabras[2].strip(".,:;")
        if NUMEROS.get(u, 99) < 10:
            return _DEC[p] + NUMEROS[u], 3
    return (ciento + NUMEROS[p], 1) if p in NUMEROS else (0, 0)


def anuncio(texto: str) -> tuple[str, int, str] | None:
    """Qué anuncia la primera frase: ('capitulo'|'numero'|'parte'|'suelto', número, título) o None."""
    texto = texto.strip().lstrip(" .¿¡\"«")
    pal = texto.split()
    if not pal:
        return None
    pl = [_plano(p) for p in pal]
    if pl[0] in ("capitulo", "parte", "libro") and len(pl) > 1:
        n, k = _numero(pl[1:])
        # «Parte uno.» es un anuncio; «parte 2 de los soldados…» no: tras el número tiene que haber una pausa
        if n and (pl[0] == "capitulo" or pal[k][-1:] in ".:" or len(pal) == k + 1):
            return ("capitulo" if pl[0] == "capitulo" else "parte"), n, f"{pal[0].capitalize()} {n}"
        return None
    for clave, bonito in SUELTOS.items():
        if re.match(rf"{clave}\s*[.:]", _plano(texto) + "."):
            return "suelto", 0, bonito
    n, k = _numero(pl)
    if n and pal[k - 1][-1:] in ".:":
        m = re.match(r"([^.¿?!¡:]{3,70})[.?!]", " ".join(pal[k:]))
        t = m.group(1).strip() if m else ""
        return "numero", n, f"{n}. {t}" if t and len(t.split()) <= 12 else f"Capítulo {n}"
    return None


def _creciente(xs: list[dict]) -> list[dict]:
    """La subsecuencia más larga con números en aumento (quita falsos anuncios y repeticiones)."""
    mejor: list[list[dict]] = []
    for i, x in enumerate(xs):
        previa = max((mejor[j] for j in range(i) if xs[j]["n"] < x["n"]), key=len, default=[])
        mejor.append(previa + [x])
    # a igual longitud, la que menos números se salta
    return max(mejor, key=lambda s: (len(s), -(s[-1]["n"] - s[0]["n"])), default=[])


def elegir(oidos: list[tuple[float, float, str]], duracion: float) -> list[tuple[float, str]]:
    """[(segundo, silencio anterior, texto oído)] -> [(segundo, título)]; vacío si no hay una numeración creíble."""
    an = []
    for t, s, x in sorted(oidos):
        a = anuncio(x)
        if a:
            an.append({"t": t, "s": s, "tipo": a[0], "n": a[1], "titulo": a[2]})
    caps = _creciente([a for a in an if a["tipo"] == "capitulo"])
    if len(caps) < 3:
        nums = [a for a in an if a["tipo"] == "numero"]
        # «Parte 1. Fundamentos. 1. Principios…»: el primer capítulo de cada parte va detrás del anuncio de la parte
        for t, s, x in oidos:
            a = anuncio(x)
            if a and a[0] == "parte":
                frases = re.split(r"(?<=[.])\s+", x)
                for i in (2, 3):
                    b = anuncio(" ".join(frases[i:]))
                    if b and b[0] == "numero":
                        nums.append({"t": t, "s": s, "tipo": "numero", "n": b[1], "titulo": b[2]})
                        break
        caps = _creciente(sorted(nums, key=lambda a: a["t"]))
    if len(caps) < 3 or caps[0]["n"] > 3:
        return []
    # huecos: si entre el 11 y el 13 falta el 12, es el silencio más largo de en medio (siempre que sea de los suyos)
    tipico = statistics.median(c["s"] for c in caps[1:])
    puestos = {c["t"] for c in caps}
    completos = []
    for a, b in zip(caps, caps[1:] + [None]):
        completos.append(a)
        faltan = (b["n"] - a["n"] - 1) if b else 0
        if faltan > 0:
            cand = sorted((o for o in oidos if a["t"] + 60 < o[0] < b["t"] - 60 and o[0] not in puestos and o[1] >= .9 * tipico),
                          key=lambda o: -o[1])[:faltan]
            if len(cand) == faltan:
                completos += [{"t": o[0], "n": a["n"] + 1 + i, "titulo": f"Capítulo {a['n'] + 1 + i}"}
                              for i, o in enumerate(sorted(cand))]
    if len(completos) < .8 * (completos[-1]["n"] - completos[0]["n"] + 1):
        return []
    marcas = {c["t"]: c["titulo"] for c in completos}
    primero, ultimo = completos[0]["t"], completos[-1]["t"]
    for a in an:   # prólogo solo antes del primero; epílogo, agradecimientos… solo después del último
        if a["tipo"] == "suelto" and (a["t"] < primero or a["t"] > ultimo) and a["titulo"] not in marcas.values():
            marcas.setdefault(a["t"], a["titulo"])
    out = sorted(marcas.items())
    if out[0][0] > 5:
        out.insert(0, (0.0, "Inicio"))
    else:
        out[0] = (0.0, out[0][1])
    return [(t, x) for t, x in out if t < duracion - 1]


def huecos(marcas: list[tuple[float, str]]) -> list[tuple[float, float]]:
    """Tramos donde se salta algún número: del 1 al 4 -> (inicio del 1, inicio del 4)."""
    n = [(t, int(m.group(1))) for t, x in marcas if (m := re.match(r"(?:Capítulo )?(\d+)", x))]
    return [(a[0], b[0]) for a, b in zip(n, n[1:]) if b[1] - a[1] > 1]


# ---------------- audio ----------------

def _ff(*cmd, timeout=6 * 3600):
    return subprocess.run(["nice", "-n", "15", *cmd], capture_output=True, text=True, timeout=timeout)


def leer(ruta: str) -> tuple[int, float]:
    r = _ff("ffprobe", "-v", "error", "-show_chapters", "-show_entries", "format=duration", "-of", "json", ruta, timeout=300)
    j = json.loads(r.stdout or "{}")
    return len(j.get("chapters") or []), float((j.get("format") or {}).get("duration") or 0)


def _oir(ruta: str, t: float) -> str:
    r = _ff("sh", "-c", 'ffmpeg -v error -nostdin -ss "$2" -t 9 -i "$1" -vn -ac 1 -ar 16000 -f f32le - | "$3" texto es',
            "x", ruta, f"{max(0.0, t - .3):.2f}", OIDO, timeout=120)
    return " ".join(w["text"] for ln in r.stdout.splitlines() if ln.startswith("[") for w in json.loads(ln))


def buscar(ruta: str, duracion: float) -> list[tuple[float, str]]:
    r = _ff("ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", ruta, "-vn", "-af", "aresample=8000,silencedetect=n=-38dB:d=1.2",
            "-f", "null", "-")
    sil = [(float(a), float(b)) for a, b in re.findall(r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)", r.stderr)]
    # se oyen los más largos: hasta 10 por hora (un libro no tiene más capítulos que eso)
    todos = [(0.3, 0.0), *sil]

    def oir(xs):
        with ThreadPoolExecutor(2) as ex:
            return [(t, d, x) for (t, d), x in zip(xs, ex.map(lambda x: _oir(ruta, x[0]), xs))]

    oidos = oir(sorted(sorted(todos, key=lambda x: -(x[1] or 99))[:max(60, int(duracion / 360))]))
    marcas = elegir(oidos, duracion)
    # segunda escucha: donde falte un número, también los silencios más cortos de ese tramo
    ya = {o[0] for o in oidos}
    otros = sorted(sorted((x for a, b in huecos(marcas) for x in todos if a < x[0] < b and x[0] not in ya), key=lambda x: -x[1])[:200])
    return elegir(sorted(oidos + oir(otros)), duracion) if otros else marcas


def _escapar(v) -> str:
    return "".join("\\" + c if c in "=;#\\\n" else c for c in str(v or ""))


def escribir(ruta: str, marcas: list[tuple[float, str]], duracion: float) -> None:
    """Copia el archivo con las marcas y lo cambia por el original (que puede seguir sembrando: es otro archivo)."""
    base, ext = os.path.splitext(ruta)
    tmp, meta = os.path.join(os.path.dirname(ruta), ".narrarr-cap" + ext), os.path.join(os.path.dirname(ruta), ".narrarr-cap.txt")
    try:
        with open(meta, "w", encoding="utf-8") as fh:
            fh.write(";FFMETADATA1\n")
            for i, (t, x) in enumerate(marcas):
                fin = marcas[i + 1][0] if i + 1 < len(marcas) else duracion
                fh.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(t * 1000)}\nEND={int(fin * 1000)}\ntitle={_escapar(x)}\n")
        cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", ruta, "-i", meta, "-map", "0:a", "-map", "0:v?", "-map_metadata", "0",
               "-map_chapters", "1", "-c", "copy"]
        cmd += ["-id3v2_version", "3", "-f", "mp3"] if ext.lower() == ".mp3" else ["-disposition:v:0", "attached_pic", "-movflags", "+faststart", "-f", "mp4"]
        r = _ff(*cmd, tmp)
        n, dur = leer(tmp) if os.path.isfile(tmp) else (0, 0)
        if r.returncode or n != len(marcas) or abs(dur - duracion) > 2 or os.path.getsize(tmp) < .97 * os.path.getsize(ruta):
            raise RuntimeError(f"la copia no salió bien ({n} de {len(marcas)} marcas): {(r.stderr or '')[-200:]}")
        st = os.stat(ruta)
        os.chmod(tmp, st.st_mode & 0o777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.replace(tmp, ruta)
    finally:
        for f in (tmp, meta):
            if os.path.exists(f):
                os.remove(f)


# ---------------- tarea ----------------

def iniciar() -> None:
    db.conexion().executescript(ESQUEMA)


def _uno(libro: dict) -> str | None:
    partes = library.archivos_audio(libro["ruta"])
    if len(partes) != 1 or os.path.splitext(partes[0])[1].lower() not in EXT:
        return None
    ruta = partes[0]
    visto = db.uno("SELECT tamano FROM capitulos_vistos WHERE ruta=?", (ruta,))
    if visto and visto["tamano"] == os.path.getsize(ruta):
        return None
    n, dur = leer(ruta)
    if n >= 3 or dur < 3600:
        res = "ya tiene capítulos" if n >= 3 else "corto"
    else:
        marcas = buscar(ruta, dur)
        if marcas:
            escribir(ruta, marcas, dur)
        res = f"{len(marcas)} capítulos" if marcas else "no se distinguen"
    db.conexion().execute("INSERT OR REPLACE INTO capitulos_vistos (ruta,tamano,resultado,fecha) VALUES (?,?,?,?)",
                          (ruta, os.path.getsize(ruta), res, db.ahora()))
    db.conexion().commit()
    return res


async def revisar() -> str:
    """Pone capítulos a los libros de un solo archivo que no los tengan. Cada archivo se mira una sola vez."""
    if not config.obtener("poner_capitulos"):
        return "Desactivado en Ajustes"
    if not (shutil.which("ffmpeg") and os.path.isfile(OIDO)):
        return "Este contenedor no trae el reconocedor de voz"
    puestos = mirados = 0
    for libro in db.consultar("SELECT * FROM libros WHERE estado='descargado' AND ruta IS NOT NULL AND ruta<>''"):
        if not os.path.isdir(libro["ruta"]):
            continue
        try:
            res = await asyncio.to_thread(_uno, libro)
        except Exception as e:  # noqa: BLE001
            log.warning("Capítulos de %s: %s", libro["titulo"], e)
            continue
        if res:
            mirados += 1
        if res and res[0].isdigit():
            puestos += 1
            db.historial("importado", f"«{libro['titulo']}»: {res} detectados por la voz del narrador", libro["id"])
    if puestos:
        for s in ("emby", "jellyfin"):
            await notify.refrescar(s)
    return f"{mirados} libros mirados, {puestos} con capítulos nuevos"
