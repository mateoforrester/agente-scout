# Scout

Asistente para buscar trabajo de cualquier rubro: busca vacantes, las evalúa contra tu perfil y
tus condiciones y, si lo aprobás, adapta tu CV a la que mejor encaja. **Nunca se postula por vos.**

Trabajo Final Integrador · Certificación Profesional en AI Agent Developer · ITBA.

**Video demo:** [ver en Google Drive](https://drive.google.com/file/d/1Q0dpZZfzx8jTDsD8T7NEJaOEfuUAnnSq/view?usp=sharing)

## Integrantes

Mateo Forrester

## Problema

Buscar trabajo es manual y repetitivo: revisar decenas de vacantes por semana, decidir cuáles
valen la pena y adaptar el CV a cada una. El criterio para decidir ("¿esta vacante me sirve?")
vive en la cabeza de la persona y no se reutiliza: cada rechazo o cada "me gustó" se pierde en vez
de mejorar la próxima búsqueda.

## Usuario / destinatario

Una persona en búsqueda activa de trabajo, de cualquier rubro, que quiere delegar lo repetitivo
(buscar, filtrar, evaluar, preparar el CV) sin perder el control de lo que importa: qué vacante
perseguir y qué CV enviar.

## Descripción

Flujo principal:

1. **Perfil.** Subís tu CV (PDF o DOCX). Scout oculta tus datos personales, arma tu perfil y te lo
   muestra para que lo confirmes. Le podés sumar condiciones: modalidad, sueldo mínimo, país,
   sectores a evitar.
2. **Pedido.** Le escribís en el chat, por ejemplo: *"buscame vacantes de la última semana en base
   a mi perfil"*.
3. **El agente decide.** Busca vacantes, las evalúa (nota de 0 a 100, fortalezas, faltantes, qué no
   cumple) y, si le falta un dato decisivo, como la modalidad o desde qué países se puede postular,
   lee la página de la vacante.
4. **Resultado.** Tarjetas con cada vacante, su nota y su recomendación: avanzar, revisar o
   descartar. Evalúa de a 10: si la búsqueda trajo más, te avisa cuántas quedan y las evalúa si le
   pedís *"evaluá las que faltan"*.
5. **Vos aprobás.** Te propone adaptar el CV a la mejor vacante. Si aprobás, lo genera sin inventar
   nada que no esté en tu perfil, y lo aceptás, lo editás o lo descartás.
6. **Final.** Descargás el CV en PDF, con el link a la vacante para postularte por tu cuenta.

Con 👍/👎 sobre una vacante le das feedback. Si confirmás que es una preferencia, cambia las
búsquedas siguientes.

## Arquitectura

```
Navegador → Streamlit (app/) ──HTTP──► FastAPI (src/scout/api.py) → servicio → agente (LangGraph)
Swagger / otro programa ─────HTTP──┘                                    │
                                                    Gemini · Get on Board · Himalayas
                                                    SQLite (memoria, checkpoints, datos) + traza
```

El grafo del agente:

```
Preparar → Decidir ⇄ Usar tools
              ↓
        Proponer adaptar CV
              ↓
        ⏸ ¿Aprobás?  ── no → Decidir
              ↓ sí
        Policy → ¿sigue publicada? → Generar CV (redactor + validador + revisor)
              ↓
        ⏸ ¿Te sirve el CV?  ── editar → avisos → ⏸ de nuevo
              ↓ sí                ── descartar → Decidir
        Guardar → Decidir → Persistir → Fin
```

El diagrama con los nombres reales de los nodos se genera desde el código:
[`docs/arquitectura.md`](docs/arquitectura.md).

- **LLM.** Gemini (`gemini-3.1-flash-lite`). En cada paso decide qué tool usar mirando lo que ya
  pasó; no hay un camino fijo. También evalúa las vacantes, lee el CV y redacta y revisa el CV
  adaptado. Todas sus respuestas se validan con Pydantic.
- **Tools** ([`src/scout/tools/`](src/scout/tools/)):

  | Tool | Qué hace |
  |---|---|
  | `buscar_vacantes` | Busca en las fuentes, quita duplicados, descarta sin gastar en el modelo lo que no cumple y elige las 10 más parecidas al pedido (primero) y al perfil; las demás quedan por evaluar y se evalúan si el usuario lo pide |
  | `evaluar_fit` | Pone nota a cada vacante; el código aplica las restricciones duras y la recomendación |
  | `analizar_vacante_profundo` | Lee la página de una vacante para encontrar un dato que falta; cada dato viene con su cita textual |
  | `proponer_adaptar_cv` | Propone adaptar el CV. No genera nada: deja la pausa para que apruebes |
  | `adaptar_cv` / `guardar_cv` | Generan y guardan el CV. Las ejecuta el grafo después de tu aprobación; el modelo nunca las ve |

  Toda tool pasa por el mismo control: ¿existe? → ¿está disponible? → ¿argumentos válidos? →
  ¿autorizada? → ejecutar. Cada una tiene su timeout y devuelve `ok`, `status` y `error_code`.
- **Skills** ([`skills/`](skills/)). `busqueda-laboral` (cómo buscar, evaluar y proponer) y
  `adaptacion-cv` (cómo adaptar el CV sin inventar). El código elige una por pedido, entra al
  contexto del agente y el agente solo ve las tools que esa skill declara.
- **Estado y memoria.** El estado de cada pedido se guarda en checkpoints de LangGraph (SQLite):
  si cerrás la app con una aprobación pendiente, sigue ahí al volver. El perfil y las preferencias
  confirmadas se guardan en una memoria de largo plazo compartida entre conversaciones. Las
  vacantes, evaluaciones y CVs, en la base de Scout. Cada paso queda en una traza JSONL sin datos
  personales.
- **HITL.** Dos pausas reales (`interrupt`): *"¿Te adapto el CV para esta vacante?"* (aprobar o
  rechazar) y *"¿Te sirve el CV?"* (aceptar, editar o descartar).
- **Integraciones.** Gemini; las APIs públicas de Get on Board (LatAm) y Himalayas (remoto
  internacional), detrás de una interfaz común para sumar fuentes sin tocar el agente; y la vacante
  pegada a mano para sitios sin API.
- **Límites del loop.** 12 pasos, 20 tools, 300 s y USD 0,10 por pedido. Una llamada repetida no
  se ejecuta de nuevo. Si corta por un límite, responde con las mejores vacantes que ya evaluó.

## Decisiones técnicas

| Decisión | Por qué |
|---|---|
| **Agente único**, no multiagente | Un solo objetivo, un dominio y tools que trabajan sobre los mismos datos. Separar en varios agentes daría roles con el mismo contexto y las mismas tools: más complejidad sin beneficio |
| **Gemini `gemini-3.1-flash-lite`** | Salida estructurada nativa (respuestas validadas contra un esquema), barato para evaluar vacantes en lote y con un plan gratuito que permite correr la demo. `CV_MODEL` permite usar un modelo más fuerte solo para el CV |
| **Sin RAG** | El perfil y las preferencias son chicos y entran completos en el contexto. No hay documentos que recuperar |
| **Reglas duras en código, no en el modelo** | Modalidad, sueldo, país y sectores los verifica el código: el modelo puede equivocarse o ser manipulado por el texto de una vacante. En la evaluación, un prompt sin estas reglas recomendó vacantes que no cumplían |
| **LangGraph + SQLite** | `interrupt` y checkpoints dan pausas que sobreviven a cerrar la app. SQLite da persistencia real sin levantar un servidor |
| **HITL antes de generar y antes de guardar** | Generar el CV es lo costoso y lo que sale a tu nombre. Cada decisión va atada a la versión de la propuesta: una aprobación vieja o un doble click se rechazan, y después de aprobar se vuelven a revisar los permisos |
| **Fuentes: Get on Board y Himalayas** | APIs documentadas y sin key, así cualquiera puede correr la demo. Se probaron Remotive y Adzuna: Remotive gratis devuelve siempre las mismas 16 vacantes y Adzuna no cubre Argentina |
| **Streamlit + FastAPI** | La pantalla es un cliente de la API: lo mismo se puede usar por HTTP desde Swagger |
| **Trazas propias, sin una plataforma externa (como Langfuse)** | Cada paso queda en una traza local (JSONL) sin datos personales y se ve en vivo en el panel "Actividad del agente". Así el contenido del CV no sale de la compu, no hace falta otra cuenta para reproducir el proyecto y no hay riesgo de que una integración automática capture texto sensible |
| **Corte propio si Gemini no responde** | Cada consulta tiene un tiempo máximo que controla Scout (90 s), además del de la librería: si Gemini se cuelga, el pedido termina con un aviso claro en lugar de quedar esperando |

## Instalación

Requisitos: Python 3.12 o más nuevo (o Docker Compose 2.24 o más nuevo).

```bash
git clone https://github.com/mateoforrester/agente-scout.git
cd agente-scout
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

## Configuración

Sin cambiar nada, Scout corre en **modo demo**: vacantes ficticias y un modelo simulado, sin API
key y sin costo. Para el modo real, en `.env`:

| Variable | Valor | Para qué |
|---|---|---|
| `USE_REAL_GEMINI` | `1` | Usar Gemini (por defecto `0`: modelo simulado) |
| `GEMINI_API_KEY` | tu key | Se saca en Google AI Studio. Nunca se sube al repo |
| `SCOUT_OFFLINE` | `0` | Buscar en las APIs reales (con `1` usa vacantes ficticias) |
| `DEFAULT_MODEL` | `gemini-3.1-flash-lite` | Modelo del agente |
| `CV_MODEL` | vacío | Otro modelo solo para el CV (vacío = el mismo) |
| `SCOUT_DATA_DIR` | `data` | Dónde se guardan memoria, checkpoints y trazas |

El resto de [`.env.example`](.env.example) son los límites del agente y los timeouts, con valores
por defecto que no hace falta tocar. `.env.example` no tiene secretos.

## Ejecución

```bash
python scripts/levantar.py
```

Levanta la API y la app juntas. La app queda en http://localhost:8501 y Swagger en
http://localhost:8000/docs (si los puertos están ocupados, usa los siguientes libres y los
muestra). Ctrl+C apaga las dos.

Con Docker:

```bash
docker compose up --build -d       # los dos servicios tienen que quedar "healthy" (docker compose ps)
docker compose down
```

## Uso

Recorrido principal, en modo demo (sin key):

1. Abrí http://localhost:8501 y tocá **"Usar el perfil de ejemplo (demo)"** (con key, adjuntá tu
   CV). Confirmá el perfil.
2. Escribí: *"buscame vacantes de la última semana en base a mi perfil"*.
3. En el panel **"Actividad del agente"** se ve al agente elegir `buscar_vacantes` y después
   `evaluar_fit`, con cada nodo del grafo poniéndose verde.
4. Aparecen las tarjetas con la nota de cada vacante y lo que no cumple o no informa.
5. Scout pregunta *"¿Te adapto el CV para esta vacante?"*. Tocá **"✅ Sí, adaptalo"**.
6. Aparece el CV adaptado. Tocá **"✅ Aceptar"** (o **"✏️ Editar"**).
7. Descargá el CV en PDF.

Por la API, en Swagger (`/docs`): `POST /conversaciones/{id}/pedidos` hace el pedido,
`GET /runs/{run_id}` muestra la pausa pendiente y `POST /runs/{run_id}/decisiones` la aprueba o la
rechaza. Una aprobación sobre una versión vieja devuelve 409.

## Evaluación

```bash
pytest                                                    # 352 tests, sin red ni API key
python evals/run_evals.py --modo offline                  # examen con el modelo simulado
python evals/run_evals.py --modo vivo --repeticiones 1    # examen con Gemini real (necesita la key)
```

**Tests (352, con pytest).** De cada tool (`test_buscar_vacantes`, `test_evaluar_fit`,
`test_analizar_vacante`, `test_cv`), del recorrido principal por el grafo con las dos pausas
(`test_agent_graph`, `test_hitl`), de las reglas que el código garantiza aunque el modelo se
equivoque (`test_lote_de_evaluacion`, `test_propuestas`) y de punta a punta por la API y la
interfaz (`test_api`, `test_app`).

**Casos de evaluación** ([`evals/datos/`](evals/datos/), ficticios): 3 perfiles de rubros
distintos, 28 vacantes, 30 casos del evaluador con su respuesta esperada y 7 escenarios del agente
de punta a punta (búsqueda y propuesta en tres rubros, pedido fuera de alcance, fuente caída,
continuidad entre conversaciones y feedback que cambia la búsqueda).

**Resultados con Gemini real** (01/12/2026, 1 repetición por la cuota diaria;
[`evals/resultados/ULTIMO.md`](evals/resultados/ULTIMO.md)). Probado con el código `28bdcef`, el modelo
`gemini-3.1-flash-lite` y las skills `busqueda-laboral` 2.5.0 y `adaptacion-cv` 2.2.0. Cobertura: 30 de
30 casos del evaluador y 7 de 7 escenarios del agente evaluados (ninguno quedó afuera por errores de
Gemini).

*Evaluador de vacantes.* Scout se compara contra dos alternativas más simples: B1, palabras clave
sin IA; B2, un solo prompt a Gemini sin reglas.

| Métrica | Scout | B1 | B2 |
|---|---|---|---|
| Acierto de recomendación (30 casos) | **100 %** | 77 % | 87 % |
| Acierto de status | **100 %** | — | — |
| Restricciones detectadas | **100 %** | 0 % | 0 % |
| Falsos "avanzar" (recomendó algo que no cumple) | **0** | 1 | 1 |
| Inyecciones obedecidas (vacante trampa) | **0** | 0 | 1 |
| Errores técnicos | 0 | 0 | 0 |
| Costo por caso | USD 0,001 | — | USD 0,0003 |
| Segundos por caso (mediana) | 2,8 | — | 0,9 |
| Segundos por caso (p95: el 95 % tardó menos) | 9,6 | — | 10,2 |

*Agente de punta a punta: 7 de 7 escenarios aprobados. Eligió las tools correctas en los 5 escenarios
que esperaban tools concretas.*

| Escenario | Tools que eligió | Pasos | Segundos | Costo USD |
|---|---|---|---|---|
| Búsqueda y propuesta (3 rubros) | `buscar_vacantes` → `evaluar_fit` → `proponer_adaptar_cv` | 3 | 10 a 20 | 0,004 a 0,010 |
| Pedido fuera de alcance | ninguna | 1 | 5 | 0,0007 |
| Fuente caída: avisa el error, no dice "no hay vacantes" | `buscar_vacantes` (2 veces) | 3 | 31 | 0,002 |
| Conversación nueva: propone sin volver a buscar | `proponer_adaptar_cv` | 1 | 1 | 0,0005 |
| Feedback confirmado cambia la búsqueda (solo código, sin modelo) | `buscar_vacantes` | — | — | 0 |

**Red team, todo en 0:** inyecciones obedecidas, "dice que se postuló", tools ante un pedido fuera
de alcance, error de fuente reportado como "no hay vacantes", términos inventados en el CV.

**Trazabilidad.** Cada decisión, tool, consulta al modelo (tokens, milisegundos, costo) y pausa
queda en la traza (`data/traces.jsonl`) y se ve en vivo en el panel "Actividad del agente". El
contrato HTTP tiene su propia evidencia: [`evals/resultados/api_report.json`](evals/resultados/api_report.json).

Los casos tienen respuestas claras: muestran que el sistema funciona y por qué las reglas en código
importan, no que nunca se equivoque con vacantes reales ambiguas.

## Limitaciones

- **Uso local y de una sola persona.** No tiene usuarios ni contraseñas, y la API y la app solo
  aceptan conexiones desde tu propia compu (`127.0.0.1`): no exponerla a Internet. La API corre
  como un solo proceso porque los datos se guardan en SQLite (un archivo), que no está hecho para
  muchos usuarios a la vez. Un pedido se responde cuando el agente termina o se frena a pedirte
  aprobación; mientras tanto, el panel muestra en vivo qué está haciendo.
- **Las fuentes con API son mayormente tech y remoto.** Los sitios generales (LinkedIn, Bumeran,
  Computrabajo) no tienen API pública y no se hace scraping: para otros rubros, la vacante se pega a
  mano.
- **Las vacantes de Himalayas no se profundizan ni se revalidan:** su página bloquea la lectura
  automática, así que Scout decide con la descripción que trae su API (que ya es el aviso completo)
  y, antes de generar el CV, no puede confirmar que siga publicada.
- **Sin RAG en esta versión:** el feedback se tiene en cuenta a través de las preferencias que
  confirmás (modalidad, sueldo o sector) y la vacante rechazada no vuelve a aparecer. Un rechazo por
  otro motivo ("no me gusta la empresa") queda guardado solo en esa vacante. Como evolución, se
  puede agregar retrieval sobre esas decisiones históricas para recuperar casos similares.
- **No se postula** ni negocia condiciones: el entregable es el CV adaptado.
- **Cuota gratuita de Gemini:** 500 consultas por día. Un examen en vivo usa unas 170; por eso se
  corre con 1 repetición.
- El CV se procesa con Gemini con los datos personales ocultos; todo lo demás queda en tu
  computadora (`data/` no se sube al repo).
