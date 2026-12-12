# 0039. Build en el servidor, sin GitHub Actions

- **Estado:** Aceptada
- **Fecha:** 2026-11-27

## Contexto
Cada deploy pasaba por GitHub Actions: los runners de GitHub (con minutos, que se acaban o se
pagan) o un runner propio (`tools/runner.sh`), que necesita la PC prendida durante todo el build.
Al migrar una app de Railway pasaron las dos cosas: la cuenta se quedó sin minutos y, con el
runner en WSL, cerrar la terminal cortó el deploy a mitad del push de la imagen, dos veces.
Coolify y Kamal compilan en el servidor; andamio no tenía esa opción.

## Decisión
- `andamio app deploy <app> --build [<commit>]`: tu máquina clona la rama de la app y manda un
  `git bundle` (todo el historial, para gitleaks) por SSH a `scripts/build-app.sh`, que arranca
  el build **en segundo plano** (`setsid`) y vuelve. La CLI sigue el log; si se corta, el build
  sigue (`andamio app build-log <app>` lo vuelve a mostrar).
- Los mismos controles que `app-build.yml` y en el mismo orden: gitleaks → etapa `test` del
  Dockerfile → imagen → Trivy (CRITICAL/HIGH con arreglo frena) → imagen de migraciones →
  `deploy-app.sh` (el mismo deploy sin caída). Las versiones de Trivy y gitleaks son las del
  pipeline; `tests/test_build_app.py` falla si se desalinean.
- Builder propio `andamio` (BuildKit en contenedor) con memoria y CPU limitadas
  (`ANDAMIO_BUILD_MEMORY`, `ANDAMIO_BUILD_CPUS` en `/etc/andamio/andamio.env`; 2560m y 2 por
  defecto): un build no le quita el servidor a las apps. Su caché queda en el servidor y se poda
  a `ANDAMIO_BUILD_CACHE` (10gb).
- La imagen no va a GHCR: `deploy-app.sh` con `ANDAMIO_LOCAL_BUILD=1` no la baja, solo revisa que
  esté. Secretos de build: los de la app en el servidor (`andamio app secret set`), con el mismo
  nombre que en `build_secrets`.
- Un build por app a la vez (`flock`), sin privilegios nuevos: lo corre el usuario de operación,
  que ya está en el grupo docker.

## Consecuencias
- Desplegar no necesita minutos de Actions ni la PC prendida (solo los segundos de subir el
  código). El deploy por push sigue igual por Actions: las dos formas conviven.
- No corren en el servidor el lint, typecheck y test de pnpm fuera de Docker (necesitarían Node en
  el host). Lo que deba frenar un deploy va en la etapa `test` del Dockerfile.
- `rollback` a una versión construida en el servidor funciona mientras su imagen siga en el disco
  (`deploy-app.sh` guarda la actual y la anterior).
- El build usa CPU y RAM del servidor de producción, dentro de sus límites. Si un build se queda
  sin memoria (`exit code: 137`), se suben los límites, no se quitan.

## Deploy al hacer push (`andamio app autobuild on <app>`)
- El servidor **sondea** y no recibe un webhook: `andamio-autobuild.timer` corre
  `scripts/autobuild.sh` un minuto después de que termina la vuelta anterior. Por cada app con
  `build: server` en su `app.yml` hace un `git ls-remote` de su rama (unos bytes). Así nada escucha
  desde internet y no hay un secreto de webhook que cuidar; el precio es hasta un minuto de espera.
- Cada app tiene su propia llave de **solo lectura** (`~/.ssh/id_ed25519_app_<app>`, deploy key
  `andamio-build-<app>` en su repo), generada en el servidor: la privada nunca sale de ahí. GitHub
  no deja usar la misma deploy key en dos repos.
- Solo construye si el commit toca la app, con las mismas reglas que el workflow de Actions: su
  carpeta, `watch:` y, si se construye desde la raíz, los manifiestos de la raíz
  (`tests/test_build_app.py` revisa que sean los mismos). Un force push o un historial desconocido
  construye: mejor un build de más que un deploy de menos.
- `on` apaga el workflow de Actions de la app (sigue en el repo): con los dos prendidos, cada push
  desplegaría dos veces. `off` lo deja todo como estaba: workflow prendido, llave fuera de GitHub y
  del servidor.
- El servicio es `oneshot`: systemd mata lo que quede al terminar, así que el timer corre el build
  en primer plano (`build-app.sh --foreground`) y una app espera a la otra.
- Un build que falla no se reintenta cada minuto (lo avisa Telegram): el próximo push, o
  `andamio app deploy <app> --build`.
