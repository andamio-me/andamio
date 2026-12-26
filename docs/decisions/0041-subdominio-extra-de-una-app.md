# 0041. Otro subdominio del servidor como dominio extra de una app

- **Estado:** Aceptada
- **Fecha:** 2026-12-26

## Contexto
Una app tiene un solo `host`. Nexo web vive en la raíz (`host: "@"`, sirve `nexotap.net` y `www`) y
necesitaba responder también en `admin.nexotap.net`, con el mismo contenedor. `app domain add`
rechazaba cualquier subdominio directo del servidor («usa --host admin»), pero cambiar el host a
`admin` dejaba sin servicio a la raíz. No había forma soportada, aunque la plantilla del compose ya
aceptaba cualquier nombre en `domains:`: el bloqueo era solo de validación.

## Opciones
- **Dejar el bloqueo y pedir un atajo a mano** (editar `app.yml`, regenerar y aplicar): funciona,
  pero se salta las comprobaciones y se olvida.
- **Varios hosts por app** (`hosts:`): cambia el modelo de apps y el nombre de los routers.
- **Aceptarlo como dominio extra.**

## Decisión
La última. `app domain add` acepta un subdominio directo del servidor; el host de la app no cambia
y el nombre se suma al router `<app>-own`. Al crear una app (`--domain`) se sigue sugiriendo
`--host`, que es lo natural. El dominio raíz se sigue rechazando (es `--host @`).

Para que no queden dos routers de Traefik con el mismo `Host`, `host_free` y la nueva `domain_free`
revisan los dos sitios: un nombre no puede ser el host de una app (`www` cuenta como host de la que
tiene la raíz) y a la vez el host o el dominio extra de otra, salvo que se repartan rutas
(`--path`). `app create --host` mira también los `domains:` ajenos.

Con `andamio_tls: cloudflare`, un subdominio de un nivel ya lo cubre el certificado comodín: su
router no pide `certresolver` y `domain add` no exige un registro A. Si se mezclan con dominios
ajenos, van en un router `<app>-sub` aparte (un certificado por router: uno que falla no debe
tumbar al otro). Con `http` no cambia nada: un certificado HTTP-01 por nombre.

`andamio-domains` (ADR 0040) no necesitó cambios: `allowed()` ya rechaza todo lo que cuelga del
dominio del servidor y los `domains:` de las apps.

## Consecuencias
- `andamio app domain add nexo-web admin.nexotap.net` funciona con `nexo-web` en `host: "@"`.
- `domain rm` lo quita igual que a cualquier otro.
- Los routers `-own` de apps que ya tenían `domains:` no cambian de texto (no se recrean contenedores).
