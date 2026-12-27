---
title: Dominios y URLs
description: Dónde queda cada app, y cómo usar un subdominio, el dominio raíz o un dominio propio.
---

El dominio que le diste a `andamio init` es el **dominio de tu servidor**. Cada app es un
subdominio suyo, con el nombre de la app:

| Al crearla | Su dirección |
|---|---|
| `andamio app create blog` | `blog.tudominio.com` |
| `--host api` | `api.tudominio.com` |
| `--host @` | `tudominio.com` (el dominio raíz) |
| `--domain app.suempresa.com` | `app.suempresa.com`, además de la suya |

Si el dominio de tu servidor es a su vez un subdominio (`lab.tudominio.com`), todo cuelga de
él: `blog.lab.tudominio.com`, `api.lab.tudominio.com`.

Cada dirección tiene su propio certificado de Let's Encrypt, que se renueva solo.

## Por qué dos registros DNS

Creaste `tudominio.com` y `*.tudominio.com` una sola vez. El `*` hace que **cualquier app
nueva** ya apunte a tu servidor: no vuelves a tocar el DNS para `blog`, `api` ni ninguna
otra.

## Un dominio propio

Para un dominio que no es el de tu servidor (`api.suempresa.com`) o un nombre de más niveles
(`v2.api.tudominio.com`):

1. Apunta su registro `A` a la IP de tu servidor.
2. Agrégalo:

```bash
andamio app domain add miapp api.suempresa.com
andamio app domain list miapp
andamio app domain rm miapp api.suempresa.com
```

andamio revisa que el DNS ya apunte a tu servidor antes de pedir el certificado, y te avisa
si no.

Al crearla, un subdominio directo del tuyo (`api.tudominio.com`) se pide con `--host api`, y el
dominio raíz con `--host @`; `app create --domain` te lo sugiere si lo intentas.

## Otro subdominio para la misma app

Una app tiene **un solo host**. Si además necesita responder en otro subdominio del servidor
(la web en `tudominio.com` y también en `admin.tudominio.com`, con el mismo contenedor),
agrégalo como dominio extra:

```bash
andamio app domain add miapp admin.tudominio.com
```

El host de la app no cambia: `domain add` solo suma un router (`<app>-own`) con las mismas
protecciones. Se rechaza si ese nombre ya es el host de otra app (o el `www` de una que tiene
la raíz) o ya es dominio extra de otra. Lo mismo al crear una app con `--host`: no puede
quedar en un nombre que otra ya tenga como dominio extra.

- En el modo HTTPS `cloudflare`, el certificado comodín `*.tudominio.com` ya lo cubre: no se
  pide uno propio ni hace falta crear un registro `A`.
- En el modo `http` se pide un certificado de Let's Encrypt para ese nombre y andamio revisa
  su DNS, como con cualquier dominio propio.
- El dominio raíz (`tudominio.com`) no se agrega así: es `--host @`.

## Certificado propio para un dominio

Si un dominio está detrás de un proxy que no deja renovar a Let's Encrypt (por ejemplo, el de
Cloudflare con Access), dale su propio certificado (un *Origin Certificate* de Cloudflare, con SSL
en modo *Full (strict)*). El dominio tiene que estar ya en la app:

```bash
andamio app domain cert miapp admin.tudominio.com --cert origin.pem --key origin.key
andamio app domain cert miapp admin.tudominio.com --remove
```

La llave va por SSH a `/etc/andamio/tls/own` del servidor; nunca al repositorio. Para renovarlo,
repite el comando. Los demás dominios siguen con Let's Encrypt. Si reconstruyes el servidor,
vuelve a correrlo. Borra el `.key` de tu PC o guárdalo en tu gestor de secretos.

## Privada o pública

Sin `--public`, la app responde **solo dentro de tu VPN**: desde internet ni siquiera
carga. Es lo más seguro para paneles, admins y herramientas internas.

:::caution
En el modo HTTPS `http` (el por defecto), el nombre de cada app, también las privadas,
aparece en los registros públicos de certificados. Si te importa, usa el modo `cloudflare`
(un solo certificado comodín). Ver [Certificado propio](/es/docs/server/certificate/).
:::

## Dominios de tus clientes

`domains` es para los dominios tuyos. Si tu app deja que **sus usuarios** conecten el suyo
(`juanperez.com` muestra su perfil), esos aparecen solos, sin commits. En el `app.yml` de la app que
los atiende:

```yaml
customer_domains:
  from: mi-api                     # la app que sabe qué dominios hay (puede ser la misma)
  path: /internal/custom-domains   # dónde los lista
  token: CUSTOM_DOMAINS_TOKEN      # una variable de esa app; andamio la manda como Bearer
```

Tu app contesta en esa ruta, solo si el token coincide:

```json
{ "domains": [
  { "host": "juanperez.com" },
  { "host": "www.juanperez.com", "redirect": "juanperez.com" }
] }
```

El servidor pregunta cada minuto. Un dominio nuevo entra cuando su DNS apunta a tu servidor (sin
registros `AAAA` ni el proxy de Cloudflare), y Traefik le saca su certificado. Cuando deja de estar en
la lista, sale. Si tu app no contesta o contesta algo raro, los que había siguen funcionando.

Pide a tus usuarios un registro `A` a la IP del servidor para la raíz y un `CNAME` a un nombre tuyo
(por ejemplo `dominios.tudominio.com`) para los subdominios. Para ver qué hace:
`journalctl -u andamio-domains` en el servidor.
