"""Repo de vacantes, evaluaciones, feedback y CV generados (SQLite).

Está separado del `MemoryStore`: las vacantes y evaluaciones son resultados de tools y
datos de dominio, no memoria durable del candidato. C10 no admite resultados crudos como
memoria, y C11 enseña a no mezclar memoria con checkpoints (PARCIAL_2.md, sección 7).

Responsabilidades:
- Deduplicar la misma vacante publicada en varias fuentes, conservando la procedencia.
- Guardar el historial de evaluaciones (con versión de skill y prompt).
- Guardar el feedback por vacante (episodios) y las propuestas rechazadas, para no
  volver a proponerlas.
- Guardar las versiones del CV adaptado.

Las vacantes son compartidas; evaluaciones, feedback, rechazos y CV se aíslan por
`user_id`.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Literal
import uuid

from .schemas import CVAdaptado, Feedback, ResultadoFit, Vacante, utc_now

EstadoCV = Literal["borrador", "final", "descartado"]

# Campos de `Vacante` que completa cada dato del análisis profundo.
_CAMPOS_POR_DATO = {
    "sueldo": ("sueldo_min", "sueldo_max", "moneda"),
    "modalidad": ("modalidad",),
    "paises": ("paises_elegibles",),
    "seniority": ("seniority",),
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS vacantes (
    id TEXT PRIMARY KEY,
    dedup_key TEXT NOT NULL UNIQUE,
    fuente TEXT NOT NULL,
    data_json TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluaciones (
    eval_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    vacante_id TEXT NOT NULL,
    resultado_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    feedback_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    vacante_id TEXT NOT NULL,
    interes INTEGER NOT NULL,
    motivo TEXT,
    fecha TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rechazos (
    user_id TEXT NOT NULL,
    vacante_id TEXT NOT NULL,
    motivo TEXT,
    fecha TEXT NOT NULL,
    PRIMARY KEY (user_id, vacante_id)
);
CREATE TABLE IF NOT EXISTS cvs (
    cv_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    vacante_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    estado TEXT NOT NULL,
    cv_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    objetivo TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS acciones (
    idempotency_key TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    -- attempted: se empezó a ejecutar; confirmed: terminó y su resultado quedó guardado.
    estado TEXT NOT NULL DEFAULT 'confirmed',
    intentos INTEGER NOT NULL DEFAULT 1,
    resultado_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- Memoria conversacional (C10 p15): el chat, separado del State del run y de la memoria
-- persistente. Se compacta antes de pasarlo al agente.
-- Conversaciones (sesiones): cada una tiene su chat y sus pedidos. Perfil, preferencias,
-- evaluaciones y CV son del usuario y se comparten entre conversaciones (C10 p20: namespace
-- user_id + session_id).
CREATE TABLE IF NOT EXISTS conversaciones (
    conv_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    titulo TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mensajes (
    mensaje_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    run_id TEXT,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    -- texto | vacantes | propuesta | cv | cv_final | pregunta_preferencia: cómo lo muestra la UI.
    tipo TEXT NOT NULL DEFAULT 'texto',
    datos_json TEXT,
    created_at TEXT NOT NULL
);
-- Lo que usa el modelo por fuera del agente (carga del CV, vacante pegada) y la confirmación del
-- perfil: no son pedidos al grafo, pero también se trazan y cuestan. Su `op_id` es el `run_id` de sus
-- eventos en la traza, así se borran junto con la conversación o con "Borrar todo".
CREATE TABLE IF NOT EXISTS operaciones (
    op_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    conv_id TEXT,
    tipo TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    resultado TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    costo_usd REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_user ON mensajes (user_id, mensaje_id);
CREATE INDEX IF NOT EXISTS idx_eval_user_vac ON evaluaciones (user_id, vacante_id);
CREATE INDEX IF NOT EXISTS idx_fb_user ON feedback (user_id, vacante_id);
CREATE INDEX IF NOT EXISTS idx_cv_user_vac ON cvs (user_id, vacante_id);
"""


class VacancyRepo:
    """Persistencia del dominio de vacantes."""

    def __init__(self, path: str | Path):
        """Crea/abre la base y asegura el schema.

        Args:
            path: Ruta del archivo SQLite.
        """
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            # WAL: lectores y un escritor a la vez, entre procesos (queda guardado en el archivo).
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            # Bases creadas con una versión anterior del schema.
            self._agregar_columna(conn, "runs", "thread_id", "TEXT NOT NULL DEFAULT ''")
            # Costo del pedido, guardado al cerrarlo (panel "Qué está haciendo Scout").
            for columna, tipo in (("input_tokens", "INTEGER"), ("output_tokens", "INTEGER"), ("costo_usd", "REAL"),
                                  ("stop_reason", "TEXT"), ("terminado_at", "TEXT")):
                self._agregar_columna(conn, "runs", columna, tipo)
            self._agregar_columna(conn, "acciones", "estado", "TEXT NOT NULL DEFAULT 'confirmed'")
            self._agregar_columna(conn, "acciones", "intentos", "INTEGER NOT NULL DEFAULT 1")
            self._agregar_columna(conn, "mensajes", "tipo", "TEXT NOT NULL DEFAULT 'texto'")
            self._agregar_columna(conn, "mensajes", "datos_json", "TEXT")
            self._agregar_columna(conn, "mensajes", "conv_id", "TEXT")
            self._agregar_columna(conn, "runs", "conv_id", "TEXT")

    @staticmethod
    def _agregar_columna(conn, tabla: str, columna: str, definicion: str) -> None:
        columnas = {row[1] for row in conn.execute(f"PRAGMA table_info({tabla})")}
        if columna not in columnas:
            conn.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {definicion}")

    @contextmanager
    def _connection(self):
        """Abre una conexión, confirma o revierte la transacción y siempre cierra.

        Mismo patrón que `MemoryStore` (C10): el context manager de sqlite3 solo maneja
        la transacción, el `finally` libera el archivo.
        """
        # timeout = espera si otro proceso (la API o la app) está escribiendo (C14: dos procesos).
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # -- vacantes ---------------------------------------------------------

    def guardar_vacante(self, vacante: Vacante) -> tuple[str, bool]:
        """Guarda una vacante deduplicando por `dedup_key`.

        - Misma vacante y misma fuente: se refrescan los datos.
        - Misma vacante desde otra fuente: no se duplica; se agrega la fuente a
          `fuentes_duplicadas` y se conserva el registro original.

        Returns:
            Tupla `(id_guardado, es_nueva)`. Si era un duplicado, el id es el de la
            vacante ya existente.
        """
        now = utc_now().isoformat()
        with self._connection() as conn:
            row = conn.execute(
                "SELECT id, fuente, data_json FROM vacantes WHERE dedup_key=?",
                (vacante.dedup_key,),
            ).fetchone()

            if row is None:
                conn.execute(
                    "INSERT INTO vacantes (id, dedup_key, fuente, data_json, first_seen, last_seen)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        vacante.id,
                        vacante.dedup_key,
                        vacante.fuente,
                        vacante.model_dump_json(),
                        now,
                        now,
                    ),
                )
                return vacante.id, True

            existente = Vacante.model_validate_json(row["data_json"])
            if row["id"] == vacante.id:
                # Misma publicación: se refresca con los datos nuevos de la fuente, pero sin
                # perder lo que Scout ya sabía (fuentes duplicadas, datos encontrados por el
                # análisis profundo y si la vacante está cerrada).
                conservar: dict = {
                    "fuentes_duplicadas": existente.fuentes_duplicadas,
                    "cerrada": existente.cerrada or vacante.cerrada,
                    "campos_inferidos": sorted(set(existente.campos_inferidos) | set(vacante.campos_inferidos)),
                }
                for dato, campos in _CAMPOS_POR_DATO.items():
                    if dato in existente.campos_inferidos and all(getattr(vacante, c) is None for c in campos):
                        conservar.update({c: getattr(existente, c) for c in campos})
                actualizada = vacante.model_copy(update=conservar)
            else:
                fuentes = list(existente.fuentes_duplicadas)
                if vacante.fuente != existente.fuente and vacante.fuente not in fuentes:
                    fuentes.append(vacante.fuente)
                actualizada = existente.model_copy(update={"fuentes_duplicadas": fuentes})

            conn.execute(
                "UPDATE vacantes SET data_json=?, last_seen=? WHERE id=?",
                (actualizada.model_dump_json(), now, row["id"]),
            )
            return row["id"], False

    def guardar_vacantes(self, vacantes: list[Vacante]) -> tuple[list[str], int]:
        """Guarda un lote de vacantes.

        Returns:
            Tupla `(ids_sin_repetir, cantidad_nuevas)`, en el orden de llegada.
        """
        ids: list[str] = []
        nuevas = 0
        for vacante in vacantes:
            vacante_id, es_nueva = self.guardar_vacante(vacante)
            nuevas += int(es_nueva)
            if vacante_id not in ids:
                ids.append(vacante_id)
        return ids, nuevas

    def obtener_vacante(self, vacante_id: str) -> Vacante | None:
        """Devuelve una vacante por id, o `None` si no existe."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT data_json FROM vacantes WHERE id=?", (vacante_id,)
            ).fetchone()
        return Vacante.model_validate_json(row["data_json"]) if row else None

    def obtener_vacantes(self, vacante_ids: list[str]) -> list[Vacante]:
        """Devuelve las vacantes existentes, en el orden pedido (ignora ids inexistentes)."""
        encontradas = (self.obtener_vacante(vacante_id) for vacante_id in vacante_ids)
        return [vacante for vacante in encontradas if vacante is not None]

    def existe(self, vacante_id: str) -> bool:
        """Indica si la vacante está en el repo (lo usan los guards de la policy)."""
        return self.obtener_vacante(vacante_id) is not None

    # -- evaluaciones -----------------------------------------------------

    def guardar_evaluacion(self, user_id: str, resultado: ResultadoFit) -> None:
        """Agrega una evaluación al historial (no pisa las anteriores)."""
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO evaluaciones (user_id, vacante_id, resultado_json, created_at)"
                " VALUES (?, ?, ?, ?)",
                (user_id, resultado.vacante_id, resultado.model_dump_json(), utc_now().isoformat()),
            )

    def ultima_evaluacion(self, user_id: str, vacante_id: str) -> ResultadoFit | None:
        """Devuelve la evaluación más reciente de una vacante para un usuario."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT resultado_json FROM evaluaciones WHERE user_id=? AND vacante_id=?"
                " ORDER BY eval_id DESC LIMIT 1",
                (user_id, vacante_id),
            ).fetchone()
        return ResultadoFit.model_validate_json(row["resultado_json"]) if row else None

    def historial_evaluaciones(self, user_id: str, vacante_id: str) -> list[ResultadoFit]:
        """Todas las evaluaciones de una vacante, de la más vieja a la más nueva."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT resultado_json FROM evaluaciones WHERE user_id=? AND vacante_id=?"
                " ORDER BY eval_id",
                (user_id, vacante_id),
            ).fetchall()
        return [ResultadoFit.model_validate_json(row["resultado_json"]) for row in rows]

    def evaluaciones_recientes(
        self, user_id: str, n: int = 10, *, candidato_hash: str | None = None
    ) -> list[tuple[Vacante, ResultadoFit]]:
        """Última evaluación de las `n` vacantes evaluadas más recientemente por el usuario.

        Sirve para que el agente entienda pedidos que siguen la conversación ("adaptame el
        CV para esa") sin volver a buscar. Las vacantes rechazadas no se incluyen. Con
        `candidato_hash`, solo las evaluadas con ese perfil y esas preferencias: si el usuario
        cambió algo, las anteriores quedan viejas y no se presentan como actuales.
        """
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT e.resultado_json FROM evaluaciones e"
                " JOIN (SELECT vacante_id, MAX(eval_id) AS ultima FROM evaluaciones"
                "       WHERE user_id=? GROUP BY vacante_id) u ON e.eval_id = u.ultima"
                " ORDER BY e.eval_id DESC",
                (user_id,),
            ).fetchall()
        recientes = []
        for row in rows:
            resultado = ResultadoFit.model_validate_json(row["resultado_json"])
            if candidato_hash is not None and resultado.candidato_hash != candidato_hash:
                continue
            vacante = self.obtener_vacante(resultado.vacante_id)
            if vacante is not None and not self.fue_rechazada(user_id, resultado.vacante_id):
                recientes.append((vacante, resultado))
            if len(recientes) >= n:
                break
        return recientes

    # -- feedback y rechazos ----------------------------------------------

    def registrar_feedback(self, user_id: str, feedback: Feedback) -> None:
        """Guarda la reacción del usuario sobre una vacante (episodio, no preferencia)."""
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO feedback (user_id, vacante_id, interes, motivo, fecha)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    user_id,
                    feedback.vacante_id,
                    int(feedback.interes),
                    feedback.motivo,
                    feedback.fecha.isoformat(),
                ),
            )
        if not feedback.interes:
            # "No me interesa" también evita que el agente la vuelva a proponer.
            self.marcar_rechazada(user_id, feedback.vacante_id, feedback.motivo)

    def listar_feedback(self, user_id: str) -> list[Feedback]:
        """Todo el feedback del usuario, del más reciente al más viejo."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT vacante_id, interes, motivo, fecha FROM feedback WHERE user_id=?"
                " ORDER BY feedback_id DESC",
                (user_id,),
            ).fetchall()
        return [
            Feedback(
                vacante_id=row["vacante_id"],
                interes=bool(row["interes"]),
                motivo=row["motivo"],
                fecha=row["fecha"],
            )
            for row in rows
        ]

    def marcar_rechazada(self, user_id: str, vacante_id: str, motivo: str | None = None) -> None:
        """Registra que el usuario rechazó esta vacante (no se vuelve a proponer)."""
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO rechazos (user_id, vacante_id, motivo, fecha) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (user_id, vacante_id) DO UPDATE SET motivo=excluded.motivo,"
                " fecha=excluded.fecha",
                (user_id, vacante_id, motivo, utc_now().isoformat()),
            )

    def fue_rechazada(self, user_id: str, vacante_id: str) -> bool:
        """Indica si el usuario ya rechazó esta vacante."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM rechazos WHERE user_id=? AND vacante_id=?",
                (user_id, vacante_id),
            ).fetchone()
        return row is not None

    # -- pedidos del usuario ------------------------------------------------

    def registrar_run(
        self, user_id: str, run_id: str, objetivo: str, *, thread_id: str, conv_id: str | None = None
    ) -> None:
        """Registra un pedido y el thread de LangGraph que lo ejecuta.

        Run y thread no son sinónimos (C11): el `run_id` identifica la ejecución lógica del
        pedido (trazas, evaluación); el `thread_id` es la identidad que usa el checkpointer
        para recuperar y continuar. En Scout son 1:1 (un thread por pedido, para que haya
        varias aprobaciones pendientes independientes), pero con ids y funciones distintas.
        """
        with self._connection() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO runs (run_id, thread_id, user_id, objetivo, created_at, conv_id)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, thread_id, user_id, objetivo, utc_now().isoformat(), conv_id),
            )

    def guardar_mensaje(
        self, user_id: str, role: str, content: str, *, run_id: str | None = None,
        tipo: str = "texto", datos: dict | None = None, conv_id: str | None = None,
    ) -> int:
        """Agrega un mensaje al historial del chat (`user` o `assistant`).

        `content` es siempre texto legible (es lo que ve el agente como conversación previa);
        `tipo` y `datos` le dicen a la interfaz cómo mostrarlo (tarjetas, botones, preview).

        Returns:
            Id del mensaje.
        """
        ahora = utc_now().isoformat()
        with self._connection() as conn:
            cursor = conn.execute(
                "INSERT INTO mensajes (user_id, run_id, role, content, tipo, datos_json, created_at, conv_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, run_id, role, content, tipo,
                 json.dumps(datos, ensure_ascii=False, default=str) if datos is not None else None,
                 ahora, conv_id),
            )
            if conv_id:
                conn.execute("UPDATE conversaciones SET updated_at=? WHERE conv_id=?", (ahora, conv_id))
            return cursor.lastrowid

    def historial(self, user_id: str, *, conv_id: str | None = None, limite: int = 50) -> list[dict]:
        """Últimos mensajes del chat, del más viejo al más nuevo (de una conversación, si se indica)."""
        filtro, params = ("AND conv_id=?", [conv_id]) if conv_id else ("", [])
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT mensaje_id, role, content, run_id, tipo, datos_json FROM mensajes WHERE user_id=? "
                f"{filtro} ORDER BY mensaje_id DESC LIMIT ?",
                (user_id, *params, limite),
            ).fetchall()
        return [
            {"id": r["mensaje_id"], "role": r["role"], "content": r["content"], "run_id": r["run_id"],
             "tipo": r["tipo"], "datos": json.loads(r["datos_json"]) if r["datos_json"] else None}
            for r in reversed(rows)
        ]

    def mensaje(self, user_id: str, mensaje_id: int, *, conv_id: str | None = None) -> dict | None:
        """Un mensaje del chat por id (del usuario y, si se indica, de esa conversación)."""
        filtro, params = ("AND conv_id=?", [conv_id]) if conv_id else ("", [])
        with self._connection() as conn:
            r = conn.execute(
                "SELECT mensaje_id, role, content, run_id, tipo, datos_json FROM mensajes "
                f"WHERE user_id=? AND mensaje_id=? {filtro}", (user_id, mensaje_id, *params),
            ).fetchone()
        if r is None:
            return None
        return {"id": r["mensaje_id"], "role": r["role"], "content": r["content"], "run_id": r["run_id"],
                "tipo": r["tipo"], "datos": json.loads(r["datos_json"]) if r["datos_json"] else None}

    def thread_de(self, run_id: str) -> str | None:
        """Thread del checkpointer que ejecuta un pedido."""
        with self._connection() as conn:
            row = conn.execute("SELECT thread_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return row["thread_id"] if row else None

    def listar_runs(self, user_id: str, *, conv_id: str | None = None, limite: int = 50) -> list[str]:
        """Ids de los pedidos del usuario (de una conversación, si se indica), del más reciente al más viejo."""
        filtro, params = ("AND conv_id=?", [conv_id]) if conv_id else ("", [])
        with self._connection() as conn:
            rows = conn.execute(
                f"SELECT run_id FROM runs WHERE user_id=? {filtro} ORDER BY created_at DESC LIMIT ?",
                (user_id, *params, limite),
            ).fetchall()
        return [row["run_id"] for row in rows]

    def cerrar_run(self, run_id: str, *, input_tokens: int, output_tokens: int, costo_usd: float,
                   stop_reason: str | None) -> None:
        """Guarda cómo terminó un pedido: tokens, costo y motivo (para el panel y la barra lateral)."""
        with self._connection() as conn:
            conn.execute("UPDATE runs SET input_tokens=?, output_tokens=?, costo_usd=?, stop_reason=?, "
                         "terminado_at=? WHERE run_id=?",
                         (int(input_tokens or 0), int(output_tokens or 0), float(costo_usd or 0), stop_reason,
                          utc_now().isoformat(), run_id))

    def pedidos(self, user_id: str, *, conv_id: str | None = None, limite: int = 50) -> list[dict]:
        """Pedidos del usuario (de una conversación), del más reciente al más viejo, con su costo."""
        filtro, params = ("AND conv_id=?", [conv_id]) if conv_id else ("", [])
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT run_id, objetivo, created_at, terminado_at, input_tokens, output_tokens, costo_usd, "
                f"stop_reason FROM runs WHERE user_id=? {filtro} ORDER BY rowid DESC LIMIT ?",
                (user_id, *params, limite),
            ).fetchall()
        return [dict(row) for row in rows]

    def registrar_operacion(self, user_id: str, op_id: str, *, conv_id: str | None, tipo: str, descripcion: str,
                            resultado: str, input_tokens: int = 0, output_tokens: int = 0,
                            costo_usd: float = 0.0) -> None:
        """Guarda una operación fuera del agente (carga del CV, vacante pegada, perfil confirmado)."""
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO operaciones (op_id, user_id, conv_id, tipo, descripcion, resultado, input_tokens,"
                " output_tokens, costo_usd, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (op_id, user_id, conv_id, tipo, descripcion, resultado, input_tokens, output_tokens, costo_usd,
                 utc_now().isoformat()),
            )

    def operaciones(self, user_id: str, *, conv_id: str | None = None, limite: int = 50) -> list[dict]:
        """Operaciones fuera del agente, de la más reciente a la más vieja."""
        filtro, params = ("AND conv_id=?", [conv_id]) if conv_id else ("", [])
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT op_id, tipo, descripcion, resultado, input_tokens, output_tokens, costo_usd, created_at"
                f" FROM operaciones WHERE user_id=? {filtro} ORDER BY created_at DESC LIMIT ?",
                (user_id, *params, limite),
            ).fetchall()
        return [dict(row) for row in rows]

    def run_del_usuario(self, user_id: str, run_id: str) -> bool:
        """¿El pedido existe y es de este usuario? (la API responde 404 si no)."""
        with self._connection() as conn:
            row = conn.execute("SELECT 1 FROM runs WHERE run_id=? AND user_id=?", (run_id, user_id)).fetchone()
        return row is not None

    def objetivo_de_run(self, run_id: str) -> str | None:
        with self._connection() as conn:
            row = conn.execute("SELECT objetivo FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return row["objetivo"] if row else None

    def conversacion_de_run(self, run_id: str) -> str | None:
        with self._connection() as conn:
            row = conn.execute("SELECT conv_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return row["conv_id"] if row else None

    # -- conversaciones (sesiones) --------------------------------------------

    def crear_conversacion(self, user_id: str, titulo: str | None = None) -> str:
        """Crea una conversación vacía y devuelve su id ("conv-…")."""
        conv_id, ahora = "conv-" + uuid.uuid4().hex[:12], utc_now().isoformat()
        with self._connection() as conn:
            conn.execute("INSERT INTO conversaciones (conv_id, user_id, titulo, created_at, updated_at)"
                         " VALUES (?, ?, ?, ?, ?)", (conv_id, user_id, titulo, ahora, ahora))
        return conv_id

    def listar_conversaciones(self, user_id: str) -> list[dict]:
        """Conversaciones del usuario, de la más reciente a la más vieja, con cantidad de mensajes."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT c.conv_id, c.titulo, c.created_at, c.updated_at,"
                " (SELECT COUNT(*) FROM mensajes m WHERE m.conv_id=c.conv_id AND m.content<>'') AS mensajes"
                " FROM conversaciones c WHERE c.user_id=? ORDER BY c.updated_at DESC",
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def titular_conversacion(self, conv_id: str, texto: str) -> None:
        """Pone título a una conversación que todavía no tiene (con su primer mensaje)."""
        titulo = " ".join(texto.split())
        titulo = titulo if len(titulo) <= 50 else titulo[:49].rstrip() + "…"
        with self._connection() as conn:
            conn.execute("UPDATE conversaciones SET titulo=? WHERE conv_id=? AND titulo IS NULL", (titulo, conv_id))

    def borrar_conversacion(self, user_id: str, conv_id: str) -> None:
        """Borra el chat y los pedidos de una conversación. Lo que es del usuario (perfil,
        evaluaciones, rechazos, CV) se conserva: no pertenece a una charla."""
        with self._connection() as conn:
            for tabla in ("mensajes", "runs", "operaciones", "conversaciones"):
                conn.execute(f"DELETE FROM {tabla} WHERE user_id=? AND conv_id=?", (user_id, conv_id))

    def migrar_sin_conversacion(self, user_id: str) -> str | None:
        """Asigna los mensajes y pedidos anteriores a las conversaciones a una "Conversación anterior"."""
        with self._connection() as conn:
            pendientes = conn.execute(
                "SELECT (SELECT COUNT(*) FROM mensajes WHERE user_id=? AND conv_id IS NULL)"
                " + (SELECT COUNT(*) FROM runs WHERE user_id=? AND conv_id IS NULL)", (user_id, user_id),
            ).fetchone()[0]
        if not pendientes:
            return None
        conv_id = self.crear_conversacion(user_id, "Conversación anterior")
        with self._connection() as conn:
            for tabla in ("mensajes", "runs"):
                conn.execute(f"UPDATE {tabla} SET conv_id=? WHERE user_id=? AND conv_id IS NULL", (conv_id, user_id))
        return conv_id

    # -- registro de acciones ejecutadas (idempotencia, C11) -------------

    def accion_ejecutada(self, idempotency_key: str) -> dict | None:
        """Devuelve el resultado de una acción **confirmada** con esa clave, o `None`.

        Está separado del checkpointer a propósito: el checkpoint permite continuar, el
        registro evita repetir el efecto (C11 p11-12). Un doble click o un rerun de la
        interfaz encuentran la acción ya registrada y no la vuelven a ejecutar.
        """
        with self._connection() as conn:
            row = conn.execute(
                "SELECT resultado_json FROM acciones WHERE idempotency_key=? AND estado='confirmed'",
                (idempotency_key,),
            ).fetchone()
        return json.loads(row["resultado_json"]) if row else None

    def estado_accion(self, idempotency_key: str) -> tuple[str, int] | None:
        """`(estado, intentos)` de una acción: `attempted` o `confirmed`; `None` si nunca empezó."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT estado, intentos FROM acciones WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
        return (row["estado"], row["intentos"]) if row else None

    def marcar_intento(self, user_id: str, idempotency_key: str) -> int:
        """Anota que una acción empieza a ejecutarse (antes del efecto). Devuelve el número de intento."""
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO acciones (idempotency_key, user_id, estado, intentos, resultado_json, created_at)"
                # "null" (JSON) y no NULL: las bases creadas antes no aceptan NULL en esta columna.
                " VALUES (?, ?, 'attempted', 1, 'null', ?)"
                " ON CONFLICT(idempotency_key) DO UPDATE SET intentos = intentos + 1"
                " WHERE estado = 'attempted'",
                (idempotency_key, user_id, utc_now().isoformat()),
            )
            row = conn.execute("SELECT intentos FROM acciones WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        return row["intentos"]

    def registrar_accion(self, user_id: str, idempotency_key: str, resultado: dict) -> bool:
        """Confirma una acción con su resultado. Devuelve `False` si ya estaba confirmada."""
        with self._connection() as conn:
            cursor = conn.execute(
                "INSERT INTO acciones (idempotency_key, user_id, estado, intentos, resultado_json, created_at)"
                " VALUES (?, ?, 'confirmed', 1, ?, ?)"
                " ON CONFLICT(idempotency_key) DO UPDATE SET estado='confirmed', resultado_json=excluded.resultado_json"
                " WHERE estado = 'attempted'",
                (idempotency_key, user_id, json.dumps(resultado, ensure_ascii=False, default=str),
                 utc_now().isoformat()),
            )
            return cursor.rowcount == 1

    def cv_por_accion(self, user_id: str, idempotency_key: str, *, estado: EstadoCV) -> CVAdaptado | None:
        """CV guardado por una acción concreta (para recuperar un efecto que no se llegó a confirmar)."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT cv_json FROM cvs WHERE user_id=? AND estado=? ORDER BY cv_id DESC", (user_id, estado)
            ).fetchall()
        for row in rows:
            cv = CVAdaptado.model_validate_json(row["cv_json"])
            if cv.clave_accion == idempotency_key:
                return cv
        return None

    # -- CV adaptados -----------------------------------------------------

    def guardar_cv(self, user_id: str, cv: CVAdaptado, *, estado: EstadoCV) -> int:
        """Guarda una versión del CV adaptado.

        Returns:
            Id interno de la versión guardada.
        """
        with self._connection() as conn:
            cursor = conn.execute(
                "INSERT INTO cvs (user_id, vacante_id, version, estado, cv_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    cv.vacante_id,
                    cv.version,
                    estado,
                    cv.model_dump_json(),
                    utc_now().isoformat(),
                ),
            )
            return int(cursor.lastrowid)

    def borrar_usuario(self, user_id: str) -> None:
        """Borra todo lo del usuario: evaluaciones, feedback, rechazos, CV, acciones, runs y chat.

        Las vacantes no se borran: son datos públicos de las fuentes, no del usuario.
        """
        with self._connection() as conn:
            for tabla in ("evaluaciones", "feedback", "rechazos", "cvs", "acciones", "runs", "operaciones",
                          "mensajes", "conversaciones"):
                conn.execute(f"DELETE FROM {tabla} WHERE user_id=?", (user_id,))

    def cvs_finales(self, user_id: str) -> list[CVAdaptado]:
        """Última versión final del CV adaptado de cada vacante, de la más reciente a la más vieja."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT c.cv_json FROM cvs c JOIN (SELECT vacante_id, MAX(cv_id) AS ultimo FROM cvs"
                " WHERE user_id=? AND estado='final' GROUP BY vacante_id) u ON c.cv_id = u.ultimo"
                " ORDER BY c.cv_id DESC",
                (user_id,),
            ).fetchall()
        return [CVAdaptado.model_validate_json(row["cv_json"]) for row in rows]

    def ultimo_cv(
        self, user_id: str, vacante_id: str, *, estado: EstadoCV | None = None
    ) -> CVAdaptado | None:
        """Devuelve la última versión del CV para una vacante (opcionalmente por estado)."""
        sql = "SELECT cv_json FROM cvs WHERE user_id=? AND vacante_id=?"
        params: list = [user_id, vacante_id]
        if estado is not None:
            sql += " AND estado=?"
            params.append(estado)
        sql += " ORDER BY cv_id DESC LIMIT 1"
        with self._connection() as conn:
            row = conn.execute(sql, params).fetchone()
        return CVAdaptado.model_validate_json(row["cv_json"]) if row else None
