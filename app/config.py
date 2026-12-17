"""Configuración de ObraLimpia OS.

Todo lo que cambia entre ambientes se lee de variables de entorno (ver .env.example).
Los valores de negocio (tarifario, política de cobros, calendario fiscal) viven aquí
como valores iniciales; el supervisor puede cambiarlos desde Ajustes.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _cargar_env(archivo: Path) -> None:
    """Lee .env (CLAVE=valor) sin pisar variables ya definidas en el sistema."""
    if not archivo.exists():
        return
    for linea in archivo.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        valor = valor.split(" #", 1)[0].strip().strip('"').strip("'")
        if valor:
            os.environ.setdefault(clave.strip(), valor)


_cargar_env(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    database_url: str = _env("DATABASE_URL", f"sqlite:///{BASE_DIR / 'data' / 'obralimpia.db'}")
    secret_key: str = _env("SECRET_KEY", "cambie-esta-clave-en-produccion")
    base_url: str = _env("BASE_URL", "http://localhost:8000")
    # "sandbox": los mensajes y e-CF se guardan en la bandeja de salida sin enviarse.
    # "live": se envían por los proveedores configurados.
    modo: str = _env("OBRALIMPIA_MODO", "sandbox")
    zona_horaria: str = "America/Santo_Domingo"

    # Claude (cerebro de los bots). Sin clave, los bots usan plantillas fijas.
    anthropic_api_key: str = _env("ANTHROPIC_API_KEY")
    claude_model: str = _env("CLAUDE_MODEL", "claude-opus-5-5")

    # WhatsApp Business Platform (Cloud API de Meta)
    whatsapp_token: str = _env("WHATSAPP_TOKEN")
    whatsapp_phone_id: str = _env("WHATSAPP_PHONE_NUMBER_ID")
    whatsapp_verify_token: str = _env("WHATSAPP_VERIFY_TOKEN", "obralimpia-verificacion")
    whatsapp_app_secret: str = _env("WHATSAPP_APP_SECRET")  # firma X-Hub-Signature-256 de Meta

    # SMS de respaldo (Twilio)
    twilio_sid: str = _env("TWILIO_ACCOUNT_SID")
    twilio_token: str = _env("TWILIO_AUTH_TOKEN")
    twilio_from: str = _env("TWILIO_FROM")

    # Correo (SMTP de Google Workspace)
    smtp_host: str = _env("SMTP_HOST", "smtp.gmail.com")
    smtp_port: int = int(_env("SMTP_PORT", "587"))
    smtp_user: str = _env("SMTP_USER")
    smtp_password: str = _env("SMTP_PASSWORD")
    correo_remitente: str = _env("CORREO_REMITENTE", "despacho@obralimpia.com.do")

    # Proveedor autorizado de e-CF (API REST del proveedor)
    ecf_api_url: str = _env("ECF_API_URL")
    ecf_api_key: str = _env("ECF_API_KEY")

    # Empresa
    razon_social: str = "ObraLimpia, SRL"
    rnc: str = _env("OBRALIMPIA_RNC", "")
    telefono_despacho: str = _env("TELEFONO_DESPACHO", "")
    instagram: str = "@obralimpia.rd"


settings = Settings()

# ---------------------------------------------------------------------------
# Tarifario 2027 (10 Comercial y Ventas/01 Tarifario 2027)
# ---------------------------------------------------------------------------
ITBIS = 0.18


@dataclass(frozen=True)
class TamanoCaja:
    yd3: int
    ideal_para: str
    carga_max_t: float
    precio: int


TARIFARIO: dict[int, TamanoCaja] = {
    10: TamanoCaja(10, "Remodelación de baño o cocina, hormigón y tierra", 6, 15_000),
    15: TamanoCaja(15, "Remodelación de villa o apartamento", 8, 17_000),
    20: TamanoCaja(20, "Construcción de villa o torre", 10, 20_000),
    30: TamanoCaja(30, "Obra grande, hoteles, material liviano", 12, 24_000),
}

PRECIO_LANZAMIENTO_20YD = 16_000
LANZAMIENTO_MESES = 4
LANZAMIENTO_FIRMA_HASTA = date(2027, 6, 30)

DIAS_INCLUIDOS = 7
CARGO_DIA_EXTRA = 500
CARGO_VIAJE_FALLIDO = 6_000
CARGO_SOBREPESO_T = 1_500
CARGO_LIMPIEZA = 2_500
CARGO_REUBICACION = 5_000
FRACCION_INDEXADA_COMBUSTIBLE = 0.20  # 20 % del precio se ajusta por gasoil óptimo MICM
CONTRATO_VOLUMEN_LEVANTES_MES = 10

MATERIALES_PROHIBIDOS = [
    "pinturas", "solventes", "aceites", "químicos", "asbesto", "neumáticos",
    "baterías", "equipos eléctricos", "líquidos", "basura doméstica", "residuos hospitalarios",
]

# ---------------------------------------------------------------------------
# Operación (07 Operaciones/01 Manual de operaciones)
# ---------------------------------------------------------------------------
HORA_CORTE_PEDIDOS = time(12, 0)
HORA_ENVIO_RUTA = time(12, 30)  # si nadie cambia la ruta propuesta, sale sola
META_LEVANTES_DIA_CAMION = 2.4
DIA_AVISO_DIAS_EXTRA = 6
HORARIO_DESPACHO = {  # weekday() -> (apertura, cierre)
    0: (time(7), time(17)), 1: (time(7), time(17)), 2: (time(7), time(17)),
    3: (time(7), time(17)), 4: (time(7), time(17)), 5: (time(8), time(12)),
}
HORAS_ESPERA_CONFIRMACION_CAMION = 2

# Inventario inicial de cajas (respuesta de Mario a B6, 17 dic. 2026): 10 cajas. Editable en Ajustes.
INVENTARIO_INICIAL = {15: 2, 20: 4, 30: 4}

# ---------------------------------------------------------------------------
# Cobros (03 Finanzas/02 Política de facturación y cobros, FIS-02)
# ---------------------------------------------------------------------------
LIMITE_CREDITO_DEFECTO = 80_000
PLAZO_PAGO_DIAS = 15
# día desde la factura -> (acción, requiere aprobación)
ESCALERA_COBRO = [
    (0, "envio_factura", False),
    (10, "recordatorio_amable", False),
    (15, "aviso_vencimiento", False),
    (30, "aviso_escrito_solo_contado", True),
    (45, "suspension_y_aviso_retiro", True),
    (60, "retiro_cajas_e_intimacion", True),
    (90, "cobro_legal", True),
]
