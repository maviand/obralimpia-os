"""Emisión de comprobantes fiscales electrónicos (e-CF) ante la DGII.

ObraLimpia emite a través de un proveedor autorizado de facturación electrónica (respuesta E1).
El proveedor firma el XML con el certificado digital de ObraLimpia, lo envía a la DGII y
devuelve el trackId y el estado. Cada proveedor tiene su propia API: `ProveedorHTTP` es un
adaptador genérico que se ajusta al proveedor elegido (rutas y nombres de campos) cuando se contrate.

En modo sandbox se asigna el e-NCF de la secuencia local y el estado queda "sandbox".
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.core import siguiente_numero
from app.models import Factura

TIPOS = {
    "E31": "Factura de crédito fiscal electrónica",
    "E32": "Factura de consumo electrónica",
    "E34": "Nota de crédito electrónica",
    "E41": "Comprobante electrónico de compras",
    "E43": "Comprobante electrónico de gastos menores",
}


@dataclass
class ResultadoECF:
    encf: str
    estado: str  # Aceptado | Aceptado Condicional | Rechazado | En proceso | sandbox
    track_id: str | None
    codigo_seguridad: str | None
    mensaje: str = ""


def tipo_para_cliente(cliente) -> str:
    """E31 a quien tiene RNC (crédito fiscal); E32 a personas sin RNC."""
    return "E31" if (cliente.rnc and cliente.tipo in ("empresa", "estado")) else "E32"


def _siguiente_encf(db: Session, tipo: str) -> str:
    # e-NCF = tipo (3) + secuencia (10). La DGII autoriza los rangos; el proveedor los administra en live.
    # En prueba se usa otra serie para no gastar números de la secuencia real.
    serie = f"encf:{tipo}" if settings.modo == "live" else f"encf-prueba:{tipo}"
    return siguiente_numero(db, serie, tipo + "{n:010d}")


def emitir(db: Session, factura: Factura) -> ResultadoECF:
    if factura.encf and factura.ecf_estado in ("Aceptado", "Aceptado Condicional", "sandbox"):
        return ResultadoECF(factura.encf, factura.ecf_estado, factura.ecf_track_id, factura.ecf_codigo_seguridad)
    encf = factura.encf or _siguiente_encf(db, factura.tipo_ecf)
    if settings.modo != "live" or not settings.ecf_api_url:
        res = ResultadoECF(encf, "sandbox", None, secrets.token_hex(3).upper(),
                           "Modo sandbox: no se envió a la DGII.")
    else:
        original = db.get(Factura, factura.factura_modificada_id) if factura.factura_modificada_id else None
        res = ProveedorHTTP().enviar(factura, encf, original.encf if original else None)
    factura.encf = res.encf
    factura.ecf_estado = res.estado
    factura.ecf_track_id = res.track_id
    factura.ecf_codigo_seguridad = res.codigo_seguridad
    if res.estado != "Rechazado":
        factura.estado = "emitida"
    return res


class ProveedorHTTP:
    """Adaptador genérico. Ajustar `_cuerpo` y las rutas a la documentación del proveedor contratado."""

    def __init__(self) -> None:
        self.base = settings.ecf_api_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {settings.ecf_api_key}"}

    def _cuerpo(self, f: Factura, encf: str, ncf_modificado: str | None) -> dict:
        return {
            "tipo": f.tipo_ecf,
            "encf": encf,
            "fecha_emision": f.fecha.isoformat(),
            "emisor": {"rnc": settings.rnc, "razon_social": settings.razon_social},
            "comprador": {"rnc": f.cliente.rnc, "nombre": f.cliente.nombre},
            "items": [
                {"descripcion": l.concepto, "cantidad": l.cantidad, "precio": float(l.precio),
                 "monto": float(l.monto), "itbis_tasa": 18}
                for l in f.lineas
            ],
            "subtotal": float(f.subtotal), "itbis": float(f.itbis), "total": float(f.total),
            "ncf_modificado": ncf_modificado,
        }

    def enviar(self, f: Factura, encf: str, ncf_modificado: str | None = None) -> ResultadoECF:
        r = httpx.post(f"{self.base}/documentos", json=self._cuerpo(f, encf, ncf_modificado), headers=self.headers, timeout=60)
        r.raise_for_status()
        d = r.json()
        return ResultadoECF(encf, d.get("estado", "En proceso"), d.get("track_id"), d.get("codigo_seguridad"),
                            d.get("mensaje", ""))

    def consultar(self, track_id: str) -> str:
        r = httpx.get(f"{self.base}/documentos/{track_id}", headers=self.headers, timeout=30)
        r.raise_for_status()
        return r.json().get("estado", "En proceso")
