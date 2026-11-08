# Arquitectura: grafo del agente

> Generado por `scripts/exportar_grafo.py` a partir del grafo compilado. No editar a mano:
> si cambia el grafo, se vuelve a correr el script.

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
