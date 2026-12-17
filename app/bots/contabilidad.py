"""Bot de contabilidad: compras y retenciones, pagos a proveedores, nómina, depreciación y cierre.

Los asientos de ventas y cobros los genera el bot de cobros al facturar y aplicar pagos.
Ningún pago sale sin aprobación (A6): el bot prepara, el supervisor paga en el banco.
"""
from __future__ import annotations

from datetime import date

from dateutil.relativedelta import relativedelta
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import contabilidad as conta
from app.aprobaciones import accion, solicitar
from app.core import hoy, leer_ajuste, rd, registrar
from app.models import Caja, Compra, Empleado, Proveedor

BOT = "contabilidad"

# Retenciones que aplica ObraLimpia (FIS-02 §5; confirmar con el contador).
RETENCION_ISR = {("hub", "fisica"): 0.10, ("profesional", "fisica"): 0.10, ("profesional", "juridica"): 0.0}
RETENCION_ITBIS_FISICA = 1.0  # 100 % del ITBIS facturado por personas físicas en servicios
CUENTA_POR_CATEGORIA = {"camion": "5.01", "vertido": "5.03", "hub": "6.04", "profesional": "6.05",
                        "taller": "5.04", "otro": "6.08"}
TIPO_606 = {"camion": "02", "vertido": "02", "hub": "03", "profesional": "02", "taller": "02", "otro": "02"}
TIPO_RET_ISR = {"hub": "01", "profesional": "02"}  # 01 alquileres, 02 honorarios


def registrar_compra(db: Session, proveedor: Proveedor, fecha: date, concepto: str, monto: float, itbis: float, *,
                     ncf: str | None, bienes: bool = False, cuenta: str | None = None, es_prueba: bool = False,
                     ncf_pendiente: bool = False, ruta_id: int | None = None) -> Compra:
    tasa_isr = RETENCION_ISR.get((proveedor.categoria, proveedor.tipo), 0.0)
    ret_itbis = round(itbis * RETENCION_ITBIS_FISICA, 2) if (proveedor.tipo == "fisica" and itbis and not bienes) else 0
    c = Compra(proveedor_id=proveedor.id, proveedor=proveedor, fecha=fecha, ncf=ncf, concepto=concepto,
               cuenta_codigo=cuenta or CUENTA_POR_CATEGORIA.get(proveedor.categoria, "6.08"),
               tipo_bien_servicio="09" if bienes else TIPO_606.get(proveedor.categoria, "02"),
               monto_servicios=0 if bienes else monto, monto_bienes=monto if bienes else 0, itbis=itbis,
               itbis_retenido=ret_itbis, isr_retenido=round(monto * tasa_isr, 2),
               tipo_retencion_isr=TIPO_RET_ISR.get(proveedor.categoria) if tasa_isr else None, es_prueba=es_prueba,
               ncf_pendiente=ncf_pendiente and not ncf, ruta_id=ruta_id)
    db.add(c)
    db.flush()
    conta.asiento_compra(db, c)
    if not ncf and ncf_pendiente:
        registrar(db, BOT, "compra_ncf_pendiente", f"{proveedor.nombre} {rd(monto)}: costo registrado; falta su comprobante")
    elif not ncf:
        registrar(db, BOT, "compra_sin_ncf", f"{proveedor.nombre} {rd(monto)}: gasto no deducible hasta tener comprobante",
                  "aviso")
    if proveedor.categoria == "camion" and proveedor.tipo == "fisica":
        registrar(db, BOT, "revisar_retencion", f"Camión de persona física ({proveedor.nombre}): emitir E41 y confirmar "
                  "retenciones con el contador", "aviso")
    c.estado = "por_aprobar"
    solicitar(db, "pagar_proveedor", "proveedores", f"Pagar {rd(c.neto_a_pagar)} a {proveedor.nombre}",
              f"{concepto} · NCF {ncf or 'pendiente'} · total {rd(c.total)}, retenciones "
              f"{rd(float(c.itbis_retenido) + float(c.isr_retenido))}. Aprobar cuando haga la transferencia.",
              {"compra_id": c.id}, bot=BOT, monto=c.neto_a_pagar, es_prueba=es_prueba)
    return c


def anotar_ncf(db: Session, c: Compra, ncf: str, itbis: float = 0.0) -> None:
    """Llega el comprobante del proveedor: se rehace el asiento con el NCF y el ITBIS."""
    from app.models import Asiento

    viejo = db.scalar(select(Asiento).where(Asiento.origen == "compra", Asiento.origen_id == c.id))
    if viejo:
        db.delete(viejo)
        db.flush()
    c.ncf, c.ncf_pendiente, c.itbis = ncf.strip().upper(), False, itbis
    if c.proveedor.tipo == "fisica" and itbis and not float(c.monto_bienes):
        c.itbis_retenido = round(itbis * RETENCION_ITBIS_FISICA, 2)
    conta.asiento_compra(db, c)
    registrar(db, BOT, "ncf_recibido", f"{c.proveedor.nombre}: {c.ncf}")


@accion("pagar_proveedor")
def _accion_pagar_proveedor(db: Session, payload: dict) -> str:
    c = db.get(Compra, payload["compra_id"])
    if c.estado == "pagada":
        return "Ya estaba pagada."
    c.estado, c.pagada_en = "pagada", hoy()
    conta.asiento_pago_proveedor(db, c, hoy())
    return f"Pago a {c.proveedor.nombre} registrado ({rd(c.neto_a_pagar)})."


# --------------------------------------------------------------------------- nómina
def preparar_nomina(db: Session, periodo: date | None = None):
    periodo = periodo or hoy().replace(day=1)
    empleados = list(db.scalars(select(Empleado).where(Empleado.activo.is_(True))))
    if not empleados:
        return None
    lineas = conta.calcular_nomina(empleados)
    detalle = "\n".join(f"{l.empleado.nombre}: salario {rd(l.salario)}, TSS {rd(l.tss_empleado)}, ISR {rd(l.isr)}, "
                        f"neto {rd(l.neto)}" for l in lineas)
    return solicitar(db, "pagar_nomina", "proveedores", f"Nómina {periodo:%m/%Y}: {rd(sum(l.neto for l in lineas))} neto",
                     detalle + "\n\nAprobar cuando pague por el banco. La TSS se paga con su factura en SUIR+.",
                     {"periodo": periodo.isoformat()}, bot=BOT, monto=sum(l.neto for l in lineas),
                     es_prueba=all(e.es_prueba for e in empleados), clave_unica=f"nomina:{periodo:%Y%m}")


@accion("pagar_nomina")
def _accion_pagar_nomina(db: Session, payload: dict) -> str:
    periodo = date.fromisoformat(payload["periodo"])
    empleados = list(db.scalars(select(Empleado).where(Empleado.activo.is_(True))))
    conta.asiento_nomina(db, periodo, conta.calcular_nomina(empleados), es_prueba=all(e.es_prueba for e in empleados))
    return f"Nómina {periodo:%m/%Y} registrada."


# --------------------------------------------------------------------------- depreciación y cierre
def depreciar_cajas(db: Session, mes: date) -> float:
    """Línea recta; costo y vida útil en Ajustes (respuesta F4: 5 años, confirmar con el contador)."""
    costo = float((leer_ajuste(db, "costo_caja") or {}).get("monto", 0))
    vida_meses = int((leer_ajuste(db, "vida_util_cajas_meses") or 60))
    n = len(list(db.scalars(select(Caja).where(Caja.estado != "fuera"))))
    monto = round(costo * n / vida_meses, 2) if costo else 0.0
    if monto:
        conta.registrar_asiento(db, mes, f"Depreciación de {n} cajas {mes:%m/%Y}",
                                [(conta.DEPRECIACION_CAJAS, monto, 0, None), (conta.DEP_ACUM_CAJAS, 0, monto, None)],
                                origen="depreciacion", origen_id=int(mes.strftime("%Y%m")))
    return monto


def cierre_mensual(db: Session, hoy_: date | None = None) -> dict:
    """Día 5: cierra el mes anterior (depreciación, balanza) y avisa al contador."""
    d = hoy_ or hoy()
    fin = d.replace(day=1) - relativedelta(days=1)
    dep = depreciar_cajas(db, fin)
    bg = conta.balance_general(db, fin)
    registrar(db, BOT, "cierre", f"{fin:%m/%Y}: depreciación {rd(dep)}, balance {'cuadra' if bg['cuadra'] else 'NO CUADRA'}",
              "info" if bg["cuadra"] else "error")
    sin_ncf = list(db.scalars(select(Compra).where(Compra.ncf_pendiente.is_(True), Compra.fecha <= fin)))
    if sin_ncf:
        registrar(db, BOT, "cierre_ncf_pendientes",
                  f"{len(sin_ncf)} costos de {fin:%m/%Y} sin comprobante ({rd(sum(c.total for c in sin_ncf))}). "
                  "Pedirlos al proveedor antes del 606 del día 15.", "aviso")
    return {"mes": fin, "depreciacion": dep, "cuadra": bg["cuadra"], "ncf_pendientes": len(sin_ncf)}
