"""Servicios comunes: hora local, registro de bots, ajustes y secuencias."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Ajuste, RegistroBot

TZ = ZoneInfo(settings.zona_horaria)

# Permite a las pruebas fijar "ahora".
_ahora_fijo: datetime | None = None


def ahora() -> datetime:
    """Hora local de Santo Domingo, sin tzinfo (así se guarda en la base)."""
    if _ahora_fijo is not None:
        return _ahora_fijo
    return datetime.now(TZ).replace(tzinfo=None)


def hoy() -> date:
    return ahora().date()


def fijar_ahora(valor: datetime | None) -> None:
    global _ahora_fijo
    _ahora_fijo = valor


def registrar(db: Session, bot: str, accion: str, detalle: str, nivel: str = "info") -> None:
    db.add(RegistroBot(bot=bot, accion=accion, detalle=detalle, nivel=nivel, en=ahora()))


def leer_ajuste(db: Session, clave: str, defecto=None):
    fila = db.get(Ajuste, clave)
    return defecto if fila is None else fila.valor


def guardar_ajuste(db: Session, clave: str, valor) -> None:
    fila = db.get(Ajuste, clave)
    if fila is None:
        db.add(Ajuste(clave=clave, valor=valor))
    else:
        fila.valor = valor


def siguiente_numero(db: Session, serie: str, formato: str) -> str:
    """Secuencia simple guardada en ajustes. formato usa {n}, p. ej. 'OL-C-{n:05d}'."""
    clave = f"secuencia:{serie}"
    n = int(leer_ajuste(db, clave, 0) or 0) + 1
    guardar_ajuste(db, clave, n)
    db.flush()
    return formato.format(n=n)


def rd(monto: float | int | None) -> str:
    """Formato de moneda dominicana: RD$20,000.00"""
    return f"RD${float(monto or 0):,.2f}"


def contar(db: Session, stmt) -> int:
    return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0


# --------------------------------------------------------------------------- enlaces públicos firmados
def firma_documento(tipo: str, id_: int) -> str:
    """Firma corta para que el cliente abra su factura o cotización sin usuario ni clave."""
    import hashlib
    import hmac

    from app.config import settings

    return hmac.new(settings.secret_key.encode(), f"{tipo}:{id_}".encode(), hashlib.sha256).hexdigest()[:24]


def enlace_documento(tipo: str, id_: int) -> str:
    from app.config import settings

    return f"{settings.base_url}/d/{tipo}/{id_}/{firma_documento(tipo, id_)}"
