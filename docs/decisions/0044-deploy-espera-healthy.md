# 0044. El deploy espera a que Docker dé por sano el contenedor nuevo

- **Estado:** Aceptada
- **Fecha:** 2026-12-27

## Contexto
`deploy-app.sh` paraba el contenedor viejo en cuanto el nuevo respondía en `health:`. Con un
`HEALTHCHECK` en la imagen, el nuevo seguía en `starting`, y Traefik no publica contenedores así:
la app se quedaba sin backend (404) y los routers de dominios de clientes fallaban con
`service "<app>@docker" does not exist`. Reproducido en local con Traefik 3.7.

## Decisión
Si la imagen trae `HEALTHCHECK`, además de responder debe estar `healthy` (la espera se ajusta a sus
tiempos, entre 90 s y 5 min), y se espera 5 s antes de apagar el viejo.

## Consecuencias
- El deploy tarda lo que tarde el primer chequeo (con `start-period`, unos segundos).
- Un `HEALTHCHECK` roto ahora hace fallar el deploy (antes habría dejado la app sin publicar).
- Los cambios de configuración (`app secret`, `app domain`) siguen recreando el contenedor en el
  sitio: ahí todavía hay un corte hasta que vuelve a estar sano.
