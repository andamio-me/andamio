---
title: Domains and URLs
description: Where each app lives, and how to use a subdomain, the root domain or a domain of your own.
---

The domain you gave `andamio init` is **your server's domain**. Each app is a subdomain of
it, named after the app:

| When you create it | Its address |
|---|---|
| `andamio app create blog` | `blog.yourdomain.com` |
| `--host api` | `api.yourdomain.com` |
| `--host @` | `yourdomain.com` (the root domain) |
| `--domain app.yourcompany.com` | `app.yourcompany.com`, besides its own |

If your server's domain is itself a subdomain (`lab.yourdomain.com`), everything hangs from
it: `blog.lab.yourdomain.com`, `api.lab.yourdomain.com`.

Each address has its own Let's Encrypt certificate, renewed on its own.

## Why two DNS records

You created `yourdomain.com` and `*.yourdomain.com` once. The `*` makes **every new app**
already point to your server: you don't touch DNS again for `blog`, `api` or any other.

## A domain of your own

For a domain that isn't your server's (`api.yourcompany.com`) or a deeper name
(`v2.api.yourdomain.com`):

1. Point its `A` record to your server's IP.
2. Add it:

```bash
andamio app domain add myapp api.yourcompany.com
andamio app domain list myapp
andamio app domain rm myapp api.yourcompany.com
```

andamio checks that DNS already points to your server before asking for the certificate,
and warns you if it doesn't.

When creating an app, a direct subdomain of yours (`api.yourdomain.com`) is requested with
`--host api`, and the root domain with `--host @`; `app create --domain` suggests it if you try.

## Another subdomain for the same app

An app has **one host**. If it must also answer on another subdomain of the server (the web
app on `yourdomain.com` and also on `admin.yourdomain.com`, same container), add it as an extra
domain:

```bash
andamio app domain add myapp admin.yourdomain.com
```

The app's host doesn't change: `domain add` only adds a router (`<app>-own`) with the same
protections. It is rejected if that name is already another app's host (or the `www` of one
that owns the root) or already another app's extra domain. The same goes for `app create
--host`: it can't take a name another app already has as an extra domain.

- With the `cloudflare` HTTPS mode, the `*.yourdomain.com` wildcard certificate already covers
  it: no certificate of its own is requested and no `A` record is needed.
- With the `http` mode, a Let's Encrypt certificate is requested for that name and andamio
  checks its DNS, as with any custom domain.
- The root domain (`yourdomain.com`) isn't added this way: it is `--host @`.

## Your own certificate for one domain

If a domain sits behind a proxy that stops Let's Encrypt from renewing (for example Cloudflare's
with Access), give it its own certificate (a Cloudflare *Origin Certificate*, with SSL mode *Full
(strict)*). The domain must already belong to the app:

```bash
andamio app domain cert myapp admin.yourdomain.com --cert origin.pem --key origin.key
andamio app domain cert myapp admin.yourdomain.com --remove
```

The key goes over SSH to `/etc/andamio/tls/own` on the server, never to the repository. To renew it,
run the command again. Every other domain keeps Let's Encrypt. If you rebuild the server, run it
again. Delete the `.key` from your computer or keep it in your password manager.

## Private or public

Without `--public`, the app answers **only inside your VPN**: from the internet it doesn't
even load. It's the safest option for dashboards, admins and internal tools.

:::caution
In the `http` HTTPS mode (the default), every app's name, private ones too, shows up in the
public certificate logs. If that matters to you, use the `cloudflare` mode (a single
wildcard certificate). See [HTTPS and certificates](/en/docs/server/certificate/).
:::

## Your customers' domains

`domains` is for your own domains. If your app lets **its users** connect theirs (`janedoe.com`
shows her profile), those come and go on their own, without commits. In the `app.yml` of the app that
serves them:

```yaml
customer_domains:
  from: my-api                     # the app that knows which domains exist (it can be the same one)
  path: /internal/custom-domains   # where it lists them
  token: CUSTOM_DOMAINS_TOKEN      # a variable of that app; andamio sends it as a Bearer token
```

Your app answers at that path, only if the token matches:

```json
{ "domains": [
  { "host": "janedoe.com" },
  { "host": "www.janedoe.com", "redirect": "janedoe.com" }
] }
```

The server asks every minute. A new domain gets in once its DNS points to your server (no `AAAA`
records, no Cloudflare proxy), and Traefik gets its certificate. When it leaves the list, it goes away.
If your app doesn't answer, or answers something odd, the existing ones keep working.

Ask your users for an `A` record to the server's IP for a root domain, and a `CNAME` to a name of yours
(for example `domains.yourdomain.com`) for subdomains. To see what it's doing:
`journalctl -u andamio-domains` on the server.
