# 0042. Certificado propio para un dominio de una app

- **Estado:** Aceptada
- **Fecha:** 2026-12-27

## Contexto
`admin.nexotap.net` está detrás del proxy de Cloudflare con Access. Let's Encrypt (HTTP-01) no puede
renovar ahí: Cloudflare redirige el desafío a HTTPS y Access lo intercepta. El certificado propio
existía solo como modo de todo el servidor (`andamio_tls: custom`).

## Opciones
- **DNS-01 por dominio** con un token de Cloudflare: renueva solo, pero deja en el servidor un token
  que puede editar la zona.
- **Certificado propio para ese dominio** (p. ej. Cloudflare Origin, 15 años).

## Decisión
El certificado propio. `andamio app domain cert <app> <dominio> --cert <pem> --key <pem>`:

- valida antes de tocar nada (la llave es la del certificado, lo cubre y no está vencido);
- copia ambos por SSH a `/etc/andamio/tls/own` (solo los lee Traefik). La llave no pasa por git;
- escribe `dynamic/own-cert-<dominio>.yml` (solo rutas) en el servidor;
- apunta el dominio en `own_certs:` del `app.yml`: su router `<app>-cert` va con `tls=true` y sin
  `certResolver`.

Si `acme.json` ya tenía un certificado para ese nombre, se borra y Traefik se reinicia: probado con
Traefik 3.7, entre dos para el mismo nombre elige al azar en cada arranque. Renovar es repetir el
comando: la huella va en el nombre del archivo y Traefik recarga sin reiniciar.

## Consecuencias
- Nadie renueva ese certificado solo.
- Al reconstruir el servidor hay que repetir el comando (el archivo no está en git ni en el repo).
- El navegador no confía en un Origin Certificate: solo sirve detrás del proxy de Cloudflare.
