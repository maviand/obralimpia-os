"""Inicio de sesión del supervisor, los socios y el contador."""
from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Usuario

ITERACIONES = 240_000
# Clave de arranque que aparece en el código y el README: en modo live nadie puede seguir usándola.
CLAVE_POR_DEFECTO = "obralimpia2027"


def hash_clave(clave: str) -> str:
    sal = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", clave.encode(), bytes.fromhex(sal), ITERACIONES).hex()
    return f"pbkdf2${ITERACIONES}${sal}${h}"


def verificar_clave(clave: str, guardado: str) -> bool:
    try:
        _, it, sal, h = guardado.split("$")
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", clave.encode(), bytes.fromhex(sal), int(it)).hex()
    return hmac.compare_digest(calc, h)


def autenticar(db: Session, correo: str, clave: str) -> Usuario | None:
    u = db.scalar(select(Usuario).where(Usuario.correo == correo.strip().lower(), Usuario.activo.is_(True)))
    return u if u and verificar_clave(clave, u.clave_hash) else None


def usuarios_con_clave_por_defecto(db: Session) -> list[str]:
    """Correos de usuarios activos que todavía entran con la clave publicada en el código."""
    return [u.correo for u in db.scalars(select(Usuario).where(Usuario.activo.is_(True)))
            if verificar_clave(CLAVE_POR_DEFECTO, u.clave_hash)]


class NoAutenticado(Exception):
    pass


def usuario_actual(request: Request, db: Session = Depends(get_db)) -> Usuario:
    uid = request.session.get("uid")
    u = db.get(Usuario, uid) if uid else None
    if u is None or not u.activo:
        raise NoAutenticado()
    return u


def puede_aprobar(u: Usuario, area: str) -> bool:
    return u.rol == "supervisor" or area in (u.areas or [])


def exigir_area(u: Usuario, area: str) -> None:
    if not puede_aprobar(u, area):
        raise HTTPException(403, f"Su usuario no aprueba el área '{area}'.")
