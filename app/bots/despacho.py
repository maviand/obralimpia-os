"""Bot de despacho: pedidos, ruta de las 12:00, camión, conduces y control de cajas.

Sigue el Manual de operaciones (07 Operaciones/01): pedido antes de las 12:00 = cambio el mismo día;
ruta cerrada a las 12:00 y enviada a las 12:30 si el supervisor no la cambia; aviso al cliente el
día 6; cada levante deja conduce firmado y ticket de vertido.
"""
from __future__ import annotations

import math
import secrets
from datetime import date, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import config as C
from app.aprobaciones import accion, solicitar
from app.core import ahora, hoy, leer_ajuste, registrar, siguiente_numero
from app.integrations import ia
from app.integrations.mensajeria import enviar
from app.models import (
    Caja, Cliente, Compra, Mensaje, Obra, Pedido, PersonalRuta, Proveedor, Ruta, SitioVertido,
)

BOT = "despacho"


# --------------------------------------------------------------------------- utilidades
def distancia_km(a: tuple[float, float] | None, b: tuple[float, float] | None) -> float:
    if not a or not b or None in a or None in b:
        return 0.0
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def es_dia_operativo(d: date) -> bool:
    return d.weekday() in C.HORARIO_DESPACHO


def siguiente_dia_operativo(d: date) -> date:
    d = d + timedelta(days=1)
    while not es_dia_operativo(d):
        d += timedelta(days=1)
    return d


def fecha_servicio(recibido: datetime) -> date:
    """Antes de las 12:00 en día operativo: hoy. Después: el siguiente día operativo."""
    d = recibido.date()
    if es_dia_operativo(d) and recibido.time() < C.HORA_CORTE_PEDIDOS:
        return d
    return siguiente_dia_operativo(d)


def en_horario(momento: datetime) -> bool:
    h = C.HORARIO_DESPACHO.get(momento.weekday())
    return bool(h and h[0] <= momento.time() < h[1])


def hub(db: Session) -> tuple[float, float] | None:
    v = leer_ajuste(db, "hub")
    return (v["lat"], v["lng"]) if v and v.get("lat") is not None else None


def sitio_principal(db: Session) -> SitioVertido | None:
    return db.scalar(select(SitioVertido).where(SitioVertido.alterno.is_(False)).order_by(SitioVertido.id))


def telefono_supervisor(db: Session) -> str:
    return (leer_ajuste(db, "supervisor") or {}).get("telefono", "")


def _norm_tel(t: str | None) -> str:
    d = "".join(c for c in (t or "") if c.isdigit())
    return d[-10:]


def buscar_remitente(db: Session, telefono: str):
    """Devuelve ('cliente', Cliente, Obra|None) | ('ruta', PersonalRuta) | ('proveedor', Proveedor) | ('desconocido',)."""
    tel = _norm_tel(telefono)
    if not tel:
        return ("desconocido",)
    for o in db.scalars(select(Obra).where(Obra.activa.is_(True), Obra.telefono_obra.is_not(None))):
        if _norm_tel(o.telefono_obra) == tel:
            return ("cliente", o.cliente, o)
    for c in db.scalars(select(Cliente).where(Cliente.telefono.is_not(None))):
        if _norm_tel(c.telefono) == tel:
            return ("cliente", c, None)
    for p in db.scalars(select(PersonalRuta).where(PersonalRuta.activo.is_(True))):
        if _norm_tel(p.telefono) == tel:
            return ("ruta", p)
    for p in db.scalars(select(Proveedor).where(Proveedor.categoria == "camion")):
        if _norm_tel(p.telefono) == tel:
            return ("proveedor", p)
    return ("desconocido",)


def _usuario_interno(db: Session, telefono: str):
    """Supervisor o socio que escribe desde su WhatsApp registrado (el del supervisor está en Ajustes)."""
    from app.models import Usuario

    tel = _norm_tel(telefono)
    if not tel:
        return None
    for u in db.scalars(select(Usuario).where(Usuario.activo.is_(True))):
        if _norm_tel(u.telefono) == tel:
            return u
    if _norm_tel(telefono_supervisor(db)) == tel:
        return db.scalar(select(Usuario).where(Usuario.rol == "supervisor", Usuario.activo.is_(True)))
    return None


def _enlace_bandeja() -> str:
    from app.config import settings

    return f"{settings.base_url}/bandeja"


def avisar_supervisor(db: Session, texto: str, relacion: str | None = None) -> None:
    enviar(db, "whatsapp", telefono_supervisor(db), f"[ObraLimpia OS] {texto}", bot=BOT, relacion=relacion)


# --------------------------------------------------------------------------- pedidos
def _elegir_obra(cliente: Cliente, obra: Obra | None, texto: str) -> Obra | None:
    if obra:
        return obra
    activas = [o for o in cliente.obras if o.activa]
    if len(activas) == 1:
        return activas[0]
    t = texto.lower()
    coincidencias = [o for o in activas if o.nombre.lower() in t or (o.complejo and o.complejo.lower() in t)]
    return coincidencias[0] if len(coincidencias) == 1 else None


def tiene_contrato_vigente(cliente: Cliente) -> bool:
    return any(c.estado == "vigente" for c in cliente.contratos)


def registrar_pedido(
    db: Session, cliente: Cliente, obra: Obra, tipo: str, tamano: int, *, canal: str = "whatsapp",
    material: str = "", nota: str = "", recibido: datetime | None = None,
) -> tuple[Pedido, str]:
    """Crea el pedido y devuelve (pedido, respuesta para el cliente)."""
    recibido = recibido or ahora()
    if tamano not in C.TARIFARIO:
        tamano = _tamano_en_obra(db, obra) or 20
    p = Pedido(cliente_id=cliente.id, obra_id=obra.id, tipo=tipo, tamano_yd3=tamano, canal=canal,
               material=material or None, nota=nota or None, recibido_en=recibido,
               fecha_programada=fecha_servicio(recibido), es_prueba=cliente.es_prueba)
    db.add(p)
    db.flush()

    prohibido = next((m for m in C.MATERIALES_PROHIBIDOS if material and m.rstrip("s") in material.lower()), None)
    if prohibido:
        p.estado = "por_aprobar"
        registrar(db, BOT, "material_prohibido", f"Pedido #{p.id}: {material}", "aviso")
        return p, (f"Recibido. {prohibido.capitalize()} no puede ir en la caja: no lo podemos levantar así. "
                   f"Lista completa: {', '.join(C.MATERIALES_PROHIBIDOS)}. ¿Lo separan y confirmamos?")

    if cliente.estado == "suspendido":
        p.estado = "por_aprobar"
        solicitar(db, "liberar_pedido", "cobros", f"Cliente suspendido pide {tipo}: {cliente.nombre}",
                  f"{cliente.nombre} tiene el servicio suspendido por cobros. Pide {tipo} en {obra.nombre}.",
                  {"pedido_id": p.id}, bot=BOT, es_prueba=p.es_prueba)
        return p, "Recibido. Su cuenta tiene saldo pendiente; un supervisor le escribe hoy para coordinar."

    sin_contrato = not tiene_contrato_vigente(cliente)
    falta_prepago = cliente.prepago_requerido and not _tiene_levante_previo(db, cliente)
    if sin_contrato or falta_prepago or cliente.estado == "solo_contado":
        p.estado = "por_aprobar"
        razon = ("contrato CON-01 sin firmar" if sin_contrato else
                 "primer levante por adelantado" if falta_prepago else "cliente solo de contado (día 30+)")
        solicitar(db, "liberar_pedido", "credito", f"Pedido retenido ({razon}): {cliente.nombre}",
                  f"{cliente.nombre} pide {tipo} de {tamano} yd³ en {obra.nombre}. Retenido por {razon} "
                  "(política FIS-02). Aprobar cuando esté el contrato o el pago.",
                  {"pedido_id": p.id}, bot=BOT, es_prueba=p.es_prueba)
        if sin_contrato:
            return p, ("Recibido. Para programar necesitamos el contrato de servicio firmado; "
                       "se lo enviamos ahora junto con los datos de pago.")
        return p, (f"Recibido. Lo programamos en cuanto recibamos el pago por adelantado de "
                   f"RD${C.TARIFARIO[tamano].precio:,} más ITBIS. Le enviamos los datos de la cuenta.")

    if tipo == "entrega" and not cajas_disponibles(db, tamano):
        p.estado = "por_aprobar"
        solicitar(db, "liberar_pedido", "flota", f"Sin cajas de {tamano} yd³ en el hub",
                  f"Pedido #{p.id} de {cliente.nombre} necesita caja de {tamano} yd³ y no hay en el hub.",
                  {"pedido_id": p.id}, bot=BOT, es_prueba=p.es_prueba)
        return p, f"Recibido. Hoy no tenemos caja de {tamano} yd³ libre; le confirmamos fecha en menos de 2 horas."

    p.estado = "recibido"
    dia = "hoy" if p.fecha_programada == recibido.date() else f"el {p.fecha_programada:%d/%m}"
    verbo = {"entrega": "Llevamos su caja", "cambio": "Cambiamos su caja", "retiro": "Retiramos su caja"}[tipo]
    registrar(db, BOT, "pedido_registrado", f"#{p.id} {tipo} {tamano}yd³ {cliente.nombre} / {obra.nombre}")
    return p, f"{verbo} de {tamano} yd³ {dia} en {obra.nombre}. Le avisamos cuando el camión vaya en camino."


def _tiene_levante_previo(db: Session, cliente: Cliente) -> bool:
    return db.scalar(select(Pedido.id).where(Pedido.cliente_id == cliente.id, Pedido.estado == "completado")) is not None


def _tamano_en_obra(db: Session, obra: Obra) -> int | None:
    c = db.scalar(select(Caja).where(Caja.obra_id == obra.id, Caja.ubicacion == "obra"))
    return c.tamano_yd3 if c else None


def cajas_disponibles(db: Session, tamano: int) -> list[Caja]:
    return list(db.scalars(select(Caja).where(Caja.ubicacion == "hub", Caja.estado == "apta",
                                              Caja.tamano_yd3 == tamano).order_by(Caja.numero)))


def procesar_entrante(db: Session, msg: Mensaje) -> str | None:
    """Atiende un WhatsApp/SMS entrante. Devuelve la respuesta enviada (o None)."""
    msg.estado = "procesado"
    usuario = _usuario_interno(db, msg.contraparte)
    if usuario is not None:
        from app.aprobaciones import comando_whatsapp

        respuesta = comando_whatsapp(db, usuario, msg.cuerpo) or (
            "Para aprobar responda SÍ y el número (ej. SÍ 12); para rechazar, NO 12 y el motivo. "
            f"Pendientes en la bandeja: {_enlace_bandeja()}")
        enviar(db, "whatsapp", msg.contraparte, respuesta, bot="aprobaciones")
        return respuesta
    quien = buscar_remitente(db, msg.contraparte)
    if quien[0] == "proveedor":
        return _respuesta_proveedor(db, msg)
    if quien[0] == "ruta":
        avisar_supervisor(db, f"Mensaje de {quien[1].nombre} ({quien[1].rol}): {msg.cuerpo}")
        return None
    if quien[0] == "desconocido":
        from app.bots import crm  # un número nuevo es un prospecto

        return crm.atender_desconocido(db, msg)

    _, cliente, obra = quien
    intent = ia.interpretar_mensaje(msg.cuerpo, f"Cliente {cliente.nombre}; obras: "
                                    + ", ".join(o.nombre for o in cliente.obras if o.activa))
    registrar(db, BOT, "mensaje_cliente", f"{cliente.nombre}: {intent.get('resumen')}")
    respuesta: str
    if intent["intencion"] == "pedido" and intent["tipo_operacion"] != "ninguna":
        obra_sel = _elegir_obra(cliente, obra, intent.get("obra_texto", "") + " " + msg.cuerpo)
        if obra_sel is None:
            nombres = "; ".join(o.nombre for o in cliente.obras if o.activa) or "ninguna registrada"
            respuesta = f"Con gusto. ¿Para cuál obra? Tenemos registradas: {nombres}."
        else:
            _, respuesta = registrar_pedido(db, cliente, obra_sel, intent["tipo_operacion"], intent["tamano_yd3"],
                                            material=intent.get("material", ""), nota=msg.cuerpo)
    elif intent["intencion"] == "pago_reportado":
        from app.bots import cobros

        respuesta = cobros.pago_reportado(db, cliente, msg.cuerpo)
    elif intent["intencion"] in ("queja", "cancelacion"):
        avisar_supervisor(db, f"{intent['intencion'].upper()} de {cliente.nombre}: {msg.cuerpo}")
        respuesta = "Recibido. El supervisor le escribe personalmente en los próximos minutos."
    else:
        respuesta = ia.redactar(
            "Responde la consulta del cliente. Si pide precio, usa el tarifario. Si no sabes, di que el supervisor responde hoy.",
            f"Cliente: {cliente.nombre}\nMensaje: {msg.cuerpo}\nTarifario (sin ITBIS): "
            + ", ".join(f"{t} yd³ RD${v.precio:,}" for t, v in C.TARIFARIO.items()),
            "Recibido, gracias. Pida el cambio antes de las 12:00 y lo hacemos hoy. "
            "Si es otra consulta, el supervisor le responde hoy.",
        )
    if not en_horario(ahora()):
        respuesta += " (Estamos fuera de horario; lo programamos al abrir.)"
    enviar(db, msg.canal, msg.contraparte, respuesta, bot=BOT, relacion=f"cliente:{cliente.id}")
    return respuesta


# --------------------------------------------------------------------------- ruta
def armar_ruta(db: Session, fecha: date | None = None) -> Ruta | None:
    """Cierre de las 12:00: agrupa pedidos del día, asigna cajas, ordena y pide aprobación."""
    fecha = fecha or hoy()
    pedidos = list(db.scalars(select(Pedido).where(
        Pedido.estado == "recibido", Pedido.fecha_programada <= fecha, Pedido.ruta_id.is_(None))))
    if not pedidos:
        registrar(db, BOT, "ruta_vacia", f"Sin pedidos para {fecha:%d/%m/%Y}")
        return None
    ruta = db.scalar(select(Ruta).where(Ruta.fecha == fecha, Ruta.estado.in_(["propuesta", "aprobada"])))
    if ruta is None:
        ruta = Ruta(fecha=fecha, estado="propuesta", token_app=secrets.token_urlsafe(24),
                    codigo_dia_camion=siguiente_numero(db, "dia_camion", "C-{n:03d}"),
                    es_prueba=all(p.es_prueba for p in pedidos))
        aux = db.scalar(select(PersonalRuta).where(PersonalRuta.rol == "auxiliar", PersonalRuta.activo.is_(True)))
        chofer = db.scalar(select(PersonalRuta).where(PersonalRuta.rol == "chofer", PersonalRuta.activo.is_(True)))
        ruta.auxiliar_id = aux.id if aux else None
        ruta.chofer_id = chofer.id if chofer else None
        prov = db.scalar(select(Proveedor).where(Proveedor.categoria == "camion"))
        ruta.costo_camion = prov.tarifa_dia if prov else None
        db.add(ruta)
        db.flush()

    sitio = sitio_principal(db)
    destino = (sitio.lat, sitio.lng) if sitio else hub(db)
    avisos = []
    # Entregas primero (salen del hub con cajas vacías); luego levantes de la obra más lejana del vertedero a la más cercana.
    pedidos.sort(key=lambda p: (p.tipo != "entrega", -distancia_km((p.obra.lat, p.obra.lng), destino)))
    reservadas: set[int] = set()
    for i, p in enumerate(pedidos, start=1):
        p.ruta_id, p.orden, p.estado = ruta.id, i, "programado"
        if p.tipo in ("entrega", "cambio"):
            libre = next((c for c in cajas_disponibles(db, p.tamano_yd3) if c.id not in reservadas), None)
            if libre:
                p.caja_entregada_id = libre.id
                reservadas.add(libre.id)
            else:
                avisos.append(f"Pedido #{p.id}: no hay caja vacía de {p.tamano_yd3} yd³ en el hub.")
        if p.tipo in ("cambio", "retiro"):
            en_obra = db.scalar(select(Caja).where(Caja.obra_id == p.obra_id, Caja.ubicacion == "obra"))
            p.caja_retirada_id = en_obra.id if en_obra else None
            if not en_obra:
                avisos.append(f"Pedido #{p.id}: no hay caja registrada en {p.obra.nombre}.")
        p.sitio_vertido_id = sitio.id if (sitio and p.tipo != "entrega") else None

    levantes = sum(1 for p in pedidos if p.tipo != "entrega")
    if levantes < 2 and len(pedidos) == 1:
        avisos.append("Un solo servicio: evaluar moverlo a mañana con acuerdo del cliente (meta ≥ 2.4 por día de camión).")
    detalle = "\n".join(f"{p.orden}. {p.tipo} {p.tamano_yd3} yd³ · {p.cliente.nombre} · {p.obra.nombre}" for p in pedidos)
    if avisos:
        detalle += "\n\nAvisos:\n" + "\n".join(avisos)
    envio = datetime.combine(fecha, C.HORA_ENVIO_RUTA)
    solicitar(db, "enviar_ruta", "ruta", f"Ruta {fecha:%d/%m} · {len(pedidos)} servicios",
              detalle, {"ruta_id": ruta.id}, bot=BOT, monto=float(ruta.costo_camion or 0),
              auto_aprobar_en=envio if ahora() < envio else ahora(), es_prueba=ruta.es_prueba,
              clave_unica=f"ruta:{ruta.id}")
    registrar(db, BOT, "ruta_propuesta", f"Ruta #{ruta.id} {fecha}: {len(pedidos)} servicios")
    return ruta


@accion("enviar_ruta")
def _accion_enviar_ruta(db: Session, payload: dict) -> str:
    ruta = db.get(Ruta, payload["ruta_id"])
    if ruta is None or ruta.estado not in ("propuesta", "aprobada"):
        return "La ruta ya no está pendiente."
    ruta.estado = "enviada"
    ruta.camion_solicitado_en = ahora()
    paradas = "\n".join(
        f"{p.orden}. {p.tipo.upper()} {p.tamano_yd3} yd³ – {p.obra.nombre}"
        + (f" ({p.obra.complejo})" if p.obra.complejo else "")
        for p in ruta.pedidos)
    from app.config import settings

    enlace = f"{settings.base_url}/ruta/{ruta.token_app}"
    if ruta.auxiliar_id:
        aux = db.get(PersonalRuta, ruta.auxiliar_id)
        enviar(db, aux.canal_preferido, aux.telefono,
               f"Ruta {ruta.fecha:%d/%m} ({ruta.codigo_dia_camion}):\n{paradas}\nAbra la app de ruta: {enlace}",
               bot=BOT, relacion=f"ruta:{ruta.id}")
    if ruta.chofer_id:
        ch = db.get(PersonalRuta, ruta.chofer_id)
        enviar(db, ch.canal_preferido, ch.telefono, f"ObraLimpia – ruta {ruta.fecha:%d/%m}:\n{paradas}",
               bot=BOT, relacion=f"ruta:{ruta.id}")
    prov = db.scalar(select(Proveedor).where(Proveedor.categoria == "camion"))
    if prov:
        cuerpo = (f"ObraLimpia solicita camión de gancho con chofer para el {ruta.fecha:%d/%m/%Y} "
                  f"({len(ruta.pedidos)} servicios, salida del hub). Responda SÍ para confirmar o NO si no tiene camión.")
        enviar(db, "whatsapp", prov.telefono, cuerpo, bot=BOT, relacion=f"ruta:{ruta.id}")
        if prov.correo:
            enviar(db, "correo", prov.correo, cuerpo, asunto=f"Solicitud de camión {ruta.fecha:%d/%m/%Y}",
                   bot=BOT, relacion=f"ruta:{ruta.id}")
    for p in ruta.pedidos:
        tel = p.obra.telefono_obra or p.cliente.telefono
        dia = "hoy" if ruta.fecha == hoy() else f"el {ruta.fecha:%d/%m}"
        enviar(db, "whatsapp", tel, f"Su {p.tipo} de caja en {p.obra.nombre} está programado para {dia}. "
               "Le avisamos cuando el camión vaya en camino. Por favor deje libre el acceso.",
               bot=BOT, relacion=f"pedido:{p.id}")
    registrar(db, BOT, "ruta_enviada", f"Ruta #{ruta.id} enviada a auxiliar, chofer, proveedor y clientes")
    return f"Ruta enviada ({len(ruta.pedidos)} servicios)."


@accion("liberar_pedido")
def _accion_liberar_pedido(db: Session, payload: dict) -> str:
    p = db.get(Pedido, payload["pedido_id"])
    if p is None or p.estado != "por_aprobar":
        return "El pedido ya no está retenido."
    p.estado = "recibido"
    if p.fecha_programada < hoy():
        p.fecha_programada = fecha_servicio(ahora())
    enviar(db, "whatsapp", p.obra.telefono_obra or p.cliente.telefono,
           f"Confirmado: su {p.tipo} de caja de {p.tamano_yd3} yd³ queda programado para el {p.fecha_programada:%d/%m}.",
           bot=BOT, relacion=f"pedido:{p.id}")
    return f"Pedido #{p.id} liberado para el {p.fecha_programada:%d/%m}."


def _respuesta_proveedor(db: Session, msg: Mensaje) -> str | None:
    texto = msg.cuerpo.strip().lower()
    ruta = db.scalar(select(Ruta).where(Ruta.estado == "enviada", Ruta.camion_confirmado.is_(False))
                     .order_by(Ruta.fecha))
    if ruta is None:
        avisar_supervisor(db, f"Mensaje del proveedor del camión: {msg.cuerpo}")
        return None
    if texto.startswith(("si", "sí", "ok", "confirm", "dale", "yes")):
        ruta.camion_confirmado = True
        registrar(db, BOT, "camion_confirmado", f"Ruta #{ruta.id}")
        respuesta = f"Gracias, camión confirmado para el {ruta.fecha:%d/%m}."
    else:
        avisar_supervisor(db, f"El proveedor NO confirma el camión para el {ruta.fecha:%d/%m}: {msg.cuerpo}. "
                          "Buscar reemplazo; si no hay en 2 horas, el bot avisará a los clientes.", f"ruta:{ruta.id}")
        respuesta = "Entendido, gracias por avisar."
    enviar(db, "whatsapp", msg.contraparte, respuesta, bot=BOT, relacion=f"ruta:{ruta.id}")
    return respuesta


def vigilar_camion(db: Session) -> None:
    """Si el proveedor no confirma en 2 horas, alerta al supervisor (una sola vez por ruta)."""
    limite = ahora() - timedelta(hours=C.HORAS_ESPERA_CONFIRMACION_CAMION)
    for r in db.scalars(select(Ruta).where(Ruta.estado == "enviada", Ruta.camion_confirmado.is_(False),
                                           Ruta.camion_solicitado_en <= limite)):
        clave = f"alerta_camion:{r.id}"
        if leer_ajuste(db, clave):
            continue
        from app.core import guardar_ajuste

        guardar_ajuste(db, clave, True)
        avisar_supervisor(db, f"El camión del {r.fecha:%d/%m} no está confirmado después de 2 horas. "
                          "Llame al proveedor o busque reemplazo.", f"ruta:{r.id}")


# --------------------------------------------------------------------------- app de ruta
def marcar_en_camino(db: Session, pedido: Pedido) -> None:
    if pedido.estado == "programado":
        pedido.estado = "en_ruta"
        if pedido.ruta and pedido.ruta.estado == "enviada":
            pedido.ruta.estado = "en_curso"
        enviar(db, "whatsapp", pedido.obra.telefono_obra or pedido.cliente.telefono,
               f"El camión de ObraLimpia va en camino a {pedido.obra.nombre}.", bot=BOT, relacion=f"pedido:{pedido.id}")


def completar_parada(
    db: Session, pedido: Pedido, *, firma_nombre: str, firma_png: str | None, fotos: list[str],
    ticket_vertido: str | None = None, peso_t: float | None = None, lat: float | None = None, lng: float | None = None,
) -> Pedido:
    if pedido.estado in ("completado", "fallido", "cancelado"):
        return pedido
    momento = ahora()
    pedido.conduce_num = pedido.conduce_num or siguiente_numero(db, "conduce", "OL-C-{n:05d}")
    pedido.firma_nombre, pedido.firma_png, pedido.fotos = firma_nombre, firma_png, list(fotos or [])
    pedido.ticket_vertido_num, pedido.peso_t = ticket_vertido, peso_t
    pedido.lat_cierre, pedido.lng_cierre = lat, lng
    pedido.completado_en, pedido.estado = momento, "completado"

    if pedido.caja_retirada_id:
        caja = db.get(Caja, pedido.caja_retirada_id)
        if caja.desde:
            pedido.dias_extra = max(0, (momento.date() - caja.desde).days - C.DIAS_INCLUIDOS)
        caja.ubicacion, caja.obra_id, caja.desde = "hub", None, momento.date()
        caja.lat, caja.lng = hub(db) or (None, None)
        caja.aviso_dia6_enviado = False
    if pedido.caja_entregada_id:
        caja = db.get(Caja, pedido.caja_entregada_id)
        caja.ubicacion, caja.obra_id, caja.desde = "obra", pedido.obra_id, momento.date()
        caja.lat, caja.lng = (lat, lng) if lat is not None else (pedido.obra.lat, pedido.obra.lng)
        caja.aviso_dia6_enviado = False
        if pedido.obra.lat is None and lat is not None:
            pedido.obra.lat, pedido.obra.lng = lat, lng
    registrar(db, BOT, "parada_completada", f"Pedido #{pedido.id} conduce {pedido.conduce_num}")

    if pedido.tipo != "entrega":
        from app.bots import cobros

        cobros.facturar_pedido(db, pedido)
    _cerrar_ruta_si_termino(db, pedido.ruta)
    return pedido


def fallar_parada(db: Session, pedido: Pedido, motivo: str, fotos: list[str]) -> Pedido:
    pedido.estado, pedido.motivo_fallo, pedido.fotos = "fallido", motivo, list(fotos or [])
    pedido.completado_en = ahora()
    solicitar(db, "cobrar_viaje_fallido", "precios", f"Viaje fallido: {pedido.cliente.nombre}",
              f"{pedido.obra.nombre}: {motivo}. Fotos: {len(fotos or [])}. Cargo según tarifario: RD${C.CARGO_VIAJE_FALLIDO:,}.",
              {"pedido_id": pedido.id}, bot=BOT, monto=C.CARGO_VIAJE_FALLIDO, es_prueba=pedido.es_prueba)
    enviar(db, "whatsapp", pedido.obra.telefono_obra or pedido.cliente.telefono,
           f"No pudimos completar el servicio en {pedido.obra.nombre}: {motivo}. "
           "Escríbanos para reprogramar.", bot=BOT, relacion=f"pedido:{pedido.id}")
    _cerrar_ruta_si_termino(db, pedido.ruta)
    return pedido


@accion("cobrar_viaje_fallido")
def _accion_viaje_fallido(db: Session, payload: dict) -> str:
    from app.bots import cobros

    p = db.get(Pedido, payload["pedido_id"])
    f = cobros.facturar_cargo(db, p.cliente, [("Viaje fallido " + (p.motivo_fallo or ""), "4.03", 1, C.CARGO_VIAJE_FALLIDO)],
                              pedido=p)
    return f"Facturado {f.encf}."


def _cerrar_ruta_si_termino(db: Session, ruta: Ruta | None) -> None:
    if ruta and all(p.estado in ("completado", "fallido", "cancelado") for p in ruta.pedidos):
        ruta.estado = "cerrada"
        hechos = sum(1 for p in ruta.pedidos if p.estado == "completado" and p.tipo != "entrega")
        registrar(db, BOT, "ruta_cerrada", f"Ruta #{ruta.id}: {hechos} levantes")
        _causar_costos_ruta(db, ruta)


def _causar_costos_ruta(db: Session, ruta: Ruta) -> None:
    """Registra el día de camión y el vertido como costos (el pago queda en la bandeja de Manuel)."""
    from app.bots import contabilidad as bot_conta

    if not any(p.estado in ("completado", "fallido") for p in ruta.pedidos):
        return
    if db.scalar(select(Compra).where(Compra.ruta_id == ruta.id)):
        return  # ya causados
    prov = db.scalar(select(Proveedor).where(Proveedor.categoria == "camion"))
    if prov and ruta.costo_camion:
        bot_conta.registrar_compra(db, prov, ruta.fecha, f"Día de camión con chofer · ruta {ruta.codigo_dia_camion}",
                                   float(ruta.costo_camion), 0, ncf=None, ncf_pendiente=True, ruta_id=ruta.id,
                                   es_prueba=ruta.es_prueba)
    cargas: dict[int, int] = {}
    for p in ruta.pedidos:
        if p.estado == "completado" and p.tipo != "entrega" and p.sitio_vertido_id:
            cargas[p.sitio_vertido_id] = cargas.get(p.sitio_vertido_id, 0) + 1
    for sid, n in cargas.items():
        sitio = db.get(SitioVertido, sid)
        if not sitio.tarifa_carga:
            continue
        prov_sitio = db.get(Proveedor, sitio.proveedor_id) if sitio.proveedor_id else None
        if prov_sitio is None:
            registrar(db, BOT, "vertido_sin_proveedor", f"{sitio.nombre}: {n} cargas sin proveedor asignado", "aviso")
            continue
        bot_conta.registrar_compra(db, prov_sitio, ruta.fecha, f"Vertido de {n} carga(s) · ruta {ruta.codigo_dia_camion}",
                                   n * float(sitio.tarifa_carga), 0, ncf=None, ncf_pendiente=True, ruta_id=ruta.id,
                                   es_prueba=ruta.es_prueba)


# --------------------------------------------------------------------------- control diario de cajas
def revisar_cajas(db: Session) -> int:
    """Aviso al cliente el día 6 en obra (días extra desde el día 8)."""
    n = 0
    for caja in db.scalars(select(Caja).where(Caja.ubicacion == "obra", Caja.desde.is_not(None),
                                              Caja.aviso_dia6_enviado.is_(False))):
        dias = (hoy() - caja.desde).days
        if dias >= C.DIA_AVISO_DIAS_EXTRA and caja.obra:
            enviar(db, "whatsapp", caja.obra.telefono_obra or caja.obra.cliente.telefono,
                   f"Su caja {caja.numero} lleva {dias} días en {caja.obra.nombre}. Desde el día 8 cada día "
                   f"adicional cuesta RD${C.CARGO_DIA_EXTRA:,}. ¿Programamos el cambio o el retiro?",
                   bot=BOT, relacion=f"caja:{caja.id}")
            caja.aviso_dia6_enviado = True
            n += 1
    for caja in db.scalars(select(Caja).where(Caja.proximo_mantenimiento.is_not(None),
                                              Caja.proximo_mantenimiento <= hoy(), Caja.ubicacion == "hub")):
        registrar(db, BOT, "mantenimiento_pendiente", f"{caja.numero}: mantenimiento preventivo vencido", "aviso")
    return n


def pedidos_abiertos(db: Session) -> list[Pedido]:
    return list(db.scalars(select(Pedido).where(or_(
        Pedido.estado.in_(["recibido", "por_aprobar", "programado", "en_ruta"]))).order_by(Pedido.fecha_programada)))
