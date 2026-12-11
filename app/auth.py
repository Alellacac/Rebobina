"""Quién eres. El resto del código lee X-Auth-User y X-Auth-Admin; las pone SOLO este middleware (las que mande el
navegador se borran siempre, para que nadie se haga pasar por otro).

Dos modos:
  · Normal (sin configurar nada): cuentas propias. La primera cuenta que se crea es admin; con ella el admin crea las
    demás. Se entra con usuario y contraseña y queda una cookie de sesión (30 días).
  · Detrás de un servidor con login propio: REBOBINA_TRUSTED_HEADER es la cabecera con el nombre de usuario que pone
    ese servidor (p. ej. Remote-User) y REBOBINA_TRUSTED_ADMIN_HEADER, opcional, la que vale «true» para sus admins.
    No hay pantalla de login. Solo es seguro si nadie llega a Rebobina sin pasar por ese servidor.
Además, en los dos modos, el admin puede hacer admin a cualquier usuario desde la app.
"""
import hashlib
import hmac
import os
import secrets
import time

COOKIE = "rebobina_session"
SESSION_DAYS = 30
TRUSTED = os.getenv("REBOBINA_TRUSTED_HEADER", "").strip().lower()
TRUSTED_ADMIN = os.getenv("REBOBINA_TRUSTED_ADMIN_HEADER", "").strip().lower()


def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def check_pw(pw: str, stored: str | None) -> bool:
    try:
        kind, salt, digest = (stored or "").split("$")
    except ValueError:
        return False
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return kind == "scrypt" and hmac.compare_digest(got, digest)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(c, uid: int) -> str:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    c.execute("DELETE FROM sessions WHERE expires < ?", (now,))
    c.execute("INSERT INTO sessions (token, user_id, expires) VALUES (?,?,?)", (token_hash(token), uid, now + SESSION_DAYS * 86400))
    return token


def cookie_value(headers: dict[bytes, bytes]) -> str:
    for part in headers.get(b"cookie", b"").decode("latin-1").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return ""


class Identity:
    """lookup(token) → (usuario, admin) de una sesión; trusted(nombre, admin_cabecera) → (usuario, admin)."""

    def __init__(self, app, lookup, trusted):
        self.app, self.lookup, self.trusted = app, lookup, trusted

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        user, admin = None, False
        if TRUSTED:
            name = headers.get(TRUSTED.encode(), b"").decode("utf-8", "replace").strip().lower()
            if name:
                user, admin = self.trusted(name, TRUSTED_ADMIN and headers.get(TRUSTED_ADMIN.encode(), b"") == b"true")
        else:
            token = cookie_value(headers)
            if token:
                user, admin = self.lookup(token)
        clean = [(k, v) for k, v in scope["headers"] if k not in (b"x-auth-user", b"x-auth-admin", b"x-internal-token")]
        if user:
            clean += [(b"x-auth-user", user.encode()), (b"x-auth-admin", b"true" if admin else b"false")]
        return await self.app({**scope, "headers": clean}, receive, send)
