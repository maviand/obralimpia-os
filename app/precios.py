"""Cálculo de precios según el Tarifario 2027."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from dateutil.relativedelta import relativedelta
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config as C
from app.core import leer_ajuste
from app.models import Cliente, Contrato, PrecioCombustible


@dataclass
class LineaPrecio:
    concepto: str
    cuenta: str
    cantidad: float
    precio: float

    @property
    def monto(self) -> float:
        return round(self.cantidad * self.precio, 2)


def contrato_vigente(db: Session, cliente: Cliente) -> Contrato | None:
    return db.scalar(
        select(Contrato).where(Contrato.cliente_id == cliente.id, Contrato.estado == "vigente")
        .order_by(Contrato.fecha_firma.desc())
    )


def precio_base(db: Session, cliente: Cliente, tamano: int, fecha: date) -> tuple[float, str]:
    """Precio por levante sin ITBIS y la razón del precio aplicado."""
    if tamano not in C.TARIFARIO:
        raise ValueError(f"Tamaño de caja no válido: {tamano} yd³")
    contrato = contrato_vigente(db, cliente)
    if contrato:
        especial = (contrato.precios_especiales or {}).get(str(tamano))
        if especial:
            return float(especial), f"precio especial del contrato {contrato.numero}"
        if (
            tamano == 20
            and contrato.precio_lanzamiento
            and contrato.fecha_firma
            and contrato.fecha_firma <= C.LANZAMIENTO_FIRMA_HASTA
            and fecha < contrato.fecha_firma + relativedelta(months=C.LANZAMIENTO_MESES)
        ):
            return float(C.PRECIO_LANZAMIENTO_20YD), "precio de lanzamiento, primeros 4 meses"
    return float(C.TARIFARIO[tamano].precio), "tarifario 2027"


def precio_combustible_semana(db: Session, fecha: date) -> PrecioCombustible | None:
    return db.scalar(
        select(PrecioCombustible).where(PrecioCombustible.semana_inicio <= fecha)
        .order_by(PrecioCombustible.semana_inicio.desc())
    )


def ajuste_combustible(db: Session, precio: float, fecha: date) -> tuple[float, str | None]:
    """El 20 % del precio se indexa al gasoil óptimo MICM de la semana del levante.

    Devuelve (monto del ajuste, aviso). Sin precio base o sin precio de la semana, el ajuste
    es 0 y se devuelve un aviso para que el bot de cumplimiento lo resuelva.
    """
    base = leer_ajuste(db, "combustible_base")  # {"precio": 245.10, "semana": "2027-01-02"}
    actual = precio_combustible_semana(db, fecha)
    if not base or not base.get("precio"):
        return 0.0, "Falta el precio base del gasoil óptimo (pregunta E6)."
    if actual is None:
        return 0.0, f"Falta el precio MICM del gasoil óptimo para la semana del {fecha:%d/%m/%Y}."
    factor = float(actual.gasoil_optimo) / float(base["precio"]) - 1
    return round(precio * C.FRACCION_INDEXADA_COMBUSTIBLE * factor, 2), None


def dias_extra(dias_en_obra: int) -> int:
    return max(0, dias_en_obra - C.DIAS_INCLUIDOS)


def lineas_levante(
    db: Session, cliente: Cliente, tamano: int, fecha: date, *, dias_en_obra: int = 0,
    sobrepeso_t: float = 0, descripcion: str = "",
) -> tuple[list[LineaPrecio], list[str]]:
    precio, razon = precio_base(db, cliente, tamano, fecha)
    avisos: list[str] = []
    lineas = [LineaPrecio(f"Levante caja {tamano} yd³ {descripcion}".strip() + f" ({razon})", "4.01", 1, precio)]
    extra = dias_extra(dias_en_obra)
    if extra:
        lineas.append(LineaPrecio(f"Días adicionales de caja ({extra})", "4.02", extra, C.CARGO_DIA_EXTRA))
    if sobrepeso_t > 0:
        lineas.append(LineaPrecio(f"Sobrepeso ({sobrepeso_t:.1f} t)", "4.03", sobrepeso_t, C.CARGO_SOBREPESO_T))
    ajuste, aviso = ajuste_combustible(db, precio, fecha)
    if aviso:
        avisos.append(aviso)
    if ajuste:
        lineas.append(LineaPrecio("Ajuste por combustible (MICM)", "4.04", 1, ajuste))
    return lineas, avisos


def itbis(subtotal: float) -> float:
    return round(subtotal * C.ITBIS, 2)
