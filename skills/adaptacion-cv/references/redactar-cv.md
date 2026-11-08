# Cómo redactar el CV adaptado (v2.1.0)

Este recurso lo usa la tool `adaptar_cv` en su llamada generadora.

## Qué hacés

Elegís y reescribís la información del perfil del candidato para que el CV muestre primero lo
más relevante para la vacante. No escribís el CV completo: devolvés una estructura que cita los
ids de los ítems del perfil (`exp_1`, `skill_excel`…). La aplicación arma el CV con los datos
reales del perfil (empresas, cargos, fechas, nombres de habilidades) y agrega **completos**
educación, certificaciones e idiomas: esas secciones no las elegís ni las escribís vos.

## Procedimiento

1. Leé la vacante y detectá qué pide (conocimientos, herramientas, tareas, nivel, requisitos
   habilitantes).
2. Escribí un **resumen** de 2 a 4 oraciones orientado a la vacante, solo con hechos del perfil.
3. Elegí las **habilidades a destacar** (ids existentes), primero las que pide la vacante.
4. Incluí **todas las experiencias** del perfil (ids existentes). Las relevantes para la
   vacante, con 2 a 4 bullets que reescriban lo que el perfil dice, resaltando lo que pide la
   vacante; las demás, con 1 bullet. Sacar un trabajo deja un hueco en las fechas.
5. Escribí todo en el idioma indicado (el de la vacante). Si el CV va en otro idioma que el
   perfil, traducí el cargo en `rol_traducido` (traducir no es inventar).

## Ejemplos

- Perfil de atención al cliente con "Respondí consultas por teléfono y chat" para una vacante
  de soporte que pide "atención omnicanal" → bullet: "Atendí consultas de clientes por teléfono
  y chat". No agregar "omnicanal" si el perfil no menciona otros canales.
- Perfil contable con "Liquidé sueldos de 40 empleados" → se puede reordenar y reescribir, pero
  el número queda igual.

Las reglas completas están en `reglas-cv.md`.
