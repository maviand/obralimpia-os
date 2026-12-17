# ObraLimpia OS

Sistema que opera ObraLimpia con una sola persona (el supervisor de operaciones) más el personal de ruta.
Seis bots hacen el trabajo diario y piden aprobación solo para lo que el documento de arquitectura
reservó a una persona (crédito, precios, pagos, cobros desde el día 30, notas de crédito).

| Bot | Qué hace |
|---|---|
| Despacho | Lee los pedidos por WhatsApp, arma la ruta a las 12:00 y la envía a las 12:30, confirma el camión, avisa al cliente, controla las cajas (aviso del día 6, días extra). |
| CRM | Seguimiento a prospectos (días 2, 7, 14, 30 y luego mensual), agenda de visitas de Mario, cotizaciones, contratos. |
| Cobros | Factura electrónica por levante o quincenal, envío al cliente, escalera de cobro, pagos, retenciones, conciliación bancaria. |
| Contabilidad | Asientos en el catálogo de 75 cuentas, compras con retenciones, costo del camión y del vertido por ruta, nómina, depreciación, cierre del día 5. |
| Cumplimiento | Calendario DGII/TSS, permisos, padrón de RNC, precio semanal del gasoil (MICM), cambios de normas. |
| Reportes | Tablero, resumen diario, paquete mensual en Excel, formatos 606/607, IT-1, IR-17, reporte mensual a cada cliente. |

Pantallas: tablero, bandeja del supervisor, mapa de flota, despacho, mensajes, CRM, clientes, facturas y cobros,
contabilidad, reportes, cumplimiento, bots y ajustes. El auxiliar usa una página de celular con el enlace de
la ruta del día (GPS, firma, fotos, ticket de vertido); no necesita usuario.

## Qué API del gobierno existe

Solo la **factura electrónica de la DGII (e-CF)** tiene API, y se usa a través de un proveedor autorizado.
Las declaraciones (606, 607, IT-1, IR-17, IR-2), la TSS, Medio Ambiente, los ayuntamientos y el MICM no tienen API:
el sistema prepara los archivos y cifras, y una persona los sube en cada portal. El padrón de RNC se descarga
del sitio de la DGII una vez por semana.

## Arranque en una computadora

Requiere Python 3.12 o más nuevo.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # llene SECRET_KEY y CLAVE_INICIAL como mínimo
python -m app.seed --demo       # catálogo, cajas, usuarios y datos de prueba marcados es_prueba
uvicorn app.main:app --port 8000
```

Abra http://localhost:8000 y entre con `supervisor@obralimpia.com.do` y la `CLAVE_INICIAL`
(si no la puso, es `obralimpia2027`: cámbiela en Ajustes). Los otros usuarios son
`mario@`, `manuel@`, `marigabi@` y `contador@obralimpia.com.do`.

Pruebas: `python -m pytest -q`.

## Modo de prueba y modo real

`OBRALIMPIA_MODO=sandbox` (el valor por defecto) guarda cada mensaje y cada e-CF en la base, pero no envía nada.
En Mensajes hay un simulador de WhatsApp para probar como si fuera un cliente o el maestro de obra.

Para pasar a `live` hacen falta estas cuentas, todas a nombre de ObraLimpia (I2):

1. **WhatsApp Business Platform** (Meta Cloud API): número verificado, token y plantillas aprobadas.
   Webhook: `https://SU-DOMINIO/webhooks/whatsapp` con el `WHATSAPP_VERIFY_TOKEN`.
2. **Twilio** u otro proveedor de SMS, como respaldo.
3. **Google Workspace** en obralimpia.com.do, con contraseña de aplicación para SMTP.
4. **Proveedor autorizado de e-CF** con API. `app/integrations/ecf.py` trae un cliente genérico
   (`ProveedorHTTP`) que hay que ajustar a la documentación del proveedor elegido.
5. **Clave de la API de Anthropic** para Claude.
6. `SECRET_KEY` larga y aleatoria (la app no arranca en `live` sin ella) y un dominio con HTTPS.

Antes de arrancar en real: `python -m app.seed --borrar-prueba` borra todos los datos de prueba,
devuelve las cajas al hub y reinicia las series de prueba.

## Claude

Claude lee los mensajes de WhatsApp (intención, tamaño de caja, material, idioma), redacta respuestas con la
voz de la marca y busca en la web el precio del gasoil y los cambios de normas. El modelo por defecto es
`claude-opus-5-5`; se puede poner uno más barato con `CLAUDE_MODEL` (por ejemplo `claude-haiku-5-5`).
Las llamadas usan el respaldo automático del servidor (`fallbacks: "default"`): si el modelo principal declina
una solicitud, la API la reintenta con otro modelo. Sin clave de API, el sistema funciona con reglas simples.

## Datos que faltan

- **Precio base del gasoil (E6):** el precio MICM del gasoil óptimo de la semana del 4 de enero de 2027.
  Se anota en Cumplimiento. Sin él, el ajuste por combustible de las facturas queda en cero.
- **Ubicación del hub y del vertedero (B5):** hoy tienen coordenadas de ejemplo. Se cambian en Ajustes.
- **Tarifa y proveedor reales del vertedero, y la tarifa del camión.**
- **Tasas de TSS y escala de ISR** para la nómina: confirmar con el contador.

## Aprobar desde WhatsApp

Cada aprobación que no sale sola llega por WhatsApp al supervisor y a los socios del área que tengan su número
en Ajustes. Se responde `SÍ 12` para aprobar o `NO 12 motivo` para rechazar. Cada uno solo aprueba su área
(A4): Mario crédito y precios, Manuel flota y pagos a proveedores, Mari Gabi cumplimiento y cobros.

## Producción

Cualquier servidor Linux con Docker sirve (I3 acepta hospedaje fuera del país):

```bash
cp .env.example .env     # llene todo, incluido POSTGRES_PASSWORD, SECRET_KEY y WHATSAPP_APP_SECRET
docker compose up -d     # aplicación + Postgres + respaldo diario a las 2:00 en ./respaldos (30 días)
```

Ponga delante Caddy o Nginx con HTTPS apuntando a `127.0.0.1:8000`. Corra una sola copia de la aplicación:
el horario de bots vive en ella. Copie `./respaldos` fuera del servidor cada semana.

Las pruebas se pueden correr contra Postgres con
`PRUEBAS_DATABASE_URL=postgresql+psycopg://... python -m pytest -q`.
