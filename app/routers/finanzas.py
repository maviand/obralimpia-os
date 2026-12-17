"""Facturas y cobros, contabilidad y reportes."""
from __future__ import annotations

import hmac
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import contabilidad as conta
from app.auth import exigir_area, usuario_actual
from app.bots import cobros, reportes
from app.bots import contabilidad as bot_conta
from app.core import firma_documento, hoy, registrar
from app.db import get_db
from app.integrations import ecf
from app.models import (
    AplicacionPago, Asiento, Cliente, Compra, Cotizacion, Cuenta, Empleado, Factura, MovimientoBanco, Pago, Proveedor,
    Usuario,
)
from app.web import render, volver

router = APIRouter()


def _get(db: Session, modelo, id_: int):
    obj = db.get(modelo, id_)
    if obj is None:
        raise HTTPException(404)
    return obj


def _num(v) -> float:
    v = str(v or "").replace(",", "").strip()
    return float(v) if v else 0.0


def _periodo(mes: str | None) -> tuple[int, int]:
    """'2027-04' → (2027, 4); por defecto el mes en curso."""
    if mes:
        a, m = mes.split("-")
        return int(a), int(m)
    d = hoy()
    return d.year, d.month


# --------------------------------------------------------------------------- facturas
@router.get("/facturas")
def facturas(request: Request, estado: str = "abiertas", db: Session = Depends(get_db),
             u: Usuario = Depends(usuario_actual)):
    q = select(Factura).order_by(Factura.fecha.desc(), Factura.id.desc())
    if estado == "abiertas":
        lista = cobros.facturas_abiertas(db)
    else:
        lista = list(db.scalars(q.limit(200)))
    pagos = list(db.scalars(select(Pago).order_by(Pago.fecha.desc(), Pago.id.desc()).limit(20)))
    movs = list(db.scalars(select(MovimientoBanco).where(MovimientoBanco.conciliado_tipo.is_(None))
                           .order_by(MovimientoBanco.fecha.desc())))
    return render(request, "facturas.html", db, usuario=u, seccion="facturas", titulo="Facturas y cobros",
                  facturas=lista, estado=estado, pagos=pagos, movs=movs, ind=cobros.indicadores(db),
                  saldo=lambda f: cobros.saldo(db, f), dias=cobros.dias_vencido, hoy=hoy(),
                  clientes=list(db.scalars(select(Cliente).order_by(Cliente.nombre))), TIPOS=ecf.TIPOS)


@router.get("/facturas/{fid}")
def factura_detalle(fid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    f = _get(db, Factura, fid)
    aplicaciones = list(db.scalars(select(AplicacionPago).where(AplicacionPago.factura_id == f.id)))
    notas = list(db.scalars(select(Factura).where(Factura.factura_modificada_id == f.id)))
    return render(request, "factura.html", db, usuario=u, seccion="facturas", titulo=f.encf or "Factura", f=f,
                  saldo=cobros.saldo(db, f), aplicaciones=aplicaciones, notas=notas, dias=cobros.dias_vencido(f),
                  TIPOS=ecf.TIPOS, firma=firma_documento("factura", f.id))


def _doc_factura(request: Request, f: Factura, db: Session):
    return render(request, "factura_imprimir.html", f=f, titulo=f.encf, TIPOS=ecf.TIPOS, saldo=cobros.saldo(db, f))


@router.get("/facturas/{fid}/imprimir")
def factura_imprimir(fid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    return _doc_factura(request, _get(db, Factura, fid), db)


@router.get("/d/{tipo}/{id_}/{firma}")
def documento_publico(tipo: str, id_: int, firma: str, request: Request, db: Session = Depends(get_db)):
    """Enlace que recibe el cliente: abre su factura o cotización sin usuario."""
    if not hmac.compare_digest(firma, firma_documento(tipo, id_)):
        raise HTTPException(404)
    if tipo == "factura":
        return _doc_factura(request, _get(db, Factura, id_), db)
    if tipo == "cotizacion":
        return render(request, "cotizacion.html", cot=_get(db, Cotizacion, id_), titulo="Cotización")
    raise HTTPException(404)


@router.post("/facturas/{fid}/nota-credito")
def factura_nota_credito(fid: int, monto: str = Form(...), motivo: str = Form(...), db: Session = Depends(get_db),
                         u: Usuario = Depends(usuario_actual)):
    f = _get(db, Factura, fid)
    m = _num(monto)
    if m <= 0 or m > float(f.subtotal):
        return volver(f"/facturas/{fid}", error="El monto (sin ITBIS) debe ser mayor que 0 y no pasar del subtotal.")
    cobros.solicitar_nota_credito(db, f, m, f"{motivo} (pedida por {u.nombre})", bot="supervisor")
    db.commit()
    return volver(f"/facturas/{fid}", ok="Nota de crédito enviada a la bandeja de Mario.")


@router.post("/facturas/{fid}/reenviar")
def factura_reenviar(fid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    f = _get(db, Factura, fid)
    cobros.enviar_factura(db, f)
    db.commit()
    return volver(f"/facturas/{fid}", ok="Factura reenviada al cliente.")


@router.post("/facturas/cargo")
def factura_cargo(cliente_id: int = Form(...), concepto: str = Form(...), cuenta: str = Form("4.04"),
                  cantidad: str = Form("1"), precio: str = Form(...), db: Session = Depends(get_db),
                  u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "precios")
    c = _get(db, Cliente, cliente_id)
    f = cobros.facturar_cargo(db, c, [(concepto, cuenta, _num(cantidad) or 1, _num(precio))])
    registrar(db, "cobros", "cargo_manual", f"{f.encf} a {c.nombre} por {u.nombre}")
    db.commit()
    return volver(f"/facturas/{f.id}", ok=f"Factura {f.encf} emitida y enviada.")


@router.post("/pagos")
def pago_nuevo(cliente_id: int = Form(...), fecha: date = Form(...), monto: str = Form(...),
               itbis_retenido: str = Form("0"), isr_retenido: str = Form("0"), referencia: str = Form(""),
               medio: str = Form("transferencia"), comprobante: bool = Form(False), db: Session = Depends(get_db),
               u: Usuario = Depends(usuario_actual)):
    c = _get(db, Cliente, cliente_id)
    p = cobros.registrar_pago(db, c, fecha, _num(monto), itbis_retenido=_num(itbis_retenido),
                              isr_retenido=_num(isr_retenido), referencia=referencia, medio=medio,
                              comprobante_retencion=comprobante)
    db.commit()
    return volver("/facturas", ok=f"Pago #{p.id} de {c.nombre} aplicado a sus facturas más viejas.")


@router.post("/banco/importar")
async def banco_importar(archivo: UploadFile = File(...), db: Session = Depends(get_db),
                         u: Usuario = Depends(usuario_actual)):
    contenido = (await archivo.read()).decode("utf-8-sig", errors="replace")
    try:
        movs = cobros.importar_estado_cuenta(db, contenido)
    except (KeyError, ValueError) as exc:
        return volver("/facturas", error=f"No pude leer el CSV ({exc}). Columnas: fecha, descripcion, monto, referencia.")
    res = cobros.conciliar(db)
    db.commit()
    return volver("/facturas", ok=f"{len(movs)} movimientos nuevos. Conciliación: {res}")


@router.post("/banco/conciliar")
def banco_conciliar(db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    res = cobros.conciliar(db)
    db.commit()
    return volver("/facturas", ok=f"Conciliación: {res}")


# --------------------------------------------------------------------------- contabilidad
@router.get("/contabilidad")
def contabilidad(request: Request, mes: str | None = None, vista: str = "resultados", db: Session = Depends(get_db),
                 u: Usuario = Depends(usuario_actual)):
    anio, m = _periodo(mes)
    desde, hasta = reportes.rango_mes(anio, m)
    nombres = {c.codigo: c.nombre for c in db.scalars(select(Cuenta))}
    ctx = dict(usuario=u, seccion="contabilidad", titulo="Contabilidad", vista=vista, mes=f"{anio}-{m:02d}",
               desde=desde, hasta=hasta, nombres=nombres, hoy_=hoy())
    if vista == "resultados":
        ctx["er"] = conta.estado_resultados(db, desde, hasta)
        ctx["acum"] = conta.estado_resultados(db, date(anio, 1, 1), hasta)
    elif vista == "balance":
        ctx["bg"] = conta.balance_general(db, hasta)
    elif vista == "balanza":
        ctx["filas"] = conta.balanza(db, hasta, desde)
        ctx["acumulada"] = conta.balanza(db, hasta)
    elif vista == "diario":
        ctx["asientos"] = list(db.scalars(select(Asiento).where(Asiento.fecha >= desde, Asiento.fecha <= hasta)
                                          .order_by(Asiento.fecha, Asiento.id)))
    elif vista == "compras":
        ctx["compras"] = list(db.scalars(select(Compra).where(Compra.fecha >= desde, Compra.fecha <= hasta)
                                         .order_by(Compra.fecha.desc())))
        ctx["por_pagar"] = list(db.scalars(select(Compra).where(Compra.estado != "pagada").order_by(Compra.fecha)))
        ctx["proveedores"] = list(db.scalars(select(Proveedor).order_by(Proveedor.nombre)))
        ctx["cuentas"] = [c for c in db.scalars(select(Cuenta).where(Cuenta.tipo == "Detalle").order_by(Cuenta.codigo))
                          if c.codigo[0] in "156"]
    elif vista == "nomina":
        empleados = list(db.scalars(select(Empleado).order_by(Empleado.nombre)))
        ctx["empleados"] = empleados
        ctx["lineas"] = conta.calcular_nomina([e for e in empleados if e.activo])
    return render(request, "contabilidad.html", db, **ctx)


@router.post("/proveedores")
def proveedor_nuevo(nombre: str = Form(...), rnc: str = Form(""), tipo: str = Form("juridica"),
                    categoria: str = Form("otro"), telefono: str = Form(""), correo: str = Form(""),
                    tarifa_dia: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "proveedores")
    db.add(Proveedor(nombre=nombre, rnc=(rnc or "").replace("-", "") or None, tipo=tipo, categoria=categoria,
                     telefono=telefono or None, correo=correo or None, tarifa_dia=_num(tarifa_dia) or None))
    db.commit()
    return volver("/contabilidad?vista=compras", ok="Proveedor agregado.")


@router.post("/compras")
def compra_nueva(proveedor_id: int = Form(...), fecha: date = Form(...), concepto: str = Form(...),
                 monto: str = Form(...), itbis: str = Form("0"), ncf: str = Form(""), bienes: bool = Form(False),
                 cuenta: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = _get(db, Proveedor, proveedor_id)
    c = bot_conta.registrar_compra(db, p, fecha, concepto, _num(monto), _num(itbis), ncf=(ncf or "").strip() or None,
                                   bienes=bienes, cuenta=cuenta or None)
    db.commit()
    return volver("/contabilidad?vista=compras", ok=f"Compra #{c.id} registrada; el pago quedó en la bandeja.")


@router.post("/compras/{cid}/ncf")
def compra_ncf(cid: int, ncf: str = Form(...), itbis: str = Form("0"), db: Session = Depends(get_db),
               u: Usuario = Depends(usuario_actual)):
    c = _get(db, Compra, cid)
    bot_conta.anotar_ncf(db, c, ncf, _num(itbis))
    db.commit()
    return volver("/contabilidad?vista=compras", ok=f"Comprobante {c.ncf} anotado.")


@router.post("/nomina/preparar")
def nomina_preparar(db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    a = bot_conta.preparar_nomina(db)
    db.commit()
    return volver("/bandeja" if a else "/contabilidad?vista=nomina",
                  ok="Nómina en la bandeja." if a else None, error=None if a else "No hay empleados activos.")


@router.post("/empleados")
def empleado_nuevo(nombre: str = Form(...), cedula: str = Form(""), puesto: str = Form(...),
                   salario: str = Form(...), ingreso: date = Form(...), db: Session = Depends(get_db),
                   u: Usuario = Depends(usuario_actual)):
    exigir_area(u, "proveedores")
    db.add(Empleado(nombre=nombre, cedula=cedula or None, puesto=puesto, salario_mensual=_num(salario), ingreso=ingreso))
    db.commit()
    return volver("/contabilidad?vista=nomina", ok="Empleado agregado.")


# --------------------------------------------------------------------------- reportes
@router.get("/reportes")
def reportes_vista(request: Request, mes: str | None = None, db: Session = Depends(get_db),
                   u: Usuario = Depends(usuario_actual)):
    anio, m = _periodo(mes)
    desde, hasta = reportes.rango_mes(anio, m)
    return render(request, "reportes.html", db, usuario=u, seccion="reportes", titulo="Reportes",
                  mes=f"{anio}-{m:02d}", k=reportes.kpis_operacion(db, desde, hasta),
                  it1=reportes.resumen_it1(db, anio, m), ir17=reportes.resumen_ir17(db, anio, m),
                  er=conta.estado_resultados(db, desde, hasta), resumen=reportes.resumen_diario(db))


@router.get("/reportes/paquete.xlsx")
def reporte_paquete(mes: str | None = None, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    anio, m = _periodo(mes)
    return Response(reportes.paquete_mensual(db, anio, m),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="ObraLimpia-{anio}-{m:02d}.xlsx"'})


@router.get("/reportes/{formato}.txt")
def reporte_dgii(formato: str, mes: str | None = None, db: Session = Depends(get_db),
                 u: Usuario = Depends(usuario_actual)):
    anio, m = _periodo(mes)
    if formato == "606":
        txt = reportes.formato_606(db, anio, m)
    elif formato == "607":
        txt = reportes.formato_607(db, anio, m)
    else:
        raise HTTPException(404)
    return Response(txt, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="DGII_F_{formato}_{anio}{m:02d}.txt"'})
