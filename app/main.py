"""ObraLimpia OS: aplicación web y bots.

Arranque:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.auth import NoAutenticado, autenticar, usuarios_con_clave_por_defecto
from app.config import BASE_DIR, settings
from app.db import get_db, init_db, session_scope
from app.routers import comercial, control, finanzas, operacion
from app.web import render

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def ciclo(app: FastAPI):
    if settings.modo == "live" and settings.secret_key.startswith("cambie"):
        raise RuntimeError("En modo live hay que fijar SECRET_KEY (una clave larga y aleatoria).")
    init_db()
    if settings.modo == "live":
        with session_scope() as db:
            pendientes = usuarios_con_clave_por_defecto(db)
        if pendientes:
            raise RuntimeError("En modo live estos usuarios aún tienen la clave por defecto publicada en el código; "
                               "cámbiela en Ajustes (o reinicie la base) antes de arrancar: " + ", ".join(pendientes))
    programador = None
    # OBRALIMPIA_BOTS=0 apaga el horario (útil en pruebas o si corre más de una copia de la app).
    if os.getenv("OBRALIMPIA_BOTS", "1") != "0":
        from app.bots import programador as prog

        programador = prog.iniciar()
    yield
    if programador:
        programador.shutdown(wait=False)


app = FastAPI(title="ObraLimpia OS", lifespan=ciclo, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="obralimpia",
                   max_age=60 * 60 * 12, https_only=settings.base_url.startswith("https"), same_site="lax")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")


@app.exception_handler(NoAutenticado)
async def _no_autenticado(request: Request, exc: NoAutenticado):
    return RedirectResponse(f"/entrar?siguiente={request.url.path}", status_code=303)


@app.get("/entrar")
def entrar(request: Request, siguiente: str = "/"):
    return render(request, "entrar.html", titulo="Entrar", siguiente=siguiente)


# Freno a intentos repetidos: 5 claves malas en 15 minutos bloquean ese correo desde esa dirección.
_FALLOS: dict[tuple[str, str], list[float]] = {}
_MAX_FALLOS, _VENTANA = 5, 15 * 60


@app.post("/entrar")
def entrar_post(request: Request, correo: str = Form(...), clave: str = Form(...), siguiente: str = Form("/"),
                db: Session = Depends(get_db)):
    clave_freno = (correo.strip().lower(), request.client.host if request.client else "")
    ahora_s = time.monotonic()
    recientes = [t for t in _FALLOS.get(clave_freno, []) if ahora_s - t < _VENTANA]
    if len(recientes) >= _MAX_FALLOS:
        return render(request, "entrar.html", titulo="Entrar", siguiente=siguiente,
                      flash="Demasiados intentos. Espere 15 minutos.", flash_error=True)
    u = autenticar(db, correo, clave)
    if not u:
        _FALLOS[clave_freno] = recientes + [ahora_s]
        return render(request, "entrar.html", titulo="Entrar", siguiente=siguiente,
                      flash="Correo o clave incorrectos.", flash_error=True)
    _FALLOS.pop(clave_freno, None)
    request.session["uid"] = u.id
    return RedirectResponse(siguiente if siguiente.startswith("/") and not siguiente.startswith("//") else "/",
                            status_code=303)


@app.get("/salir")
def salir(request: Request):
    request.session.clear()
    return RedirectResponse("/entrar", status_code=303)


@app.get("/salud")
def salud():
    return {"ok": True, "modo": settings.modo}


for r in (operacion.router, comercial.router, finanzas.router, control.router):
    app.include_router(r)
