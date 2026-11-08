# Scout — Entrega Parcial 1

Certificación Profesional en AI Agent Developer · ITBA Educación Ejecutiva
Trabajo Final Integrador

## 1. Nombre del proyecto e integrantes

**Proyecto:** Scout
**Integrante:** Mateo Forrester (trabajo individual)

## 2. Problema y usuario

**Problema.** Buscar trabajo en tecnología es un proceso manual, repetitivo y con alta carga cognitiva:
revisar decenas de vacantes por semana, decidir cuáles realmente valen la pena, y adaptar el CV a
cada una. Ese criterio de decisión ("¿esta vacante me sirve?") es implícito — vive en la cabeza del
candidato y no se reutiliza ni mejora de forma sistemática: cada rechazo o cada "me gustó" se pierde
en vez de informar la próxima búsqueda.

**Usuario.** El propio candidato en búsqueda activa de un rol tech (developer/ingeniero de software),
que quiere delegar la parte repetitiva del proceso (buscar, filtrar, evaluar, preparar material) sin
perder control sobre las decisiones que importan — qué vacante perseguir y qué versión de su CV usar.

## 3. Caso de uso y alcance

**Dentro de alcance:**
- Un único usuario/perfil de candidato (no multi-usuario).
- El usuario carga su CV una vez al inicio (PDF o DOCX → extracción de texto → perfil estructurado), y
  puede volver a cargarlo cuando quiera actualizarlo.
- El usuario también declara preferencias explícitas (modalidad, rango salarial, sectores a evitar,
  etc.), separadas del perfil — ver sección 5.
- Búsqueda de vacantes contra una o dos APIs públicas de empleo documentadas (ej. Remotive, Adzuna),
  diseñada de forma desacoplada para poder sumar nuevas fuentes más adelante sin tocar la lógica del
  agente.
- El usuario puede además pegar manualmente el link o el texto de una vacante puntual (de cualquier
  sitio, incluido LinkedIn) para que el agente la analice — sin depender de scraping automatizado.
- Evaluación de fit de cada vacante contra el perfil y las preferencias del candidato, con salida
  estructurada (fit, fortalezas, gaps, restricciones, justificación), visible siempre para el usuario.
- Adaptación del CV a una vacante puntual, **solo tras aprobación explícita del usuario** (HITL) — es
  el entregable final del agente para esa vacante.
- Aprendizaje a partir del feedback que el usuario da sobre vacantes ya vistas (aprobaciones, rechazos
  con motivo), que se guarda como preferencias estructuradas y se usa en evaluaciones futuras.
- Trazabilidad de por qué el agente profundizó, descartó o recomendó cada vacante.

**Fuera de alcance (v1):**
- Múltiples candidatos/usuarios simultáneos (sería un proyecto de agencia, no personal).
- **Scraping automatizado de LinkedIn.** No tiene API pública y automatizarlo agrega complejidad y
  riesgo de ToS sin aportar al objetivo del TFI — la alternativa es que el usuario pegue la vacante
  manualmente (ver arriba).
- **RAG/retrieval semántico sobre el historial de vacantes evaluadas.** No se descarta para siempre,
  pero para esta versión alcanza con memoria estructurada (perfil + preferencias, ambos chicos y
  explícitos) en vez de indexar y recuperar — evita complejidad que no se justifica todavía. Queda
  como posible evolución si el historial crece lo suficiente.
- **Envío de postulaciones.** Scout no manda nada por el usuario: el entregable final es el CV
  adaptado y listo; la postulación en sí la hace el usuario por su cuenta.
- Garantizar que el usuario consiga trabajo — el agente asiste la decisión, no la reemplaza.
- Negociación automática de condiciones/sueldo.

## 4. Solución propuesta

El usuario le da a Scout un objetivo en lenguaje natural (ej. *"buscá vacantes de los últimos 5
días"*, *"evaluame esta vacante puntual"*). A partir de ahí, Scout corre como un **agent loop real**:
en cada paso, el propio modelo decide qué tool llamar a continuación, mirando lo que ya sabe hasta ese
momento — no hay un árbol de decisión fijo (tipo *"si fit > 80 hacer X"*) escrito de antemano en
código. Eso es lo que lo hace agéntico y no un workflow con un LLM adentro de un paso.

1. **Búsqueda.** `buscar_vacantes` trae postings según el objetivo (o el usuario pega una vacante
   puntual). Antes de gastar una llamada al LLM, puede aplicarse un filtro barato y determinístico
   (ej. descartar por keyword de stack obviamente no relacionado) — ahí sí está bien una regla fija,
   porque no requiere juicio.
2. **Evaluación, con margen para profundizar y reconsiderar.** El agente llama a `evaluar_fit`
   (perfil + preferencias + vacante). Si el resultado es ambiguo por falta de información (ej. no
   sabe si el sueldo entra en rango), es el **propio agente** el que decide llamar a
   `analizar_vacante_profundo` para conseguir esa información — y luego puede volver a evaluar el fit
   con esa evidencia nueva, revisando una conclusión anterior. Este ciclo (evaluar → detectar que falta
   info → profundizar → reevaluar) no está hardcodeado como regla; es el modelo decidiendo turno a
   turno si ya tiene suficiente para concluir.
3. **El agente propone, nunca ejecuta solo lo costoso.** Cuando concluye que una vacante vale la pena,
   arma una propuesta de avanzar y queda pendiente de aprobación — no ejecuta `adaptar_cv` por su
   cuenta.
4. **Transparencia total.** El usuario ve en el panel el resultado de todas las vacantes evaluadas
   (incluidas las descartadas), con la justificación de cada decisión.
5. **HITL antes de tocar el CV.** Sobre las vacantes que el agente propuso avanzar, pregunta
   explícitamente *"¿Adapto el CV para esta vacante?"* — el usuario aprueba, pide ajustar algo, o
   rechaza (con motivo). Si en cambio el usuario pide directamente *"adaptame el CV para esta"* sobre
   cualquier vacante de la lista, ese pedido explícito ya funciona como aprobación, no hace falta
   repreguntar.
6. **Entregable final:** CV adaptado a esa vacante, listo para que el usuario se postule por su
   cuenta.
7. **Cierre del ciclo.** Cualquier feedback del usuario sobre cualquier vacante del listado (le
   interesa / no le interesa, con motivo) se guarda como preferencia estructurada — no requiere que
   la vacante haya llegado hasta el paso de aprobar el CV. Así el criterio del agente mejora con el
   uso real.
8. El usuario puede, en cualquier momento, darle un nuevo objetivo — Scout responde a pedidos
   abiertos, no corre un botón fijo de "ejecutar pipeline".

## 5. Arquitectura preliminar

**Enfoque elegido: Agente único robusto** (Opción A de la consigna), no multiagente — el flujo tiene
una sola decisión central cohesionada (evaluar → decidir si profundizar o avanzar), por lo que un
supervisor con agentes especializados agregaría complejidad sin beneficio real.

```
┌──────────────────────────────────────────────────────┐
│                     AGENTE SCOUT                      │
│   (Agent Loop: en cada paso decide qué tool llamar,   │
│    si ya tiene suficiente info, y cuándo terminó —    │
│    sin árbol de decisión fijo escrito en código)      │
└───────────────────────┬────────────────────────────────┘
                         │ elige dinámicamente, turno a turno
 ┌───────────┬───────────┼────────────┬──────────────┐
 ▼            ▼           ▼            ▼              ▼
cargar_   buscar_      evaluar_    analizar_       adaptar_cv
perfil_   vacantes     fit         vacante_        (con HITL
cv                                 profundo        antes de
                                                    ejecutar)
 │            │            │
 ▼            ▼            ▼
Perfil    APIs de      Memoria estructurada (JSON), separada en dos:
estruc-   empleo +     - Perfil (hechos del CV: skills, experiencia, seniority)
turado    vacante      - Preferencias (explícitas + aprendidas del feedback:
(del CV)  manual          modalidad, sueldo mínimo, sectores a evitar, motivos
          pegada          de rechazos anteriores)
                       Trazabilidad (JsonlTraceStore): por qué el agente
                       profundizó, descartó o recomendó cada vacante
```

**Perfil vs. preferencias — por qué van separados.** El perfil sale del CV y son hechos objetivos
("sabe Python", "3 años de experiencia"), solo cambia cuando el usuario actualiza su CV. Las
preferencias son subjetivas y evolucionan todo el tiempo: se declaran al inicio (modalidad, sueldo
mínimo) y se van actualizando con cada feedback del usuario (ej. "evitar roles con más de 2 días
presenciales"). `evaluar_fit` usa el perfil para calcular el match técnico, y las preferencias como
restricciones/filtros. Como ambos objetos son chicos, entran enteros en cada evaluación — no hace
falta retrieval semántico (RAG) para que el agente los tenga en cuenta.

**Base técnica — reuso del paquete del curso.** Scout extiende el paquete Python acumulativo que ya
se construyó clase a clase en `NOTEBOOKS/ai_agent_project/src/ai_agent_course/`, en vez de partir de
cero:

| Pieza de Scout | Módulo del curso que reusa |
|---|---|
| Cliente LLM (Gemini) | `gemini_client.py`, `providers.py`, `settings.py` |
| Manejo de sesión/historial | `conversation.py`, `app.py` |
| Extracción de texto del CV (PDF/DOCX) | A sumar, no existe aún en el paquete del curso |
| Trazabilidad de decisiones | `runtime.py` (`JsonlTraceStore`) |
| Contrato de tools + loop de decisión agéntica | Patrón `Tool` / `ToolPolicy` / `ToolRegistry` / Agent Loop de clase 9 (`tools.py`, a materializar), incluido `decide_next`/`repair_decider` para el ciclo de reevaluación |
| Convención de tests | Mismo esquema `tests/test_class0N.py` + `pytest.ini` |

Si más adelante se suma RAG sobre historial de vacantes (evolución post-v1), ahí sí se reusarían
`embeddings.py`, `chunking.py`, `retrieval.py` y `embedding_cache.py` del paquete del curso — quedan
identificados pero no forman parte del alcance inicial.

Las piezas que el curso todavía no enseñó (skills formales, memoria persistente, HITL, interfaz,
Docker) se diseñan específicamente para Scout en las próximas clases/entregas.

## 6. Tools previstas

| # | Tool | Qué hace | Entrada / Salida |
|---|---|---|---|
| 1 | `cargar_perfil_cv` | Extrae texto de un CV (PDF/DOCX) y lo parsea a un perfil estructurado (skills, experiencia, seniority) | CV crudo → perfil estructurado |
| 2 | `buscar_vacantes` | Consulta APIs públicas de empleo (Remotive, Adzuna), de forma desacoplada para sumar fuentes a futuro; deduplica vacantes repetidas entre fuentes; también acepta una vacante pegada manualmente por el usuario | Filtros/objetivo → lista de vacantes (sin duplicados) |
| 3 | `evaluar_fit` | Compara la vacante contra el perfil (match técnico) y las preferencias (restricciones); si falta información decisiva, el agente puede decidir profundizar antes de concluir | Vacante + perfil + preferencias → `{fit, fortalezas, gaps, restricciones, justificación}` |
| 4 | `analizar_vacante_profundo` | Investiga una vacante específica con más detalle — el propio agente decide invocarla cuando el fit queda ambiguo por falta de info | Vacante → información adicional (ej. rango salarial real, modalidad exacta) |
| 5 | `adaptar_cv` | Genera una versión del CV enfocada en la vacante puntual, solo tras aprobación (HITL) o pedido explícito del usuario | Vacante + perfil + aprobación → CV adaptado |

Cumple de sobra el mínimo de 2 tools exigido. La selección es dinámica y real: no hay una regla fija
en código que determine el camino — el agente decide turno a turno qué tool necesita, incluyendo
volver a `evaluar_fit` después de `analizar_vacante_profundo` si la nueva evidencia cambia su
conclusión.

## 7. Skill propuesta

**Nombre:** Criterio de evaluación de fit para vacantes tech

**Qué contiene:**
- Rúbrica de dimensiones de match técnico contra el **perfil**: stack/tecnologías, seniority,
  potencial de crecimiento.
- Reglas de restricción contra las **preferencias**: modalidad, rango salarial, sectores a evitar,
  motivos de rechazos anteriores — estas pueden descalificar una vacante aunque el match técnico sea
  alto.
- Instrucciones de cómo combinar ambas en la salida estructurada (`fit, fortalezas, gaps,
  restricciones, justificación`), con la justificación siempre explícita, no un número solo.
- Instrucciones de cuándo el agente debe considerar que le falta información para concluir, y delegar
  en `analizar_vacante_profundo` antes de dar una evaluación definitiva.

Es reutilizable porque no depende de una vacante particular ni del perfil de un candidato puntual: el
mismo procedimiento se aplica a cualquier combinación de vacante + perfil + preferencias que entre al
sistema.

---

*Documento preparado para la entrega parcial sugerida después de Clase 10. Revisado con feedback del
profesor (Gabriel): se descartó RAG y LinkedIn automático para esta versión, se redefinió el flujo
como un agent loop real (sin árbol de decisión por umbrales fijos), se separó perfil de preferencias,
y se agregó trazabilidad y salida estructurada de `evaluar_fit`. Pendiente para la Parcial 2: definir
casos de evaluación concretos que demuestren que el agente cambia de comportamiento al recibir
feedback del usuario.*
