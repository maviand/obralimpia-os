"""Tablero, bandeja, mapa, despacho, mensajes, app de ruta y webhook de WhatsApp."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import date, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config as C
from app.aprobaciones import AREAS, decidir, pendientes
from app.auth import exigir_area, puede_aprobar, usuario_actual
from app.bots import cobros, despacho, reportes
from app.config import BASE_DIR, settings
from app.core import ahora, hoy, leer_ajuste, registrar
from app.db import get_db
from app.integrations.mensajeria import registrar_entrante
from app.models import (
    Aprobacion, Caja, Cliente, Mensaje, Obra, Pedido, PosicionGPS, RegistroBot, Ruta, SitioVertido, Usuario,
)
from app.web import render, volver

router = APIRouter()
FOTOS = BASE_DIR / "data" / "fotos"


# --------------------------------------------------------------------------- tablero
@router.get("/")
def tablero(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    d = hoy()
    inicio_mes = d.replace(day=1)
    from app import contabilidad as conta

    return render(request, "tablero.html", db, usuario=u, seccion="tablero", titulo="Tablero",
                  k_mes=reportes.kpis_operacion(db, inicio_mes, d), k_hoy=reportes.kpis_operacion(db, d, d),
                  er=conta.estado_resultados(db, inicio_mes, d), cobro=cobros.indicadores(db),
                  pendientes=pendientes(db)[:6], abiertos=despacho.pedidos_abiertos(db)[:8],
                  registro=list(db.scalars(select(RegistroBot).order_by(RegistroBot.id.desc()).limit(12))),
                  rutas=list(db.scalars(select(Ruta).where(Ruta.fecha >= d).order_by(Ruta.fecha))), hoy=d)


# --------------------------------------------------------------------------- bandeja
@router.get("/bandeja")
def bandeja(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    hechas = list(db.scalars(select(Aprobacion).where(Aprobacion.estado != "pendiente")
                             .order_by(Aprobacion.decidida_en.desc()).limit(25)))
    return render(request, "bandeja.html", db, usuario=u, seccion="bandeja", titulo="Bandeja del supervisor",
                  pendientes=pendientes(db), hechas=hechas, AREAS=AREAS, puede=lambda a: puede_aprobar(u, a.area))


@router.post("/bandeja/{aid}")
def bandeja_decidir(aid: int, decision: str = Form(...), comentario: str = Form(""),
                    db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    a = db.get(Aprobacion, aid) or _404()
    exigir_area(u, a.area)
    decidir(db, a, decision == "aprobar", u.nombre, comentario or None)
    db.commit()
    return volver("/bandeja", ok=f"#{a.id}: {a.resultado or a.estado}")


def _404():
    raise HTTPException(404)


# --------------------------------------------------------------------------- mapa
@router.get("/mapa")
def mapa(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    return render(request, "mapa.html", db, usuario=u, seccion="mapa", titulo="Mapa de flota")


@router.get("/api/mapa")
def api_mapa(db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    h = leer_ajuste(db, "hub") or {}
    cajas = []
    for c in db.scalars(select(Caja).order_by(Caja.numero)):
        dias = (hoy() - c.desde).days if (c.desde and c.ubicacion == "obra") else None
        cajas.append({"numero": c.numero, "tamano": c.tamano_yd3, "ubicacion": c.ubicacion, "estado": c.estado,
                      "lat": c.lat, "lng": c.lng, "dias": dias,
                      "obra": c.obra.nombre if c.obra else None,
                      "cliente": c.obra.cliente.nombre if c.obra else None})
    camion = None
    ruta = db.scalar(select(Ruta).where(Ruta.fecha == hoy()).order_by(Ruta.id.desc()))
    if ruta:
        pos = db.scalar(select(PosicionGPS).where(PosicionGPS.ruta_id == ruta.id).order_by(PosicionGPS.id.desc()))
        if pos:
            camion = {"lat": pos.lat, "lng": pos.lng, "hora": pos.en.strftime("%H:%M"), "ruta": ruta.codigo_dia_camion}
    paradas = []
    if ruta:
        paradas = [{"orden": p.orden, "tipo": p.tipo, "obra": p.obra.nombre, "lat": p.obra.lat, "lng": p.obra.lng,
                    "estado": p.estado} for p in ruta.pedidos]
    sitios = [{"nombre": s.nombre, "lat": s.lat, "lng": s.lng, "alterno": s.alterno}
              for s in db.scalars(select(SitioVertido))]
    return {"hub": h, "cajas": cajas, "camion": camion, "paradas": paradas, "sitios": sitios}


# --------------------------------------------------------------------------- despacho
@router.get("/despacho")
def despacho_vista(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    rutas = list(db.scalars(select(Ruta).where(Ruta.fecha >= hoy() - timedelta(days=7)).order_by(Ruta.fecha.desc())))
    return render(request, "despacho.html", db, usuario=u, seccion="despacho", titulo="Despacho",
                  abiertos=despacho.pedidos_abiertos(db), rutas=rutas,
                  cajas=list(db.scalars(select(Caja).order_by(Caja.numero))),
                  obras=list(db.scalars(select(Obra).where(Obra.activa.is_(True)).join(Cliente).order_by(Cliente.nombre))),
                  hoy=hoy(), base_url=settings.base_url)


@router.post("/despacho/pedido")
def despacho_pedido(obra_id: int = Form(...), tipo: str = Form(...), tamano: int = Form(20), material: str = Form(""),
                    nota: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    obra = db.get(Obra, obra_id) or _404()
    p, respuesta = despacho.registrar_pedido(db, obra.cliente, obra, tipo, tamano, canal="telefono",
                                             material=material, nota=f"{nota} (registrado por {u.nombre})".strip())
    db.commit()
    return volver("/despacho", ok=f"Pedido #{p.id}: {respuesta}")


@router.post("/despacho/armar-ruta")
def despacho_armar(fecha: date = Form(...), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    r = despacho.armar_ruta(db, fecha)
    db.commit()
    return volver("/despacho", ok=f"Ruta #{r.id} propuesta; está en la bandeja." if r else "No hay pedidos para esa fecha.")


@router.post("/despacho/pedido/{pid}/cancelar")
def despacho_cancelar(pid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = db.get(Pedido, pid) or _404()
    if p.estado in ("recibido", "por_aprobar", "programado"):
        p.estado = "cancelado"
        registrar(db, "despacho", "pedido_cancelado", f"#{p.id} por {u.nombre}")
        db.commit()
    return volver("/despacho", ok=f"Pedido #{pid} cancelado.")


@router.post("/despacho/caja/{cid}")
def despacho_caja(cid: int, estado: str = Form(...), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    c = db.get(Caja, cid) or _404()
    c.estado = estado
    if estado == "apta":
        c.ultima_inspeccion = hoy()
    db.commit()
    return volver("/despacho", ok=f"{c.numero}: {estado}")


# --------------------------------------------------------------------------- mensajes y simulador
@router.get("/mensajes")
def mensajes(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    return render(request, "mensajes.html", db, usuario=u, seccion="mensajes", titulo="Mensajes",
                  mensajes=list(db.scalars(select(Mensaje).order_by(Mensaje.id.desc()).limit(150))))


@router.post("/mensajes/simular")
def mensajes_simular(telefono: str = Form(...), texto: str = Form(...), db: Session = Depends(get_db),
                     u: Usuario = Depends(usuario_actual)):
    m = registrar_entrante(db, "whatsapp", telefono, texto)
    m.es_prueba = True
    resp = despacho.procesar_entrante(db, m)
    db.commit()
    return volver("/mensajes", ok=f"Respuesta del bot: {resp or '(sin respuesta, ver registro)'}")


# --------------------------------------------------------------------------- webhook WhatsApp (Meta Cloud API)
@router.get("/webhooks/whatsapp")
def wa_verificar(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == settings.whatsapp_verify_token:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


def _firma_meta_valida(cuerpo: bytes, firma: str | None) -> bool:
    """Meta firma cada aviso con HMAC-SHA256 del cuerpo usando el App Secret."""
    if not settings.whatsapp_app_secret:
        return settings.modo != "live"  # en live sin secreto no se acepta nada
    if not firma or not firma.startswith("sha256="):
        return False
    esperado = hmac.new(settings.whatsapp_app_secret.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(firma[7:], esperado)


@router.post("/webhooks/whatsapp")
async def wa_entrante(request: Request, db: Session = Depends(get_db)):
    cuerpo = await request.body()
    if not _firma_meta_valida(cuerpo, request.headers.get("X-Hub-Signature-256")):
        registrar(db, "despacho", "webhook_rechazado", "Aviso de WhatsApp sin firma válida de Meta", "aviso")
        db.commit()
        raise HTTPException(403)
    datos = json.loads(cuerpo or b"{}")
    for entrada in datos.get("entry", []):
        for cambio in entrada.get("changes", []):
            for m in cambio.get("value", {}).get("messages", []):
                if db.scalar(select(Mensaje.id).where(Mensaje.proveedor_msg_id == m.get("id"))):
                    continue  # Meta reintenta: no procesar dos veces
                texto = (m.get("text") or {}).get("body") or f"[{m.get('type')}]"
                msg = registrar_entrante(db, "whatsapp", m.get("from", ""), texto, m.get("id"))
                despacho.procesar_entrante(db, msg)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- app de ruta (auxiliar)
def _ruta_por_token(db: Session, token: str) -> Ruta:
    r = db.scalar(select(Ruta).where(Ruta.token_app == token))
    if r is None or r.fecha < hoy() - timedelta(days=1):
        raise HTTPException(404, "Enlace de ruta vencido o inválido")
    return r


@router.get("/ruta/{token}")
def ruta_app(token: str, request: Request, db: Session = Depends(get_db)):
    r = _ruta_por_token(db, token)
    sitios = list(db.scalars(select(SitioVertido)))
    return render(request, "ruta.html", None, ruta=r, sitios=sitios, prohibidos=C.MATERIALES_PROHIBIDOS,
                  titulo=f"Ruta {r.fecha:%d/%m}")


@router.post("/ruta/{token}/gps")
async def ruta_gps(token: str, request: Request, db: Session = Depends(get_db)):
    r = _ruta_por_token(db, token)
    d = await request.json()
    db.add(PosicionGPS(ruta_id=r.id, lat=float(d["lat"]), lng=float(d["lng"]), precision_m=d.get("precision"), en=ahora()))
    db.commit()
    return {"ok": True}


@router.post("/ruta/{token}/parada/{pid}/en-camino")
def ruta_en_camino(token: str, pid: int, db: Session = Depends(get_db)):
    r = _ruta_por_token(db, token)
    p = db.get(Pedido, pid)
    if not p or p.ruta_id != r.id:
        raise HTTPException(404)
    despacho.marcar_en_camino(db, p)
    db.commit()
    return volver(f"/ruta/{token}", ok="Cliente avisado: van en camino.")


MAX_FOTOS = 6
MAX_FOTO_BYTES = 8 * 1024 * 1024
MAX_FIRMA_CHARS = 400_000
_HEIC = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}


def _extension_imagen(b: bytes) -> str | None:
    """Tipo real de la imagen según sus primeros bytes (el nombre o el Content-Type los pone quien sube)."""
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    if b[4:8] == b"ftyp" and b[8:12] in _HEIC:
        return "heic"
    return None


def _validar_firma(firma_png: str) -> str | None:
    if not firma_png:
        return None
    if len(firma_png) > MAX_FIRMA_CHARS or not firma_png.startswith("data:image/png;base64,"):
        raise HTTPException(400, "Firma no válida.")
    return firma_png


async def _guardar_fotos(fotos: list[UploadFile]) -> list[str]:
    subidas = [f for f in (fotos or []) if f and f.filename]
    if len(subidas) > MAX_FOTOS:
        raise HTTPException(400, f"Máximo {MAX_FOTOS} fotos por envío.")
    FOTOS.mkdir(parents=True, exist_ok=True)
    rutas = []
    for f in subidas:
        contenido = await f.read(MAX_FOTO_BYTES + 1)  # nunca se lee más del límite
        if not contenido:
            continue
        if len(contenido) > MAX_FOTO_BYTES:
            raise HTTPException(413, f"Cada foto puede pesar hasta {MAX_FOTO_BYTES // (1024 * 1024)} MB.")
        ext = _extension_imagen(contenido)
        if ext is None:
            raise HTTPException(400, "Solo se aceptan fotos (JPG, PNG, WEBP o HEIC).")
        nombre = f"{hoy():%Y%m%d}-{secrets.token_hex(6)}.{ext}"
        (FOTOS / nombre).write_bytes(contenido)
        rutas.append(f"/fotos/{nombre}")
    return rutas


@router.post("/ruta/{token}/parada/{pid}/completar")
async def ruta_completar(token: str, pid: int, firma_nombre: str = Form(...), firma_png: str = Form(""),
                         ticket: str = Form(""), peso_t: str = Form(""), lat: str = Form(""), lng: str = Form(""),
                         fotos: list[UploadFile] = File(default=[]), db: Session = Depends(get_db)):
    r = _ruta_por_token(db, token)
    p = db.get(Pedido, pid)
    if not p or p.ruta_id != r.id:
        raise HTTPException(404)
    if p.tipo != "entrega" and not ticket.strip():
        return volver(f"/ruta/{token}", error="Falta el número del ticket de vertido.")
    despacho.completar_parada(db, p, firma_nombre=firma_nombre, firma_png=_validar_firma(firma_png),
                              fotos=await _guardar_fotos(fotos), ticket_vertido=ticket.strip() or None,
                              peso_t=float(peso_t) if peso_t.strip() else None,
                              lat=float(lat) if lat else None, lng=float(lng) if lng else None)
    db.commit()
    return volver(f"/ruta/{token}", ok=f"Parada {p.orden} completada. Conduce {p.conduce_num}.")


@router.post("/ruta/{token}/parada/{pid}/fallo")
async def ruta_fallo(token: str, pid: int, motivo: str = Form(...), fotos: list[UploadFile] = File(default=[]),
                     db: Session = Depends(get_db)):
    r = _ruta_por_token(db, token)
    p = db.get(Pedido, pid)
    if not p or p.ruta_id != r.id:
        raise HTTPException(404)
    despacho.fallar_parada(db, p, motivo, await _guardar_fotos(fotos))
    db.commit()
    return volver(f"/ruta/{token}", ok="Registrado. El supervisor decide el cargo por viaje fallido.")


@router.get("/fotos/{nombre}")
def foto(nombre: str, u: Usuario = Depends(usuario_actual)):
    from fastapi.responses import FileResponse

    ruta = (FOTOS / nombre).resolve()
    if ruta.parent != FOTOS.resolve() or not ruta.exists():
        raise HTTPException(404)
    return FileResponse(ruta)
