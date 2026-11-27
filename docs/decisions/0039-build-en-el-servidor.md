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
- Pendiente: el deploy automático al hacer push sin Actions (un webhook o un timer en el servidor,
  con una llave de solo lectura por repo).
