"""CRM, cotizaciones y clientes."""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config as C
from app.auth import exigir_area, usuario_actual
from app.bots import cobros, crm, reportes
from app.core import hoy, registrar
from app.db import get_db
from app.models import Actividad, Cliente, Contrato, Cotizacion, Factura, Obra, Pedido, Prospecto, Usuario
from app.web import render, volver

router = APIRouter()


def _get(db: Session, modelo, id_: int):
    obj = db.get(modelo, id_)
    if obj is None:
        raise HTTPException(404)
    return obj


def _num(v: str) -> float | None:
    v = (v or "").replace(",", "").strip()
    return float(v) if v else None


# --------------------------------------------------------------------------- CRM
@router.get("/crm")
def crm_vista(request: Request, etapa: str = "abiertos", db: Session = Depends(get_db),
              u: Usuario = Depends(usuario_actual)):
    q = select(Prospecto).order_by(Prospecto.proximo_seguimiento.nulls_last(), Prospecto.empresa)
    if etapa == "abiertos":
        q = q.where(Prospecto.etapa.in_(crm.ETAPAS_ABIERTAS))
    elif etapa != "todos":
        q = q.where(Prospecto.etapa == etapa)
    return render(request, "crm.html", db, usuario=u, seccion="crm", titulo="CRM y ventas",
                  embudo=crm.embudo(db), prospectos=list(db.scalars(q)), etapa=etapa, ETAPAS=crm.ETAPAS,
                  agenda=crm.agenda_visitas(db), hoy=hoy(),
                  cotizaciones=list(db.scalars(select(Cotizacion).order_by(Cotizacion.id.desc()).limit(10))))


@router.post("/crm/nuevo")
def crm_nuevo(empresa: str = Form(...), contacto: str = Form(""), cargo: str = Form(""), telefono: str = Form(""),
              correo: str = Form(""), zona: str = Form(""), fuente: str = Form("visita"), levantes: str = Form(""),
              whatsapp_optin: bool = Form(False), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = crm.crear_prospecto(db, empresa.strip(), contacto=contacto or None, cargo=cargo or None,
                            telefono=telefono or None, correo=(correo or "").strip().lower() or None, zona=zona or None,
                            fuente=fuente, levantes_mes_estimados=_num(levantes), whatsapp_optin=whatsapp_optin)
    db.commit()
    return volver(f"/crm/{p.id}", ok="Prospecto creado. El bot le dará seguimiento.")


@router.get("/crm/agenda.ics")
def crm_agenda_ics(db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    inicio = hoy() + timedelta(days=1)
    while inicio.weekday() > 4:
        inicio += timedelta(days=1)
    ics = crm.agenda_ics(crm.agenda_visitas(db), inicio)
    return Response(ics, media_type="text/calendar",
                    headers={"Content-Disposition": 'attachment; filename="visitas-obralimpia.ics"'})


@router.get("/crm/{pid}")
def crm_detalle(pid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = _get(db, Prospecto, pid)
    cots = list(db.scalars(select(Cotizacion).where(Cotizacion.prospecto_id == p.id).order_by(Cotizacion.id.desc())))
    return render(request, "prospecto.html", db, usuario=u, seccion="crm", titulo=p.empresa, p=p, cotizaciones=cots,
                  ETAPAS=crm.ETAPAS, hoy=hoy())


@router.post("/crm/{pid}/editar")
def crm_editar(pid: int, contacto: str = Form(""), cargo: str = Form(""), telefono: str = Form(""),
               correo: str = Form(""), zona: str = Form(""), levantes: str = Form(""), etapa: str = Form(...),
               proximo: str = Form(""), whatsapp_optin: bool = Form(False), no_contactar: bool = Form(False),
               motivo_perdida: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = _get(db, Prospecto, pid)
    p.contacto, p.cargo, p.telefono = contacto or None, cargo or None, telefono or None
    p.correo, p.zona = (correo or "").strip().lower() or None, zona or None
    p.levantes_mes_estimados = _num(levantes)
    p.whatsapp_optin, p.no_contactar = whatsapp_optin, no_contactar
    if etapa != p.etapa:
        crm.anotar(db, p, "nota", f"Etapa: {p.etapa} → {etapa}", por=u.nombre)
        p.etapa = etapa
    p.motivo_perdida = motivo_perdida or None
    p.proximo_seguimiento = date.fromisoformat(proximo) if proximo else None
    db.commit()
    return volver(f"/crm/{pid}", ok="Guardado.")


@router.post("/crm/{pid}/actividad")
def crm_actividad(pid: int, tipo: str = Form(...), resumen: str = Form(...), levantes: str = Form(""),
                  db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = _get(db, Prospecto, pid)
    if tipo == "visita":
        crm.registrar_visita(db, p, resumen, u.nombre, _num(levantes))
    else:
        crm.anotar(db, p, tipo, resumen, por=u.nombre)
        if tipo in ("llamada", "correo", "whatsapp") and p.etapa == "nuevo":
            p.etapa = "contactado"
    db.commit()
    return volver(f"/crm/{pid}", ok="Actividad anotada.")


@router.post("/crm/{pid}/cotizar")
async def crm_cotizar(pid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = _get(db, Prospecto, pid)
    form = await request.form()
    tamanos = {t: int(form.get(f"t{t}") or 0) for t in C.TARIFARIO}
    tamanos = {t: n for t, n in tamanos.items() if n > 0}
    if not tamanos:
        return volver(f"/crm/{pid}", error="Indique cuántos levantes al mes de algún tamaño.")
    cot = crm.cotizar(db, p, tamanos, lanzamiento=bool(form.get("lanzamiento")))
    db.commit()
    msg = (f"{cot.numero} enviada al cliente." if cot.estado == "enviada"
           else f"{cot.numero} es contrato de volumen: quedó en la bandeja para aprobar el precio.")
    return volver(f"/crm/{pid}", ok=msg)


@router.post("/crm/{pid}/convertir")
def crm_convertir(pid: int, rnc: str = Form(""), tipo: str = Form("empresa"), obra_nombre: str = Form(...),
                  complejo: str = Form(""), parte_vinculada: bool = Form(False), lanzamiento: bool = Form(False),
                  db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = _get(db, Prospecto, pid)
    if p.cliente_id:
        return volver(f"/clientes/{p.cliente_id}", error="Ya es cliente.")
    c, contrato = crm.convertir_en_cliente(db, p, rnc=(rnc or "").replace("-", "").strip() or None, tipo=tipo,
                                           obra_nombre=obra_nombre, complejo=complejo or None,
                                           parte_vinculada=parte_vinculada, lanzamiento=lanzamiento)
    db.commit()
    return volver(f"/clientes/{c.id}", ok=f"Cliente creado. Contrato {contrato.numero} enviado para firma.")


@router.get("/crm/cotizaciones/{cid}/imprimir")
def cotizacion_imprimir(cid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    return render(request, "cotizacion.html", cot=_get(db, Cotizacion, cid), titulo="Cotización")


# --------------------------------------------------------------------------- clientes
@router.get("/clientes")
def clientes(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    filas = []
    for c in db.scalars(select(Cliente).order_by(Cliente.nombre)):
        abiertas = cobros.facturas_abiertas(db, c)
        filas.append({"c": c, "saldo": sum(cobros.saldo(db, f) for f in abiertas),
                      "vencido": max((cobros.dias_vencido(f) for f in abiertas), default=0),
                      "contrato": next((k for k in c.contratos if k.estado == "vigente"), None)})
    return render(request, "clientes.html", db, usuario=u, seccion="clientes", titulo="Clientes", filas=filas)


@router.get("/clientes/{cid}")
def cliente_detalle(cid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    c = _get(db, Cliente, cid)
    facturas = list(db.scalars(select(Factura).where(Factura.cliente_id == c.id).order_by(Factura.fecha.desc())))
    pedidos = list(db.scalars(select(Pedido).where(Pedido.cliente_id == c.id).order_by(Pedido.id.desc()).limit(30)))
    actividades = list(db.scalars(select(Actividad).where(Actividad.cliente_id == c.id).order_by(Actividad.fecha.desc())))
    d = hoy().replace(day=1) - timedelta(days=1)
    return render(request, "cliente.html", db, usuario=u, seccion="clientes", titulo=c.nombre, c=c,
                  facturas=facturas, pedidos=pedidos, actividades=actividades, saldo=lambda f: cobros.saldo(db, f),
                  reporte=reportes.reporte_cliente(db, c, d.year, d.month), hoy=hoy())


@router.post("/clientes/{cid}/editar")
def cliente_editar(cid: int, nombre: str = Form(...), rnc: str = Form(""), tipo: str = Form("empresa"),
                   contacto: str = Form(""), telefono: str = Form(""), correo: str = Form(""),
                   correo_facturacion: str = Form(""), limite_credito: str = Form("0"),
                   facturacion: str = Form("por_levante"), prepago_requerido: bool = Form(False),
                   estado: str = Form("activo"), whatsapp_optin: bool = Form(False), idioma: str = Form("es"),
                   parte_vinculada: bool = Form(False), db: Session = Depends(get_db),
                   u: Usuario = Depends(usuario_actual)):
    c = _get(db, Cliente, cid)
    limite = _num(limite_credito) or 0
    cambia_credito = (limite != float(c.limite_credito or 0) or estado != c.estado
                      or prepago_requerido != c.prepago_requerido)
    if cambia_credito:
        exigir_area(u, "credito")  # A4: crédito lo aprueba Mario (o el supervisor por delegación)
    nuevo_rnc = (rnc or "").replace("-", "").strip() or None
    if nuevo_rnc != c.rnc:
        from app.bots import cumplimiento

        c.rnc, c.rnc_validado = nuevo_rnc, bool(nuevo_rnc and cumplimiento.validar_rnc(db, nuevo_rnc))
    c.nombre, c.tipo, c.contacto, c.telefono = nombre, tipo, contacto or None, telefono or None
    c.correo, c.correo_facturacion = correo or None, correo_facturacion or None
    c.limite_credito, c.facturacion, c.prepago_requerido, c.estado = limite, facturacion, prepago_requerido, estado
    c.whatsapp_optin, c.idioma, c.parte_vinculada = whatsapp_optin, idioma, parte_vinculada
    if cambia_credito:
        registrar(db, "crm", "credito_cambiado", f"{c.nombre}: límite {limite:,.0f}, {estado}, prepago {prepago_requerido} "
                  f"(por {u.nombre})")
    db.commit()
    return volver(f"/clientes/{cid}", ok="Guardado.")


@router.post("/clientes/{cid}/obra")
def cliente_obra(cid: int, nombre: str = Form(...), complejo: str = Form(""), direccion: str = Form(""),
                 lat: str = Form(""), lng: str = Form(""), contacto_obra: str = Form(""), telefono_obra: str = Form(""),
                 ubicacion_aprobada: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    c = _get(db, Cliente, cid)
    db.add(Obra(cliente_id=c.id, nombre=nombre, complejo=complejo or None, direccion=direccion or None,
                lat=_num(lat), lng=_num(lng), contacto_obra=contacto_obra or None, telefono_obra=telefono_obra or None,
                ubicacion_aprobada=ubicacion_aprobada or None, es_prueba=c.es_prueba))
    db.commit()
    return volver(f"/clientes/{cid}", ok="Obra agregada.")


@router.post("/obras/{oid}")
def obra_editar(oid: int, nombre: str = Form(...), complejo: str = Form(""), direccion: str = Form(""),
                lat: str = Form(""), lng: str = Form(""), contacto_obra: str = Form(""), telefono_obra: str = Form(""),
                ubicacion_aprobada: str = Form(""), activa: bool = Form(False), db: Session = Depends(get_db),
                u: Usuario = Depends(usuario_actual)):
    o = _get(db, Obra, oid)
    o.nombre, o.complejo, o.direccion = nombre, complejo or None, direccion or None
    o.lat, o.lng = _num(lat), _num(lng)
    o.contacto_obra, o.telefono_obra, o.ubicacion_aprobada = contacto_obra or None, telefono_obra or None, ubicacion_aprobada or None
    o.activa = activa
    db.commit()
    return volver(f"/clientes/{o.cliente_id}", ok="Obra guardada.")


@router.post("/contratos/{kid}/firmado")
def contrato_firmado(kid: int, fecha: date = Form(...), db: Session = Depends(get_db),
                     u: Usuario = Depends(usuario_actual)):
    k = _get(db, Contrato, kid)
    crm.marcar_contrato_firmado(db, k, fecha, u.nombre)
    db.commit()
    return volver(f"/clientes/{k.cliente_id}", ok=f"Contrato {k.numero} vigente desde el {fecha:%d/%m/%Y}.")


@router.post("/contratos/{kid}/precios")
async def contrato_precios(kid: int, request: Request, db: Session = Depends(get_db),
                           u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "precios")
    k = _get(db, Contrato, kid)
    form = await request.form()
    k.precios_especiales = {str(t): float(form[f"p{t}"]) for t in C.TARIFARIO if (form.get(f"p{t}") or "").strip()}
    registrar(db, "crm", "precio_especial", f"{k.numero}: {k.precios_especiales} (por {u.nombre})")
    db.commit()
    return volver(f"/clientes/{k.cliente_id}", ok="Precios especiales guardados.")
