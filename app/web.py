"""Utilidades compartidas por las pantallas."""
from __future__ import annotations

from datetime import date, datetime

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, MATERIALES_PROHIBIDOS, TARIFARIO, settings
from app.core import rd

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
templates.env.filters["rd"] = rd
templates.env.filters["fecha"] = lambda d: d.strftime("%d/%m/%Y") if isinstance(d, (date, datetime)) else (d or "")
templates.env.filters["fechahora"] = lambda d: d.strftime("%d/%m %H:%M") if isinstance(d, datetime) else (d or "")
templates.env.filters["num"] = lambda v, n=0: f"{float(v or 0):,.{n}f}"
templates.env.globals["TARIFARIO"] = TARIFARIO
templates.env.globals["prohibidos"] = ", ".join(MATERIALES_PROHIBIDOS)
templates.env.globals["rnc_empresa"] = settings.rnc

ETIQUETAS = {
    # estado -> clase de color
    "completado": "verde", "pagada": "verde", "vigente": "verde", "aprobada": "verde", "auto": "verde",
    "presentada": "verde", "ganado": "verde", "apta": "verde", "enviado": "verde", "cerrada": "verde",
    "emitida": "azul", "programado": "azul", "enviada": "azul", "en_ruta": "azul", "en_curso": "azul", "obra": "azul",
    "propuesta": "naranja", "pendiente": "naranja", "por_aprobar": "naranja", "recibido": "naranja",
    "sandbox": "naranja", "en_tramite": "naranja", "reparar": "naranja", "por_pagar": "naranja", "solo_contado": "naranja",
    "fallido": "rojo", "rechazada": "rojo", "suspendido": "rojo", "vencido": "rojo", "perdido": "rojo", "fuera": "rojo",
}
templates.env.filters["etq"] = lambda estado: ETIQUETAS.get(str(estado), "")


def render(request: Request, plantilla: str, db=None, **ctx):
    from app.aprobaciones import pendientes

    base = {
        "request": request, "usuario": ctx.pop("usuario", None), "modo": settings.modo,
        "n_pendientes": len(pendientes(db)) if db is not None else 0,
        "flash": request.query_params.get("ok") or request.query_params.get("error"),
        "flash_error": "error" in request.query_params,
    }
    base.update(ctx)
    return templates.TemplateResponse(request, plantilla, base)


def volver(url: str, ok: str | None = None, error: str | None = None) -> RedirectResponse:
    from urllib.parse import urlencode

    q = urlencode({k: v for k, v in (("ok", ok), ("error", error)) if v})
    return RedirectResponse(f"{url}{'&' if '?' in url else '?'}{q}" if q else url, status_code=303)
