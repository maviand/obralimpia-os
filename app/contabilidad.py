"""Libro mayor de partida doble sobre el catálogo de cuentas.

Cada hecho económico (factura, cobro, compra, pago a proveedor, nómina, depreciación) genera
un asiento balanceado. Los reportes (balanza, estado de resultados, balance general) se leen de aquí.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalogo import CATALOGO
from app.models import (
    Asiento, Compra, Cuenta, Empleado, Factura, LineaAsiento, Pago,
)

# Cuentas usadas por los bots
BANCO = "1.1.02"
CXC = "1.1.03"
CXC_VINCULADAS = "1.1.04"
ITBIS_COMPRAS = "1.1.06"
ITBIS_RETENIDO_CLIENTES = "1.1.07"
ISR_RETENIDO_CLIENTES = "1.1.08"
CAJAS = "1.2.01"
DEP_ACUM_CAJAS = "1.2.02"
CXP = "2.1.01"
ITBIS_POR_PAGAR = "2.1.02"
RETENCIONES_POR_PAGAR = "2.1.03"
RET_SALARIOS = "2.1.04"
TSS_POR_PAGAR = "2.1.05"
NAVIDAD_POR_PAGAR = "2.1.08"
ANTICIPOS_CLIENTES = "2.1.10"
DESCUENTOS_NC = "4.05"
DEPRECIACION_CAJAS = "5.06"
SUELDOS = "6.01"
APORTES_PATRONALES = "6.02"
NAVIDAD_GASTO = "6.03"


class AsientoDescuadrado(ValueError):
    pass


def cargar_catalogo(db: Session) -> None:
    existentes = set(db.scalars(select(Cuenta.codigo)))
    for codigo, nombre, tipo, naturaleza, nota in CATALOGO:
        if codigo not in existentes:
            db.add(Cuenta(codigo=codigo, nombre=nombre, tipo=tipo, naturaleza=naturaleza, nota=nota))
    db.flush()


def registrar_asiento(
    db: Session, fecha: date, descripcion: str, lineas: list[tuple[str, float, float, str | None]],
    *, origen: str, origen_id: int | None = None, creado_por: str = "bot:contabilidad", es_prueba: bool = False,
) -> Asiento:
    """lineas = [(cuenta, debe, haber, tercero)]. Rechaza asientos descuadrados o vacíos."""
    lineas = [(c, round(float(d or 0), 2), round(float(h or 0), 2), t) for c, d, h, t in lineas if (d or h)]
    debe = round(sum(l[1] for l in lineas), 2)
    haber = round(sum(l[2] for l in lineas), 2)
    if not lineas or abs(debe - haber) > 0.005:
        raise AsientoDescuadrado(f"{descripcion}: debe {debe} ≠ haber {haber}")
    validas = {c.codigo: c.tipo for c in db.scalars(select(Cuenta))}
    for c, *_ in lineas:
        if validas.get(c) != "Detalle":
            raise ValueError(f"Cuenta {c} no existe o no es de detalle")
    existente = None
    if origen_id is not None:
        existente = db.scalar(select(Asiento).where(Asiento.origen == origen, Asiento.origen_id == origen_id))
    if existente:  # idempotente: un hecho, un asiento
        return existente
    a = Asiento(fecha=fecha, descripcion=descripcion, origen=origen, origen_id=origen_id,
                creado_por=creado_por, es_prueba=es_prueba)
    a.lineas = [LineaAsiento(cuenta_codigo=c, debe=d, haber=h, tercero=t) for c, d, h, t in lineas]
    db.add(a)
    db.flush()
    return a


# --------------------------------------------------------------------------- hechos
def asiento_factura(db: Session, f: Factura) -> Asiento:
    cxc = CXC_VINCULADAS if f.cliente.parte_vinculada else CXC
    if f.tipo_ecf == "E34":  # nota de crédito: revierte ingreso e ITBIS
        lineas = [(DESCUENTOS_NC, float(f.subtotal), 0, None), (ITBIS_POR_PAGAR, float(f.itbis), 0, None),
                  (cxc, 0, float(f.total), f.cliente.nombre)]
    else:
        por_cuenta: dict[str, float] = defaultdict(float)
        for l in f.lineas:
            por_cuenta[l.cuenta_codigo] += float(l.monto)
        lineas = [(cxc, float(f.total), 0, f.cliente.nombre)]
        lineas += [(c, 0, m, None) for c, m in por_cuenta.items()]
        lineas.append((ITBIS_POR_PAGAR, 0, float(f.itbis), None))
    return registrar_asiento(db, f.fecha, f"{f.tipo_ecf} {f.encf} · {f.cliente.nombre}", lineas,
                             origen="factura", origen_id=f.id, es_prueba=f.es_prueba)


def asiento_pago(db: Session, p: Pago) -> Asiento:
    cxc = CXC_VINCULADAS if p.cliente.parte_vinculada else CXC
    aplicado = float(p.monto_recibido) + float(p.itbis_retenido) + float(p.isr_retenido)
    lineas = [
        (BANCO, float(p.monto_recibido), 0, None),
        (ITBIS_RETENIDO_CLIENTES, float(p.itbis_retenido), 0, p.cliente.nombre),
        (ISR_RETENIDO_CLIENTES, float(p.isr_retenido), 0, p.cliente.nombre),
    ]
    facturas = sum(float(a.monto) for a in p.aplicaciones)
    if facturas:
        lineas.append((cxc, 0, facturas, p.cliente.nombre))
    if aplicado - facturas > 0.005:  # pago adelantado (primer levante) o saldo a favor
        lineas.append((ANTICIPOS_CLIENTES, 0, aplicado - facturas, p.cliente.nombre))
    return registrar_asiento(db, p.fecha, f"Cobro {p.referencia or ''} · {p.cliente.nombre}".strip(), lineas,
                             origen="pago", origen_id=p.id, es_prueba=p.es_prueba)


def asiento_compra(db: Session, c: Compra) -> Asiento:
    gasto = float(c.monto_servicios) + float(c.monto_bienes)
    lineas = [
        (c.cuenta_codigo, gasto, 0, c.proveedor.nombre),
        (ITBIS_COMPRAS, float(c.itbis), 0, c.proveedor.nombre),
        (CXP, 0, c.neto_a_pagar, c.proveedor.nombre),
        (RETENCIONES_POR_PAGAR, 0, float(c.itbis_retenido) + float(c.isr_retenido), c.proveedor.nombre),
    ]
    if not c.ncf and not c.ncf_pendiente:  # sin comprobante fiscal: el gasto no es deducible y el ITBIS no se acredita
        lineas = [("6.13", gasto + float(c.itbis), 0, c.proveedor.nombre)] + lineas[2:]
    return registrar_asiento(db, c.fecha, f"Compra {c.ncf or 'sin NCF'} · {c.proveedor.nombre}: {c.concepto}",
                             lineas, origen="compra", origen_id=c.id, es_prueba=c.es_prueba)


def asiento_pago_proveedor(db: Session, c: Compra, fecha: date) -> Asiento:
    return registrar_asiento(db, fecha, f"Pago a {c.proveedor.nombre}: {c.concepto}",
                             [(CXP, c.neto_a_pagar, 0, c.proveedor.nombre), (BANCO, 0, c.neto_a_pagar, None)],
                             origen="pago_proveedor", origen_id=c.id, es_prueba=c.es_prueba)


# --------------------------------------------------------------------------- nómina
# Tasas TSS vigentes según la guía fiscal del expediente (confirmar con el contador cada año).
TSS_EMPLEADO = {"SFS": 0.0304, "AFP": 0.0287}
TSS_EMPLEADOR = {"SFS": 0.0709, "AFP": 0.0710, "SRL": 0.0110, "INFOTEP": 0.01}
# Escala anual ISR de personas físicas (DGII). Valores de referencia; el bot de cumplimiento avisa
# cada enero para que el contador confirme la escala y los topes del año.
ESCALA_ISR = [(416_220.00, 0.0, 0), (624_329.00, 0.15, 416_220.01), (867_123.00, 0.20, 624_329.01),
              (float("inf"), 0.25, 867_123.01)]
CUOTA_FIJA_ISR = {0.15: 0, 0.20: 31_216.00, 0.25: 79_776.00}


def isr_mensual(salario_mensual: float) -> float:
    gravable_anual = (salario_mensual - salario_mensual * sum(TSS_EMPLEADO.values())) * 12
    for tope, tasa, desde in ESCALA_ISR:
        if gravable_anual <= tope:
            if tasa == 0:
                return 0.0
            return round((CUOTA_FIJA_ISR[tasa] + (gravable_anual - desde) * tasa) / 12, 2)
    return 0.0


@dataclass
class LineaNomina:
    empleado: Empleado
    salario: float
    tss_empleado: float
    isr: float
    neto: float
    tss_empleador: float
    navidad: float


def calcular_nomina(empleados: list[Empleado]) -> list[LineaNomina]:
    out = []
    for e in empleados:
        s = float(e.salario_mensual)
        tss_e = round(s * sum(TSS_EMPLEADO.values()), 2)
        isr = isr_mensual(s)
        out.append(LineaNomina(e, s, tss_e, isr, round(s - tss_e - isr, 2),
                               round(s * sum(TSS_EMPLEADOR.values()), 2), round(s / 12, 2)))
    return out


def asiento_nomina(db: Session, periodo: date, lineas: list[LineaNomina], es_prueba: bool = False) -> Asiento:
    sal = sum(l.salario for l in lineas)
    tss_e = sum(l.tss_empleado for l in lineas)
    isr = sum(l.isr for l in lineas)
    neto = sum(l.neto for l in lineas)
    patr = sum(l.tss_empleador for l in lineas)
    nav = sum(l.navidad for l in lineas)
    return registrar_asiento(db, periodo, f"Nómina {periodo:%m/%Y}", [
        (SUELDOS, sal, 0, None), (APORTES_PATRONALES, patr, 0, None), (NAVIDAD_GASTO, nav, 0, None),
        (BANCO, 0, neto, None), (TSS_POR_PAGAR, 0, tss_e + patr, None), (RET_SALARIOS, 0, isr, None),
        (NAVIDAD_POR_PAGAR, 0, nav, None),
    ], origen="nomina", origen_id=int(periodo.strftime("%Y%m")), es_prueba=es_prueba)


# --------------------------------------------------------------------------- reportes
def saldos(db: Session, hasta: date, desde: date | None = None, incluir_prueba: bool = True) -> dict[str, float]:
    """Saldo deudor (+) / acreedor (-) por cuenta de detalle."""
    q = select(LineaAsiento.cuenta_codigo, LineaAsiento.debe, LineaAsiento.haber).join(Asiento).where(Asiento.fecha <= hasta)
    if desde:
        q = q.where(Asiento.fecha >= desde)
    if not incluir_prueba:
        q = q.where(Asiento.es_prueba.is_(False))
    out: dict[str, float] = defaultdict(float)
    for c, d, h in db.execute(q):
        out[c] += float(d) - float(h)
    return {k: round(v, 2) for k, v in out.items() if abs(v) > 0.004}


def balanza(db: Session, hasta: date, desde: date | None = None) -> list[dict]:
    s = saldos(db, hasta, desde)
    cuentas = {c.codigo: c for c in db.scalars(select(Cuenta))}
    filas = []
    for codigo in sorted(s, key=lambda x: [int(p) for p in x.split(".")]):
        v = s[codigo]
        filas.append({"codigo": codigo, "nombre": cuentas[codigo].nombre,
                      "deudor": v if v > 0 else 0, "acreedor": -v if v < 0 else 0})
    return filas


def _suma_grupo(s: dict[str, float], prefijo: str) -> float:
    return round(sum(v for k, v in s.items() if k == prefijo or k.startswith(prefijo + ".")), 2)


def estado_resultados(db: Session, desde: date, hasta: date) -> dict:
    s = saldos(db, hasta, desde)
    ingresos = -_suma_grupo(s, "4")
    costos = _suma_grupo(s, "5")
    gastos = _suma_grupo(s, "6")
    otros = -_suma_grupo(s, "7")
    antes_isr = ingresos - costos - gastos + otros
    isr = _suma_grupo(s, "8")
    dep = s.get(DEPRECIACION_CAJAS, 0) + s.get("6.12", 0)
    return {
        "ingresos": ingresos, "costos": costos, "margen_bruto": ingresos - costos, "gastos": gastos,
        "otros": otros, "antes_isr": antes_isr, "isr": isr, "neto": antes_isr - isr,
        "ebitda": antes_isr + dep + s.get("7.02", 0) + s.get("7.01", 0),  # 7.01 es acreedora (negativa)
        "detalle": {k: v for k, v in s.items() if k[0] in "45678"},
    }


def balance_general(db: Session, hasta: date) -> dict:
    s = saldos(db, hasta)
    activos = _suma_grupo(s, "1")
    pasivos = -_suma_grupo(s, "2")
    patrimonio = -_suma_grupo(s, "3")
    resultado = -sum(v for k, v in s.items() if k[0] in "45678")
    return {"activos": activos, "pasivos": pasivos, "patrimonio": patrimonio,
            "resultado_periodo": resultado, "cuadra": abs(activos - pasivos - patrimonio - resultado) < 0.01,
            "detalle": {k: v for k, v in s.items() if k[0] in "123"}}
