FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=America/Santo_Domingo
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN useradd --create-home obralimpia && mkdir -p /app/data && chown -R obralimpia /app
USER obralimpia
EXPOSE 8000
# Siembra idempotente (catálogo, cajas, usuarios) y arranque. Una sola copia: el horario de bots corre aquí.
CMD ["sh", "-c", "python -m app.seed && uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
