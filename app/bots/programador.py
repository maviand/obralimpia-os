"""Horario de los bots (hora de Santo Domingo). Se arranca junto con la aplicación."""
from __future__ import annotations

import logging
from collections.abc import Callable

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from dateutil.relativedelta import relativedelta

from app.aprobaciones import auto_aprobar_vencidas
from app.core import hoy, registrar
from app.db import session_scope

log = logging.getLogger(__name__)
TZ = "America/Santo_Domingo"


def _correr(nombre: str, fn: Callable) -> Callable[[], None]:
    def job():
        try:
            with session_scope() as db:
                fn(db)
        except Exception as exc:  # un bot que falla no detiene a los demás
            log.exception("Bot %s falló", nombre)
            with session_scope() as db:
                registrar(db, nombre, "error", str(exc)[:500], "error")
    job.__name__ = nombre
    return job


def _mes_anterior():
    d = hoy().replace(day=1) - relativedelta(days=1)
    return d.year, d.month


def tareas() -> list[tuple[str, Callable, CronTrigger]]:
    from app.bots import cobros, contabilidad, crm, cumplimiento, despacho, reportes

    def resumen(db):
        despacho.avisar_supervisor(db, reportes.resumen_diario(db))

    def quincena(db):
        d = hoy()
        if d.day == 15 or (d + relativedelta(days=1)).day == 1:
            cobros.facturar_quincena(db)

    return [
        ("aprobaciones", lambda db: (auto_aprobar_vencidas(db), despacho.vigilar_camion(db)),
         CronTrigger(minute="*/5", timezone=TZ)),
        ("ruta_12", lambda db: despacho.armar_ruta(db), CronTrigger(day_of_week="mon-sat", hour=12, minute=0, timezone=TZ)),
        ("manana_operacion", lambda db: despacho.revisar_cajas(db), CronTrigger(hour=7, minute=0, timezone=TZ)),
        ("cobros_diario", lambda db: (cobros.conciliar(db), cobros.escalera(db)), CronTrigger(hour=8, minute=0, timezone=TZ)),
        ("crm_seguimientos", lambda db: crm.seguimientos_del_dia(db),
         CronTrigger(day_of_week="mon-fri", hour=9, minute=0, timezone=TZ)),
        ("vencimientos", lambda db: cumplimiento.revisar_vencimientos(db), CronTrigger(hour=7, minute=30, timezone=TZ)),
        ("resumen_diario", resumen, CronTrigger(day_of_week="mon-sat", hour=17, minute=30, timezone=TZ)),
        ("quincena", quincena, CronTrigger(hour=18, minute=0, timezone=TZ)),
        ("combustible", lambda db: cumplimiento.buscar_precio_combustible(db),
         CronTrigger(day_of_week="fri,sat", hour="9,18", timezone=TZ)),
        ("normas", lambda db: cumplimiento.vigilar_normas(db), CronTrigger(day_of_week="mon", hour=8, timezone=TZ)),
        ("reportes_clientes", lambda db: reportes.enviar_reportes_clientes(db, *_mes_anterior()),
         CronTrigger(day=3, hour=9, timezone=TZ)),
        ("cierre", lambda db: contabilidad.cierre_mensual(db), CronTrigger(day=5, hour=6, timezone=TZ)),
        ("nomina", lambda db: contabilidad.preparar_nomina(db), CronTrigger(day=25, hour=9, timezone=TZ)),
        ("calendario", lambda db: cumplimiento.generar_calendario(db, hoy().year + 1),
         CronTrigger(month=12, day=1, hour=6, timezone=TZ)),
        ("padron_rnc", lambda db: cumplimiento.actualizar_padron(db), CronTrigger(day_of_week="sun", hour=3, timezone=TZ)),
    ]


def iniciar() -> BackgroundScheduler:
    s = BackgroundScheduler(timezone=TZ)
    for nombre, fn, trigger in tareas():
        s.add_job(_correr(nombre, fn), trigger, id=nombre, replace_existing=True, max_instances=1, coalesce=True)
    s.start()
    log.info("Bots programados: %s", ", ".join(j.id for j in s.get_jobs()))
    return s
