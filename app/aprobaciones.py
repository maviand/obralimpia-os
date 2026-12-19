"""Bandeja del supervisor: lo que un bot no puede hacer solo pasa por aquí.

Un bot llama `solicitar(...)` con el nombre de una acción registrada y sus datos. Cuando una
persona aprueba, se ejecuta la acción; si la rechaza, el bot lo registra y no hace nada.
Algunas solicitudes se aprueban solas a una hora (p. ej. la ruta de las 12:30) si nadie las cambia.

Reglas de qué necesita aprobación: respuesta A5 del documento de diseño.
"""
from __future__ import annotations

import re

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import ahora, registrar
from app.models import Aprobacion

_ACCIONES: dict[str, Callable[[Session, dict], str]] = {}

# Quién aprueba cada área (A4). El supervisor ve todas; un socio aprueba lo de su área.
AREAS = {
    "credito": "Mario (gerencia)",
    "precios": "Mario (gerencia)",
    "flota": "Manuel (operaciones)",
    "proveedores": "Manuel (operaciones)",
    "cumplimiento": "Mari Gabi (cumplimiento)",
    "cobros": "Mari Gabi (cobros día 30+)",
    "fiscal": "Mari Gabi y el contador",
    "ruta": "Supervisor",
}


def accion(nombre: str):
    def deco(fn: Callable[[Session, dict], str]):
        _ACCIONES[nombre] = fn
        return fn
    return deco


def acciones_registradas() -> list[str]:
    return sorted(_ACCIONES)


def solicitar(
    db: Session, accion_nombre: str, area: str, titulo: str, detalle: str, payload: dict, *,
    bot: str, monto: float | None = None, auto_aprobar_en: datetime | None = None, es_prueba: bool = False,
    clave_unica: str | None = None,
) -> Aprobacion:
    if accion_nombre not in _ACCIONES:
        raise KeyError(f"Acción no registrada: {accion_nombre}")
    if clave_unica:  # no duplicar la misma solicitud pendiente
        payload = {**payload, "_clave": clave_unica}
        for a in db.scalars(select(Aprobacion).where(Aprobacion.estado == "pendiente",
                                                     Aprobacion.accion == accion_nombre)):
            if (a.payload or {}).get("_clave") == clave_unica:
                return a
    a = Aprobacion(accion=accion_nombre, area=area, titulo=titulo, detalle=detalle, payload=payload,
                   monto=monto, solicitada_por=bot, auto_aprobar_en=auto_aprobar_en, es_prueba=es_prueba,
                   creada=ahora())
    db.add(a)
    db.flush()
    registrar(db, bot, "solicita_aprobacion", f"#{a.id} {titulo}")
    if auto_aprobar_en is None:  # las que salen solas (la ruta de las 12:30) no molestan por WhatsApp
        _avisar_por_whatsapp(db, a)
    return a


def aprobadores(db: Session, area: str) -> list:
    """Usuarios que pueden aprobar el área y tienen WhatsApp registrado."""
    from app.models import Usuario

    return [u for u in db.scalars(select(Usuario).where(Usuario.activo.is_(True), Usuario.telefono.is_not(None)))
            if u.telefono and (u.rol == "supervisor" or area in (u.areas or []))]


def _avisar_por_whatsapp(db: Session, a: Aprobacion) -> None:
    from app.core import leer_ajuste, rd
    from app.integrations.mensajeria import enviar

    texto = (f"[ObraLimpia OS] Aprobación #{a.id} ({AREAS.get(a.area, a.area)}): {a.titulo}"
             + (f" · {rd(a.monto)}" if a.monto else "") + f"\n{a.detalle[:300]}\n\nResponda SÍ {a.id} o NO {a.id}.")
    destinos = {u.telefono for u in aprobadores(db, a.area)}
    sup = (leer_ajuste(db, "supervisor") or {}).get("telefono")
    if sup:
        destinos.add(sup)
    for tel in sorted(destinos):
        enviar(db, "whatsapp", tel, texto, bot="aprobaciones", relacion=f"aprobacion:{a.id}")


# Aprobar exige el mensaje completo ("SÍ 12"): una frase como "sí 2 cajas de 20" no puede aprobar la #2.
# Rechazar admite motivo después del número: equivocarse ahí solo frena una acción, nunca la ejecuta.
APROBAR = re.compile(r"^\s*(?:s[ií]|ok|aprobar|aprobado)\s*#?\s*(\d+)\s*[.!]?\s*$", re.I)
RECHAZAR = re.compile(r"^\s*(?:no|rechazar|rechazado)\s*#?\s*(\d+)\b(.*)$", re.I | re.S)


def comando_whatsapp(db: Session, usuario, texto: str) -> str | None:
    """'SÍ 12' aprueba, 'NO 12 motivo' rechaza. Devuelve la respuesta, o None si el texto no es un comando."""
    m = APROBAR.match(texto or "")
    if m:
        aprobar, aid, resto = True, int(m.group(1)), ""
    else:
        m = RECHAZAR.match(texto or "")
        if not m:
            return None
        aprobar, aid, resto = False, int(m.group(1)), m.group(2).strip()
    a = db.get(Aprobacion, aid)
    if a is None:
        return f"No encuentro la aprobación #{aid}."
    if a.estado != "pendiente":
        return f"La #{aid} ya estaba {a.estado} ({a.decidida_por or ''})."
    if not (usuario.rol == "supervisor" or a.area in (usuario.areas or [])):
        return f"La #{aid} es del área {AREAS.get(a.area, a.area)}; su usuario no la aprueba."
    decidir(db, a, aprobar, f"{usuario.nombre} (WhatsApp)", resto or None)
    return f"#{aid} {'aprobada' if aprobar else 'rechazada'}." + (f" {a.resultado}" if a.resultado else "")


def decidir(db: Session, aprobacion: Aprobacion, aprobar: bool, por: str, comentario: str | None = None) -> Aprobacion:
    if aprobacion.estado != "pendiente":
        return aprobacion
    aprobacion.decidida_por = por
    aprobacion.decidida_en = ahora()
    aprobacion.comentario = comentario
    if not aprobar:
        aprobacion.estado = "rechazada"
        registrar(db, aprobacion.solicitada_por, "aprobacion_rechazada", f"#{aprobacion.id} por {por}")
        return aprobacion
    aprobacion.estado = "auto" if por == "auto" else "aprobada"
    try:
        aprobacion.resultado = _ACCIONES[aprobacion.accion](db, dict(aprobacion.payload or {}))
    except Exception as exc:
        aprobacion.resultado = f"Error al ejecutar: {exc}"
        registrar(db, aprobacion.solicitada_por, "aprobacion_error", f"#{aprobacion.id}: {exc}", "error")
    return aprobacion


def auto_aprobar_vencidas(db: Session) -> int:
    n = 0
    for a in db.scalars(select(Aprobacion).where(Aprobacion.estado == "pendiente",
                                                 Aprobacion.auto_aprobar_en.is_not(None),
                                                 Aprobacion.auto_aprobar_en <= ahora())):
        decidir(db, a, True, "auto", "Nadie la cambió antes de la hora límite")
        n += 1
    return n


def pendientes(db: Session, area: str | None = None) -> list[Aprobacion]:
    q = select(Aprobacion).where(Aprobacion.estado == "pendiente").order_by(Aprobacion.creada)
    if area:
        q = q.where(Aprobacion.area == area)
    return list(db.scalars(q))
