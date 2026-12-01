# Scout — Entrega Parcial 2

Certificación Profesional en AI Agent Developer · ITBA Educación Ejecutiva
Trabajo Final Integrador · Mateo Forrester (trabajo individual)

## 1. Agente funcionando

Scout es un asistente para buscar trabajo **de cualquier rubro**. Busca vacantes, las evalúa contra
el perfil (sacado del CV) y las preferencias del usuario, profundiza cuando falta un dato y propone
adaptar el CV a la que mejor encaja. **Nunca se postula por el usuario.**

Es un **agente único**: en cada paso, Gemini decide qué tool usar mirando lo que ya pasó. No hay un
camino fijo. El código controla qué tools puede ver, los permisos, los límites y las pausas para la
aprobación humana. Está armado como un grafo de LangGraph:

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

El diagrama con los nombres reales de los nodos se genera desde el código en
[`docs/arquitectura.md`](arquitectura.md).

**Quién decide qué:**

| Decide | Qué |
|---|---|
| **El agente** (Gemini) | Qué tool usar en cada paso; si le falta información y tiene que profundizar; qué tan bien encaja cada vacante; qué vacante proponer; cómo redactar el CV; cuándo terminó |
| **El código** | Qué skill usar según el pedido; qué tools están disponibles; si una llamada está autorizada; el prefiltro de vacantes; las restricciones duras (modalidad, sueldo, país, sectores); que el CV no invente nada; los límites del loop; qué se guarda en memoria |
| **El usuario** | Confirmar su perfil; aprobar que se adapte el CV; aceptar, editar o descartar el CV; convertir un feedback en preferencia; postularse |

**Skills:** `busqueda-laboral` (cómo buscar, evaluar y proponer) y `adaptacion-cv` (cómo adaptar el
CV sin inventar). El código elige una por pedido y entra al contexto del agente. El agente solo ve
las tools que esa skill declara.

**Límites del loop:** 12 pasos, 20 tools, 300 s y USD 0,10 por pedido. Una llamada repetida no se
vuelve a ejecutar y, si insiste, el pedido corta. Si corta por un límite, la respuesta resume las
mejores vacantes que ya evaluó.

## 2. Tools principales

| Tool | Quién la usa | Qué hace | Controles |
|---|---|---|---|
| `buscar_vacantes` | El agente | Busca en las fuentes, deduplica, descarta sin gastar en el modelo lo que no cumple y elige las 10 más parecidas al pedido (primero) y al perfil; las demás quedan por evaluar: el chat avisa cuántas son y el agente las evalúa si el usuario pide "evaluá las que faltan" | Una fuente caída deja el resultado `partial`: nunca "no hay vacantes" |
| `evaluar_fit` | El agente | Le pone nota (0–100) a cada vacante con Gemini, con fortalezas, gaps y faltantes. El código aplica las restricciones duras y la recomendación (avanzar / revisar / descartar) | En lote y en paralelo. Si Gemini falla, la vacante queda `ERROR`, nunca "fit bajo". Lo que no cambió se reutiliza sin llamar al modelo |
| `analizar_vacante_profundo` | El agente | Lee la página de una vacante para encontrar un dato que falta (sueldo, modalidad) | Cada dato tiene que venir con su cita textual de la página. Máximo 3 por pedido |
| `proponer_adaptar_cv` | El agente | Propone adaptar el CV a una vacante. **No genera nada**: deja la pausa para que el usuario apruebe | Por su cuenta, solo vacantes "avanzar", abiertas y que cumplen las restricciones |
| `adaptar_cv` | El grafo, después de la aprobación | Genera el CV adaptado: un redactor, un validador en código y un revisor con checklist, hasta 3 vueltas | El modelo nunca la ve. Si algo falla, no deja borrador |
| `guardar_cv` | El grafo, después de aceptar el CV | Guarda el CV como final | El modelo nunca la ve. No se repite ante un doble click |

Toda tool pasa por el mismo control: ¿existe? → ¿está disponible? → ¿argumentos válidos? →
¿autorizada? → ejecutar. Cada una tiene su timeout y su contrato de salida (`ok`, `status`,
`error_code`).

## 3. Integración externa

| Sistema | Para qué | Cómo |
|---|---|---|
| **Gemini** (`gemini-3.1-flash-lite`) | Decidir el próximo paso, evaluar vacantes, leer el CV, redactar y revisar el CV | Con reintentos ante errores temporales, timeout en cada llamada y respuestas validadas con Pydantic. La cuota diaria agotada se informa sin reintentar |
| **Get on Board** (API pública) | Vacantes de LatAm en español | Adaptador detrás de una interfaz común (`JobSource`) |
| **Himalayas** (API pública) | Vacantes remotas internacionales | Mismo adaptador; el sueldo se lleva a mensual |
| **Vacante pegada a mano** | Rubros o sitios sin API (Bumeran, LinkedIn, un mail) | Gemini la convierte en datos y se evalúa igual que las demás |

Las fuentes se pueden cambiar o sumar sin tocar el agente. Un error de una fuente nunca se informa
como "no hay vacantes". Sin API key, Scout corre en modo demo con vacantes ficticias y un modelo
simulado.

## 4. Estado o memoria

| Qué | Dónde | Para qué |
|---|---|---|
| Estado de cada pedido | Checkpoints de LangGraph (SQLite) | Pausar y retomar: si se cierra la app con una aprobación pendiente, sigue ahí al volver |
| Perfil y preferencias | Memoria de largo plazo (SQLite) | Solo guarda lo que el usuario confirmó; una preferencia nueva reemplaza a la anterior sin borrar el historial. Se comparte entre conversaciones |
| Vacantes, evaluaciones, CVs, conversaciones y chat | Base de datos de Scout (SQLite) | El historial: qué se evaluó, qué se rechazó, qué CV se aceptó |
| Qué pasó y cuánto costó | Traza (JSONL) | Cada decisión, tool y pausa, sin datos personales |

El agente ve en su contexto el perfil, las preferencias, las vacantes evaluadas recientes, las que
quedaron por evaluar en la última búsqueda y el chat de la conversación actual, ya resumido. Así
entiende "adaptame el CV para la segunda" o "evaluá las que faltan" sin volver a buscar. Cuando el
pedido de adaptar el CV nombra una vacante ya evaluada ("la de Puerto Sur"), la encuentra el código
y se la indica al agente, para que no dependa de leerla bien en la lista. Con el mismo criterio,
cuando el agente decide evaluar las vacantes de una búsqueda (o las que faltan), la lista completa
de ids la arma el código: el modelo decide cuándo evaluar, pero no tiene que copiar diez ids largos.
Y si hay una vacante recomendada para avanzar y el modelo responde en texto en lugar de proponerla,
la propone el código, para que la aprobación siempre aparezca con sus botones. Si ya hay una
propuesta esperando tu decisión, se propone otra solo si encaja mejor, y se avisa cuál sigue
esperando.

Antes de mandar el CV a Gemini se ocultan los datos personales (DNI, teléfono, email, dirección).
"Borrar todo" elimina perfil, conversaciones, CVs, checkpoints y traza.

## 5. Human-in-the-Loop

Hay dos pausas reales: el grafo se detiene (`interrupt`) y espera la decisión del usuario.

| | Pausa 1: ¿adapto el CV? | Pausa 2: ¿te sirve el CV? |
|---|---|---|
| Qué ve el usuario | La vacante, su nota y el motivo de la propuesta | El CV adaptado, los avisos y las sugerencias del revisor |
| Puede | **Aprobar** o **rechazar** (con comentario) | **Aceptar**, **editar** o **descartar** |
| Después | Aprobar → control de permisos → se confirma que la vacante sigue publicada (salvo en Himalayas, cuya página no se puede leer) → se genera el CV. Rechazar → el agente sigue con otra opción | Aceptar → se guarda y se descarga en PDF. Editar → versión nueva, con aviso si agrega algo que no está en el perfil. Descartar → no se guarda |

- Cada decisión va atada al id, la versión y la huella de la propuesta: una aprobación vieja o un
  doble click se rechazan.
- Aprobar no es ejecutar: después de cada aprobación se vuelven a revisar los permisos.
- Cada efecto (generar o guardar el CV) queda registrado: no se repite aunque se retome el pedido.
- Si el usuario toca "Adaptar CV" en una tarjeta, eso cuenta como su aprobación, y el CV igual pasa
  por la pausa 2.

## 6. API o interfaz

```
Navegador ──► Streamlit (app/) ──HTTP──┐
                                       ├──► API (FastAPI) ──► servicio ──► agente (LangGraph)
Swagger / otro programa ──────HTTP─────┘                                       │
                                                                     SQLite + traza
```

- **Interfaz (Streamlit):** un chat donde aparece todo: tarjetas de vacantes con su nota, las dos
  pausas con sus botones, el CV para revisar y la descarga en PDF. La pantalla no importa el agente:
  todo se lo pide a la API.
- **Panel "Actividad del agente":** al lado del chat, muestra en vivo el grafo (el nodo que corre en
  azul, lo hecho en verde, la pausa en ámbar), quién decidió cada paso, cada consulta al modelo con
  tokens y tiempo, cada tool con su resultado y el costo del pedido.
- **API (FastAPI):** la misma funcionalidad por HTTP, documentada en Swagger (`/docs`). Endpoints
  principales:

| Endpoint | Qué hace |
|---|---|
| `POST /conversaciones/{id}/pedidos` | Un pedido al agente (también en vivo, por `/stream`) |
| `GET /runs/{run_id}` | Cómo quedó el pedido y la pausa pendiente |
| `POST /runs/{run_id}/decisiones` | Aprobar, editar o rechazar (409 si la versión es vieja) |
| `POST /conversaciones/{id}/cv` | Subir el CV |
| `GET /cvs/{vacante_id}/pdf` | Descargar el CV aceptado |
| `GET /health/ready` | Si la API está lista |

## 7. Demo del flujo principal

**Cómo levantarlo:**

```bash
cd scout
python scripts/levantar.py        # API + app; abre en http://localhost:8501
# o con Docker:
docker compose up --build -d
```

Sin API key corre en modo demo (vacantes ficticias y modelo simulado), así el recorrido se puede
reproducir sin costo. Con `GEMINI_API_KEY` usa Gemini y vacantes reales.

**Recorrido** (entrada → decisión del agente → tools → resultado → intervención humana → respuesta
final):

1. **Perfil:** se adjunta el CV en el chat (o, en modo demo, "Usar el perfil de ejemplo"). Scout
   oculta los datos personales, arma el perfil y lo muestra en un formulario. El usuario lo confirma.
2. **Entrada:** *"buscame vacantes de la última semana en base a mi perfil"*.
3. **Decisión del agente y tools:** en el panel se ve a Gemini elegir `buscar_vacantes` y después
   `evaluar_fit`, con cada nodo del grafo poniéndose verde.
4. **Resultado:** tarjetas con la nota de cada vacante, lo que no cumple y lo que no informa (por
   ejemplo, "Sueldo no publicado: confirmalo en la entrevista").
5. **Intervención humana (pausa 1):** el agente usa `proponer_adaptar_cv` y pregunta *"¿Te adapto el
   CV para esta vacante?"*. El usuario aprueba.
6. **Intervención humana (pausa 2):** aparece el CV adaptado. El usuario lo acepta (o lo edita).
7. **Respuesta final:** el CV queda listo para descargar en PDF, con el link a la vacante para que
   el usuario se postule por su cuenta.
8. **Por la API:** el mismo pedido se puede ver y decidir desde Swagger; una aprobación sobre una
   versión vieja devuelve 409.
