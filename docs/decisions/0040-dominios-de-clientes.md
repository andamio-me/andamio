# 0040. Dominios de clientes

- **Estado:** Aceptada
- **Fecha:** 2026-12-12

## Contexto
Algunas apps dejan que sus usuarios conecten su propio dominio (`juanperez.com` muestra su perfil).
`domains:` en `app.yml` sirve para los tuyos: cada uno es un commit y un apply. Los de los clientes
aparecen y desaparecen solos, pueden ser miles y los decide la app. Plataformas como Vercel lo
resuelven con una API; al mudar una app de ahí al VPS, esa pieza faltaba.

## Opciones
- **La app escribe en Traefik** (su API, Redis o etiquetas): la más directa, pero una app
  comprometida podría publicar los paneles privados o desviar a otras apps.
- **Proveedor HTTP de Traefik** apuntando a la app: lo mismo, Traefik cree todo lo que recibe.
- **Caddy con certificados a demanda** delante: otro proxy en los puertos 80 y 443.
- **El servidor pregunta y traduce:** la app solo da nombres.

## Decisión
La última. `customer_domains` en el `app.yml` de la app que los atiende dice a qué app preguntar,
en qué ruta y con qué variable como token. `andamio-domains.timer` corre cada minuto
`scripts/customer-domains.py`, que valida la lista y escribe un archivo en la configuración dinámica
de Traefik: un router por dominio, con certificado de Let's Encrypt (HTTP-01), y los `www.` que
redirigen.

- **Lo que no puede hacer la app:** pedir tu dominio, sus subdominios ni los de otras apps; apuntar a
  otro servicio; usar nombres con caracteres que Traefik interprete.
- **Un dominio nuevo entra cuando su DNS apunta solo a este servidor**, sin IPv6. Así no se gastan
  intentos de Let's Encrypt (5 fallos por hora y nombre) y nadie publica un dominio que no controla.
- **Dos nuevos por minuto** como mucho: el límite de Let's Encrypt es de 300 cada 3 horas.
- **Ante la duda no cambia nada.** Sin respuesta, con una respuesta rara o si de 10 dominios o más
  desaparece más de la mitad, sigue la lista anterior (y avisa por Telegram en el último caso).

## Consecuencias
- Un dominio nuevo tarda uno o dos minutos en abrir desde que la app lo da por bueno.
- La IP del servidor queda escrita en el DNS de los clientes que conectan una raíz: cambiar de
  servidor los obliga a cambiarla. Los subdominios van por CNAME a un nombre tuyo, que sí se mueve.
- Detrás del proxy de Cloudflare (nube naranja) el dominio no apunta a este servidor y no entra.
