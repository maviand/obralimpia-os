"""Bot de reportes: indicadores, borradores fiscales, paquete mensual y reportes a clientes.

Los archivos 606 y 607 siguen la estructura de la Norma General 07-2018 de la DGII. Antes de
cargarlos en la Oficina Virtual, el contador los pasa por la herramienta de pre-validación de la DGII
y confirma si, como emisor electrónico, el 607 sigue siendo exigible para los e-CF.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config as C
from app import contabilidad as conta
from app.bots import cobros
from app.config import settings
from app.core import hoy, rd, registrar
from app.integrations.mensajeria import enviar
from app.models import AplicacionPago, Caja, Cliente, Compra, Factura, Pago, Pedido, Ruta

BOT = "reportes"


def rango_mes(anio: int, mes: int) -> tuple[date, date]:
    return date(anio, mes, 1), date(anio, mes, calendar.monthrange(anio, mes)[1])


# --------------------------------------------------------------------------- indicadores operativos
def kpis_operacion(db: Session, desde: date, hasta: date) -> dict:
    pedidos = list(db.scalars(select(Pedido).where(Pedido.fecha_programada >= desde, Pedido.fecha_programada <= hasta)))
    levantes = [p for p in pedidos if p.estado == "completado" and p.tipo != "entrega"]
    fallidos = [p for p in pedidos if p.estado == "fallido"]
    cerrados = [p for p in pedidos if p.estado in ("completado", "fallido")]
    a_tiempo = [p for p in pedidos if p.estado == "completado" and p.completado_en
                and p.completado_en.date() <= p.fecha_programada]
    dias_camion = len({r.fecha for r in db.scalars(select(Ruta).where(
        Ruta.fecha >= desde, Ruta.fecha <= hasta, Ruta.estado.in_(["enviada", "en_curso", "cerrada"])))})
    completados = [p for p in pedidos if p.estado == "completado"]
    documentados = [p for p in completados if p.firma_nombre and (p.tipo == "entrega" or p.ticket_vertido_num)]
    cajas = list(db.scalars(select(Caja).where(Caja.estado != "fuera")))
    en_obra = sum(1 for c in cajas if c.ubicacion == "obra")
    return {
        "levantes": len(levantes),
        "dias_camion": dias_camion or 0,
        "levantes_por_dia": round(len(levantes) / dias_camion, 2) if dias_camion else None,
        "meta_levantes_por_dia": C.META_LEVANTES_DIA_CAMION,
        "pct_a_tiempo": round(100 * len(a_tiempo) / len(completados), 1) if completados else None,
        "pct_fallidos": round(100 * len(fallidos) / len(cerrados), 1) if cerrados else None,
        "pct_documentados": round(100 * len(documentados) / len(completados), 1) if completados else None,
        "utilizacion_cajas": round(100 * en_obra / len(cajas), 1) if cajas else None,
        "cajas_total": len(cajas), "cajas_en_obra": en_obra,
        "toneladas_estimadas": round(sum(p.peso_t or C.TARIFARIO.get(p.tamano_yd3, C.TARIFARIO[20]).carga_max_t * 0.6
                                         for p in levantes), 1),
    }


# --------------------------------------------------------------------------- formatos DGII
def _tipo_id(rnc: str | None) -> str:
    d = "".join(c for c in (rnc or "") if c.isdigit())
    return "1" if len(d) == 9 else "2" if len(d) == 11 else "3"


def _m(v) -> str:
    return f"{float(v or 0):.2f}"


def formato_607(db: Session, anio: int, mes: int) -> str:
    desde, hasta = rango_mes(anio, mes)
    filas = []
    for f in db.scalars(select(Factura).where(Factura.fecha >= desde, Factura.fecha <= hasta,
                                              Factura.estado != "borrador", Factura.es_prueba.is_(False))):
        modificado = db.get(Factura, f.factura_modificada_id).encf if f.factura_modificada_id else ""
        signo = -1 if f.tipo_ecf == "E34" else 1
        ret_itbis = ret_isr = 0.0
        fecha_ret = ""
        for a in db.scalars(select(AplicacionPago).where(AplicacionPago.factura_id == f.id)):
            p = a.pago
            if p.comprobante_retencion and (p.itbis_retenido or p.isr_retenido):
                ret_itbis += float(p.itbis_retenido)
                ret_isr += float(p.isr_retenido)
                fecha_ret = p.fecha.strftime("%Y%m%d")
        filas.append("|".join([
            "".join(c for c in (f.cliente.rnc or "") if c.isdigit()), _tipo_id(f.cliente.rnc), f.encf or "", modificado,
            "01", f.fecha.strftime("%Y%m%d"), fecha_ret, _m(signo * float(f.subtotal)), _m(signo * float(f.itbis)),
            _m(ret_itbis), "0.00", _m(ret_isr), "0.00", "0.00", "0.00", "0.00",
            "0.00", "0.00", "0.00", _m(signo * float(f.total)), "0.00", "0.00", "0.00",
        ]))
    return "\n".join([f"607|{settings.rnc}|{anio}{mes:02d}|{len(filas)}", *filas])


def formato_606(db: Session, anio: int, mes: int) -> str:
    desde, hasta = rango_mes(anio, mes)
    filas = []
    for c in db.scalars(select(Compra).where(Compra.fecha >= desde, Compra.fecha <= hasta, Compra.ncf.is_not(None),
                                             Compra.es_prueba.is_(False))):
        pago = c.pagada_en
        filas.append("|".join([
            "".join(x for x in (c.proveedor.rnc or "") if x.isdigit()), _tipo_id(c.proveedor.rnc), c.tipo_bien_servicio,
            c.ncf or "", "", c.fecha.strftime("%Y%m"), c.fecha.strftime("%d"),
            pago.strftime("%Y%m") if pago else "", pago.strftime("%d") if pago else "",
            _m(c.monto_servicios), _m(c.monto_bienes), _m(float(c.monto_servicios) + float(c.monto_bienes)),
            _m(c.itbis), _m(c.itbis_retenido), "0.00", "0.00", _m(c.itbis), "0.00",
            c.tipo_retencion_isr or "", _m(c.isr_retenido), "0.00", "0.00", "0.00", "0.00", c.forma_pago,
        ]))
    return "\n".join([f"606|{settings.rnc}|{anio}{mes:02d}|{len(filas)}", *filas])


def resumen_it1(db: Session, anio: int, mes: int) -> dict:
    desde, hasta = rango_mes(anio, mes)
    facturas = list(db.scalars(select(Factura).where(Factura.fecha >= desde, Factura.fecha <= hasta,
                                                     Factura.estado != "borrador")))
    itbis_facturado = sum(float(f.itbis) * (-1 if f.tipo_ecf == "E34" else 1) for f in facturas)
    compras = list(db.scalars(select(Compra).where(Compra.fecha >= desde, Compra.fecha <= hasta, Compra.ncf.is_not(None))))
    itbis_compras = sum(float(c.itbis) for c in compras)
    retenido = sum(float(p.itbis_retenido) for p in db.scalars(select(Pago).where(
        Pago.fecha >= desde, Pago.fecha <= hasta, Pago.comprobante_retencion.is_(True))))
    retenido_a_terceros = sum(float(c.itbis_retenido) for c in compras)
    a_pagar = itbis_facturado - itbis_compras - retenido
    return {
        "ventas_gravadas": sum(float(f.subtotal) * (-1 if f.tipo_ecf == "E34" else 1) for f in facturas),
        "itbis_facturado": round(itbis_facturado, 2), "itbis_compras": round(itbis_compras, 2),
        "itbis_retenido_por_clientes": round(retenido, 2), "itbis_retenido_a_terceros": round(retenido_a_terceros, 2),
        "a_pagar": round(max(a_pagar, 0) + retenido_a_terceros, 2), "saldo_a_favor": round(max(-a_pagar, 0), 2),
    }


def resumen_ir17(db: Session, anio: int, mes: int) -> dict:
    desde, hasta = rango_mes(anio, mes)
    compras = list(db.scalars(select(Compra).where(Compra.fecha >= desde, Compra.fecha <= hasta)))
    return {"isr_retenido": round(sum(float(c.isr_retenido) for c in compras), 2),
            "detalle": [(c.proveedor.nombre, c.concepto, float(c.isr_retenido)) for c in compras if c.isr_retenido]}


# --------------------------------------------------------------------------- paquete mensual (Excel)
AZUL, CARBON = "3E6A85", "31393C"


def _hoja(wb: Workbook, titulo: str, encabezados: list[str], filas: list[list], primera: bool = False):
    ws = wb.active if primera else wb.create_sheet()
    ws.title = titulo[:31]
    ws.append([f"ObraLimpia, SRL · {titulo}"])
    ws["A1"].font = Font(name="Google Sans", size=14, bold=True, color=CARBON)
    ws.append([])
    ws.append(encabezados)
    for c in ws[3]:
        c.font = Font(name="Google Sans", bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=AZUL)
        c.alignment = Alignment(horizontal="center")
    for f in filas:
        ws.append(f)
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = max(12, min(48, max(len(str(c.value or "")) for c in col) + 2))
    for row in ws.iter_rows(min_row=4):
        for c in row:
            c.font = Font(name="Google Sans", size=10, color=CARBON)
            if isinstance(c.value, float):
                c.number_format = '#,##0.00'
    return ws


def paquete_mensual(db: Session, anio: int, mes: int) -> bytes:
    desde, hasta = rango_mes(anio, mes)
    wb = Workbook()
    er = conta.estado_resultados(db, desde, hasta)
    bg = conta.balance_general(db, hasta)
    k = kpis_operacion(db, desde, hasta)
    ind = cobros.indicadores(db)
    _hoja(wb, "Resumen", ["Indicador", "Valor"], [
        ["Ingresos", er["ingresos"]], ["Costos del servicio", er["costos"]], ["Margen bruto", er["margen_bruto"]],
        ["Gastos operativos", er["gastos"]], ["EBITDA", er["ebitda"]], ["Resultado neto", er["neto"]],
        ["Levantes", k["levantes"]], ["Levantes por día de camión (meta 2.4)", k["levantes_por_dia"]],
        ["Cambios a tiempo % (meta 95)", k["pct_a_tiempo"]], ["Viajes fallidos % (meta ≤ 5)", k["pct_fallidos"]],
        ["Utilización de cajas % (meta 85)", k["utilizacion_cajas"]],
        ["Cuentas por cobrar", ind["cartera"]], ["% cartera > 45 días (meta < 10)", ind["pct_mas_45"]],
        ["Días promedio de cobro (meta ≤ 30)", ind["dias_promedio_cobro"]],
    ], primera=True)
    _hoja(wb, "Balanza", ["Cuenta", "Nombre", "Deudor", "Acreedor"],
          [[f["codigo"], f["nombre"], f["deudor"], f["acreedor"]] for f in conta.balanza(db, hasta, desde)])
    _hoja(wb, "Estado de resultados", ["Cuenta", "Saldo del mes"], [[c, -v if c[0] in "47" else v] for c, v in sorted(er["detalle"].items())])
    _hoja(wb, "Balance general", ["Cuenta", "Saldo"], [[c, v] for c, v in sorted(bg["detalle"].items())]
          + [["Resultado del periodo", bg["resultado_periodo"]], ["Cuadra", "Sí" if bg["cuadra"] else "NO"]])
    _hoja(wb, "Facturas", ["e-NCF", "Fecha", "Cliente", "Subtotal", "ITBIS", "Total", "Saldo", "Estado"],
          [[f.encf, f.fecha.isoformat(), f.cliente.nombre, float(f.subtotal), float(f.itbis), float(f.total),
            cobros.saldo(db, f), f.estado]
           for f in db.scalars(select(Factura).where(Factura.fecha >= desde, Factura.fecha <= hasta))])
    it1 = resumen_it1(db, anio, mes)
    _hoja(wb, "IT-1 borrador", ["Concepto", "Monto"], [[k_.replace("_", " "), v] for k_, v in it1.items()])
    _hoja(wb, "606", ["Línea"], [[l] for l in formato_606(db, anio, mes).splitlines()])
    _hoja(wb, "607", ["Línea"], [[l] for l in formato_607(db, anio, mes).splitlines()])
    buf = BytesIO()
    wb.save(buf)
    registrar(db, BOT, "paquete_mensual", f"{mes:02d}/{anio}")
    return buf.getvalue()


# --------------------------------------------------------------------------- reportes a clientes (D8)
def reporte_cliente(db: Session, cliente: Cliente, anio: int, mes: int) -> str:
    desde, hasta = rango_mes(anio, mes)
    pedidos = [p for p in db.scalars(select(Pedido).where(Pedido.cliente_id == cliente.id, Pedido.estado == "completado"))
               if p.completado_en and desde <= p.completado_en.date() <= hasta and p.tipo != "entrega"]
    if not pedidos:
        return ""
    t = sum(p.peso_t or C.TARIFARIO[p.tamano_yd3].carga_max_t * 0.6 for p in pedidos)
    lineas = [f"- {p.completado_en:%d/%m} · {p.obra.nombre} · caja {p.tamano_yd3} yd³ · conduce {p.conduce_num} · "
              f"ticket de vertido {p.ticket_vertido_num or 'pendiente'}" for p in pedidos]
    return (f"Reporte de {mes:02d}/{anio} para {cliente.nombre}\n\nLevantes: {len(pedidos)}\n"
            f"Toneladas estimadas: {t:.1f}\n\n" + "\n".join(lineas) +
            "\n\nTodos los residuos se llevaron a sitios de disposición autorizados. ObraLimpia, SRL")


def enviar_reportes_clientes(db: Session, anio: int, mes: int) -> int:
    n = 0
    for c in db.scalars(select(Cliente).where(Cliente.estado != "suspendido")):
        texto = reporte_cliente(db, c, anio, mes)
        if texto and (c.correo or c.correo_facturacion):
            enviar(db, "correo", c.correo or c.correo_facturacion, texto, asunto=f"Reporte mensual {mes:02d}/{anio} – ObraLimpia",
                   bot=BOT, relacion=f"cliente:{c.id}")
            n += 1
    return n


# --------------------------------------------------------------------------- resúmenes internos
def resumen_diario(db: Session) -> str:
    from app.aprobaciones import pendientes

    d = hoy()
    k = kpis_operacion(db, d, d)
    ind = cobros.indicadores(db)
    manana = [p for p in db.scalars(select(Pedido).where(Pedido.fecha_programada == d + timedelta(days=1),
                                                         Pedido.estado.in_(["recibido", "programado"])))]
    texto = (f"ObraLimpia – resumen del {d:%d/%m}\n"
             f"Levantes hoy: {k['levantes']} · cajas en obra {k['cajas_en_obra']}/{k['cajas_total']}\n"
             f"Pedidos para mañana: {len(manana)}\n"
             f"Por cobrar: {rd(ind['cartera'])} ({ind['pct_mas_45']}% > 45 días)\n"
             f"Aprobaciones pendientes: {len(pendientes(db))}\n"
             f"Tablero: {settings.base_url}/")
    return texto
