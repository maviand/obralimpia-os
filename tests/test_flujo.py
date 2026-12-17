"""Un día de trabajo completo, por las pantallas: pedido por WhatsApp → ruta → app del auxiliar → factura → pago."""
from sqlalchemy import select

from app.core import firma_documento
from app.db import session_scope
from app.models import Aprobacion, Caja, Compra, Factura, Mensaje, Pedido, Ruta
from tests.conftest import en, entrar

TEL_OBRA = "8095550301"  # maestro de obra del cliente de ejemplo 1


def _aprobar_pendientes(c, accion):
    with session_scope() as db:
        ids = [a.id for a in db.scalars(select(Aprobacion).where(Aprobacion.accion == accion,
                                                                Aprobacion.estado == "pendiente"))]
    assert ids, f"no hay aprobación pendiente de {accion}"
    for i in ids:
        r = c.post(f"/bandeja/{i}", data={"decision": "aprobar"}, follow_redirects=False)
        assert r.status_code == 303


def _ruta_del_dia():
    with session_scope() as db:
        r = db.scalar(select(Ruta).order_by(Ruta.id.desc()))
        return r.token_app, [(p.id, p.tipo) for p in r.pedidos]


def test_login_obligatorio(cliente):
    r = cliente.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/entrar")
    r = cliente.post("/entrar", data={"correo": "supervisor@obralimpia.com.do", "clave": "mala"})
    assert "incorrectos" in r.text
    entrar(cliente)
    assert cliente.get("/").status_code == 200


def test_dia_completo(cliente):
    entrar(cliente)

    # Lunes 5 de abril de 2027, 9:00: el maestro de obra pide una caja por WhatsApp.
    en("2027-04-05T09:00")
    r = cliente.post("/mensajes/simular", data={"telefono": TEL_OBRA, "texto": "Necesito una caja de 20 yardas"})
    assert r.status_code == 200 and "hoy" in r.text
    cliente.post("/despacho/armar-ruta", data={"fecha": "2027-04-05"})
    _aprobar_pendientes(cliente, "enviar_ruta")
    token, paradas = _ruta_del_dia()
    assert paradas[0][1] == "entrega"

    # El auxiliar abre su app (sin usuario), manda GPS y completa la entrega con firma.
    assert cliente.get(f"/ruta/{token}").status_code == 200
    assert cliente.post(f"/ruta/{token}/gps", json={"lat": 18.42, "lng": -68.96}).json() == {"ok": True}
    cliente.post(f"/ruta/{token}/parada/{paradas[0][0]}/en-camino")
    r = cliente.post(f"/ruta/{token}/parada/{paradas[0][0]}/completar",
                     data={"firma_nombre": "Maestro de obra 1", "firma_png": "data:image/png;base64,AAAA"})
    assert "OL-C-" in r.text
    with session_scope() as db:
        assert db.scalar(select(Caja).where(Caja.ubicacion == "obra")) is not None
    assert cliente.get("/api/mapa").json()["camion"]["lat"] == 18.42

    # Miércoles 14 (9 días después): pide el cambio. Lleva 2 días extra y 1 t de sobrepeso.
    en("2027-04-14T08:30")
    cliente.post("/mensajes/simular", data={"telefono": TEL_OBRA, "texto": "La caja está llena, cambio por favor"})
    cliente.post("/despacho/armar-ruta", data={"fecha": "2027-04-14"})
    _aprobar_pendientes(cliente, "enviar_ruta")
    token, paradas = _ruta_del_dia()
    pid = paradas[0][0]
    r = cliente.post(f"/ruta/{token}/parada/{pid}/completar", data={"firma_nombre": "Maestro de obra 1"})
    assert "ticket" in r.text  # sin ticket de vertido no se cierra
    cliente.post(f"/ruta/{token}/parada/{pid}/completar",
                 data={"firma_nombre": "Maestro de obra 1", "ticket": "VH-1001", "peso_t": "11"})

    with session_scope() as db:
        f = db.scalar(select(Factura).order_by(Factura.id.desc()))
        assert f.encf.startswith("E31")
        assert float(f.subtotal) == 16000 + 2 * 500 + 1500  # lanzamiento + días extra + sobrepeso
        assert float(f.total) == round(float(f.subtotal) * 1.18, 2)
        fid, total = f.id, float(f.total)
        assert db.scalar(select(Mensaje).where(Mensaje.relacion == f"factura:{f.id}")).estado == "sandbox"

    # El cliente abre su factura con el enlace firmado; un enlace alterado no abre.
    assert cliente.get(f"/d/factura/{fid}/{firma_documento('factura', fid)}").status_code == 200
    assert cliente.get(f"/d/factura/{fid}/xxxxxxxxxxxx").status_code == 404

    # Paga por transferencia y la factura queda saldada.
    en("2027-04-20T10:00")
    cliente.post("/pagos", data={"cliente_id": 1, "fecha": "2027-04-20", "monto": str(total)})
    with session_scope() as db:
        assert db.get(Factura, fid).estado == "pagada"

    # Cada ruta cerrada causa el día de camión (2 × 15,000) y el vertido (1 carga × 3,000), con NCF pendiente.
    from app import contabilidad as conta
    from datetime import date
    with session_scope() as db:
        er = conta.estado_resultados(db, date(2027, 4, 1), date(2027, 4, 30))
        assert er["costos"] == 2 * 15000 + 3000
        compra = db.scalar(select(Compra).where(Compra.ncf_pendiente.is_(True)))
        cid = compra.id
    cliente.post(f"/compras/{cid}/ncf", data={"ncf": "B0100000010", "itbis": "0"})
    with session_scope() as db:
        assert db.get(Compra, cid).ncf == "B0100000010"
        assert conta.estado_resultados(db, date(2027, 4, 1), date(2027, 4, 30))["costos"] == 33000

    # Las pantallas de finanzas reflejan el mes.
    r = cliente.get("/reportes?mes=2027-04")
    assert "RD$18,500.00" in r.text
    assert cliente.get("/contabilidad?vista=balance&mes=2027-04").text.count("Cuadra") == 1
    # Todas las pantallas abren con datos reales de un mes.
    for url in ("/", "/bandeja", "/despacho", "/mapa", "/mensajes", "/clientes", "/clientes/1", "/facturas",
                f"/facturas/{fid}", "/facturas?estado=todas", "/crm", "/cumplimiento", "/bots", "/ajustes",
                "/contabilidad?vista=diario&mes=2027-04", "/contabilidad?vista=balanza&mes=2027-04",
                "/contabilidad?vista=compras&mes=2027-04", "/contabilidad?vista=nomina", "/reportes/paquete.xlsx?mes=2027-04"):
        assert cliente.get(url).status_code == 200, url
    # Los archivos para la DGII nunca llevan datos de prueba.
    assert cliente.get("/reportes/607.txt?mes=2027-04").text.endswith("|202704|0")


def test_pedido_con_material_prohibido_queda_retenido(cliente):
    entrar(cliente)
    en("2027-04-05T09:00")
    cliente.post("/mensajes/simular", data={"telefono": TEL_OBRA, "texto": "Necesito una caja para tirar asbesto"})
    with session_scope() as db:
        p = db.scalar(select(Pedido).order_by(Pedido.id.desc()))
        assert p.estado == "por_aprobar"
