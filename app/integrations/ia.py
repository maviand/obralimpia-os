"""Claude como cerebro de los bots.

Se usa para dos cosas acotadas:
  1. entender mensajes libres (WhatsApp, correo) y devolver JSON con la intención;
  2. redactar mensajes en la voz de ObraLimpia (manual de marca MAR-01, sección Voz).

Sin ANTHROPIC_API_KEY, cada función cae a reglas fijas para que el sistema siga operando.
Nada de lo que Claude devuelve mueve dinero por sí solo: las reglas de aprobación se aplican después.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.config import MATERIALES_PROHIBIDOS, TARIFARIO, settings

log = logging.getLogger(__name__)

VOZ = (
    "Eres el asistente de ObraLimpia, SRL, empresa de cajas para escombros (roll-off) en el este de "
    "República Dominicana: Casa de Campo, Cap Cana, Punta Cana y Miches. Voz de marca: frases cortas, "
    "números concretos, de usted con clientes y autoridades, ninguna promesa que la flota no pueda cumplir. "
    "Ejemplos de la voz: 'Cambiamos su caja hoy si nos escribe antes de las 12:00.', "
    "'RD$20,000 más ITBIS por levante.', 'Comprobante de vertido en cada levante.' "
    "Nunca digas 'soluciones integrales' ni 'precios competitivos'. Si el cliente escribe en inglés, responde en inglés."
)

ESQUEMA_INTENCION = {
    "type": "object",
    "additionalProperties": False,
    "required": ["intencion", "tipo_operacion", "tamano_yd3", "obra_texto", "material", "urgente", "resumen", "idioma"],
    "properties": {
        "intencion": {"type": "string", "enum": [
            "pedido", "cotizacion", "pago_reportado", "queja", "cancelacion", "pregunta", "saludo", "otro"]},
        "tipo_operacion": {"type": "string", "enum": ["entrega", "cambio", "retiro", "ninguna"]},
        "tamano_yd3": {"type": "integer", "description": "10, 15, 20 o 30; 0 si no lo dice"},
        "obra_texto": {"type": "string", "description": "Obra, villa, lote o complejo mencionado; vacío si no hay"},
        "material": {"type": "string", "description": "Material que dice que va en la caja; vacío si no dice"},
        "urgente": {"type": "boolean"},
        "resumen": {"type": "string", "description": "Una línea en español para el registro"},
        "idioma": {"type": "string", "enum": ["es", "en"]},
    },
}

_client = None


def disponible() -> bool:
    return bool(settings.anthropic_api_key)


def _cliente():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return _client


def _llamar(system: str, contenido: str, *, esquema: dict | None = None, max_tokens: int = 2000) -> str | None:
    """Una llamada a Claude. Devuelve el texto o None si no hay clave, hay error o hubo rechazo."""
    if not disponible():
        return None
    kwargs: dict[str, Any] = {
        "model": settings.claude_model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": contenido}],
        "output_config": {"effort": "low"},
        # Si el modelo declina, la API reintenta en el modelo de respaldo dentro de la misma llamada.
        "betas": ["server-side-fallback-2026-07-01"],
        "fallbacks": "default",
    }
    if esquema:
        kwargs["output_config"]["format"] = {"type": "json_schema", "schema": esquema}
    try:
        resp = _cliente().beta.messages.create(**kwargs)
    except Exception as exc:  # red, cuota, clave inválida: el bot sigue con reglas
        log.warning("Claude no disponible: %s", exc)
        return None
    if resp.stop_reason == "refusal":
        log.warning("Claude declinó la solicitud")
        return None
    texto = "".join(b.text for b in resp.content if b.type == "text")
    return texto or None


# --------------------------------------------------------------------------- intención
def interpretar_mensaje(texto: str, contexto: str = "") -> dict:
    """Clasifica un mensaje entrante de cliente o prospecto."""
    salida = _llamar(
        VOZ + "\nClasifica el mensaje del cliente. Responde solo con el JSON pedido.",
        f"Contexto del remitente: {contexto or 'desconocido'}\n\nMensaje:\n{texto}",
        esquema=ESQUEMA_INTENCION, max_tokens=1000,
    )
    if salida:
        try:
            datos = json.loads(salida)
            if datos.get("tamano_yd3") not in TARIFARIO:
                datos["tamano_yd3"] = 0
            return datos
        except json.JSONDecodeError:
            log.warning("JSON inválido de Claude: %s", salida[:200])
    return interpretar_con_reglas(texto)


def interpretar_con_reglas(texto: str) -> dict:
    t = texto.lower()
    idioma = "en" if re.search(r"\b(hello|hi|please|dumpster|pick ?up|container|swap)\b", t) else "es"
    tipo = "ninguna"
    if re.search(r"\b(cambio|cambiar|cambi[oa]|llena|swap|exchange)\b", t):
        tipo = "cambio"
    elif re.search(r"\b(retir|recoger|llevarse|pick ?up|remove)\w*", t):
        tipo = "retiro"
    elif re.search(r"\b(necesito|quiero|traer|llevar|mandar|enviar|need|deliver)\w*.*\b(caja|bote|contenedor|container|dumpster)", t):
        tipo = "entrega"
    if tipo != "ninguna":
        intencion = "pedido"
    elif re.search(r"\b(precio|cu[aá]nto|cotiza|price|quote|cost)\w*", t):
        intencion = "cotizacion"
    elif re.search(r"\b(pagu[eé]|transfer[ií]|deposit|paid|pago realizado)\w*", t):
        intencion = "pago_reportado"
    elif re.search(r"\b(cancel)\w*", t):
        intencion = "cancelacion"
    elif re.search(r"\b(queja|mal|problema|da[ñn]o|complain)\w*", t):
        intencion = "queja"
    elif re.search(r"^(hola|buen[oa]s|hi|hello)\b", t):
        intencion = "saludo"
    else:
        intencion = "pregunta" if "?" in t else "otro"
    m = re.search(r"\b(10|15|20|30)\s*(yd|yardas|yards|y)", t)
    tamano = int(m.group(1)) if m else 0
    material = next((p for p in MATERIALES_PROHIBIDOS if p.rstrip("s") in t), "")
    return {
        "intencion": intencion, "tipo_operacion": tipo, "tamano_yd3": tamano, "obra_texto": "",
        "material": material, "urgente": bool(re.search(r"\b(urgente|ya|hoy|asap|today)\b", t)),
        "resumen": texto[:120], "idioma": idioma,
    }


# --------------------------------------------------------------------------- redacción
def redactar(instruccion: str, datos: str, plantilla_respaldo: str) -> str:
    """Redacta un mensaje corto en la voz de la marca; si no hay Claude, usa la plantilla."""
    salida = _llamar(
        VOZ + "\nEscribe solo el texto del mensaje, sin saludo de cierre largo ni comillas. Máximo 6 líneas.",
        f"Tarea: {instruccion}\n\nDatos:\n{datos}",
        max_tokens=1500,
    )
    return (salida or plantilla_respaldo).strip()


# --------------------------------------------------------------------------- búsqueda web
def buscar_web(pregunta: str, *, dominios: list[str] | None = None, max_busquedas: int = 5) -> tuple[str, list[str]] | None:
    """Pregunta a Claude con búsqueda web. Devuelve (respuesta, urls consultadas) o None sin Claude."""
    if not disponible():
        return None
    herramienta: dict[str, Any] = {"type": "web_search_20260318", "name": "web_search", "max_uses": max_busquedas}
    if dominios:
        herramienta["allowed_domains"] = dominios
    mensajes: list[dict[str, Any]] = [{"role": "user", "content": pregunta}]
    try:
        for _ in range(3):  # pause_turn: el servidor pide continuar el mismo turno
            resp = _cliente().beta.messages.create(
                model=settings.claude_model, max_tokens=4000, messages=mensajes, tools=[herramienta],
                system="Responde en español, breve y con cifras exactas. Indica la fecha de lo que encuentres.",
                output_config={"effort": "low"}, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            )
            if resp.stop_reason != "pause_turn":
                break
            mensajes = [mensajes[0], {"role": "assistant", "content": resp.content}]
    except Exception as exc:
        log.warning("Búsqueda web no disponible: %s", exc)
        return None
    if resp.stop_reason == "refusal":
        return None
    texto = "".join(b.text for b in resp.content if b.type == "text")
    urls: list[str] = []
    for b in resp.content:
        if b.type == "web_search_tool_result" and isinstance(b.content, list):
            urls += [r.url for r in b.content if getattr(r, "url", None)]
    return texto, list(dict.fromkeys(urls))
