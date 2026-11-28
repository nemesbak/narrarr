"""Peticiones de usuarios (como Seerr, pero de audiolibros).

Los usuarios piden desde fuera (el bot de Telegram u otro cliente con la clave API) y el administrador
decide desde el panel: aprobar a mano o automáticamente, quién puede pedir y cuántos libros por periodo.
Una petición aprobada se convierte en un libro deseado y se busca al momento; cuando el libro queda
descargado, la petición pasa a «disponible» y se avisa a quien la hizo.
"""
import asyncio
import html
import logging
import secrets
from datetime import datetime, timedelta

import httpx

from . import config, db, metadata, notify

log = logging.getLogger("narrarr.peticiones")

ESTADOS = ("pendiente", "aprobada", "disponible", "rechazada", "fallida")
ESQUEMA = """
CREATE TABLE IF NOT EXISTS peticiones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario TEXT NOT NULL, servidor TEXT, chat_id TEXT, origen TEXT,
    asin TEXT, titulo TEXT, autor TEXT, narrador TEXT, portada_url TEXT, duracion_min INTEGER,
    estado TEXT NOT NULL DEFAULT 'pendiente', libro_id INTEGER, motivo TEXT,
    fecha TEXT, resuelta TEXT, resuelta_por TEXT, avisado INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_pet_usuario ON peticiones(usuario);
CREATE INDEX IF NOT EXISTS ix_pet_estado ON peticiones(estado);
CREATE TABLE IF NOT EXISTS usuarios_peticiones (
    usuario TEXT PRIMARY KEY COLLATE NOCASE,
    permitido INTEGER, autoaprobar INTEGER, limite INTEGER, nota TEXT, actualizado TEXT
);
"""


def iniciar() -> None:
    db.conexion().executescript(ESQUEMA)
    cols = {f["name"] for f in db.consultar("PRAGMA table_info(peticiones)")}
    for c in ("serie", "serie_pos"):
        if c not in cols:
            db.ejecutar(f"ALTER TABLE peticiones ADD COLUMN {c} TEXT")
    if not config.obtener("api_key"):
        db.ajuste_guardar("api_key", secrets.token_hex(20))


# ---------------- permisos ----------------

def _usuario(nombre: str) -> dict:
    return db.uno("SELECT * FROM usuarios_peticiones WHERE usuario=?", (nombre,)) or {}


def periodo_inicio() -> str:
    dias = max(1, int(config.obtener("peticiones_periodo_dias") or 30))
    return (datetime.now() - timedelta(days=dias)).isoformat(timespec="seconds")


def permisos(nombre: str) -> dict:
    """Lo que puede hacer este usuario ahora mismo (valores propios o los generales)."""
    u = _usuario(nombre)
    activas = bool(config.obtener("peticiones_activas"))
    permitido = u.get("permitido")
    permitido = bool(config.obtener("peticiones_nuevos_permitidos")) if permitido is None else bool(permitido)
    auto = u.get("autoaprobar")
    auto = bool(config.obtener("peticiones_autoaprobar")) if auto is None else bool(auto)
    limite = u.get("limite")
    limite = int(config.obtener("peticiones_limite") or 0) if limite is None else int(limite)
    usadas = db.uno("SELECT COUNT(*) n FROM peticiones WHERE usuario=? COLLATE NOCASE AND estado!='rechazada' AND fecha>=?",
                    (nombre, periodo_inicio()))["n"]
    return {"usuario": nombre, "activas": activas, "permitido": permitido, "autoaprobar": auto,
            "limite": limite, "usadas": usadas, "quedan": None if limite <= 0 else max(0, limite - usadas),
            "periodo_dias": int(config.obtener("peticiones_periodo_dias") or 30)}


# ---------------- estado de un libro para el usuario ----------------

def situacion(asin: str) -> dict:
    """¿Lo tenemos, se está buscando o está pedido?"""
    l = db.uno("SELECT id, estado FROM libros WHERE asin=?", (asin,)) if asin else None
    p = db.uno("SELECT id, estado, usuario FROM peticiones WHERE asin=? AND estado IN ('pendiente','aprobada') ORDER BY id DESC",
               (asin,)) if asin else None
    if l and l["estado"] == "descargado":
        return {"situacion": "disponible", "libro_id": l["id"]}
    if l and l["estado"] in ("deseado", "buscando", "descargando"):
        return {"situacion": "en_camino", "libro_id": l["id"]}
    if p and p["estado"] == "pendiente":
        return {"situacion": "pendiente", "peticion_id": p["id"]}
    return {"situacion": "libre"}


# ---------------- crear / resolver ----------------

class Rechazo(Exception):
    """Motivo legible para el usuario."""


async def crear(usuario: str, asin: str, servidor: str = "", chat_id: str = "", origen: str = "api",
                avisar_admin: bool = True) -> dict:
    usuario = (usuario or "").strip()
    if not usuario or not asin:
        raise Rechazo("Falta el usuario o el libro")
    p = permisos(usuario)
    if not p["activas"]:
        raise Rechazo("Ahora mismo no se aceptan peticiones de audiolibros.")
    if not p["permitido"]:
        raise Rechazo("Tu cuenta no tiene permiso para pedir audiolibros. Habla con el administrador.")
    s = situacion(asin)
    if s["situacion"] == "disponible":
        raise Rechazo("Ese audiolibro ya está disponible en la biblioteca.")
    if s["situacion"] == "en_camino":
        raise Rechazo("Ese audiolibro ya se está buscando; estará pronto.")
    ya = db.uno("SELECT id FROM peticiones WHERE asin=? AND usuario=? COLLATE NOCASE AND estado IN ('pendiente','aprobada')",
                (asin, usuario))
    if ya:
        raise Rechazo("Ya lo tienes pedido.")
    if p["quedan"] is not None and p["quedan"] <= 0:
        raise Rechazo(f"Has llegado a tu límite de {p['limite']} peticiones cada {p['periodo_dias']} días.")
    m = await metadata.ficha(asin)
    if not m:
        raise Rechazo("No encuentro ese audiolibro en Audible.")
    f = metadata.a_libro(m)
    pid = db.insertar("peticiones", {
        "usuario": usuario, "servidor": servidor, "chat_id": str(chat_id or ""), "origen": origen,
        "asin": asin, "titulo": f.get("titulo"), "autor": f.get("autor"), "narrador": f.get("narrador"),
        "portada_url": f.get("portada_url"), "duracion_min": f.get("duracion_min"),
        "serie": f.get("serie") or None, "serie_pos": f.get("serie_pos") or None,
        "estado": "pendiente", "fecha": db.ahora()})
    db.historial("peticion", f"{usuario} pide «{f.get('titulo')}»")
    if p["autoaprobar"]:
        await aprobar(pid, "automático")
    elif s["situacion"] != "pendiente" and avisar_admin:  # si otro ya lo pidió, el administrador ya tiene el aviso
        _tarea(aviso_admin(obtener(pid)))
    return obtener(pid)


async def crear_serie(usuario: str, asin: str, servidor: str = "", chat_id: str = "", origen: str = "api") -> dict:
    """Pide todos los libros de la serie de este que aún no tenemos ni están pedidos (hasta donde llegue el cupo)."""
    libros = await metadata.serie(asin)
    if not libros:
        raise Rechazo("Este audiolibro no pertenece a ninguna serie.")
    creadas, ya, motivo = [], 0, ""
    for m in libros:
        if situacion(m["asin"])["situacion"] != "libre" or db.uno(
                "SELECT id FROM peticiones WHERE asin=? AND usuario=? COLLATE NOCASE AND estado IN ('pendiente','aprobada')", (m["asin"], usuario)):
            ya += 1
            continue
        try:
            creadas.append(await crear(usuario, m["asin"], servidor, chat_id, origen, avisar_admin=False))
        except Rechazo as e:
            motivo = str(e)
            break
    pend = [c for c in creadas if c["estado"] == "pendiente"]
    if pend:
        nombres = ", ".join(f"«{html.escape(c['titulo'] or '')}»" for c in pend[:8])
        _tarea(aviso_admin(pend[0], f"📚 <b>Saga pedida</b>\n{html.escape(usuario)} pide {len(pend)} libros de «{html.escape(libros[0].get('serie') or '')}»: {nombres}",
                           [[{"text": f"✅ Aprobar los {len(pend)}", "callback_data": f"b:audiolibro:as:{','.join(str(c['id']) for c in pend)}"[:64]}]]))
    return {"serie": libros[0].get("serie"), "total": len(libros), "creadas": creadas, "ya_estaban": ya, "motivo": motivo,
            "permisos": permisos(usuario)}


async def aviso_admin(p: dict, texto: str | None = None, botones: list | None = None) -> None:
    """Aviso de petición pendiente al administrador por el bot de usuarios, con botones para aprobar o rechazar.
    Si no hay bot de usuarios configurado, por el Telegram normal de Narrarr (sin botones)."""
    texto = texto or (f"📚 <b>Petición de audiolibro</b>\n\n👤 {html.escape(p['usuario'])}\n🎧 <b>{html.escape(p['titulo'] or '')}</b>"
                      f"{chr(10) + '✍️ ' + html.escape(p['autor']) if p.get('autor') else ''}"
                      f"{chr(10) + '⏱️ ' + str(p['duracion_min'] // 60) + ' h' if p.get('duracion_min') else ''}")
    token = config.obtener("telegram_token_usuarios")
    chat = config.obtener("peticiones_chat_admin") or config.obtener("telegram_chat")
    if not token or not chat:
        await notify.telegram(texto + "\n\nApruébala o recházala en Narrarr → Peticiones.")
        return
    botones = botones or [[{"text": "✅ Aprobar", "callback_data": f"b:audiolibro:a:{p['id']}"},
                           {"text": "❌ Rechazar", "callback_data": f"b:audiolibro:r:{p['id']}"}]]
    try:
        async with httpx.AsyncClient(timeout=15) as cli:
            body = {"chat_id": chat, "parse_mode": "HTML", "reply_markup": {"inline_keyboard": botones}}
            if p.get("portada_url"):
                r = await cli.post(f"https://api.telegram.org/bot{token}/sendPhoto", json={**body, "photo": p["portada_url"], "caption": texto[:1000]})
                if r.status_code == 200:
                    return
            await cli.post(f"https://api.telegram.org/bot{token}/sendMessage", json={**body, "text": texto})
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo avisar al administrador: %s", e)


async def aprobar(pid: int, quien: str = "admin") -> dict:
    p = obtener(pid)
    if p["estado"] not in ("pendiente", "fallida"):
        return p
    libro = db.uno("SELECT * FROM libros WHERE asin=?", (p["asin"],))
    if not libro:
        m = await metadata.ficha(p["asin"])
        if not m:
            db.actualizar("peticiones", pid, {"estado": "fallida", "motivo": "No se encontró en Audible", "resuelta": db.ahora()})
            return obtener(pid)
        fila = metadata.a_libro(m)
        fila.update({"estado": "deseado", "añadido": db.ahora(), "actualizado": db.ahora()})
        lid = db.insertar("libros", fila)
        db.historial("buscado", f"Añadido por la petición de {p['usuario']}: {fila['titulo']}", lid)
        libro = db.uno("SELECT * FROM libros WHERE id=?", (lid,))
        from . import scheduler  # evita import circular
        _tarea(scheduler.buscar_y_capturar(libro))
    elif libro["estado"] == "ignorado":
        db.actualizar("libros", libro["id"], {"estado": "deseado", "actualizado": db.ahora()})
    # todas las pendientes del mismo libro se aprueban a la vez
    juntas = db.consultar("SELECT * FROM peticiones WHERE asin=? AND estado IN ('pendiente','fallida')", (p["asin"],))
    for q in juntas:
        db.actualizar("peticiones", q["id"], {"estado": "aprobada", "libro_id": libro["id"], "resuelta": db.ahora(),
                                              "resuelta_por": quien, "motivo": None})
    if quien != "automático":
        for q in juntas:
            _tarea(avisar_usuario(q, f"👍 Tu petición de «{html.escape(q['titulo'] or '')}» está aprobada. Te aviso cuando esté para escuchar."))
    revisar_disponibles()
    return obtener(pid)


async def rechazar(pid: int, motivo: str = "", quien: str = "admin") -> dict:
    p = obtener(pid)
    db.actualizar("peticiones", pid, {"estado": "rechazada", "motivo": motivo or None, "resuelta": db.ahora(), "resuelta_por": quien})
    _tarea(avisar_usuario(p, f"❌ Tu petición de «{html.escape(p['titulo'] or '')}» no se ha aprobado"
                             + (f": {html.escape(motivo)}" if motivo else ".")))
    return obtener(pid)


def obtener(pid: int) -> dict:
    p = db.uno("SELECT * FROM peticiones WHERE id=?", (pid,))
    if not p:
        raise KeyError(pid)
    return p


def listar(estado: str | None = None, usuario: str | None = None, limite: int = 200) -> list[dict]:
    sql, par = ("SELECT p.*, l.estado AS libro_estado FROM peticiones p LEFT JOIN libros l ON l.id=p.libro_id WHERE 1=1", [])
    if estado:
        sql += " AND p.estado=?"
        par.append(estado)
    if usuario:
        sql += " AND p.usuario=? COLLATE NOCASE"
        par.append(usuario)
    sql += " ORDER BY p.id DESC LIMIT ?"
    par.append(max(1, min(limite, 2000)))
    return db.consultar(sql, par)


def revisar_disponibles() -> int:
    """Aprobadas cuyo libro ya se descargó → disponibles (y aviso). Lo llama el planificador."""
    n = 0
    for p in db.consultar("SELECT p.* FROM peticiones p JOIN libros l ON l.id=p.libro_id "
                          "WHERE p.estado='aprobada' AND l.estado='descargado'"):
        db.actualizar("peticiones", p["id"], {"estado": "disponible"})
        n += 1
        if not p["avisado"]:
            db.actualizar("peticiones", p["id"], {"avisado": 1})
            _tarea(avisar_usuario(p, f"🎧 Ya puedes escuchar «{html.escape(p['titulo'] or '')}»"
                                     f"{' de ' + html.escape(p['autor']) if p.get('autor') else ''}. Está en la biblioteca de audiolibros."))
    return n


# ---------------- avisos al usuario ----------------

async def avisar_usuario(p: dict, texto: str) -> None:
    token, chat = config.obtener("telegram_token_usuarios"), p.get("chat_id")
    if not token or not chat:
        return
    try:
        async with httpx.AsyncClient(timeout=15) as cli:
            await cli.post(f"https://api.telegram.org/bot{token}/sendMessage",
                           json={"chat_id": chat, "text": texto, "parse_mode": "HTML"})
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo avisar a %s: %s", p.get("usuario"), e)


_TAREAS: set = set()


def _tarea(coro) -> None:
    try:
        t = asyncio.get_running_loop().create_task(coro)
        _TAREAS.add(t)
        t.add_done_callback(_TAREAS.discard)
    except RuntimeError:
        coro.close()


# ---------------- usuarios ----------------

async def usuarios_servidor() -> list[str]:
    """Nombres de usuario de Emby y Jellyfin (para poder dar permisos antes de que pidan nada)."""
    nombres = set()
    for s in ("emby", "jellyfin"):
        url, clave = config.obtener(f"{s}_url"), config.obtener(f"{s}_key")
        if not url or not clave:
            continue
        try:
            async with httpx.AsyncClient(timeout=15) as cli:
                r = await cli.get(f"{url}/Users", headers={"Authorization": f'MediaBrowser Token="{clave}"'})
            if r.status_code == 200:
                nombres.update(u.get("Name") for u in r.json() if u.get("Name"))
        except Exception as e:  # noqa: BLE001
            log.info("No se pudo leer los usuarios de %s: %s", s, e)
    return sorted(nombres, key=str.lower)


async def lista_usuarios() -> list[dict]:
    nombres = {n.lower(): n for n in await usuarios_servidor()}
    for f in db.consultar("SELECT usuario FROM usuarios_peticiones UNION SELECT usuario FROM peticiones"):
        nombres.setdefault(f["usuario"].lower(), f["usuario"])
    res = []
    for n in sorted(nombres.values(), key=str.lower):
        u = _usuario(n)
        p = permisos(n)
        tot = db.uno("SELECT COUNT(*) n FROM peticiones WHERE usuario=? COLLATE NOCASE", (n,))["n"]
        res.append({"usuario": n, "permitido": u.get("permitido"), "autoaprobar": u.get("autoaprobar"),
                    "limite": u.get("limite"), "nota": u.get("nota") or "", "efectivo": p, "total": tot})
    return res


def guardar_usuario(nombre: str, datos: dict) -> dict:
    def tri(v):
        return None if v in (None, "", "defecto") else (1 if v in (True, 1, "1", "si", "sí", "true") else 0)
    lim = datos.get("limite")
    lim = None if lim in (None, "", "defecto") else max(0, int(lim))
    db.ejecutar("INSERT INTO usuarios_peticiones(usuario, permitido, autoaprobar, limite, nota, actualizado) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(usuario) DO UPDATE SET permitido=excluded.permitido, autoaprobar=excluded.autoaprobar, "
                "limite=excluded.limite, nota=excluded.nota, actualizado=excluded.actualizado",
                (nombre, tri(datos.get("permitido")), tri(datos.get("autoaprobar")), lim, (datos.get("nota") or "").strip(), db.ahora()))
    return permisos(nombre)
