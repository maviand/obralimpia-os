"""Envío de WhatsApp, SMS y correo.

Todo mensaje pasa por la tabla `mensajes`. En modo sandbox se guarda con estado
"sandbox" y no sale; en modo live se envía por el proveedor del canal.
"""
from __future__ import annotations

import smtplib
from email.message import EmailMessage

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.core import ahora, registrar
from app.models import Mensaje

WHATSAPP_API = "https://graph.facebook.com/v21.0"


def enviar(
    db: Session, canal: str, destino: str, cuerpo: str, *, asunto: str | None = None,
    bot: str | None = None, relacion: str | None = None, adjunto: str | None = None,
    plantilla_whatsapp: str | None = None,
) -> Mensaje:
    """Registra y envía un mensaje. Nunca lanza: un fallo queda en el mensaje y en el registro."""
    msg = Mensaje(
        direccion="saliente", canal=canal, contraparte=destino, asunto=asunto, cuerpo=cuerpo,
        bot=bot, relacion=relacion, adjunto=adjunto, creado=ahora(),
    )
    db.add(msg)
    db.flush()
    if not destino:
        msg.estado, msg.error = "fallido", "Sin destino"
        return msg
    if settings.modo != "live":
        msg.estado = "sandbox"
        return msg
    try:
        if canal == "whatsapp":
            msg.proveedor_msg_id = _whatsapp(destino, cuerpo, plantilla_whatsapp)
        elif canal == "sms":
            msg.proveedor_msg_id = _sms(destino, cuerpo)
        elif canal == "correo":
            _correo(destino, asunto or "ObraLimpia", cuerpo)
        else:
            raise ValueError(f"Canal desconocido: {canal}")
        msg.estado = "enviado"
    except Exception as exc:  # el bot sigue; el supervisor ve el fallo
        msg.estado, msg.error = "fallido", str(exc)[:500]
        registrar(db, bot or "mensajeria", "envio_fallido", f"{canal} a {destino}: {exc}", "error")
    return msg


def _whatsapp(destino: str, cuerpo: str, plantilla: str | None) -> str:
    if not (settings.whatsapp_token and settings.whatsapp_phone_id):
        raise RuntimeError("WhatsApp no configurado (WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID)")
    numero = "".join(c for c in destino if c.isdigit())
    if plantilla:
        # Fuera de la ventana de 24 h, Meta solo permite plantillas aprobadas.
        data = {"messaging_product": "whatsapp", "to": numero, "type": "template",
                "template": {"name": plantilla, "language": {"code": "es"},
                             "components": [{"type": "body", "parameters": [{"type": "text", "text": cuerpo}]}]}}
    else:
        data = {"messaging_product": "whatsapp", "to": numero, "type": "text", "text": {"body": cuerpo}}
    r = httpx.post(
        f"{WHATSAPP_API}/{settings.whatsapp_phone_id}/messages", json=data, timeout=20,
        headers={"Authorization": f"Bearer {settings.whatsapp_token}"},
    )
    r.raise_for_status()
    return r.json()["messages"][0]["id"]


def _sms(destino: str, cuerpo: str) -> str:
    if not (settings.twilio_sid and settings.twilio_token and settings.twilio_from):
        raise RuntimeError("SMS no configurado (TWILIO_*)")
    r = httpx.post(
        f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_sid}/Messages.json",
        data={"To": destino, "From": settings.twilio_from, "Body": cuerpo[:1500]},
        auth=(settings.twilio_sid, settings.twilio_token), timeout=20,
    )
    r.raise_for_status()
    return r.json()["sid"]


def _correo(destino: str, asunto: str, cuerpo: str) -> None:
    if not (settings.smtp_user and settings.smtp_password):
        raise RuntimeError("Correo no configurado (SMTP_USER, SMTP_PASSWORD)")
    em = EmailMessage()
    em["From"] = f"ObraLimpia <{settings.correo_remitente}>"
    em["To"] = destino
    em["Subject"] = asunto
    em.set_content(cuerpo)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as s:
        s.starttls()
        s.login(settings.smtp_user, settings.smtp_password)
        s.send_message(em)


def registrar_entrante(db: Session, canal: str, origen: str, cuerpo: str, proveedor_id: str | None = None) -> Mensaje:
    msg = Mensaje(direccion="entrante", canal=canal, contraparte=origen, cuerpo=cuerpo,
                  estado="recibido", proveedor_msg_id=proveedor_id, creado=ahora())
    db.add(msg)
    db.flush()
    return msg
