"""Cumplimiento, bots y ajustes."""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import exigir_area, hash_clave, usuario_actual, verificar_clave
from app.bots import cumplimiento, programador
from app.core import guardar_ajuste, hoy, leer_ajuste, registrar
from app.db import get_db, session_scope
from app.models import (
    AvisoNormativo, Obligacion, PersonalRuta, PrecioCombustible, RegistroBot, SitioVertido, Tramite, Usuario,
)
from app.web import render, volver

router = APIRouter()


def _get(db: Session, modelo, id_: int):
    obj = db.get(modelo, id_)
    if obj is None:
        raise HTTPException(404)
    return obj


def _num(v) -> float | None:
    v = str(v or "").replace(",", "").strip()
    return float(v) if v else None


# --------------------------------------------------------------------------- cumplimiento
@router.get("/cumplimiento")
def cumplimiento_vista(request: Request, todas: bool = False, db: Session = Depends(get_db),
                       u: Usuario = Depends(usuario_actual)):
    q = select(Obligacion).order_by(Obligacion.vence)
    if not todas:
        q = q.where(Obligacion.estado != "presentada", Obligacion.vence <= hoy() + timedelta(days=60))
    return render(request, "cumplimiento.html", db, usuario=u, seccion="cumplimiento", titulo="Cumplimiento",
                  obligaciones=list(db.scalars(q)), todas=todas, hoy=hoy(),
                  tramites=list(db.scalars(select(Tramite).order_by(Tramite.estado, Tramite.nombre))),
                  precios=list(db.scalars(select(PrecioCombustible).order_by(PrecioCombustible.semana_inicio.desc()).limit(8))),
                  base=leer_ajuste(db, "combustible_base"),
                  avisos=list(db.scalars(select(AvisoNormativo).order_by(AvisoNormativo.revisado,
                                                                         AvisoNormativo.detectado.desc()).limit(20))))


@router.post("/obligaciones/{oid}")
def obligacion_estado(oid: int, estado: str = Form(...), monto: str = Form(""), nota: str = Form(""),
                      db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    o = _get(db, Obligacion, oid)
    o.estado, o.monto = estado, _num(monto)
    if nota:
        o.nota = f"{o.nota or ''}\n{hoy():%d/%m} {u.nombre}: {nota}".strip()
    registrar(db, "cumplimiento", "obligacion", f"{o.codigo} {o.periodo}: {estado} (por {u.nombre})")
    db.commit()
    return volver("/cumplimiento", ok=f"{o.codigo} {o.periodo or ''}: {estado}.")


@router.post("/tramites/{tid}")
def tramite_editar(tid: int, estado: str = Form(...), numero: str = Form(""), vence: str = Form(""),
                   proximo_paso: str = Form(""), responsable: str = Form(""), db: Session = Depends(get_db),
                   u: Usuario = Depends(usuario_actual)):
    t = _get(db, Tramite, tid)
    t.estado, t.numero, t.proximo_paso, t.responsable = estado, numero or None, proximo_paso or None, responsable or None
    t.vence = date.fromisoformat(vence) if vence else None
    db.commit()
    return volver("/cumplimiento", ok=f"{t.nombre}: guardado.")


@router.post("/combustible")
def combustible(semana_inicio: date = Form(...), precio: str = Form(...), fuente: str = Form("MICM"),
                es_base: bool = Form(False), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = _num(precio)
    if not p:
        return volver("/cumplimiento", error="Indique el precio.")
    cumplimiento.registrar_precio_combustible(db, semana_inicio, p, f"{fuente} (anotado por {u.nombre})")
    if es_base:
        exigir_area(u, "precios")
        guardar_ajuste(db, "combustible_base", {"precio": p, "semana": semana_inicio.isoformat()})
    db.commit()
    return volver("/cumplimiento", ok="Precio del gasoil guardado.")


@router.post("/avisos/{aid}/revisado")
def aviso_revisado(aid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    a = _get(db, AvisoNormativo, aid)
    a.revisado = True
    db.commit()
    return volver("/cumplimiento", ok="Aviso marcado como revisado.")


# --------------------------------------------------------------------------- bots
DESCRIPCIONES = {
    "aprobaciones": "Cada 5 minutos: aprueba lo que vence solo (ruta 12:30) y vigila la confirmación del camión.",
    "ruta_12": "L–S 12:00: arma la ruta del día con los pedidos recibidos.",
    "manana_operacion": "7:00: avisa el día 6 de cada caja y el mantenimiento.",
    "cobros_diario": "8:00: concilia el banco y aplica la escalera de cobro.",
    "crm_seguimientos": "L–V 9:00: seguimientos a prospectos (días 2, 7, 14, 30).",
    "vencimientos": "7:30: avisa obligaciones y trámites que vencen.",
    "resumen_diario": "L–S 17:30: resumen del día al supervisor.",
    "quincena": "18:00 del 15 y del último día: facturas quincenales.",
    "combustible": "Vie y sáb: busca el precio MICM del gasoil óptimo.",
    "normas": "Lunes 8:00: revisa cambios de DGII, Medio Ambiente y COE.",
    "reportes_clientes": "Día 3: reporte mensual a cada cliente.",
    "cierre": "Día 5: depreciación y cierre del mes anterior.",
    "nomina": "Día 25: prepara la nómina.",
    "calendario": "1 de diciembre: calendario fiscal del año siguiente.",
    "padron_rnc": "Domingo 3:00: actualiza el padrón de RNC de la DGII.",
}


@router.get("/bots")
def bots(request: Request, bot: str | None = None, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    q = select(RegistroBot).order_by(RegistroBot.id.desc()).limit(200)
    if bot:
        q = q.where(RegistroBot.bot == bot)
    return render(request, "bots.html", db, usuario=u, seccion="bots", titulo="Bots",
                  tareas=[(n, DESCRIPCIONES.get(n, "")) for n, _, _ in programador.tareas()],
                  registro=list(db.scalars(q)), bot=bot)


@router.post("/bots/{nombre}/correr")
def bot_correr(nombre: str, u: Usuario = Depends(usuario_actual)):
    tareas = {n: fn for n, fn, _ in programador.tareas()}
    if nombre not in tareas:
        raise HTTPException(404)
    programador._correr(nombre, tareas[nombre])()
    with session_scope() as db:
        registrar(db, nombre, "manual", f"Corrido a mano por {u.nombre}")
    return volver(f"/bots?bot={nombre}", ok=f"{nombre}: listo. Abajo está lo que hizo.")


# --------------------------------------------------------------------------- ajustes
@router.get("/ajustes")
def ajustes(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    return render(request, "ajustes.html", db, usuario=u, seccion="ajustes", titulo="Ajustes",
                  hub=leer_ajuste(db, "hub") or {}, sup=leer_ajuste(db, "supervisor") or {},
                  costo_caja=leer_ajuste(db, "costo_caja"), vida=leer_ajuste(db, "vida_util_cajas_meses", 60),
                  padron=leer_ajuste(db, "padron_rnc_url") or cumplimiento.PADRON_URL_DEFECTO,
                  sitios=list(db.scalars(select(SitioVertido))),
                  personal=list(db.scalars(select(PersonalRuta).order_by(PersonalRuta.rol, PersonalRuta.nombre))),
                  usuarios=list(db.scalars(select(Usuario).order_by(Usuario.nombre))))


@router.post("/ajustes/generales")
def ajustes_generales(hub_lat: str = Form(...), hub_lng: str = Form(...), hub_nombre: str = Form("Hub"),
                      sup_nombre: str = Form(""), sup_telefono: str = Form(""), costo_caja: str = Form(""),
                      vida: str = Form("60"), padron: str = Form(""), db: Session = Depends(get_db),
                      u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "flota")
    guardar_ajuste(db, "hub", {"lat": _num(hub_lat), "lng": _num(hub_lng), "nombre": hub_nombre})
    guardar_ajuste(db, "supervisor", {"nombre": sup_nombre, "telefono": sup_telefono})
    if _num(costo_caja):
        guardar_ajuste(db, "costo_caja", _num(costo_caja))
    guardar_ajuste(db, "vida_util_cajas_meses", int(_num(vida) or 60))
    if padron:
        guardar_ajuste(db, "padron_rnc_url", padron.strip())
    registrar(db, "ajustes", "generales", f"Cambiados por {u.nombre}")
    db.commit()
    return volver("/ajustes", ok="Ajustes guardados.")


@router.post("/ajustes/sitio/{sid}")
def ajustes_sitio(sid: int, nombre: str = Form(...), lat: str = Form(""), lng: str = Form(""),
                  tarifa: str = Form(""), horario: str = Form(""), alterno: bool = Form(False),
                  db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "flota")
    s = _get(db, SitioVertido, sid)
    s.nombre, s.lat, s.lng, s.tarifa_carga, s.horario, s.alterno = nombre, _num(lat), _num(lng), _num(tarifa), horario or None, alterno
    db.commit()
    return volver("/ajustes", ok="Sitio de vertido guardado.")


@router.post("/ajustes/personal")
def ajustes_personal(nombre: str = Form(...), rol: str = Form(...), telefono: str = Form(...),
                     empresa: str = Form("ObraLimpia"), canal: str = Form("whatsapp"), db: Session = Depends(get_db),
                     u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "flota")
    db.add(PersonalRuta(nombre=nombre, rol=rol, telefono=telefono, empresa=empresa, canal_preferido=canal,
                        lleva_app=rol == "auxiliar"))
    db.commit()
    return volver("/ajustes", ok="Personal de ruta agregado.")


@router.post("/ajustes/personal/{pid}/activo")
def ajustes_personal_activo(pid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "flota")
    p = _get(db, PersonalRuta, pid)
    p.activo = not p.activo
    db.commit()
    return volver("/ajustes", ok=f"{p.nombre}: {'activo' if p.activo else 'inactivo'}.")


@router.post("/ajustes/usuario/{uid}/telefono")
def ajustes_usuario_telefono(uid: int, telefono: str = Form(""), db: Session = Depends(get_db),
                             u: Usuario = Depends(usuario_actual)):
    if uid != u.id and u.rol != "supervisor":
        raise HTTPException(403, "Solo el supervisor cambia el WhatsApp de otro usuario.")
    x = _get(db, Usuario, uid)
    x.telefono = telefono.strip() or None
    db.commit()
    return volver("/ajustes", ok=f"WhatsApp de {x.nombre} guardado: recibirá las aprobaciones de su área.")


@router.post("/ajustes/clave")
def ajustes_clave(actual: str = Form(...), nueva: str = Form(...), db: Session = Depends(get_db),
                  u: Usuario = Depends(usuario_actual)):
    if not verificar_clave(actual, u.clave_hash):
        return volver("/ajustes", error="La clave actual no es correcta.")
    if len(nueva) < 10:
        return volver("/ajustes", error="La clave nueva debe tener al menos 10 caracteres.")
    u.clave_hash = hash_clave(nueva)
    db.commit()
    return volver("/ajustes", ok="Clave cambiada.")
