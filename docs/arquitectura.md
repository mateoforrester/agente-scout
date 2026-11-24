# Arquitectura de Scout

> Generado por `scripts/exportar_grafo.py` a partir del código (grafo compilado y contrato
> OpenAPI). No editar a mano: si cambia algo, se vuelve a correr el script.

## Capas (C14 p5)

```mermaid
graph LR;
    navegador([Persona en el navegador]) --> ui[Streamlit<br/>app/streamlit_app.py]
    otro([Swagger / otro programa]) --> api
    ui -- HTTP --> api[FastAPI<br/>src/scout/api.py]
    api --> servicio[Servicio de aplicación<br/>src/scout/servicio.py]
    servicio --> agente[Agente: LangGraph + tools + skills<br/>src/scout/agent/]
    agente --> datos[(SQLite + trazas<br/>memoria, checkpoints, repo)]
    agente --> gemini([Gemini])
    agente --> fuentes([Get on Board / Himalayas])
```

La interfaz no importa el agente: le habla a la API por HTTP. En Docker, `ui` llama a
`http://api:8000` y solo `api` monta el volumen de datos.

## Grafo del agente

Etapas de C10 (preparación → ejecución → persistencia) envolviendo el Agent Loop de C9
(`decidir` ⇄ `ejecutar_tool`) y los dos puntos de aprobación humana de C11:
`aprobar_intencion` (¿adapto el CV para esta vacante?) y `revisar_cv` (aceptar, editar o
descartar el CV generado). Las flechas punteadas son rutas condicionales.

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	preparar(preparar)
	decidir(decidir)
	ejecutar_tool(ejecutar_tool)
	pedido_explicito(pedido_explicito)
	aprobar_intencion(aprobar_intencion)
	rechazar_propuesta(rechazar_propuesta)
	policy_intencion(policy_intencion)
	generar_cv(generar_cv)
	revisar_cv(revisar_cv)
	validar_edicion(validar_edicion)
	descartar_cv(descartar_cv)
	guardar_cv(guardar_cv)
	persistir(persistir)
	__end__([<p>__end__</p>]):::last
	__start__ --> preparar;
	aprobar_intencion -.-> policy_intencion;
	aprobar_intencion -.-> rechazar_propuesta;
	decidir -.-> ejecutar_tool;
	decidir -.-> persistir;
	descartar_cv -.-> decidir;
	descartar_cv -.-> persistir;
	ejecutar_tool -.-> aprobar_intencion;
	ejecutar_tool -.-> decidir;
	generar_cv -.-> decidir;
	generar_cv -.-> persistir;
	generar_cv -.-> revisar_cv;
	guardar_cv -.-> decidir;
	guardar_cv -.-> persistir;
	pedido_explicito --> policy_intencion;
	policy_intencion -.-> decidir;
	policy_intencion -.-> generar_cv;
	policy_intencion -.-> persistir;
	preparar -.-> decidir;
	preparar -.-> pedido_explicito;
	preparar -.-> persistir;
	rechazar_propuesta --> decidir;
	revisar_cv -.-> descartar_cv;
	revisar_cv -.-> guardar_cv;
	revisar_cv -.-> validar_edicion;
	validar_edicion --> revisar_cv;
	persistir --> __end__;
	aprobar_intencion -.-> aprobar_intencion;
	revisar_cv -.-> revisar_cv;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## Endpoints de la API (desde `/openapi.json`)

| Método | Ruta | Qué hace | Respuestas |
|---|---|---|---|
| GET | `/health/live` | ¿El proceso está vivo? | 200 |
| GET | `/health/ready` | ¿Puede atender? Skills, base de datos y, en modo real, la API key (503 si no). | 200, 503 |
| GET | `/arquitectura` | Nodos y aristas del grafo, tools y skills, leídos del código que corre. | 200 |
| GET | `/conversaciones` | Conversaciones del usuario, con cuántas pausas esperan una decisión (⏸). | 200 |
| POST | `/conversaciones` | Una conversación nueva (el perfil y los CV se comparten entre todas). | 201 |
| DELETE | `/conversaciones/{conv_id}` | Borra el chat y los pedidos. Perfil, evaluaciones y CV quedan (son del usuario). | 204, 404, 422 |
| GET | `/conversaciones/{conv_id}/mensajes` | El chat, con `respondida` y la pausa `activo` (versión y hash) de cada mensaje. Solo lee. | 200, 404, 422 |
| POST | `/conversaciones/{conv_id}/sincronizar` | Publica en el chat las pausas que quedaron sin mensaje (por ejemplo, tras una caída). | 200, 404, 422 |
| POST | `/conversaciones/{conv_id}/cv` | CV adjunto (PDF o DOCX): se ocultan los datos personales y aparece el formulario en el chat. | 201, 404, 413, 422, 503 |
| POST | `/conversaciones/{conv_id}/perfil/demo` | Solo en modo demo: el perfil ficticio como formulario para confirmar. | 201, 404, 409, 422 |
| POST | `/conversaciones/{conv_id}/perfil/edicion` | Muestra el perfil confirmado como formulario en el chat. | 201, 404, 422 |
| POST | `/conversaciones/{conv_id}/perfil/confirmacion` | La persona confirmó el formulario: recién ahora se escribe en la memoria (Write Gate, C10). | 200, 404, 409, 422 |
| GET | `/perfil` | Perfil y preferencias confirmados (memoria persistente). El contacto no se devuelve. | 200, 404 |
| POST | `/conversaciones/{conv_id}/pedidos` | Un mensaje al agente. Responde cuando termina o cuando pausa esperando tu decisión. | 201, 404, 422 |
| GET | `/conversaciones/{conv_id}/pedidos` | Lo que costó la conversación: los pedidos al agente y lo que usó el modelo fuera de él (carga del CV, | 200, 404, 422 |
| POST | `/conversaciones/{conv_id}/pedidos/stream` | Lo mismo, pero con el progreso **en vivo** por SSE (`curl -N`). | 200, 404, 422 |
| POST | `/conversaciones/{conv_id}/adaptaciones` | Pedido explícito de adaptar el CV para una vacante (el botón de la tarjeta). | 201, 404, 422 |
| POST | `/conversaciones/{conv_id}/adaptaciones/stream` | Lo mismo, con el progreso en vivo. | 200, 404, 422 |
| GET | `/runs/{run_id}` | Cómo está ahora el pedido (snapshot del checkpoint) y, si pausó, qué espera. | 200, 404, 422 |
| POST | `/runs/{run_id}/decisiones` | Aprobar, editar o rechazar la pausa vigente. 409 si la versión o el hash son viejos. | 200, 404, 409, 422 |
| POST | `/runs/{run_id}/decisiones/stream` | Lo mismo, con el progreso en vivo (por ejemplo, mientras genera el CV). | 200, 404, 422 |
| GET | `/vacantes` | Vacantes con su última evaluación (para dibujar las tarjetas de una vez). | 200, 422 |
| POST | `/conversaciones/{conv_id}/vacantes` | Vacante pegada a mano: se registra, se evalúa y aparece como tarjeta en el chat. | 201, 404, 422, 503 |
| POST | `/conversaciones/{conv_id}/feedback` | 👍 / 👎 sobre una vacante; si el motivo es una regla general, queda una pregunta en el chat. | 200, 404, 422 |
| POST | `/conversaciones/{conv_id}/preferencias/respuesta` | Sí / no a "¿lo tengo en cuenta de ahora en más?" (solo con un sí se guarda). | 200, 404, 409, 422 |
| GET | `/cvs` | Los CV adaptados que aceptaste (última versión de cada vacante). | 200 |
| GET | `/cvs/{vacante_id}/pdf` | El CV aceptado en PDF (el mismo Markdown que revisaste). | 200, 404, 422 |
| GET | `/cvs/{vacante_id}/markdown` | El CV aceptado en Markdown. | 200, 404, 422 |
| GET | `/runs/{run_id}/eventos` | Qué pasó en el pedido: el event log (sin CV, contacto ni secretos). | 200, 404, 422 |
| GET | `/runs/{run_id}/eventos/stream` | Los mismos eventos en formato SSE. Es un **replay**: reproduce lo guardado y termina. | 200, 404, 422 |
| GET | `/conversaciones/{conv_id}/inspeccion` | El panel "🔍 Qué está haciendo Scout": traza, state, contexto y memoria del último pedido. | 200, 404, 422 |
| DELETE | `/datos` | Borra perfil, preferencias, chat, evaluaciones y CV del usuario. No se puede deshacer. | 204, 422 |
