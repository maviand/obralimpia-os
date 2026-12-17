"""Modelo de datos único de ObraLimpia OS.

Una sola base de datos para todos los módulos: despacho, CRM, facturación, contabilidad,
cumplimiento y reportes. Los registros de prueba llevan es_prueba=True y se borran al arrancar.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, Numeric, String, Text, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

Money = Numeric(14, 2)


class PruebaMixin:
    es_prueba: Mapped[bool] = mapped_column(Boolean, default=False)


# --------------------------------------------------------------------------- personas
class Usuario(Base):
    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120))
    correo: Mapped[str] = mapped_column(String(160), unique=True)
    telefono: Mapped[str | None] = mapped_column(String(30))
    rol: Mapped[str] = mapped_column(String(20))  # supervisor | socio | contador
    # áreas que puede aprobar: credito, precios, flota, proveedores, cumplimiento, cobros, fiscal
    areas: Mapped[list] = mapped_column(JSON, default=list)
    clave_hash: Mapped[str] = mapped_column(String(200))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)


class PersonalRuta(Base, PruebaMixin):
    """Auxiliar de patio y ruta, y choferes del proveedor del camión."""
    __tablename__ = "personal_ruta"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120))
    rol: Mapped[str] = mapped_column(String(20))  # auxiliar | chofer
    telefono: Mapped[str | None] = mapped_column(String(30))
    empresa: Mapped[str] = mapped_column(String(120), default="ObraLimpia")
    canal_preferido: Mapped[str] = mapped_column(String(12), default="whatsapp")  # whatsapp | sms
    lleva_app: Mapped[bool] = mapped_column(Boolean, default=False)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)


class Empleado(Base, PruebaMixin):
    __tablename__ = "empleados"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120))
    cedula: Mapped[str | None] = mapped_column(String(20))
    puesto: Mapped[str] = mapped_column(String(80))
    salario_mensual: Mapped[float] = mapped_column(Money)
    ingreso: Mapped[date] = mapped_column(Date)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)


# --------------------------------------------------------------------------- clientes
class Cliente(Base, PruebaMixin):
    __tablename__ = "clientes"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(160))
    rnc: Mapped[str | None] = mapped_column(String(20))
    rnc_validado: Mapped[bool] = mapped_column(Boolean, default=False)
    tipo: Mapped[str] = mapped_column(String(12), default="empresa")  # empresa | persona | estado
    parte_vinculada: Mapped[bool] = mapped_column(Boolean, default=False)
    contacto: Mapped[str | None] = mapped_column(String(120))
    telefono: Mapped[str | None] = mapped_column(String(30))
    correo: Mapped[str | None] = mapped_column(String(160))
    correo_facturacion: Mapped[str | None] = mapped_column(String(160))
    limite_credito: Mapped[float] = mapped_column(Money, default=80_000)
    facturacion: Mapped[str] = mapped_column(String(12), default="por_levante")  # por_levante | quincenal
    prepago_requerido: Mapped[bool] = mapped_column(Boolean, default=True)
    estado: Mapped[str] = mapped_column(String(16), default="activo")  # activo | solo_contado | suspendido
    whatsapp_optin: Mapped[bool] = mapped_column(Boolean, default=True)
    idioma: Mapped[str] = mapped_column(String(2), default="es")
    creado: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    obras: Mapped[list[Obra]] = relationship(back_populates="cliente")
    contratos: Mapped[list[Contrato]] = relationship(back_populates="cliente")


class Contrato(Base, PruebaMixin):
    __tablename__ = "contratos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    numero: Mapped[str] = mapped_column(String(30), unique=True)
    fecha_firma: Mapped[date | None] = mapped_column(Date)
    precio_lanzamiento: Mapped[bool] = mapped_column(Boolean, default=False)
    precios_especiales: Mapped[dict] = mapped_column(JSON, default=dict)  # {"20": 18000}
    estado: Mapped[str] = mapped_column(String(16), default="borrador")  # borrador | enviado | vigente | terminado
    cliente: Mapped[Cliente] = relationship(back_populates="contratos")


class Obra(Base, PruebaMixin):
    __tablename__ = "obras"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    nombre: Mapped[str] = mapped_column(String(160))
    complejo: Mapped[str | None] = mapped_column(String(80))  # Casa de Campo, Cap Cana, Punta Cana, Miches
    direccion: Mapped[str | None] = mapped_column(String(240))
    lat: Mapped[float | None] = mapped_column(Float)
    lng: Mapped[float | None] = mapped_column(Float)
    contacto_obra: Mapped[str | None] = mapped_column(String(120))
    telefono_obra: Mapped[str | None] = mapped_column(String(30))
    ubicacion_aprobada: Mapped[str | None] = mapped_column(String(240))
    activa: Mapped[bool] = mapped_column(Boolean, default=True)
    cliente: Mapped[Cliente] = relationship(back_populates="obras")


# --------------------------------------------------------------------------- flota
class Caja(Base, PruebaMixin):
    __tablename__ = "cajas"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[str] = mapped_column(String(10), unique=True)  # OL-01
    tamano_yd3: Mapped[int] = mapped_column(Integer)
    ubicacion: Mapped[str] = mapped_column(String(12), default="hub")  # hub | obra | transito | taller
    obra_id: Mapped[int | None] = mapped_column(ForeignKey("obras.id"))
    desde: Mapped[date | None] = mapped_column(Date)
    lat: Mapped[float | None] = mapped_column(Float)
    lng: Mapped[float | None] = mapped_column(Float)
    ultima_inspeccion: Mapped[date | None] = mapped_column(Date)
    proximo_mantenimiento: Mapped[date | None] = mapped_column(Date)
    estado: Mapped[str] = mapped_column(String(12), default="apta")  # apta | reparar | fuera
    aviso_dia6_enviado: Mapped[bool] = mapped_column(Boolean, default=False)
    obra: Mapped[Obra | None] = relationship()


class SitioVertido(Base, PruebaMixin):
    __tablename__ = "sitios_vertido"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120))
    lat: Mapped[float | None] = mapped_column(Float)
    lng: Mapped[float | None] = mapped_column(Float)
    tarifa_carga: Mapped[float | None] = mapped_column(Money)
    alterno: Mapped[bool] = mapped_column(Boolean, default=False)
    horario: Mapped[str | None] = mapped_column(String(80))
    proveedor_id: Mapped[int | None] = mapped_column(ForeignKey("proveedores.id"))


class Ruta(Base, PruebaMixin):
    __tablename__ = "rutas"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    estado: Mapped[str] = mapped_column(String(12), default="propuesta")  # propuesta | aprobada | enviada | en_curso | cerrada
    codigo_dia_camion: Mapped[str | None] = mapped_column(String(12))  # C-001
    camion_confirmado: Mapped[bool] = mapped_column(Boolean, default=False)
    camion_solicitado_en: Mapped[datetime | None] = mapped_column(DateTime)
    costo_camion: Mapped[float | None] = mapped_column(Money)
    auxiliar_id: Mapped[int | None] = mapped_column(ForeignKey("personal_ruta.id"))
    chofer_id: Mapped[int | None] = mapped_column(ForeignKey("personal_ruta.id"))
    token_app: Mapped[str | None] = mapped_column(String(64), unique=True)
    pedidos: Mapped[list[Pedido]] = relationship(back_populates="ruta", order_by="Pedido.orden")


class Pedido(Base, PruebaMixin):
    """Una operación de campo: entrega, cambio (levante) o retiro (levante final)."""
    __tablename__ = "pedidos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    obra_id: Mapped[int] = mapped_column(ForeignKey("obras.id"))
    tipo: Mapped[str] = mapped_column(String(10))  # entrega | cambio | retiro
    tamano_yd3: Mapped[int] = mapped_column(Integer, default=20)
    material: Mapped[str | None] = mapped_column(String(120))
    canal: Mapped[str] = mapped_column(String(12), default="whatsapp")
    recibido_en: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    fecha_programada: Mapped[date | None] = mapped_column(Date)
    estado: Mapped[str] = mapped_column(String(14), default="recibido")
    # recibido | por_aprobar | programado | en_ruta | completado | fallido | cancelado
    nota: Mapped[str | None] = mapped_column(Text)
    ruta_id: Mapped[int | None] = mapped_column(ForeignKey("rutas.id"))
    orden: Mapped[int | None] = mapped_column(Integer)
    caja_entregada_id: Mapped[int | None] = mapped_column(ForeignKey("cajas.id"))
    caja_retirada_id: Mapped[int | None] = mapped_column(ForeignKey("cajas.id"))
    conduce_num: Mapped[str | None] = mapped_column(String(20), unique=True)
    firma_nombre: Mapped[str | None] = mapped_column(String(120))
    firma_png: Mapped[str | None] = mapped_column(Text)  # data URL
    fotos: Mapped[list] = mapped_column(JSON, default=list)
    sitio_vertido_id: Mapped[int | None] = mapped_column(ForeignKey("sitios_vertido.id"))
    ticket_vertido_num: Mapped[str | None] = mapped_column(String(40))
    peso_t: Mapped[float | None] = mapped_column(Float)
    dias_extra: Mapped[int] = mapped_column(Integer, default=0)
    motivo_fallo: Mapped[str | None] = mapped_column(String(240))
    completado_en: Mapped[datetime | None] = mapped_column(DateTime)
    lat_cierre: Mapped[float | None] = mapped_column(Float)
    lng_cierre: Mapped[float | None] = mapped_column(Float)
    factura_id: Mapped[int | None] = mapped_column(ForeignKey("facturas.id"))

    cliente: Mapped[Cliente] = relationship()
    obra: Mapped[Obra] = relationship()
    ruta: Mapped[Ruta | None] = relationship(back_populates="pedidos")
    sitio_vertido: Mapped[SitioVertido | None] = relationship()


class PosicionGPS(Base):
    __tablename__ = "posiciones_gps"
    id: Mapped[int] = mapped_column(primary_key=True)
    ruta_id: Mapped[int] = mapped_column(ForeignKey("rutas.id"), index=True)
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    precision_m: Mapped[float | None] = mapped_column(Float)
    en: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# --------------------------------------------------------------------------- facturación
class Factura(Base, PruebaMixin):
    __tablename__ = "facturas"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    tipo_ecf: Mapped[str] = mapped_column(String(3))  # E31 | E32 | E34
    encf: Mapped[str | None] = mapped_column(String(13), unique=True)  # E310000000001
    fecha: Mapped[date] = mapped_column(Date)
    vence: Mapped[date | None] = mapped_column(Date)
    subtotal: Mapped[float] = mapped_column(Money, default=0)
    itbis: Mapped[float] = mapped_column(Money, default=0)
    total: Mapped[float] = mapped_column(Money, default=0)
    estado: Mapped[str] = mapped_column(String(12), default="borrador")
    # borrador | emitida | pagada | anulada
    ecf_estado: Mapped[str | None] = mapped_column(String(20))  # Aceptado | Rechazado | En proceso | sandbox
    ecf_track_id: Mapped[str | None] = mapped_column(String(80))
    ecf_codigo_seguridad: Mapped[str | None] = mapped_column(String(10))
    factura_modificada_id: Mapped[int | None] = mapped_column(ForeignKey("facturas.id"))
    ultima_accion_cobro: Mapped[str | None] = mapped_column(String(40))
    nota: Mapped[str | None] = mapped_column(Text)

    cliente: Mapped[Cliente] = relationship()
    lineas: Mapped[list[LineaFactura]] = relationship(back_populates="factura", cascade="all, delete-orphan")


class LineaFactura(Base):
    __tablename__ = "lineas_factura"
    id: Mapped[int] = mapped_column(primary_key=True)
    factura_id: Mapped[int] = mapped_column(ForeignKey("facturas.id"))
    concepto: Mapped[str] = mapped_column(String(240))
    cuenta_codigo: Mapped[str] = mapped_column(String(10))
    cantidad: Mapped[float] = mapped_column(Float, default=1)
    precio: Mapped[float] = mapped_column(Money)
    monto: Mapped[float] = mapped_column(Money)
    pedido_id: Mapped[int | None] = mapped_column(ForeignKey("pedidos.id"))
    factura: Mapped[Factura] = relationship(back_populates="lineas")


class Pago(Base, PruebaMixin):
    __tablename__ = "pagos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id"))
    fecha: Mapped[date] = mapped_column(Date)
    monto_recibido: Mapped[float] = mapped_column(Money)
    itbis_retenido: Mapped[float] = mapped_column(Money, default=0)
    isr_retenido: Mapped[float] = mapped_column(Money, default=0)
    medio: Mapped[str] = mapped_column(String(14), default="transferencia")
    referencia: Mapped[str | None] = mapped_column(String(80))
    comprobante_retencion: Mapped[bool] = mapped_column(Boolean, default=False)
    conciliado: Mapped[bool] = mapped_column(Boolean, default=False)
    cliente: Mapped[Cliente] = relationship()
    aplicaciones: Mapped[list[AplicacionPago]] = relationship(back_populates="pago", cascade="all, delete-orphan")


class AplicacionPago(Base):
    __tablename__ = "aplicaciones_pago"
    id: Mapped[int] = mapped_column(primary_key=True)
    pago_id: Mapped[int] = mapped_column(ForeignKey("pagos.id"))
    factura_id: Mapped[int] = mapped_column(ForeignKey("facturas.id"))
    monto: Mapped[float] = mapped_column(Money)  # incluye retenciones imputadas
    pago: Mapped[Pago] = relationship(back_populates="aplicaciones")
    factura: Mapped[Factura] = relationship()


# --------------------------------------------------------------------------- proveedores
class Proveedor(Base, PruebaMixin):
    __tablename__ = "proveedores"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(160))
    rnc: Mapped[str | None] = mapped_column(String(20))
    tipo: Mapped[str] = mapped_column(String(10), default="juridica")  # juridica | fisica
    categoria: Mapped[str] = mapped_column(String(14))  # camion | vertido | hub | profesional | taller | otro
    telefono: Mapped[str | None] = mapped_column(String(30))
    correo: Mapped[str | None] = mapped_column(String(160))
    tarifa_dia: Mapped[float | None] = mapped_column(Money)


class Compra(Base, PruebaMixin):
    """Gasto o compra a proveedor; alimenta el 606 y las cuentas por pagar."""
    __tablename__ = "compras"
    id: Mapped[int] = mapped_column(primary_key=True)
    proveedor_id: Mapped[int] = mapped_column(ForeignKey("proveedores.id"))
    fecha: Mapped[date] = mapped_column(Date)
    ncf: Mapped[str | None] = mapped_column(String(19))
    # Costo causado por la operación (camión, vertido) cuyo comprobante llega después.
    ncf_pendiente: Mapped[bool] = mapped_column(Boolean, default=False)
    tipo_bien_servicio: Mapped[str] = mapped_column(String(2), default="02")  # catálogo 606
    concepto: Mapped[str] = mapped_column(String(240))
    cuenta_codigo: Mapped[str] = mapped_column(String(10))
    monto_servicios: Mapped[float] = mapped_column(Money, default=0)
    monto_bienes: Mapped[float] = mapped_column(Money, default=0)
    itbis: Mapped[float] = mapped_column(Money, default=0)
    itbis_retenido: Mapped[float] = mapped_column(Money, default=0)
    isr_retenido: Mapped[float] = mapped_column(Money, default=0)
    tipo_retencion_isr: Mapped[str | None] = mapped_column(String(2))
    estado: Mapped[str] = mapped_column(String(12), default="por_pagar")  # por_pagar | por_aprobar | pagada
    pagada_en: Mapped[date | None] = mapped_column(Date)
    forma_pago: Mapped[str] = mapped_column(String(2), default="02")
    ruta_id: Mapped[int | None] = mapped_column(ForeignKey("rutas.id"))
    proveedor: Mapped[Proveedor] = relationship()

    @property
    def total(self) -> float:
        return float(self.monto_servicios) + float(self.monto_bienes) + float(self.itbis)

    @property
    def neto_a_pagar(self) -> float:
        return self.total - float(self.itbis_retenido) - float(self.isr_retenido)


# --------------------------------------------------------------------------- contabilidad
class Cuenta(Base):
    __tablename__ = "cuentas"
    codigo: Mapped[str] = mapped_column(String(10), primary_key=True)
    nombre: Mapped[str] = mapped_column(String(160))
    tipo: Mapped[str] = mapped_column(String(10))  # Grupo | Subgrupo | Detalle
    naturaleza: Mapped[str] = mapped_column(String(10))  # Deudora | Acreedora | Mixta
    nota: Mapped[str | None] = mapped_column(String(160))


class Asiento(Base, PruebaMixin):
    __tablename__ = "asientos"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    descripcion: Mapped[str] = mapped_column(String(240))
    origen: Mapped[str] = mapped_column(String(20))  # factura | pago | compra | pago_proveedor | nomina | ajuste | depreciacion | apertura
    origen_id: Mapped[int | None] = mapped_column(Integer)
    creado_por: Mapped[str] = mapped_column(String(40), default="bot:contabilidad")
    lineas: Mapped[list[LineaAsiento]] = relationship(back_populates="asiento", cascade="all, delete-orphan")


class LineaAsiento(Base):
    __tablename__ = "lineas_asiento"
    id: Mapped[int] = mapped_column(primary_key=True)
    asiento_id: Mapped[int] = mapped_column(ForeignKey("asientos.id"))
    cuenta_codigo: Mapped[str] = mapped_column(ForeignKey("cuentas.codigo"))
    debe: Mapped[float] = mapped_column(Money, default=0)
    haber: Mapped[float] = mapped_column(Money, default=0)
    tercero: Mapped[str | None] = mapped_column(String(160))
    asiento: Mapped[Asiento] = relationship(back_populates="lineas")


class MovimientoBanco(Base, PruebaMixin):
    __tablename__ = "movimientos_banco"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date)
    descripcion: Mapped[str] = mapped_column(String(240))
    monto: Mapped[float] = mapped_column(Money)  # + entrada, - salida
    referencia: Mapped[str | None] = mapped_column(String(80))
    conciliado_tipo: Mapped[str | None] = mapped_column(String(12))  # pago | compra | otro
    conciliado_id: Mapped[int | None] = mapped_column(Integer)


# --------------------------------------------------------------------------- CRM
class Prospecto(Base, PruebaMixin):
    __tablename__ = "prospectos"
    id: Mapped[int] = mapped_column(primary_key=True)
    empresa: Mapped[str] = mapped_column(String(160))
    contacto: Mapped[str | None] = mapped_column(String(120))
    cargo: Mapped[str | None] = mapped_column(String(80))
    telefono: Mapped[str | None] = mapped_column(String(30))
    correo: Mapped[str | None] = mapped_column(String(160))
    zona: Mapped[str | None] = mapped_column(String(80))
    fuente: Mapped[str] = mapped_column(String(40), default="lista_desarrolladores")
    etapa: Mapped[str] = mapped_column(String(14), default="nuevo")
    # nuevo | contactado | visita | cotizado | negociacion | ganado | perdido
    levantes_mes_estimados: Mapped[float | None] = mapped_column(Float)
    notas: Mapped[str | None] = mapped_column(Text)
    proximo_seguimiento: Mapped[date | None] = mapped_column(Date, index=True)
    seguimientos_hechos: Mapped[int] = mapped_column(Integer, default=0)
    ultimo_contacto: Mapped[date | None] = mapped_column(Date)
    whatsapp_optin: Mapped[bool] = mapped_column(Boolean, default=False)
    no_contactar: Mapped[bool] = mapped_column(Boolean, default=False)
    motivo_perdida: Mapped[str | None] = mapped_column(String(240))
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    actividades: Mapped[list[Actividad]] = relationship(back_populates="prospecto", order_by="Actividad.fecha.desc()")


class Actividad(Base, PruebaMixin):
    __tablename__ = "actividades"
    id: Mapped[int] = mapped_column(primary_key=True)
    prospecto_id: Mapped[int | None] = mapped_column(ForeignKey("prospectos.id"))
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"))
    tipo: Mapped[str] = mapped_column(String(12))  # visita | llamada | correo | whatsapp | nota | cotizacion
    fecha: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    resumen: Mapped[str] = mapped_column(Text)
    por: Mapped[str] = mapped_column(String(40), default="bot:crm")
    prospecto: Mapped[Prospecto | None] = relationship(back_populates="actividades")


class Cotizacion(Base, PruebaMixin):
    __tablename__ = "cotizaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[str] = mapped_column(String(20), unique=True)
    prospecto_id: Mapped[int | None] = mapped_column(ForeignKey("prospectos.id"))
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"))
    fecha: Mapped[date] = mapped_column(Date)
    valida_hasta: Mapped[date] = mapped_column(Date)
    lineas: Mapped[list] = mapped_column(JSON, default=list)  # [{concepto, cantidad, precio}]
    precio_lanzamiento: Mapped[bool] = mapped_column(Boolean, default=False)
    subtotal: Mapped[float] = mapped_column(Money, default=0)
    itbis: Mapped[float] = mapped_column(Money, default=0)
    total: Mapped[float] = mapped_column(Money, default=0)
    estado: Mapped[str] = mapped_column(String(12), default="borrador")  # borrador | por_aprobar | enviada | aceptada | rechazada
    prospecto: Mapped[Prospecto | None] = relationship()


class PlantillaMensaje(Base):
    """Plantillas que el supervisor aprueba una vez; el bot solo envía en frío con plantillas aprobadas."""
    __tablename__ = "plantillas"
    id: Mapped[int] = mapped_column(primary_key=True)
    clave: Mapped[str] = mapped_column(String(40), unique=True)
    canal: Mapped[str] = mapped_column(String(10))  # correo | whatsapp | sms
    asunto: Mapped[str | None] = mapped_column(String(200))
    cuerpo: Mapped[str] = mapped_column(Text)
    aprobada: Mapped[bool] = mapped_column(Boolean, default=False)


# --------------------------------------------------------------------------- mensajería y control
class Mensaje(Base, PruebaMixin):
    __tablename__ = "mensajes"
    id: Mapped[int] = mapped_column(primary_key=True)
    direccion: Mapped[str] = mapped_column(String(9))  # entrante | saliente
    canal: Mapped[str] = mapped_column(String(10))  # whatsapp | sms | correo
    contraparte: Mapped[str] = mapped_column(String(160))  # teléfono o correo
    asunto: Mapped[str | None] = mapped_column(String(200))
    cuerpo: Mapped[str] = mapped_column(Text)
    adjunto: Mapped[str | None] = mapped_column(String(240))
    estado: Mapped[str] = mapped_column(String(10), default="pendiente")  # pendiente | enviado | sandbox | fallido | recibido | procesado
    error: Mapped[str | None] = mapped_column(Text)
    proveedor_msg_id: Mapped[str | None] = mapped_column(String(120))
    bot: Mapped[str | None] = mapped_column(String(20))
    relacion: Mapped[str | None] = mapped_column(String(40))  # "pedido:12", "factura:3"
    creado: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class Aprobacion(Base, PruebaMixin):
    __tablename__ = "aprobaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    accion: Mapped[str] = mapped_column(String(40))  # clave del registro de acciones
    area: Mapped[str] = mapped_column(String(14))  # credito | precios | flota | proveedores | cumplimiento | cobros | fiscal
    titulo: Mapped[str] = mapped_column(String(200))
    detalle: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    monto: Mapped[float | None] = mapped_column(Money)
    solicitada_por: Mapped[str] = mapped_column(String(30))
    estado: Mapped[str] = mapped_column(String(10), default="pendiente")  # pendiente | aprobada | rechazada | auto
    auto_aprobar_en: Mapped[datetime | None] = mapped_column(DateTime)
    decidida_por: Mapped[str | None] = mapped_column(String(120))
    decidida_en: Mapped[datetime | None] = mapped_column(DateTime)
    comentario: Mapped[str | None] = mapped_column(Text)
    resultado: Mapped[str | None] = mapped_column(Text)
    creada: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class RegistroBot(Base):
    __tablename__ = "registro_bots"
    id: Mapped[int] = mapped_column(primary_key=True)
    bot: Mapped[str] = mapped_column(String(20), index=True)
    accion: Mapped[str] = mapped_column(String(60))
    detalle: Mapped[str] = mapped_column(Text)
    nivel: Mapped[str] = mapped_column(String(8), default="info")  # info | aviso | error
    en: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class Obligacion(Base, PruebaMixin):
    __tablename__ = "obligaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    codigo: Mapped[str] = mapped_column(String(30))  # IT-1, IR-17, 606, AMB-INFORME...
    nombre: Mapped[str] = mapped_column(String(200))
    entidad: Mapped[str] = mapped_column(String(20))  # DGII | TSS | Medio Ambiente | Ayuntamiento | Interna
    periodo: Mapped[str | None] = mapped_column(String(10))  # 2027-04
    vence: Mapped[date] = mapped_column(Date, index=True)
    responsable: Mapped[str] = mapped_column(String(60), default="supervisor")
    estado: Mapped[str] = mapped_column(String(12), default="pendiente")  # pendiente | preparada | presentada | pagada | no_aplica
    archivo: Mapped[str | None] = mapped_column(String(240))
    monto: Mapped[float | None] = mapped_column(Money)
    nota: Mapped[str | None] = mapped_column(Text)


class Tramite(Base, PruebaMixin):
    """Permisos y registros con estado: RNC, Registro Mercantil, autorización ambiental, etc."""
    __tablename__ = "tramites"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(160))
    entidad: Mapped[str] = mapped_column(String(60))
    estado: Mapped[str] = mapped_column(String(14), default="pendiente")  # pendiente | en_tramite | vigente | vencido
    numero: Mapped[str | None] = mapped_column(String(60))
    responsable: Mapped[str | None] = mapped_column(String(60))
    vence: Mapped[date | None] = mapped_column(Date)
    proximo_paso: Mapped[str | None] = mapped_column(String(240))
    nota: Mapped[str | None] = mapped_column(Text)


class PrecioCombustible(Base):
    __tablename__ = "precios_combustible"
    id: Mapped[int] = mapped_column(primary_key=True)
    semana_inicio: Mapped[date] = mapped_column(Date, unique=True)
    gasoil_optimo: Mapped[float] = mapped_column(Money)
    fuente: Mapped[str] = mapped_column(String(240))


class AvisoNormativo(Base):
    __tablename__ = "avisos_normativos"
    id: Mapped[int] = mapped_column(primary_key=True)
    fuente: Mapped[str] = mapped_column(String(60))
    titulo: Mapped[str] = mapped_column(String(240))
    url: Mapped[str | None] = mapped_column(String(400))
    resumen: Mapped[str | None] = mapped_column(Text)
    impacto: Mapped[str] = mapped_column(String(8), default="revisar")  # ninguno | revisar | alto
    detectado: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    revisado: Mapped[bool] = mapped_column(Boolean, default=False)


class Ajuste(Base):
    __tablename__ = "ajustes"
    clave: Mapped[str] = mapped_column(String(60), primary_key=True)
    valor: Mapped[dict | list | str | float | None] = mapped_column(JSON)
