# 0043. Logs de contenedores en journald

- **Estado:** Aceptada (reemplaza el driver de la 0003)
- **Fecha:** 2026-12-27

## Contexto
Con `json-file` los logs viven con el contenedor: cada deploy lo reemplaza y se pierden. Un error de
ayer ya no se podía consultar después de un merge.

## Opciones
- **Loki en todos los servidores:** ya existe con `andamio_monitoring: completo`, pero pesa demasiado
  para el nivel `minimo`.
- **journald:** ya está en el sistema, guarda por tamaño y tiempo, y `docker logs` sigue funcionando.

## Decisión
journald, persistente, con tope `andamio_journal_max` (2G) y `andamio_journal_retention` (30 días).
`andamio app logs <app> --since 3d` lee del journal, también de contenedores borrados. El usuario de
operación entra al grupo `systemd-journal`. Alloy descarta del journal los logs de contenedores (ya
los lee por Docker). `andamio servidor` avisa y pide confirmación antes de reiniciar Docker.

## Consecuencias
- Cada contenedor pasa a journald al recrearse (su próximo deploy); lo anterior sigue en `docker logs`
  hasta entonces.
- El journal lo comparten el sistema y las apps: una app muy habladora acorta la historia de todo.
