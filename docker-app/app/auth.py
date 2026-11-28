"""Clave para entrar en la web de Narrarr (opcional: sin clave puesta, todo abierto como antes).

La clave se guarda con PBKDF2; la sesión es una cookie firmada (90 días). La API externa (/api/externo/*)
va con su propia clave API, y /api/estado se deja abierta solo desde el propio contenedor (healthcheck).
"""
import hashlib
import hmac
import secrets
import time

from . import db

COOKIE = "narrarr_sesion"
DURACION = 90 * 86400
LIBRES = ("/api/sesion", "/api/login", "/api/logout", "/api/externo/")


def _leer(clave: str) -> str:
    f = db.uno("SELECT valor FROM ajustes WHERE clave=?", (clave,))
    if not f:
        return ""
    v = f["valor"]
    return v[1:-1] if v.startswith('"') and v.endswith('"') else v


def protegido() -> bool:
    return bool(_leer("clave_web_hash"))


def _secreto() -> bytes:
    s = _leer("secreto_sesion")
    if not s:
        s = secrets.token_hex(32)
        db.ajuste_guardar("secreto_sesion", s)
    return s.encode()


def _hash(clave: str, sal: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", clave.encode(), sal.encode(), 200_000).hex()


def poner_clave(nueva: str) -> None:
    if not nueva:
        db.ejecutar("DELETE FROM ajustes WHERE clave='clave_web_hash'")
        return
    sal = secrets.token_hex(16)
    db.ajuste_guardar("clave_web_hash", f"{sal}${_hash(nueva, sal)}")
    db.ajuste_guardar("secreto_sesion", secrets.token_hex(32))  # cambiar la clave cierra las sesiones abiertas


def comprobar_clave(clave: str) -> bool:
    guardado = _leer("clave_web_hash")
    if not guardado or "$" not in guardado:
        return False
    sal, h = guardado.split("$", 1)
    return hmac.compare_digest(_hash(clave or "", sal), h)


def crear_sesion() -> str:
    ts = str(int(time.time()))
    return ts + "." + hmac.new(_secreto(), ts.encode(), hashlib.sha256).hexdigest()


def sesion_valida(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    ts, firma = token.split(".", 1)
    if not ts.isdigit() or time.time() - int(ts) > DURACION:
        return False
    return hmac.compare_digest(hmac.new(_secreto(), ts.encode(), hashlib.sha256).hexdigest(), firma)


def permitido(ruta: str, cookie: str | None, ip: str) -> bool:
    if not ruta.startswith("/api/"):
        return True  # la interfaz se sirve siempre; sin sesión enseña la pantalla de entrar
    if not protegido() or any(ruta.startswith(l) for l in LIBRES):
        return True
    if ruta == "/api/estado" and ip in ("127.0.0.1", "::1"):
        return True
    return sesion_valida(cookie)
