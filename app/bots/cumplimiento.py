"""Bot de cumplimiento: calendario fiscal y ambiental, trámites, padrón de RNC, combustible y normas.

Ninguna entidad (salvo la DGII para e-CF) ofrece API pública: este bot prepara, recuerda y vigila.
Las declaraciones se presentan en la Oficina Virtual de la DGII y el pago en el banco o SUIR+: lo hace una persona.
Fuente del calendario: 06 Cumplimiento/01 Guía de obligaciones fiscales y calendario (verificar cada año).
"""
from __future__ import annotations

import calendar
import io
import json
import re
import zipfile
from datetime import date, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import BASE_DIR
from app.core import guardar_ajuste, hoy, leer_ajuste, registrar
from app.integrations import ia
from app.models import AvisoNormativo, Obligacion, PrecioCombustible, Tramite

BOT = "cumplimiento"
PADRON = BASE_DIR / "data" / "padron_rnc.txt"
# URL pública del padrón de RNC de la DGII (verificar si cambia; se puede fijar en Ajustes).
PADRON_URL_DEFECTO = "https://dgii.gov.do/app/WebApps/Consultas/RNC/DGII_RNC.zip"


def _dia_habil(d: date) -> date:
    """Si vence en fin de semana, pasa al lunes (los feriados se ajustan a mano)."""
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d


MENSUALES = [  # (código, nombre, entidad, día, responsable)
    ("IR-17", "Retenciones a terceros (IR-17)", "DGII", 10, "contador"),
    ("IR-3", "Retenciones de salarios (IR-3)", "DGII", 10, "contador"),
    ("TSS", "Factura de la TSS (SFS, pensiones, riesgos) e INFOTEP", "TSS", 3, "supervisor"),
    ("606", "Formato 606 (compras)", "DGII", 15, "contador"),
    ("607", "Formato 607 (ventas)", "DGII", 15, "contador"),
    ("608", "Formato 608 (comprobantes anulados)", "DGII", 15, "contador"),
    ("IT-1", "Declaración de ITBIS (IT-1)", "DGII", 20, "contador"),
    ("CIERRE", "Cierre de cuentas por cobrar y conciliación bancaria", "Interna", 0, "supervisor"),
]


def generar_calendario(db: Session, anio: int, *, desde_mes: int = 1, anticipos: bool = False) -> int:
    """Crea las obligaciones del año (idempotente). anticipos=True desde el segundo ejercicio."""
    n = 0

    def alta(codigo, nombre, entidad, vence, periodo, responsable="contador", nota=None):
        nonlocal n
        if db.scalar(select(Obligacion).where(Obligacion.codigo == codigo, Obligacion.periodo == periodo)):
            return
        db.add(Obligacion(codigo=codigo, nombre=nombre, entidad=entidad, vence=_dia_habil(vence), periodo=periodo,
                          responsable=responsable, nota=nota))
        n += 1

    for mes in range(desde_mes, 13):
        periodo = f"{anio}-{mes:02d}"
        sig = date(anio + (mes == 12), mes % 12 + 1, 1)
        for codigo, nombre, entidad, dia, resp in MENSUALES:
            if codigo == "CIERRE":
                vence = date(anio, mes, calendar.monthrange(anio, mes)[1])
            else:
                vence = sig.replace(day=dia)
            alta(codigo, f"{nombre} – {mes:02d}/{anio}", entidad, vence, periodo, resp)
        if anticipos:
            alta("ANTICIPO-ISR", f"Anticipo de ISR – {mes:02d}/{anio}", "DGII", sig.replace(day=15), periodo)
    alta("IR-13", f"Declaración anual de retenciones de salarios (IR-13) {anio}", "DGII", date(anio + 1, 2, 28), str(anio))
    alta("IR-2", f"IR-2 con estados financieros, impuesto sobre activos y 1.ª cuota contribución por residuos {anio}",
         "DGII", date(anio + 1, 4, 30), str(anio), nota="120 días después del cierre")
    alta("ASAMBLEA", f"Asamblea general ordinaria anual (ejercicio {anio})", "Interna", date(anio + 1, 4, 30), str(anio),
         "supervisor")
    alta("BENEFICIOS", f"Participación de los empleados en los beneficios {anio}, si hubo utilidad", "Interna",
         date(anio + 1, 5, 31), str(anio), "contador")
    alta("RESIDUOS-2", f"2.ª cuota contribución por residuos (Ley 36-26) e impuesto sobre activos {anio}", "DGII",
         date(anio + 1, 10, 31), str(anio))
    alta("NAVIDAD", f"Pago del salario de Navidad {anio}", "Interna", date(anio, 12, 20), str(anio), "supervisor")
    alta("TASAS-ANUALES", f"Confirmar escala ISR, topes TSS y tasas del año {anio + 1}", "Interna",
         date(anio + 1, 1, 15), str(anio + 1), "contador")
    registrar(db, BOT, "calendario", f"{n} obligaciones creadas para {anio}")
    return n


TRAMITES_BASE = [
    ("Registro Mercantil", "Cámara de Comercio", "Renovación cada dos años"),
    ("RNC y alta en el régimen ordinario", "DGII", "Inscribir y confirmar régimen con el contador"),
    ("Certificado digital para e-CF", "Entidad certificadora autorizada", "Necesario para facturar electrónicamente"),
    ("Alta como emisor electrónico vía proveedor autorizado", "DGII / proveedor e-CF", "Pruebas en ambiente de certificación"),
    ("Autorización ambiental (¿registro de transportista o constancia C?)", "Ministerio de Medio Ambiente",
     "Reunión de análisis previo para fijar la categoría"),
    ("Uso de suelo o no objeción del hub", "Ayuntamiento del hub", "Requisito del expediente ambiental"),
    ("Acuerdos escritos con sitios de vertido (principal y alterno)", "Ayuntamientos / sitios", "PER-03, CON-03"),
    ("Registro de empleador en la TSS", "TSS", "Antes de la primera nómina (marzo 2027)"),
    ("Póliza de responsabilidad civil", "Aseguradora", "Daños a terceros en obra y vía"),
]


def asegurar_tramites(db: Session) -> None:
    for nombre, entidad, paso in TRAMITES_BASE:
        if db.scalar(select(Tramite).where(Tramite.nombre == nombre)) is None:
            db.add(Tramite(nombre=nombre, entidad=entidad, proximo_paso=paso, responsable="Mari Gabi"))
    db.flush()


def revisar_vencimientos(db: Session, dias_aviso: int = 5) -> list[Obligacion]:
    from app.bots.despacho import avisar_supervisor

    proximas = list(db.scalars(select(Obligacion).where(
        Obligacion.estado.in_(["pendiente", "preparada"]), Obligacion.vence <= hoy() + timedelta(days=dias_aviso)
    ).order_by(Obligacion.vence)))
    if proximas:
        lineas = [f"- {o.nombre}: vence {o.vence:%d/%m}" + (" (VENCIDA)" if o.vence < hoy() else "")
                  + f" · {o.responsable}" for o in proximas]
        avisar_supervisor(db, "Obligaciones próximas:\n" + "\n".join(lineas))
    for t in db.scalars(select(Tramite).where(Tramite.vence.is_not(None), Tramite.vence <= hoy() + timedelta(days=60),
                                              Tramite.estado == "vigente")):
        avisar_supervisor(db, f"El trámite '{t.nombre}' vence el {t.vence:%d/%m/%Y}. Iniciar renovación.")
    return proximas


# --------------------------------------------------------------------------- padrón RNC
_padron_cache: dict[str, str] | None = None


def actualizar_padron(db: Session) -> int:
    """Descarga el padrón de RNC de la DGII (archivo público, ~700 mil filas separadas por '|')."""
    url = leer_ajuste(db, "padron_rnc_url", PADRON_URL_DEFECTO)
    r = httpx.get(url, timeout=180, follow_redirects=True)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        nombre = next(n for n in z.namelist() if n.upper().endswith(".TXT"))
        datos = z.read(nombre).decode("latin-1")
    PADRON.parent.mkdir(exist_ok=True)
    PADRON.write_text(datos, encoding="utf-8")
    global _padron_cache
    _padron_cache = None
    filas = datos.count("\n")
    guardar_ajuste(db, "padron_rnc_fecha", hoy().isoformat())
    registrar(db, BOT, "padron_actualizado", f"{filas} contribuyentes")
    return filas


def _padron() -> dict[str, str]:
    global _padron_cache
    if _padron_cache is None:
        _padron_cache = {}
        if PADRON.exists():
            for linea in PADRON.read_text(encoding="utf-8").splitlines():
                partes = linea.split("|")
                if len(partes) > 1:
                    _padron_cache[partes[0].strip()] = partes[1].strip()
    return _padron_cache


def validar_rnc(db: Session, rnc: str) -> str | None:
    """Devuelve la razón social si el RNC está en el padrón; None si no está o no hay padrón."""
    limpio = re.sub(r"\D", "", rnc or "")
    return _padron().get(limpio)


# --------------------------------------------------------------------------- combustible MICM
def registrar_precio_combustible(db: Session, semana_inicio: date, precio: float, fuente: str) -> PrecioCombustible:
    fila = db.scalar(select(PrecioCombustible).where(PrecioCombustible.semana_inicio == semana_inicio))
    if fila is None:
        fila = PrecioCombustible(semana_inicio=semana_inicio, gasoil_optimo=precio, fuente=fuente)
        db.add(fila)
    else:
        fila.gasoil_optimo, fila.fuente = precio, fuente
    if not leer_ajuste(db, "combustible_base"):
        guardar_ajuste(db, "combustible_base", {"precio": precio, "semana": semana_inicio.isoformat()})
        registrar(db, BOT, "combustible_base", f"Base fijada en RD${precio} (semana {semana_inicio})", "aviso")
    db.flush()
    return fila


def buscar_precio_combustible(db: Session) -> PrecioCombustible | None:
    """El MICM publica cada viernes los precios de la semana (sábado a viernes)."""
    sabado = hoy() - timedelta(days=(hoy().weekday() - 5) % 7)
    if db.scalar(select(PrecioCombustible).where(PrecioCombustible.semana_inicio == sabado)):
        return None
    r = ia.buscar_web(
        f"¿Cuál es el precio oficial del gasoil óptimo por galón en República Dominicana para la semana que "
        f"empieza el sábado {sabado:%d/%m/%Y}, según el MICM? Responde SOLO con JSON: "
        '{"precio": 000.00, "semana_inicio": "AAAA-MM-DD"}')
    if r:
        texto, urls = r
        m = re.search(r"\{.*\}", texto, re.S)
        try:
            datos = json.loads(m.group(0)) if m else {}
            precio = float(datos["precio"])
            semana = date.fromisoformat(datos.get("semana_inicio") or sabado.isoformat())
            if 100 < precio < 1000:
                return registrar_precio_combustible(db, semana, precio, "; ".join(urls[:2]) or "búsqueda web")
        except (KeyError, ValueError, TypeError):
            pass
    from app.bots.despacho import avisar_supervisor

    avisar_supervisor(db, f"No pude leer el precio MICM del gasoil óptimo de la semana del {sabado:%d/%m}. "
                      "Cárguelo en Cumplimiento > Combustible para que las facturas lleven el ajuste.")
    return None


# --------------------------------------------------------------------------- vigilancia de normas
TEMAS = [
    ("DGII", "normas generales, avisos o cambios de la DGII de República Dominicana sobre facturación electrónica e-CF, "
             "ITBIS, retenciones o formatos 606/607", ["dgii.gov.do"]),
    ("Medio Ambiente", "resoluciones o cambios del Ministerio de Medio Ambiente de República Dominicana sobre residuos "
                       "de construcción y demolición, transportistas de residuos o la Ley 225-20", None),
    ("COE", "alertas del COE de República Dominicana por tormentas o huracanes para La Altagracia, La Romana o El Seibo",
     None),
]


def vigilar_normas(db: Session) -> list[AvisoNormativo]:
    nuevos = []
    for fuente, tema, dominios in TEMAS:
        r = ia.buscar_web(
            f"Busca novedades de los últimos 7 días (hoy es {hoy():%d/%m/%Y}): {tema}. "
            "Para una empresa de cajas para escombros en el este del país. Si no hay nada nuevo, responde 'SIN NOVEDADES'. "
            "Si hay, una línea por novedad: título | impacto (ninguno, revisar, alto) | qué hacer.",
            dominios=dominios)
        if not r or "SIN NOVEDADES" in r[0].upper():
            continue
        texto, urls = r
        for linea in [l for l in texto.splitlines() if "|" in l][:5]:
            partes = [p.strip(" -*") for p in linea.split("|")]
            impacto = partes[1].lower() if len(partes) > 1 and partes[1].lower() in ("ninguno", "revisar", "alto") else "revisar"
            if db.scalar(select(AvisoNormativo).where(AvisoNormativo.titulo == partes[0][:240])):
                continue
            a = AvisoNormativo(fuente=fuente, titulo=partes[0][:240], url=urls[0] if urls else None,
                               resumen=" | ".join(partes[1:]), impacto=impacto)
            db.add(a)
            nuevos.append(a)
    if any(a.impacto == "alto" for a in nuevos):
        from app.bots.despacho import avisar_supervisor

        avisar_supervisor(db, "Novedad normativa de impacto alto: " + "; ".join(a.titulo for a in nuevos if a.impacto == "alto"))
    registrar(db, BOT, "vigilancia_normas", f"{len(nuevos)} novedades")
    return nuevos
