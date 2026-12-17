"""Firma de Meta en el webhook, freno de claves y aprobaciones por WhatsApp."""
import hashlib
import hmac
import json

from sqlalchemy import select

from app.core import guardar_ajuste
from app.db import session_scope
from app.models import Aprobacion, Compra, Mensaje, Proveedor
from tests.conftest import en, entrar

TEL_SUP = "8095559999"


def _aviso_meta(texto, de="8095550301", mid="wamid.1"):
    return {"entry": [{"changes": [{"value": {"messages": [{"id": mid, "from": de, "type": "text",
                                                             "text": {"body": texto}}]}}]}]}


def test_webhook_exige_firma_de_meta(cliente):
    from app.config import settings

    object.__setattr__(settings, "whatsapp_app_secret", "secreto-de-prueba")
    try:
        cuerpo = json.dumps(_aviso_meta("Necesito una caja de 20")).encode()
        r = cliente.post("/webhooks/whatsapp", content=cuerpo, headers={"Content-Type": "application/json"})
        assert r.status_code == 403
        r = cliente.post("/webhooks/whatsapp", content=cuerpo, headers={
            "Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + "0" * 64})
        assert r.status_code == 403
        firma = hmac.new(b"secreto-de-prueba", cuerpo, hashlib.sha256).hexdigest()
        en("2027-04-05T09:00")
        r = cliente.post("/webhooks/whatsapp", content=cuerpo, headers={
            "Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={firma}"})
        assert r.status_code == 200
        # Meta reintenta el mismo aviso: no se procesa dos veces.
        cliente.post("/webhooks/whatsapp", content=cuerpo, headers={
            "Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={firma}"})
        with session_scope() as db:
            assert len(list(db.scalars(select(Mensaje).where(Mensaje.proveedor_msg_id == "wamid.1")))) == 1
    finally:
        object.__setattr__(settings, "whatsapp_app_secret", "")


def test_freno_de_claves(cliente):
    for _ in range(5):
        cliente.post("/entrar", data={"correo": "mario@obralimpia.com.do", "clave": "mala"})
    r = cliente.post("/entrar", data={"correo": "mario@obralimpia.com.do", "clave": "obralimpia2027"})
    assert "Demasiados intentos" in r.text


def test_aprobar_por_whatsapp(cliente):
    entrar(cliente)
    en("2027-04-30T10:00")
    with session_scope() as db:
        guardar_ajuste(db, "supervisor", {"nombre": "Supervisor", "telefono": TEL_SUP})
        hub = db.scalar(select(Proveedor).where(Proveedor.categoria == "hub")).id
    cliente.post("/compras", data={"proveedor_id": hub, "fecha": "2027-04-30", "concepto": "Alquiler del hub",
                                   "monto": "30000", "ncf": "B1100000001"})
    with session_scope() as db:
        a = db.scalar(select(Aprobacion).where(Aprobacion.accion == "pagar_proveedor", Aprobacion.estado == "pendiente"))
        aid = a.id
        aviso = db.scalar(select(Mensaje).where(Mensaje.relacion == f"aprobacion:{aid}"))
        assert aviso.contraparte == TEL_SUP and f"SÍ {aid}" in aviso.cuerpo

    r = cliente.post("/mensajes/simular", data={"telefono": "+1 " + TEL_SUP, "texto": "hola"})
    assert "SÍ y el número" in r.text
    r = cliente.post("/mensajes/simular", data={"telefono": TEL_SUP, "texto": f"Sí {aid}"})
    assert "aprobada" in r.text
    with session_scope() as db:
        assert db.get(Aprobacion, aid).decidida_por.endswith("(WhatsApp)")
        assert db.scalar(select(Compra).order_by(Compra.id.desc())).estado == "pagada"
    r = cliente.post("/mensajes/simular", data={"telefono": TEL_SUP, "texto": f"NO {aid}"})
    assert "ya estaba" in r.text


def test_socio_solo_aprueba_su_area_por_whatsapp(cliente):
    entrar(cliente)
    en("2027-04-30T10:00")
    with session_scope() as db:
        from app.models import Usuario
        mg = db.scalar(select(Usuario).where(Usuario.correo == "marigabi@obralimpia.com.do"))
        mg_id = mg.id
        hub = db.scalar(select(Proveedor).where(Proveedor.categoria == "hub")).id
    cliente.post(f"/ajustes/usuario/{mg_id}/telefono", data={"telefono": "8095558888"})
    cliente.post("/compras", data={"proveedor_id": hub, "fecha": "2027-04-30", "concepto": "Alquiler",
                                   "monto": "1000", "ncf": "B1100000002"})
    with session_scope() as db:
        aid = db.scalar(select(Aprobacion).where(Aprobacion.estado == "pendiente")).id
    r = cliente.post("/mensajes/simular", data={"telefono": "8095558888", "texto": f"SI {aid}"})
    assert "no la aprueba" in r.text  # pagos a proveedores son de Manuel
