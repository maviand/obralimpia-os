"""CRM, compras con aprobación, permisos por área, bots y limpieza de datos de prueba."""
from sqlalchemy import func, select

from app.db import session_scope
from app.models import Aprobacion, Caja, Cliente, Compra, Contrato, Cotizacion, Factura, Pedido, Prospecto
from tests.conftest import en, entrar


def test_prospecto_cotizacion_y_cliente(cliente):
    entrar(cliente)
    en("2027-03-10T10:00")
    r = cliente.post("/crm/nuevo", data={"empresa": "Constructora Nueva", "contacto": "Ing. Rosa", "correo": "rosa@nueva.do",
                                         "zona": "Cap Cana", "levantes": "6"}, follow_redirects=False)
    pid = int(r.headers["location"].split("/")[2].split("?")[0])
    cliente.post(f"/crm/{pid}/actividad", data={"tipo": "visita", "resumen": "Visita en obra, 6 levantes al mes"})
    cliente.post(f"/crm/{pid}/cotizar", data={"t20": "6", "lanzamiento": "1"})
    cliente.post(f"/crm/{pid}/cotizar", data={"t30": "12"})  # volumen: va a la bandeja
    with session_scope() as db:
        cots = list(db.scalars(select(Cotizacion).where(Cotizacion.prospecto_id == pid).order_by(Cotizacion.id)))
        assert [c.estado for c in cots] == ["enviada", "por_aprobar"]
        assert float(cots[0].subtotal) == 6 * 16000
    r = cliente.post(f"/crm/{pid}/convertir", data={"rnc": "131-00000-1", "obra_nombre": "Villa 3", "complejo": "Cap Cana",
                                                    "lanzamiento": "true"}, follow_redirects=False)
    cid = int(r.headers["location"].split("/")[2].split("?")[0])
    with session_scope() as db:
        k = db.scalar(select(Contrato).where(Contrato.cliente_id == cid))
        assert k.estado == "enviado" and k.precio_lanzamiento
        kid = k.id
    cliente.post(f"/contratos/{kid}/firmado", data={"fecha": "2027-03-12"})
    with session_scope() as db:
        assert db.get(Contrato, kid).estado == "vigente"
    assert cliente.get(f"/clientes/{cid}").status_code == 200


def test_compra_pasa_por_aprobacion(cliente):
    entrar(cliente)
    en("2027-04-30T10:00")
    with session_scope() as db:
        from app.models import Proveedor
        hub = db.scalar(select(Proveedor).where(Proveedor.categoria == "hub")).id
    cliente.post("/compras", data={"proveedor_id": hub, "fecha": "2027-04-30", "concepto": "Alquiler del hub abril",
                                   "monto": "30000", "itbis": "0", "ncf": "B1100000001"})
    with session_scope() as db:
        c = db.scalar(select(Compra).order_by(Compra.id.desc()))
        assert float(c.isr_retenido) == 3000  # 10 % a persona física por alquiler
        a = db.scalar(select(Aprobacion).where(Aprobacion.accion == "pagar_proveedor", Aprobacion.estado == "pendiente",
                                               Aprobacion.payload["compra_id"].as_integer() == c.id))
        aid, comp_id = a.id, c.id
    cliente.post(f"/bandeja/{aid}", data={"decision": "aprobar"})
    with session_scope() as db:
        assert db.get(Compra, comp_id).estado == "pagada"
    assert "Cuadra" in cliente.get("/contabilidad?vista=balance&mes=2027-04").text


def test_permisos_por_area(cliente):
    entrar(cliente, "manuel@obralimpia.com.do")
    r = cliente.post("/clientes/1/editar", data={"nombre": "Constructora Ejemplo Uno", "limite_credito": "500000",
                                                 "estado": "activo"})
    assert r.status_code == 403  # el crédito lo aprueba Mario
    r = cliente.post("/facturas/cargo", data={"cliente_id": 1, "concepto": "Limpieza", "precio": "2500"})
    assert r.status_code == 403
    assert cliente.post("/ajustes/generales", data={"hub_lat": "18.6", "hub_lng": "-68.6"},
                        follow_redirects=False).status_code == 303


def test_bots_se_pueden_correr_a_mano(cliente):
    entrar(cliente)
    en("2027-04-05T09:00")
    for bot in ("aprobaciones", "manana_operacion", "cobros_diario", "crm_seguimientos", "vencimientos", "resumen_diario"):
        r = cliente.post(f"/bots/{bot}/correr", follow_redirects=False)
        assert r.status_code == 303, bot
    with session_scope() as db:
        from app.models import RegistroBot
        errores = list(db.scalars(select(RegistroBot).where(RegistroBot.nivel == "error")))
        assert not errores, [e.detalle for e in errores]


def test_borrar_prueba_deja_la_base_limpia(cliente):
    # Genera actividad de prueba (pedido, ruta, factura) y luego la borra.
    from tests.test_flujo import test_dia_completo

    test_dia_completo(cliente)
    from app import seed

    with session_scope() as db:
        seed.borrar_prueba(db)
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Cliente)) == 0
        assert db.scalar(select(func.count()).select_from(Pedido)) == 0
        assert db.scalar(select(func.count()).select_from(Factura)) == 0
        assert db.scalar(select(func.count()).select_from(Prospecto)) == 0
        cajas = list(db.scalars(select(Caja)))
        assert len(cajas) == 10 and all(c.ubicacion == "hub" for c in cajas)
