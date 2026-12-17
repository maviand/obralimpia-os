"""Bot de CRM y ventas: prospectos, seguimientos, cotizaciones y paso a cliente.

Reglas (respuestas D1–D8):
- Correo en frío solo con plantillas que el supervisor aprobó una vez.
- WhatsApp solo a quien ya escribió o dio su número (exigencia de Meta).
- Seguimientos los días 2, 7, 14 y 30 después del último contacto; luego mensual hasta un "no".
- Precio de lanzamiento lo puede ofrecer el bot; contratos de volumen (>10 levantes/mes) requieren aprobación.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from dateutil.relativedelta import relativedelta
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config as C
from app.aprobaciones import accion, solicitar
from app.core import ahora, hoy, rd, registrar, siguiente_numero
from app.integrations import ia
from app.integrations.mensajeria import enviar
from app.models import (
    Actividad, Cliente, Contrato, Cotizacion, Mensaje, Obra, PlantillaMensaje, Prospecto,
)
from app.precios import itbis

BOT = "crm"
CADENCIA = [2, 7, 14, 30]
ETAPAS = ["nuevo", "contactado", "visita", "cotizado", "negociacion", "ganado", "perdido"]
ETAPAS_ABIERTAS = ETAPAS[:5]


def proximo_seguimiento(desde: date, hechos: int) -> date:
    if hechos < len(CADENCIA):
        return desde + timedelta(days=CADENCIA[hechos] - (CADENCIA[hechos - 1] if hechos else 0))
    return desde + relativedelta(months=1)


def anotar(db: Session, prospecto: Prospecto | None, tipo: str, resumen: str, por: str = f"bot:{BOT}",
           cliente: Cliente | None = None) -> Actividad:
    a = Actividad(prospecto_id=prospecto.id if prospecto else None, cliente_id=cliente.id if cliente else None,
                  tipo=tipo, resumen=resumen, por=por, fecha=ahora(),
                  es_prueba=bool(prospecto and prospecto.es_prueba))
    db.add(a)
    if prospecto and tipo in ("visita", "llamada", "correo", "whatsapp", "cotizacion"):
        prospecto.ultimo_contacto = hoy()
    return a


# --------------------------------------------------------------------------- entrada de prospectos
def atender_desconocido(db: Session, msg: Mensaje) -> str:
    """Un número que no es cliente escribe por WhatsApp: se vuelve prospecto y se le responde."""
    tel = msg.contraparte
    p = db.scalar(select(Prospecto).where(Prospecto.telefono == tel))
    intent = ia.interpretar_mensaje(msg.cuerpo, "Número desconocido, posible cliente nuevo")
    if p is None:
        p = Prospecto(empresa="(por identificar)", telefono=tel, fuente="whatsapp_entrante", etapa="contactado",
                      whatsapp_optin=True, proximo_seguimiento=hoy() + timedelta(days=1),
                      notas=intent.get("resumen"))
        db.add(p)
        db.flush()
    p.whatsapp_optin = True
    anotar(db, p, "whatsapp", f"Escribió: {msg.cuerpo[:300]}")
    precios = "; ".join(f"{t} yd³: RD${v.precio:,} ({v.ideal_para.lower()})" for t, v in C.TARIFARIO.items())
    respuesta = ia.redactar(
        "Responde a un posible cliente nuevo. Da el precio si lo pide, explica en una línea que cada levante "
        "incluye entrega, 7 días en obra, retiro, vertido autorizado y comprobante, y pide nombre de la empresa, "
        "obra y complejo para preparar el contrato.",
        f"Mensaje: {msg.cuerpo}\nTarifario 2027 sin ITBIS: {precios}\nLanzamiento: caja de 20 yd³ a "
        f"RD${C.PRECIO_LANZAMIENTO_20YD:,} los primeros 4 meses (contratos firmados hasta el 30/06/2027).",
        "Gracias por escribir a ObraLimpia. Cada levante incluye entrega, 7 días en obra, retiro, vertido "
        f"autorizado y comprobante. Caja de 20 yd³: RD${C.TARIFARIO[20].precio:,} más ITBIS "
        f"(lanzamiento RD${C.PRECIO_LANZAMIENTO_20YD:,}). ¿Nos dice su empresa, la obra y el complejo?",
    )
    enviar(db, msg.canal, tel, respuesta, bot=BOT, relacion=f"prospecto:{p.id}")
    registrar(db, BOT, "prospecto_entrante", f"#{p.id} {tel}: {intent.get('resumen')}")
    return respuesta


def crear_prospecto(db: Session, empresa: str, **datos) -> Prospecto:
    p = Prospecto(empresa=empresa, proximo_seguimiento=datos.pop("proximo_seguimiento", hoy()), **datos)
    db.add(p)
    db.flush()
    anotar(db, p, "nota", f"Prospecto creado ({p.fuente})")
    return p


def registrar_visita(db: Session, p: Prospecto, resumen: str, por: str, levantes_mes: float | None = None) -> None:
    anotar(db, p, "visita", resumen, por=por)
    if ETAPAS.index(p.etapa) < ETAPAS.index("visita"):
        p.etapa = "visita"
    if levantes_mes:
        p.levantes_mes_estimados = levantes_mes
    p.seguimientos_hechos = 0
    p.proximo_seguimiento = proximo_seguimiento(hoy(), 0)


# --------------------------------------------------------------------------- seguimientos
PLANTILLAS_BASE = {
    "presentacion": ("correo", "Cajas para escombros en {zona} – ObraLimpia",
                     "Saludos, {contacto}.\n\nSomos ObraLimpia, cajas para escombros en Casa de Campo, Cap Cana, "
                     "Punta Cana y Miches. Cada levante incluye entrega, 7 días en obra, retiro, vertido en sitio "
                     "autorizado y comprobante de disposición.\n\nCaja de 20 yd³: RD$20,000 más ITBIS por levante; "
                     "precio de lanzamiento RD$16,000 los primeros 4 meses.\nPida el cambio antes de las 12:00 y lo "
                     "hacemos hoy.\n\n¿Le parece si pasamos por {empresa} esta semana?\n\nObraLimpia, SRL"),
    "seguimiento": ("correo", "Seguimiento – cajas para escombros para {empresa}",
                    "Saludos, {contacto}.\n\nLe escribo para dar seguimiento a nuestra conversación. Si tiene obra "
                    "activa en {zona}, podemos dejar la primera caja esta semana.\n\nObraLimpia, SRL"),
    "seguimiento_wa": ("whatsapp", None,
                       "Saludos, {contacto}. Le escribe ObraLimpia. ¿Le dejamos la primera caja esta semana en su obra?"),
}


def asegurar_plantillas(db: Session) -> None:
    for clave, (canal, asunto, cuerpo) in PLANTILLAS_BASE.items():
        if db.scalar(select(PlantillaMensaje).where(PlantillaMensaje.clave == clave)) is None:
            db.add(PlantillaMensaje(clave=clave, canal=canal, asunto=asunto, cuerpo=cuerpo, aprobada=False))
    db.flush()


def _plantilla(db: Session, clave: str) -> PlantillaMensaje | None:
    pl = db.scalar(select(PlantillaMensaje).where(PlantillaMensaje.clave == clave))
    if pl and not pl.aprobada:
        solicitar(db, "aprobar_plantilla", "precios", f"Aprobar plantilla '{clave}' ({pl.canal})",
                  (pl.asunto or "") + "\n\n" + pl.cuerpo, {"plantilla_id": pl.id}, bot=BOT,
                  clave_unica=f"plantilla:{pl.id}")
        return None
    return pl


@accion("aprobar_plantilla")
def _accion_aprobar_plantilla(db: Session, payload: dict) -> str:
    pl = db.get(PlantillaMensaje, payload["plantilla_id"])
    pl.aprobada = True
    return f"Plantilla '{pl.clave}' aprobada; el bot ya puede usarla."


def _rellenar(texto: str, p: Prospecto) -> str:
    return texto.format(contacto=p.contacto or "estimado(a)", empresa=p.empresa, zona=p.zona or "el este")


def seguimientos_del_dia(db: Session) -> dict[str, int]:
    res = {"correo": 0, "whatsapp": 0, "sin_canal": 0, "plantilla_pendiente": 0}
    q = select(Prospecto).where(Prospecto.etapa.in_(ETAPAS_ABIERTAS), Prospecto.no_contactar.is_(False),
                                Prospecto.proximo_seguimiento <= hoy())
    for p in db.scalars(q):
        primera = p.seguimientos_hechos == 0 and p.etapa == "nuevo"
        enviado = False
        if p.whatsapp_optin and p.telefono:
            pl = _plantilla(db, "seguimiento_wa")
            if pl:
                enviar(db, "whatsapp", p.telefono, _rellenar(pl.cuerpo, p), bot=BOT, relacion=f"prospecto:{p.id}",
                       plantilla_whatsapp="seguimiento_obralimpia")
                anotar(db, p, "whatsapp", "Seguimiento automático por WhatsApp")
                res["whatsapp"] += 1
                enviado = True
            else:
                res["plantilla_pendiente"] += 1
        elif p.correo:
            pl = _plantilla(db, "presentacion" if primera else "seguimiento")
            if pl:
                enviar(db, "correo", p.correo, _rellenar(pl.cuerpo, p), asunto=_rellenar(pl.asunto or "", p),
                       bot=BOT, relacion=f"prospecto:{p.id}")
                anotar(db, p, "correo", f"{'Presentación' if primera else 'Seguimiento'} automático por correo")
                res["correo"] += 1
                enviado = True
            else:
                res["plantilla_pendiente"] += 1
        else:
            res["sin_canal"] += 1
        if enviado:
            if p.etapa == "nuevo":
                p.etapa = "contactado"
            p.seguimientos_hechos += 1
            p.proximo_seguimiento = proximo_seguimiento(hoy(), p.seguimientos_hechos)
    registrar(db, BOT, "seguimientos", str(res))
    return res


def agenda_visitas(db: Session, dias: int = 7) -> list[Prospecto]:
    """Prospectos para visitar cara a cara (meta del plan: 15 visitas por semana)."""
    q = select(Prospecto).where(Prospecto.etapa.in_(["nuevo", "contactado", "cotizado", "negociacion"]),
                                Prospecto.no_contactar.is_(False)).order_by(
        Prospecto.levantes_mes_estimados.desc().nulls_last(), Prospecto.proximo_seguimiento)
    return list(db.scalars(q.limit(15)))


def agenda_ics(prospectos: list[Prospecto], inicio: date) -> str:
    """Archivo .ics para importar en Google Calendar: 3 visitas por día hábil desde las 9:00."""
    lineas = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ObraLimpia OS//CRM//ES"]
    d, slot = inicio, 0
    for i, p in enumerate(prospectos):
        while d.weekday() > 4:
            d += timedelta(days=1)
        h = datetime.combine(d, datetime.min.time()).replace(hour=9 + 2 * slot)
        fin = h + timedelta(hours=1)
        lineas += ["BEGIN:VEVENT", f"UID:obralimpia-visita-{p.id}-{d:%Y%m%d}", f"DTSTAMP:{h:%Y%m%dT%H%M%S}",
                   f"DTSTART;TZID=America/Santo_Domingo:{h:%Y%m%dT%H%M%S}",
                   f"DTEND;TZID=America/Santo_Domingo:{fin:%Y%m%dT%H%M%S}",
                   f"SUMMARY:Visita ObraLimpia – {p.empresa}",
                   f"LOCATION:{p.zona or ''}",
                   f"DESCRIPTION:Contacto: {p.contacto or ''} {p.telefono or ''}. Etapa: {p.etapa}.", "END:VEVENT"]
        slot += 1
        if slot == 3:
            slot, d = 0, d + timedelta(days=1)
    lineas.append("END:VCALENDAR")
    return "\r\n".join(lineas)


# --------------------------------------------------------------------------- cotizaciones
def cotizar(db: Session, p: Prospecto, tamanos: dict[int, int], *, lanzamiento: bool = True,
            levantes_mes: float | None = None) -> Cotizacion:
    """tamanos = {20: 4} → 4 levantes de 20 yd³ por mes (estimado)."""
    lineas = []
    for t, cant in tamanos.items():
        precio = C.PRECIO_LANZAMIENTO_20YD if (t == 20 and lanzamiento and hoy() <= C.LANZAMIENTO_FIRMA_HASTA) else C.TARIFARIO[t].precio
        nota = " (lanzamiento, primeros 4 meses)" if precio != C.TARIFARIO[t].precio else ""
        lineas.append({"concepto": f"Levante caja {t} yd³{nota}", "cantidad": cant, "precio": precio})
    sub = round(sum(l["cantidad"] * l["precio"] for l in lineas), 2)
    cot = Cotizacion(numero=siguiente_numero(db, "cotizacion", "COT-{n:04d}"), prospecto_id=p.id, fecha=hoy(),
                     valida_hasta=hoy() + timedelta(days=30), lineas=lineas, precio_lanzamiento=lanzamiento,
                     subtotal=sub, itbis=itbis(sub), total=round(sub + itbis(sub), 2), es_prueba=p.es_prueba)
    db.add(cot)
    db.flush()
    volumen = levantes_mes or sum(tamanos.values())
    if volumen > C.CONTRATO_VOLUMEN_LEVANTES_MES:
        cot.estado = "por_aprobar"
        solicitar(db, "enviar_cotizacion", "precios", f"Contrato de volumen: {p.empresa} ({volumen:g} levantes/mes)",
                  f"{cot.numero}: {rd(cot.total)} con ITBIS. Más de {C.CONTRATO_VOLUMEN_LEVANTES_MES} levantes al mes: "
                  "el tarifario pide precio especial por escrito. Ajuste precios en la cotización antes de aprobar.",
                  {"cotizacion_id": cot.id}, bot=BOT, monto=float(cot.total), es_prueba=p.es_prueba)
    else:
        _enviar_cotizacion(db, cot)
    p.etapa = "cotizado" if ETAPAS.index(p.etapa) < ETAPAS.index("cotizado") else p.etapa
    return cot


def _enviar_cotizacion(db: Session, cot: Cotizacion) -> None:
    from app.core import enlace_documento

    p = cot.prospecto
    enlace = enlace_documento("cotizacion", cot.id)
    texto = (f"Cotización {cot.numero} de ObraLimpia para {p.empresa}: {rd(cot.total)} con ITBIS. "
             f"Válida hasta el {cot.valida_hasta:%d/%m/%Y}. Detalle: {enlace}")
    if p.correo:
        enviar(db, "correo", p.correo, texto, asunto=f"Cotización {cot.numero} – ObraLimpia", bot=BOT,
               relacion=f"cotizacion:{cot.id}", adjunto=enlace)
    if p.telefono and p.whatsapp_optin:
        enviar(db, "whatsapp", p.telefono, texto, bot=BOT, relacion=f"cotizacion:{cot.id}")
    cot.estado = "enviada"
    anotar(db, p, "cotizacion", f"{cot.numero} enviada por {rd(cot.total)}")
    p.seguimientos_hechos = 0
    p.proximo_seguimiento = proximo_seguimiento(hoy(), 0)


@accion("enviar_cotizacion")
def _accion_enviar_cotizacion(db: Session, payload: dict) -> str:
    cot = db.get(Cotizacion, payload["cotizacion_id"])
    _enviar_cotizacion(db, cot)
    return f"{cot.numero} enviada."


# --------------------------------------------------------------------------- paso a cliente
def convertir_en_cliente(db: Session, p: Prospecto, *, rnc: str | None, tipo: str = "empresa",
                         obra_nombre: str, complejo: str | None = None, parte_vinculada: bool = False,
                         lanzamiento: bool = True) -> tuple[Cliente, Contrato]:
    c = Cliente(nombre=p.empresa, rnc=rnc, tipo=tipo, contacto=p.contacto, telefono=p.telefono, correo=p.correo,
                correo_facturacion=p.correo, parte_vinculada=parte_vinculada,
                prepago_requerido=not parte_vinculada, limite_credito=C.LIMITE_CREDITO_DEFECTO,
                whatsapp_optin=p.whatsapp_optin or bool(p.telefono), es_prueba=p.es_prueba)
    db.add(c)
    db.flush()
    db.add(Obra(cliente_id=c.id, nombre=obra_nombre, complejo=complejo, contacto_obra=p.contacto,
                telefono_obra=p.telefono, es_prueba=p.es_prueba))
    contrato = Contrato(cliente_id=c.id, numero=siguiente_numero(db, "contrato", "CON-01-{n:04d}"),
                        precio_lanzamiento=lanzamiento and hoy() <= C.LANZAMIENTO_FIRMA_HASTA,
                        estado="enviado", es_prueba=p.es_prueba)
    db.add(contrato)
    p.etapa, p.cliente_id = "ganado", c.id
    anotar(db, p, "nota", f"Ganado: cliente #{c.id}, contrato {contrato.numero} enviado para firma")
    db.flush()
    if rnc:
        from app.bots import cumplimiento

        c.rnc_validado = cumplimiento.validar_rnc(db, rnc) is not None
        if not c.rnc_validado:
            registrar(db, BOT, "rnc_no_encontrado", f"{c.nombre}: RNC {rnc} no está en el padrón cargado", "aviso")
    registrar(db, BOT, "cliente_nuevo", f"{c.nombre} · contrato {contrato.numero}")
    return c, contrato


def marcar_contrato_firmado(db: Session, contrato: Contrato, fecha: date, por: str) -> None:
    contrato.estado, contrato.fecha_firma = "vigente", fecha
    anotar(db, None, "nota", f"Contrato {contrato.numero} firmado el {fecha:%d/%m/%Y}", por=por, cliente=contrato.cliente)


def embudo(db: Session) -> dict[str, int]:
    out = {e: 0 for e in ETAPAS}
    for (e,) in db.execute(select(Prospecto.etapa)):
        out[e] = out.get(e, 0) + 1
    return out
