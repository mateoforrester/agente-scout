# Scout

Asistente para buscar trabajo **de cualquier rubro**. Busca vacantes (Get on Board, Himalayas o
pegadas a mano), las evalúa contra tu perfil y tus condiciones, profundiza cuando falta un dato y
te propone adaptar el CV a la que mejor encaja. Vos aprobás antes de que genere nada y revisás,
editás o descartás el CV. **Scout nunca se postula por vos.**

Trabajo Final Integrador · Certificación Profesional en AI Agent Developer · ITBA.
Diseño técnico completo: [`docs/PARCIAL_2.md`](docs/PARCIAL_2.md) · arquitectura generada desde el
código: [`docs/arquitectura.md`](docs/arquitectura.md).

> README mínimo para correr la demo. La versión final con las 13 secciones de la consigna se
> completa para la entrega.

## Cómo está armado

```
Navegador → Streamlit (app/) ──HTTP──► FastAPI (src/scout/api.py) → servicio → agente (LangGraph)
Swagger / otro programa ─────HTTP──┘                                            └→ SQLite + trazas
```

La pantalla no importa el agente: le pide todo a la API (Clase 14). La API también se puede usar
sola, desde Swagger.

A la derecha del chat, el panel **"Actividad del agente"** muestra en vivo qué hace Scout:
- el grafo real, con el nodo que corre en azul, lo hecho en verde y la pausa para tu aprobación
  en ámbar;
- quién decidió cada paso (código, modelo o vos);
- cada consulta al modelo, con tokens y milisegundos;
- cada tool, con su resultado;
- lo que costó.

![Panel de actividad del agente](docs/img/panel.png)

## Correrlo

Requisitos: Python 3.12 o más nuevo. Sin API key funciona en **modo demo** (vacantes ficticias y un
modelo simulado); para el modo real hace falta una key de Gemini.

```bash
cd scout
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # opcional: USE_REAL_GEMINI=1 + GEMINI_API_KEY
python scripts/levantar.py
```

`levantar.py` levanta la API y la app juntas y muestra las direcciones (por defecto la app en
http://localhost:8501 y Swagger en http://localhost:8000/docs). Si esos puertos están ocupados,
usa los siguientes libres. Ctrl+C apaga las dos.

También a mano, en dos terminales (como en la Clase 14):

```bash
uvicorn scout.api:app --app-dir src --port 8000
SCOUT_API_URL=http://localhost:8000 streamlit run app/streamlit_app.py
```

### Con Docker

Requiere Docker Compose 2.24 o más nuevo (`docker compose version`).

```bash
docker compose up --build -d        # app: http://localhost:8501 · Swagger: http://localhost:8000/docs
docker compose ps                   # los dos servicios tienen que quedar "healthy"
docker compose down                 # apaga; sin -v tus datos quedan en el volumen
```

Si los puertos están ocupados: `SCOUT_API_PORT=8010 SCOUT_UI_PORT=8511 docker compose up -d`.
Los datos de Docker (un volumen) son distintos de los de la ejecución local (`data/`).

## Probarlo

```bash
pytest                                   # tests sin red ni API key
python evals/run_evals.py --modo offline # examen del agente (modo simulado)
python evals/run_evals.py --modo vivo    # con Gemini real (necesita la key; cuesta centavos)
python scripts/reporte_api.py            # evidencia del contrato HTTP → evals/resultados/api_report.json
```

Resultados del examen con Gemini real: [`evals/resultados/ULTIMO.md`](evals/resultados/ULTIMO.md).

## Límites (a propósito)

- Uso local, de un solo usuario y **sin autenticación**: la API y la app escuchan solo en
  `127.0.0.1`. No exponer a Internet.
- Un solo proceso de la API (SQLite). Un pedido se responde cuando el agente termina o pausa;
  el progreso se puede seguir en vivo.
- Las fuentes con API pública son mayormente tech/remoto; para otros rubros, la vacante se pega a
  mano.
- El CV se procesa con Gemini con los datos personales ocultos; todo lo demás queda en tu
  computadora. Nunca se sube al repo (`data/` está ignorado).
