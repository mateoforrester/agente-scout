# Imagen de Scout: la misma para la API (FastAPI) y la interfaz (Streamlit), como
# Dockerfile.class14 del curso (C14 p27-28). Compose elige el comando de cada servicio.
FROM python:3.12-slim

WORKDIR /app

# Dependencias primero: si solo cambia el código, Docker reutiliza esta capa.
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt

# Código, skills, interfaz y datos ficticios (vacantes de ejemplo). Nunca .env ni el CV real
# (ver .dockerignore).
COPY src/ /app/src/
COPY skills/ /app/skills/
COPY app/ /app/app/
COPY .streamlit/ /app/.streamlit/
COPY data/fixtures/ /app/data/fixtures/

# Los datos de runtime (memoria, checkpoints, trazas) van a /app/runtime, que Compose monta
# como volumen: sobreviven aunque se reemplace el contenedor (C14 p27, p29).
ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    SCOUT_DATA_DIR=/app/runtime

# Usuario sin privilegios; la carpeta del volumen le pertenece.
RUN useradd --create-home scout && mkdir -p /app/runtime && chown scout:scout /app/runtime
USER scout

EXPOSE 8000 8501

# Un solo worker: SQLite + un lock por proceso (C14 p17: persistir no es soportar concurrencia ilimitada).
CMD ["uvicorn", "scout.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
