"""Carga inicial: datos fijos de la empresa y, opcionalmente, datos de ejemplo marcados como prueba.

    python -m app.seed            # solo datos fijos (catálogo, cajas, calendario, plantillas, usuarios)
    python -m app.seed --demo     # además clientes, obras, prospectos y operaciones de ejemplo
    python -m app.seed --borrar-prueba   # borra todo lo marcado es_prueba (al arrancar de verdad)
"""
from __future__ import annotations

import argparse
import os
from datetime import date

from sqlalchemy import delete, select

from app import config as C
from app import contabilidad as conta
from app.auth import CLAVE_POR_DEFECTO, hash_clave
from app.config import settings
from app.bots import crm, cumplimiento
from app.core import guardar_ajuste, hoy, leer_ajuste
from app.db import Base, init_db, session_scope
from app.models import (
    Caja, Cliente, Contrato, Empleado, Obra, PersonalRuta, Prospecto, Proveedor, SitioVertido, Usuario,
)

# Coordenadas aproximadas para el mapa de ejemplo. Reemplazar por las reales (pregunta B5).
ZONAS = {
    "Casa de Campo": (18.4140, -68.9180),
    "Cap Cana": (18.4730, -68.4060),
    "Punta Cana": (18.5600, -68.3720),
    "Miches": (18.9830, -69.0430),
}
HUB_EJEMPLO = {"lat": 18.6200, "lng": -68.6500, "nombre": "Hub (ubicación de ejemplo)", "es_ejemplo": True}
VERTEDERO_HIGUEY = (18.6400, -68.7400)  # aproximado, confirmar


def datos_fijos(db) -> None:
    conta.cargar_catalogo(db)
    crm.asegurar_plantillas(db)
    cumplimiento.asegurar_tramites(db)
    cumplimiento.generar_calendario(db, 2027, desde_mes=3)
    if not leer_ajuste(db, "hub"):
        guardar_ajuste(db, "hub", HUB_EJEMPLO)
    if not leer_ajuste(db, "supervisor"):
        guardar_ajuste(db, "supervisor", {"nombre": "Supervisor de operaciones", "telefono": os.environ.get("TELEFONO_SUPERVISOR", "")})
    if leer_ajuste(db, "vida_util_cajas_meses") is None:
        guardar_ajuste(db, "vida_util_cajas_meses", 60)
    n = 0
    for tamano, cantidad in C.INVENTARIO_INICIAL.items():
        for _ in range(cantidad):
            n += 1
            numero = f"OL-{n:02d}"
            if db.scalar(select(Caja).where(Caja.numero == numero)) is None:
                db.add(Caja(numero=numero, tamano_yd3=tamano, ubicacion="hub", estado="apta",
                            lat=HUB_EJEMPLO["lat"], lng=HUB_EJEMPLO["lng"], desde=date(2027, 3, 1),
                            proximo_mantenimiento=date(2027, 6, 1)))
    if db.scalar(select(SitioVertido)) is None:
        prov = Proveedor(nombre="Vertedero de Higüey (Ayuntamiento, confirmar)", tipo="juridica", categoria="vertido")
        db.add(prov)
        db.flush()
        db.add(SitioVertido(nombre="Vertedero de Higüey", lat=VERTEDERO_HIGUEY[0], lng=VERTEDERO_HIGUEY[1],
                            tarifa_carga=3000, horario="Confirmar", proveedor_id=prov.id))
    for nombre, correo, rol, areas in [
        ("Supervisor de operaciones", "supervisor@obralimpia.com.do", "supervisor",
         ["credito", "precios", "flota", "proveedores", "cumplimiento", "cobros", "fiscal", "ruta"]),
        ("Mario Guerra", "mario@obralimpia.com.do", "socio", ["credito", "precios", "ruta"]),
        ("Manuel", "manuel@obralimpia.com.do", "socio", ["flota", "proveedores", "ruta"]),
        ("Mari Gabi", "marigabi@obralimpia.com.do", "socio", ["cumplimiento", "cobros", "fiscal"]),
        ("Contador", "contador@obralimpia.com.do", "contador", []),
    ]:
        if db.scalar(select(Usuario).where(Usuario.correo == correo)) is None:
            db.add(Usuario(nombre=nombre, correo=correo, rol=rol, areas=areas,
                           clave_hash=hash_clave(clave_inicial())))
    db.flush()


def clave_inicial() -> str:
    """Clave con la que se crean los usuarios. En modo live exige una propia (12+ caracteres, no la publicada)."""
    clave = os.environ.get("CLAVE_INICIAL", "")
    if settings.modo == "live" and (len(clave) < 12 or clave == CLAVE_POR_DEFECTO):
        raise RuntimeError("En modo live hay que definir CLAVE_INICIAL con una clave propia de 12 caracteres o más "
                           "(no la que aparece en el README) antes de crear los usuarios.")
    return clave or CLAVE_POR_DEFECTO


def datos_demo(db) -> None:
    if db.scalar(select(Cliente).where(Cliente.es_prueba.is_(True))):
        return
    P = {"es_prueba": True}
    db.add_all([
        PersonalRuta(nombre="Auxiliar (ejemplo)", rol="auxiliar", telefono="8095550101", lleva_app=True, **P),
        PersonalRuta(nombre="Chofer de Don Quico (ejemplo)", rol="chofer", telefono="8095550102",
                     empresa="Don Quico", canal_preferido="sms", **P),
        Proveedor(nombre="Don Quico – camión con chofer (ejemplo)", tipo="fisica", categoria="camion",
                  telefono="8095550103", tarifa_dia=15000, **P),
        Proveedor(nombre="Propietario del hub (ejemplo)", tipo="fisica", categoria="hub", telefono="8095550104", **P),
        Empleado(nombre="Supervisor(a) de operaciones (ejemplo)", puesto="Supervisor de operaciones",
                 salario_mensual=40000, ingreso=date(2027, 3, 1), **P),
        Empleado(nombre="Auxiliar de patio y ruta (ejemplo)", puesto="Auxiliar de patio y ruta",
                 salario_mensual=22000, ingreso=date(2027, 4, 1), **P),
    ])
    clientes = [
        ("Constructora Ejemplo Uno", "101000001", "empresa", False, "Casa de Campo", "Villa 12, Casa de Campo"),
        ("Remodelaciones Ejemplo", "101000002", "empresa", False, "Cap Cana", "Lote 7, Cap Cana"),
        ("Constructora Aybar (ejemplo, parte vinculada)", "101000003", "empresa", True, "Punta Cana", "Torre B, Punta Cana"),
    ]
    for i, (nombre, rnc, tipo, vinc, zona, obra) in enumerate(clientes, start=1):
        c = Cliente(nombre=nombre, rnc=rnc, rnc_validado=True, tipo=tipo, parte_vinculada=vinc, contacto=f"Ing. Ejemplo {i}",
                    telefono=f"80955502{i:02d}", correo=f"cliente{i}@ejemplo.do", correo_facturacion=f"pagos{i}@ejemplo.do",
                    prepago_requerido=False, **P)
        db.add(c)
        db.flush()
        lat, lng = ZONAS[zona]
        db.add(Obra(cliente_id=c.id, nombre=obra, complejo=zona, lat=lat + 0.004 * i, lng=lng - 0.003 * i,
                    contacto_obra=f"Maestro de obra {i}", telefono_obra=f"80955503{i:02d}", **P))
        db.add(Contrato(cliente_id=c.id, numero=f"CON-01-90{i:02d}", fecha_firma=date(2027, 3, 15),
                        precio_lanzamiento=True, estado="vigente", **P))
    for empresa, contacto, zona, fuente, lev in [
        ("Desarrolladora Este (ejemplo)", "Arq. Pérez", "Cap Cana", "lista_desarrolladores", 8),
        ("Hotel en remodelación (ejemplo)", "Ing. Gómez", "Punta Cana", "lista_desarrolladores", 12),
        ("Administración de complejo (ejemplo)", "Lic. Martínez", "Casa de Campo", "administraciones", 3),
        ("Remodelador independiente (ejemplo)", "Sr. Díaz", "Miches", "instagram", 1),
    ]:
        db.add(Prospecto(empresa=empresa, contacto=contacto, zona=zona, fuente=fuente, levantes_mes_estimados=lev,
                         correo=f"{contacto.split()[-1].lower()}@ejemplo.do", proximo_seguimiento=hoy(), **P))
    db.flush()


def borrar_prueba(db) -> int:
    """Borra todo lo marcado es_prueba (A10) antes de arrancar en real. Devuelve filas borradas."""
    from sqlalchemy import update

    from app.models import (
        AplicacionPago, Asiento, Factura, LineaAsiento, LineaFactura, Obra, Pago, PosicionGPS, Ruta,
    )

    obras_prueba = select(Obra.id).where(Obra.es_prueba.is_(True))
    # Las cajas son reales: las que estaban en obras de prueba vuelven al hub.
    db.execute(update(Caja).where(Caja.obra_id.in_(obras_prueba))
               .values(obra_id=None, ubicacion="hub", desde=None, lat=None, lng=None, aviso_dia6_enviado=False))
    # Tablas hijas sin marca propia.
    facturas_prueba = select(Factura.id).where(Factura.es_prueba.is_(True))
    db.execute(delete(LineaFactura).where(LineaFactura.factura_id.in_(facturas_prueba)))
    db.execute(delete(AplicacionPago).where(AplicacionPago.factura_id.in_(facturas_prueba)
                                            | AplicacionPago.pago_id.in_(select(Pago.id).where(Pago.es_prueba.is_(True)))))
    db.execute(delete(LineaAsiento).where(LineaAsiento.asiento_id.in_(select(Asiento.id).where(Asiento.es_prueba.is_(True)))))
    db.execute(delete(PosicionGPS).where(PosicionGPS.ruta_id.in_(select(Ruta.id).where(Ruta.es_prueba.is_(True)))))
    db.execute(update(Factura).where(Factura.es_prueba.is_(True)).values(factura_modificada_id=None))
    n = 0
    for tabla in reversed(Base.metadata.sorted_tables):
        if "es_prueba" in tabla.c:
            n += db.execute(delete(tabla).where(tabla.c.es_prueba.is_(True))).rowcount or 0
    # Las series de prueba (e-NCF de prueba, conduces y cotizaciones de prueba) vuelven a cero.
    from app.models import Ajuste

    db.execute(delete(Ajuste).where(Ajuste.clave.like("secuencia:encf-prueba:%")))
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--borrar-prueba", action="store_true")
    a = ap.parse_args()
    init_db()
    with session_scope() as db:
        if a.borrar_prueba:
            print(f"Borrados {borrar_prueba(db)} registros de prueba")
            return
        datos_fijos(db)
        if a.demo:
            datos_demo(db)
    print("Listo.")


if __name__ == "__main__":
    main()
