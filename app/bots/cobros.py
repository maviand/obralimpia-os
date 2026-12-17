"""Bot de facturación y cobros (política FIS-02).

- Factura cada levante al completarse (o al cierre de quincena para clientes quincenales).
- Emite el e-CF (E31 con RNC, E32 sin RNC) y lo envía por correo y WhatsApp.
- Lleva la escalera de cobro: días 0, 10 y 15 solos; 30, 45, 60 y 90 con aprobación.
- Aplica pagos y retenciones; concilia contra el estado de cuenta del banco.
"""
from __future__ import annotations

import csv
import io
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config as C
from app import contabilidad as conta
from app.aprobaciones import accion, solicitar
from app.core import enlace_documento, hoy, rd, registrar
from app.integrations import ecf
from app.integrations.mensajeria import enviar
from app.models import (
    AplicacionPago, Caja, Cliente, Factura, LineaFactura, MovimientoBanco, Pago, Pedido,
)
from app.precios import itbis, lineas_levante

BOT = "cobros"


# --------------------------------------------------------------------------- facturar
def _crear_factura(db: Session, cliente: Cliente, lineas: list[tuple[str, str, float, float, int | None]],
                   fecha: date | None = None, tipo: str | None = None, modifica: Factura | None = None,
                   es_prueba: bool | None = None) -> Factura:
    fecha = fecha or hoy()
    f = Factura(cliente_id=cliente.id, cliente=cliente, tipo_ecf=tipo or ecf.tipo_para_cliente(cliente),
                fecha=fecha, vence=fecha + timedelta(days=C.PLAZO_PAGO_DIAS),
                factura_modificada_id=modifica.id if modifica else None,
                es_prueba=cliente.es_prueba if es_prueba is None else es_prueba)
    for concepto, cuenta, cant, precio, pedido_id in lineas:
        f.lineas.append(LineaFactura(concepto=concepto, cuenta_codigo=cuenta, cantidad=cant, precio=precio,
                                     monto=round(cant * precio, 2), pedido_id=pedido_id))
    f.subtotal = round(sum(float(l.monto) for l in f.lineas), 2)
    f.itbis = itbis(float(f.subtotal))  # regla operativa: todo con 18 % hasta criterio escrito de la DGII
    f.total = round(float(f.subtotal) + float(f.itbis), 2)
    db.add(f)
    db.flush()
    res = ecf.emitir(db, f)
    if res.estado == "Rechazado":
        registrar(db, BOT, "ecf_rechazado", f"Factura #{f.id}: {res.mensaje}", "error")
        return f
    conta.asiento_factura(db, f)
    _aplicar_anticipos(db, f)
    enviar_factura(db, f)
    registrar(db, BOT, "factura_emitida", f"{f.encf} {cliente.nombre} {rd(f.total)}")
    return f


def facturar_pedido(db: Session, pedido: Pedido) -> Factura | None:
    if pedido.factura_id or pedido.estado != "completado":
        return None
    if pedido.cliente.facturacion == "quincenal":
        registrar(db, BOT, "levante_para_quincena", f"Pedido #{pedido.id} se factura al cierre de quincena")
        return None
    return _facturar_pedidos(db, pedido.cliente, [pedido])


def _facturar_pedidos(db: Session, cliente: Cliente, pedidos: list[Pedido]) -> Factura:
    lineas, avisos = [], []
    for p in pedidos:
        caja = db.get(Caja, p.caja_retirada_id) if p.caja_retirada_id else None
        tamano = caja.tamano_yd3 if caja else p.tamano_yd3
        sobrepeso = max(0.0, (p.peso_t or 0) - C.TARIFARIO[tamano].carga_max_t) if p.peso_t else 0
        dias_obra = p.dias_extra + C.DIAS_INCLUIDOS if p.dias_extra else 0
        ls, av = lineas_levante(db, cliente, tamano, p.completado_en.date() if p.completado_en else hoy(),
                                dias_en_obra=dias_obra, sobrepeso_t=sobrepeso,
                                descripcion=f"· {p.obra.nombre} · conduce {p.conduce_num}")
        lineas += [(l.concepto, l.cuenta, l.cantidad, l.precio, p.id) for l in ls]
        avisos += av
    f = _crear_factura(db, cliente, lineas, es_prueba=all(p.es_prueba for p in pedidos))
    for p in pedidos:
        p.factura_id = f.id
    for a in set(avisos):
        registrar(db, BOT, "aviso_precio", a, "aviso")
    return f


def facturar_quincena(db: Session, corte: date | None = None) -> list[Factura]:
    corte = corte or hoy()
    out = []
    for cliente in db.scalars(select(Cliente).where(Cliente.facturacion == "quincenal")):
        pendientes = list(db.scalars(select(Pedido).where(
            Pedido.cliente_id == cliente.id, Pedido.estado == "completado", Pedido.factura_id.is_(None),
            Pedido.tipo != "entrega")))
        if pendientes:
            out.append(_facturar_pedidos(db, cliente, pendientes))
    return out


def facturar_cargo(db: Session, cliente: Cliente, cargos: list[tuple[str, str, float, float]],
                   pedido: Pedido | None = None) -> Factura:
    return _crear_factura(db, cliente, [(c, cta, q, p, pedido.id if pedido else None) for c, cta, q, p in cargos])


def enviar_factura(db: Session, f: Factura) -> None:
    c = f.cliente
    enlace = enlace_documento("factura", f.id)
    texto = (f"ObraLimpia – {ecf.TIPOS.get(f.tipo_ecf, f.tipo_ecf)} {f.encf}\n"
             f"Total: {rd(f.total)} (ITBIS incluido). Vence: {f.vence:%d/%m/%Y}.\n"
             f"Factura y comprobantes: {enlace}\n"
             "Pago por transferencia a la cuenta de ObraLimpia, SRL. El personal de ruta no recibe efectivo.")
    if c.correo_facturacion or c.correo:
        enviar(db, "correo", c.correo_facturacion or c.correo, texto, asunto=f"Factura {f.encf} – ObraLimpia",
               bot=BOT, relacion=f"factura:{f.id}", adjunto=enlace)
    if c.telefono and c.whatsapp_optin:
        enviar(db, "whatsapp", c.telefono, texto, bot=BOT, relacion=f"factura:{f.id}")
    f.ultima_accion_cobro = "envio_factura"


# --------------------------------------------------------------------------- saldos y pagos
def saldo(db: Session, f: Factura) -> float:
    aplicado = sum(float(a.monto) for a in db.scalars(select(AplicacionPago).where(AplicacionPago.factura_id == f.id)))
    notas = sum(float(n.total) for n in db.scalars(select(Factura).where(
        Factura.factura_modificada_id == f.id, Factura.tipo_ecf == "E34", Factura.estado != "anulada")))
    return round(float(f.total) - aplicado - notas, 2)


def facturas_abiertas(db: Session, cliente: Cliente | None = None) -> list[Factura]:
    q = select(Factura).where(Factura.estado == "emitida", Factura.tipo_ecf != "E34").order_by(Factura.fecha)
    if cliente:
        q = q.where(Factura.cliente_id == cliente.id)
    return [f for f in db.scalars(q) if saldo(db, f) > 0.005]


def registrar_pago(db: Session, cliente: Cliente, fecha: date, monto: float, *, itbis_retenido: float = 0,
                   isr_retenido: float = 0, referencia: str = "", comprobante_retencion: bool = False,
                   medio: str = "transferencia", conciliado: bool = False) -> Pago:
    """Aplica el pago a las facturas más viejas. Sin comprobante, las retenciones no saldan la factura."""
    ret_aplicable = (itbis_retenido + isr_retenido) if comprobante_retencion else 0
    p = Pago(cliente_id=cliente.id, cliente=cliente, fecha=fecha, monto_recibido=monto,
             itbis_retenido=itbis_retenido if comprobante_retencion else 0,
             isr_retenido=isr_retenido if comprobante_retencion else 0, medio=medio, referencia=referencia,
             comprobante_retencion=comprobante_retencion, conciliado=conciliado, es_prueba=cliente.es_prueba)
    db.add(p)
    disponible = round(monto + ret_aplicable, 2)
    for f in facturas_abiertas(db, cliente):
        if disponible <= 0.005:
            break
        s = saldo(db, f)
        m = min(s, disponible)
        p.aplicaciones.append(AplicacionPago(factura_id=f.id, monto=m))
        db.flush()
        disponible = round(disponible - m, 2)
        if saldo(db, f) <= 0.005:
            f.estado = "pagada"
    db.flush()
    conta.asiento_pago(db, p)
    if (itbis_retenido or isr_retenido) and not comprobante_retencion:
        enviar(db, "correo", cliente.correo_facturacion or cliente.correo or "",
               f"Recibimos su pago {referencia}. Para aplicar la retención de {rd(itbis_retenido + isr_retenido)} "
               "necesitamos el comprobante de retención. ¿Nos lo envía?", asunto="Comprobante de retención",
               bot=BOT, relacion=f"cliente:{cliente.id}")
    if cliente.estado in ("solo_contado", "suspendido") and not facturas_vencidas(db, cliente, 15):
        registrar(db, BOT, "cliente_al_dia", f"{cliente.nombre} saldó; revisar reactivación", "aviso")
    registrar(db, BOT, "pago_registrado", f"{cliente.nombre} {rd(monto)} ref {referencia}")
    return p


def _aplicar_anticipos(db: Session, f: Factura) -> None:
    """Si el cliente pagó por adelantado (primer levante), el anticipo salda la factura nueva."""
    if f.tipo_ecf == "E34":
        return
    aplicado_total = 0.0
    for pago in db.scalars(select(Pago).where(Pago.cliente_id == f.cliente_id).order_by(Pago.fecha, Pago.id)):
        libre = round(float(pago.monto_recibido) + float(pago.itbis_retenido) + float(pago.isr_retenido)
                      - sum(float(x.monto) for x in pago.aplicaciones), 2)
        pendiente = saldo(db, f)
        if libre <= 0.005 or pendiente <= 0.005:
            continue
        m = round(min(libre, pendiente), 2)
        pago.aplicaciones.append(AplicacionPago(factura_id=f.id, monto=m))
        db.flush()
        aplicado_total += m
    if aplicado_total:
        cxc = conta.CXC_VINCULADAS if f.cliente.parte_vinculada else conta.CXC
        conta.registrar_asiento(db, f.fecha, f"Aplica anticipo a {f.encf}",
                                [(conta.ANTICIPOS_CLIENTES, aplicado_total, 0, f.cliente.nombre),
                                 (cxc, 0, aplicado_total, f.cliente.nombre)],
                                origen="anticipo", origen_id=f.id, es_prueba=f.es_prueba)
        if saldo(db, f) <= 0.005:
            f.estado = "pagada"


def pago_reportado(db: Session, cliente: Cliente, texto: str) -> str:
    from app.bots.despacho import avisar_supervisor

    avisar_supervisor(db, f"{cliente.nombre} reporta un pago: {texto}. Se aplicará al conciliar el banco.")
    return "Gracias. Lo aplicamos en cuanto aparezca en el banco y le enviamos la confirmación."


# --------------------------------------------------------------------------- escalera de cobro
def dias_vencido(f: Factura, ref: date | None = None) -> int:
    return ((ref or hoy()) - f.fecha).days


def facturas_vencidas(db: Session, cliente: Cliente, dias: int) -> list[Factura]:
    return [f for f in facturas_abiertas(db, cliente) if dias_vencido(f) >= dias]


ORDEN_ESCALERA = [paso for _, paso, _ in C.ESCALERA_COBRO]


def escalera(db: Session) -> dict[str, int]:
    """Corre una vez al día. Cada factura avanza a lo sumo un escalón por día."""
    hechos: dict[str, int] = {}
    for f in facturas_abiertas(db):
        d = dias_vencido(f)
        actual = ORDEN_ESCALERA.index(f.ultima_accion_cobro) if f.ultima_accion_cobro in ORDEN_ESCALERA else -1
        for dia, paso, requiere in C.ESCALERA_COBRO:
            idx = ORDEN_ESCALERA.index(paso)
            if d >= dia and idx > actual:
                _paso_cobro(db, f, paso, requiere, saldo(db, f))
                hechos[paso] = hechos.get(paso, 0) + 1
                break
    return hechos


def _paso_cobro(db: Session, f: Factura, paso: str, requiere: bool, pendiente: float) -> None:
    c = f.cliente
    tel = c.telefono if c.whatsapp_optin else None
    if paso == "envio_factura":
        enviar_factura(db, f)
        return
    if paso == "recordatorio_amable":
        if tel:
            enviar(db, "whatsapp", tel, f"Saludos de ObraLimpia. Le recordamos la factura {f.encf} por {rd(pendiente)}, "
                   f"que vence el {f.vence:%d/%m}. Si ya pagó, ignore este mensaje.", bot=BOT, relacion=f"factura:{f.id}")
        f.ultima_accion_cobro = paso
        return
    if paso == "aviso_vencimiento":
        enviar(db, "correo", c.correo_facturacion or c.correo or "",
               f"La factura {f.encf} por {rd(pendiente)} venció hoy. Le agradecemos el pago o la fecha en que lo hará.",
               asunto=f"Factura {f.encf} vencida", bot=BOT, relacion=f"factura:{f.id}")
        from app.bots.despacho import avisar_supervisor

        avisar_supervisor(db, f"Factura {f.encf} de {c.nombre} vence hoy ({rd(pendiente)}). Toca llamada al contacto de pagos.")
        f.ultima_accion_cobro = paso
        return
    titulos = {
        "aviso_escrito_solo_contado": "Aviso escrito y pasar a solo contado",
        "suspension_y_aviso_retiro": "Suspender servicio y avisar retiro de cajas",
        "retiro_cajas_e_intimacion": "Retirar cajas y carta de intimación",
        "cobro_legal": "Enviar a cobro legal",
    }
    solicitar(db, "paso_cobro", "cobros", f"{titulos[paso]}: {c.nombre}",
              f"Factura {f.encf} de {f.fecha:%d/%m/%Y}, {dias_vencido(f)} días, saldo {rd(pendiente)}.",
              {"factura_id": f.id, "paso": paso}, bot=BOT, monto=pendiente, es_prueba=f.es_prueba,
              clave_unica=f"cobro:{f.id}:{paso}")
    f.ultima_accion_cobro = paso  # no repetir la solicitud; si se rechaza, la factura queda en este escalón


@accion("paso_cobro")
def _accion_paso_cobro(db: Session, payload: dict) -> str:
    f = db.get(Factura, payload["factura_id"])
    c, paso, pendiente = f.cliente, payload["paso"], saldo(db, f)
    if pendiente <= 0.005:
        return "La factura ya está saldada; no se hizo nada."
    correo = c.correo_facturacion or c.correo or ""
    if paso == "aviso_escrito_solo_contado":
        c.estado = "solo_contado"
        enviar(db, "correo", correo, f"Su factura {f.encf} tiene 30 días y un saldo de {rd(pendiente)}. "
               "Desde hoy los nuevos levantes se programan solo con pago al contado hasta ponerse al día.",
               asunto="Aviso de saldo vencido – ObraLimpia", bot=BOT, relacion=f"factura:{f.id}")
        return "Cliente pasa a solo contado; aviso enviado."
    if paso == "suspension_y_aviso_retiro":
        c.estado = "suspendido"
        enviar(db, "correo", correo, f"Por el saldo vencido de {rd(pendiente)} (45 días) suspendemos el servicio. "
               "Si no se regulariza en 15 días retiraremos las cajas de sus obras.",
               asunto="Suspensión de servicio – ObraLimpia", bot=BOT, relacion=f"factura:{f.id}")
        return "Servicio suspendido; aviso de retiro enviado."
    if paso == "retiro_cajas_e_intimacion":
        from app.bots.despacho import registrar_pedido

        n = 0
        for caja in db.scalars(select(Caja).where(Caja.ubicacion == "obra")):
            if caja.obra and caja.obra.cliente_id == c.id:
                p, _ = registrar_pedido(db, c, caja.obra, "retiro", caja.tamano_yd3, canal="interno",
                                        nota="Retiro por cobro (día 60)")
                p.estado = "recibido"  # el retiro por cobro no se retiene por la suspensión
                n += 1
        enviar(db, "correo", correo, f"Intimación de pago: saldo de {rd(pendiente)} con 60 días de vencido. "
               "Retiramos las cajas y, sin pago, el caso pasa a cobro legal.",
               asunto="Intimación de pago – ObraLimpia", bot=BOT, relacion=f"factura:{f.id}")
        return f"{n} retiros programados; carta de intimación enviada (revisar con el abogado)."
    if paso == "cobro_legal":
        from app.bots.despacho import avisar_supervisor

        avisar_supervisor(db, f"Enviar a cobro legal: {c.nombre}, factura {f.encf}, {rd(pendiente)}.")
        return "Caso marcado para cobro legal; el abogado recibe el expediente del supervisor."
    return "Paso desconocido."


# --------------------------------------------------------------------------- notas de crédito
def solicitar_nota_credito(db: Session, f: Factura, monto_sin_itbis: float, motivo: str, bot: str = BOT):
    return solicitar(db, "emitir_nota_credito", "precios", f"Nota de crédito a {f.cliente.nombre}",
                     f"Sobre {f.encf}: {rd(monto_sin_itbis)} más ITBIS. Motivo: {motivo}",
                     {"factura_id": f.id, "monto": monto_sin_itbis, "motivo": motivo}, bot=bot,
                     monto=monto_sin_itbis, es_prueba=f.es_prueba)


@accion("emitir_nota_credito")
def _accion_nota_credito(db: Session, payload: dict) -> str:
    f = db.get(Factura, payload["factura_id"])
    nc = _crear_factura(db, f.cliente, [(f"Nota de crédito: {payload['motivo']}", "4.05", 1, payload["monto"], None)],
                        tipo="E34", modifica=f, es_prueba=f.es_prueba)
    if saldo(db, f) <= 0.005:
        f.estado = "pagada"
    return f"Nota de crédito {nc.encf} emitida."


# --------------------------------------------------------------------------- conciliación bancaria
def importar_estado_cuenta(db: Session, contenido: str) -> list[MovimientoBanco]:
    """CSV con columnas fecha (AAAA-MM-DD o DD/MM/AAAA), descripcion, monto, referencia."""
    nuevos = []
    for fila in csv.DictReader(io.StringIO(contenido)):
        f = (fila.get("fecha") or "").strip()
        fecha = date.fromisoformat(f) if "-" in f else date(int(f[6:10]), int(f[3:5]), int(f[0:2]))
        monto = float(str(fila.get("monto", "0")).replace(",", ""))
        ref = (fila.get("referencia") or "").strip() or None
        ya = db.scalar(select(MovimientoBanco).where(MovimientoBanco.fecha == fecha, MovimientoBanco.monto == monto,
                                                     MovimientoBanco.referencia == ref))
        if ya:
            continue
        m = MovimientoBanco(fecha=fecha, descripcion=(fila.get("descripcion") or "").strip(), monto=monto, referencia=ref)
        db.add(m)
        nuevos.append(m)
    db.flush()
    return nuevos


def conciliar(db: Session) -> dict[str, int]:
    """Empareja depósitos con facturas abiertas por monto exacto (neto o total) y nombre del cliente."""
    res = {"pagos_creados": 0, "sin_emparejar": 0}
    for m in db.scalars(select(MovimientoBanco).where(MovimientoBanco.conciliado_tipo.is_(None), MovimientoBanco.monto > 0)):
        candidatas = []
        for f in facturas_abiertas(db):
            s = saldo(db, f)
            nombre = f.cliente.nombre.lower().split()[0]
            if abs(s - float(m.monto)) < 0.01 or (nombre in m.descripcion.lower() and float(m.monto) <= s + 0.01):
                candidatas.append(f)
        clientes = {f.cliente_id for f in candidatas}
        if len(clientes) == 1:
            f = candidatas[0]
            p = registrar_pago(db, f.cliente, m.fecha, float(m.monto), referencia=m.referencia or m.descripcion,
                               conciliado=True)
            m.conciliado_tipo, m.conciliado_id = "pago", p.id
            enviar(db, "whatsapp", f.cliente.telefono if f.cliente.whatsapp_optin else "",
                   f"Recibimos su pago de {rd(m.monto)}. Gracias.", bot=BOT, relacion=f"pago:{p.id}")
            res["pagos_creados"] += 1
        else:
            res["sin_emparejar"] += 1
    if res["sin_emparejar"]:
        registrar(db, BOT, "conciliacion_pendiente", f"{res['sin_emparejar']} depósitos sin emparejar", "aviso")
    return res


# --------------------------------------------------------------------------- indicadores
def indicadores(db: Session) -> dict:
    abiertas = facturas_abiertas(db)
    cartera = sum(saldo(db, f) for f in abiertas)
    mas_45 = sum(saldo(db, f) for f in abiertas if dias_vencido(f) > 45)
    pagadas = list(db.scalars(select(Factura).where(Factura.estado == "pagada", Factura.tipo_ecf != "E34")))
    dias_cobro = []
    for f in pagadas:
        fechas = [a.pago.fecha for a in db.scalars(select(AplicacionPago).where(AplicacionPago.factura_id == f.id))]
        if fechas:
            dias_cobro.append((max(fechas) - f.fecha).days)
    return {
        "cartera": round(cartera, 2),
        "pct_mas_45": round(100 * mas_45 / cartera, 1) if cartera else 0.0,
        "dias_promedio_cobro": round(sum(dias_cobro) / len(dias_cobro), 1) if dias_cobro else None,
        "facturas_abiertas": len(abiertas),
    }
