"""Endurecimiento de la revisión: aprobar solo con "SÍ 12" exacto, clave inicial en live y subidas del auxiliar."""
import asyncio
import io

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from starlette.datastructures import UploadFile

from app.auth import CLAVE_POR_DEFECTO, usuarios_con_clave_por_defecto
from app.config import settings
from app.core import guardar_ajuste
from app.db import session_scope
from app.models import Aprobacion, Proveedor
from tests.conftest import en, entrar

TEL_SUP = "8095559999"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100


# --------------------------------------------------------------------------- aprobaciones por WhatsApp
def _solicitud_pendiente(cliente) -> int:
    entrar(cliente)
    en("2027-04-30T10:00")
    with session_scope() as db:
        guardar_ajuste(db, "supervisor", {"nombre": "Supervisor", "telefono": TEL_SUP})
        hub = db.scalar(select(Proveedor).where(Proveedor.categoria == "hub")).id
    cliente.post("/compras", data={"proveedor_id": hub, "fecha": "2027-04-30", "concepto": "Alquiler del hub",
                                   "monto": "30000", "ncf": "B1100000001"})
    with session_scope() as db:
        return db.scalar(select(Aprobacion).where(Aprobacion.estado == "pendiente")).id


@pytest.mark.parametrize("texto", ["Sí {id} cajas de 20", "si {id} viajes mañana", "ok {id} pero dime el monto"])
def test_frase_con_numero_no_aprueba(cliente, texto):
    aid = _solicitud_pendiente(cliente)
    r = cliente.post("/mensajes/simular", data={"telefono": TEL_SUP, "texto": texto.format(id=aid)})
    assert "SÍ y el número" in r.text  # se trata como texto normal, con la ayuda de cómo aprobar
    with session_scope() as db:
        assert db.get(Aprobacion, aid).estado == "pendiente"


def test_aprobar_con_mensaje_exacto(cliente):
    aid = _solicitud_pendiente(cliente)
    r = cliente.post("/mensajes/simular", data={"telefono": TEL_SUP, "texto": f"  SÍ {aid}. "})
    assert "aprobada" in r.text
    with session_scope() as db:
        assert db.get(Aprobacion, aid).estado == "aprobada"


def test_rechazar_acepta_motivo(cliente):
    aid = _solicitud_pendiente(cliente)
    r = cliente.post("/mensajes/simular", data={"telefono": TEL_SUP, "texto": f"NO {aid} falta la factura"})
    assert "rechazada" in r.text
    with session_scope() as db:
        a = db.get(Aprobacion, aid)
        assert a.estado == "rechazada" and a.comentario == "falta la factura"


# --------------------------------------------------------------------------- clave inicial
def test_clave_inicial_en_live_exige_clave_propia(monkeypatch, db_limpia):
    from app import seed

    object.__setattr__(settings, "modo", "live")  # Settings es inmutable: se cambia y se restaura a mano
    try:
        for mala in ("", CLAVE_POR_DEFECTO, "corta"):
            monkeypatch.setenv("CLAVE_INICIAL", mala)
            with pytest.raises(RuntimeError, match="CLAVE_INICIAL"):
                seed.clave_inicial()
        monkeypatch.setenv("CLAVE_INICIAL", "una-clave-larga-y-propia")
        assert seed.clave_inicial() == "una-clave-larga-y-propia"
    finally:
        object.__setattr__(settings, "modo", "sandbox")


def test_detecta_usuarios_con_la_clave_publicada(db_limpia):
    with session_scope() as db:
        assert "supervisor@obralimpia.com.do" in usuarios_con_clave_por_defecto(db)


# --------------------------------------------------------------------------- subidas del auxiliar
def _archivo(contenido: bytes, nombre="foto.jpg") -> UploadFile:
    return UploadFile(file=io.BytesIO(contenido), filename=nombre)


def _guardar(archivos):
    from app.routers import operacion

    return asyncio.run(operacion._guardar_fotos(archivos))


@pytest.fixture()
def carpeta_fotos(tmp_path, monkeypatch):
    from app.routers import operacion

    monkeypatch.setattr(operacion, "FOTOS", tmp_path)
    return tmp_path


def test_foto_valida_se_guarda_con_su_extension_real(carpeta_fotos):
    rutas = _guardar([_archivo(JPEG), _archivo(PNG, "otra.jpg")])
    assert rutas[0].endswith(".jpg") and rutas[1].endswith(".png")  # el .jpg del nombre no manda
    assert len(list(carpeta_fotos.iterdir())) == 2


def test_archivo_que_no_es_imagen_se_rechaza(carpeta_fotos):
    with pytest.raises(HTTPException) as e:
        _guardar([_archivo(b"<?php echo 1; ?>", "foto.jpg")])
    assert e.value.status_code == 400
    assert not list(carpeta_fotos.iterdir())


def test_foto_demasiado_grande_se_rechaza(carpeta_fotos):
    from app.routers.operacion import MAX_FOTO_BYTES

    with pytest.raises(HTTPException) as e:
        _guardar([_archivo(JPEG + b"0" * MAX_FOTO_BYTES)])
    assert e.value.status_code == 413


def test_demasiadas_fotos_se_rechazan(carpeta_fotos):
    with pytest.raises(HTTPException) as e:
        _guardar([_archivo(JPEG) for _ in range(7)])
    assert e.value.status_code == 400
    assert not list(carpeta_fotos.iterdir())


def test_firma_debe_ser_png_pequeno():
    from app.routers.operacion import MAX_FIRMA_CHARS, _validar_firma

    assert _validar_firma("") is None
    assert _validar_firma("data:image/png;base64,AAAA") == "data:image/png;base64,AAAA"
    for mala in ("<script>alert(1)</script>", "data:text/html;base64,AAAA",
                 "data:image/png;base64," + "A" * MAX_FIRMA_CHARS):
        with pytest.raises(HTTPException):
            _validar_firma(mala)


def test_live_no_arranca_con_la_clave_publicada(db_limpia):
    from fastapi.testclient import TestClient

    from app.main import app

    object.__setattr__(settings, "modo", "live")
    object.__setattr__(settings, "secret_key", "x" * 48)
    try:
        with pytest.raises(RuntimeError, match="clave por defecto"):
            with TestClient(app):
                pass
    finally:
        object.__setattr__(settings, "modo", "sandbox")
        object.__setattr__(settings, "secret_key", "cambie-esta-clave-en-produccion")
