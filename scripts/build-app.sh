#!/usr/bin/env bash
# Build en el servidor, sin GitHub Actions: lo que hace app-build.yml, pero aquí.
#
#   build-app.sh <app> <sha> < repo.bundle   recibe el código (git bundle) y arranca el build
#                                            en segundo plano; vuelve enseguida
#   build-app.sh --follow <app>              muestra el log del último build y lo sigue si corre
#
# Lo llama `andamio app deploy <app> --build` desde tu máquina, que solo manda el código: el build
# no necesita minutos de Actions ni tu PC prendida (si se corta la conexión, sigue).
#
# Los mismos controles que el pipeline, en el mismo orden:
#   gitleaks (todo el historial) → etapa "test" del Dockerfile → imagen (sin publicar) → Trivy
#   (CRITICAL/HIGH con arreglo = no se despliega) → imagen de migraciones → deploy-app.sh.
# Lo que no corre aquí: lint/typecheck/test de pnpm fuera de Docker (necesitan Node en el
# servidor); los tests que deban frenar un deploy van en la etapa "test" del Dockerfile.
#
# Construye con un builder propio ("andamio", BuildKit en contenedor) con memoria y CPU
# limitadas, para que un build no le quite el servidor a las apps que ya corren. Su caché queda
# entre builds (el segundo build es de segundos si cambió poco). Límites en /etc/andamio/andamio.env:
#   ANDAMIO_BUILD_MEMORY=2560m   ANDAMIO_BUILD_CPUS=2   ANDAMIO_BUILD_CACHE=10gb
# Las imágenes quedan solo en el servidor (no en GHCR): deploy-app.sh no las baja, y rollback
# vuelve a la anterior mientras siga en el disco (deploy-app.sh guarda la actual y la anterior).
set -euo pipefail

INFRA=/srv/andamio/infra
LNG=$(sed -n 's/^ANDAMIO_LANG=//p' /etc/andamio/andamio.env 2> /dev/null || true)
L() { if [ "${LNG:-en}" = es ]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }
conf() { sed -n "s/^$1=//p" /etc/andamio/andamio.env 2> /dev/null | tail -n 1; }
die() { echo "✗ $*" >&2; exit 1; }

# Las mismas versiones que .github/workflows/app-build.yml (tests/test_build_app.py lo revisa).
TRIVY_IMAGE=aquasec/trivy:0.74.0@sha256:62b1e65e8869bc4b4c6aa4fa2b21595256c7c2f6018a9d9ad61caf87187c1969
GITLEAKS_VERSION=8.30.1
GITLEAKS_SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
BUILDKIT_IMAGE=moby/buildkit:v0.26.2
BUILDER=andamio

MODE=start
case ${1:-} in
  --follow) MODE=follow; shift ;;
  --run) MODE=run; shift ;;
esac
APP=${1:?uso: build-app.sh <app> <sha> < repo.bundle | build-app.sh --follow <app>}
[[ $APP =~ ^[a-z0-9-]+$ ]] || die "$(L "App inválida" "Invalid app")"
DIR=$INFRA/apps/$APP
[ -f "$DIR/compose.yaml" ] || die "$(L "App desconocida: $APP" "Unknown app: $APP")"
WORK=${XDG_CACHE_HOME:-$HOME/.cache}/andamio-build/$APP
LOG=$WORK/build.log
install -m 700 -d "$WORK"

# --follow: el log del último build; si sigue corriendo, hasta que termine. Sale con 0 solo si
# terminó bien (así `andamio app deploy --build` sabe cómo acabó).
if [ "$MODE" = follow ]; then
  [ -f "$LOG" ] || die "$(L "$APP no tiene builds en el servidor" "$APP has no builds on the server")"
  pid=$(cat "$WORK/pid" 2> /dev/null || true)
  if [ -n "$pid" ] && kill -0 "$pid" 2> /dev/null; then
    tail -n +1 -f --pid="$pid" "$LOG"
  else
    cat "$LOG"
  fi
  [ "$(cat "$WORK/status" 2> /dev/null)" = ok ]
  exit
fi

SHA=${2:-}
[[ $SHA =~ ^[0-9a-f]{40}$ ]] || die "$(L "SHA inválido (40 hex)" "Invalid SHA (40 hex)")"

if [ "$MODE" = start ]; then
  if grep -qx 'stopped: true' "$DIR/app.yml" 2> /dev/null; then
    die "$(L "$APP está detenida: no la construyo. Para volver: andamio app start $APP" "$APP is stopped: not building it. To bring it back: andamio app start $APP")"
  fi
  # Un build por app a la vez: el candado lo hereda el proceso de fondo y dura lo que dure el build.
  exec 9> "$WORK/lock"
  flock -n 9 || die "$(L "Ya hay un build de $APP en curso. Míralo con: andamio app build-log $APP" \
                         "A build of $APP is already running. Watch it with: andamio app build-log $APP")"
  cat > "$WORK/src.bundle"
  # list-heads y no verify: verify necesita estar dentro de un repo (aquí no lo hay). Si llegó
  # cortado, no se puede leer; el clone de abajo revisa el resto.
  git bundle list-heads "$WORK/src.bundle" 2> /dev/null | grep -q . \
    || die "$(L "El código no llegó completo (bundle inválido): vuelve a intentarlo" "The code didn't arrive complete (invalid bundle): try again")"
  echo running > "$WORK/status"
  setsid "$0" --run "$APP" "$SHA" > "$LOG" 2>&1 < /dev/null &
  echo $! > "$WORK/pid"
  echo "✓ $(L "Build de $APP (${SHA:0:7}) en curso en el servidor" "Build of $APP (${SHA:0:7}) running on the server")"
  exit 0
fi

# --- De aquí en adelante corre en segundo plano (--run), con el log en $LOG. ---
SRC=$WORK/src
SECRETS=$WORK/secrets
STARTED=$SECONDS
step() { printf '\n==> [%ss] %s\n' "$(( SECONDS - STARTED ))" "$*"; }
# El builder se apaga al terminar: prendido ocupa ~400 MB de RAM sin hacer nada. Su caché vive
# en un volumen y queda para el próximo build, que lo vuelve a prender solo.
cleanup() { rm -rf "$SRC" "$SECRETS" "$WORK/src.bundle"; docker buildx stop "$BUILDER" > /dev/null 2>&1 || true; }
notify() {
  [ -r /etc/andamio/telegram.env ] || return 0
  ( set -a; . /etc/andamio/telegram.env; set +a; echo "$1" | "$INFRA/scripts/telegram-send.sh" ) > /dev/null 2>&1 || true
}
fail() {
  echo "❌ $1"
  echo failed > "$WORK/status"
  notify "❌ Build de $APP (${SHA:0:7}) en el servidor falló: $1. Sigue corriendo la versión anterior."
  cleanup; exit 1
}
trap 'fail "$(L "error inesperado en la línea $LINENO" "unexpected error at line $LINENO")"' ERR

echo "==> $APP @ ${SHA:0:7} $(L "en el servidor" "on the server") ($(date -u '+%F %T') UTC)"
# El servidor tiene la configuración al día (app.yml, compose) antes de leerla.
flock "$INFRA/.git/andamio-pull.lock" git -C "$INFRA" pull --ff-only --quiet origin main \
  || fail "$(L "no pude poner al día $INFRA" "couldn't update $INFRA")"

step "$(L "Código" "Code")"
rm -rf "$SRC"
git clone -q "$WORK/src.bundle" "$SRC" 2> /dev/null || fail "$(L "no pude abrir el código recibido" "couldn't open the received code")"
git -C "$SRC" -c advice.detachedHead=false checkout -q "$SHA" 2> /dev/null \
  || fail "$(L "el commit ${SHA:0:7} no está en lo que llegó" "commit ${SHA:0:7} isn't in what arrived")"

# Qué construir: dir/context/migrate de app.yml (como en el workflow de la app) y, del workflow
# del repo, target y build_secrets (lo que app-build.yml recibe en with:).
read -r APPDIR CONTEXT MIGRATE TARGET BUILD_SECRETS < <(python3 - "$DIR/app.yml" "$SRC" "$APP" <<'PY'
import glob, sys, yaml
app_yml, src, name = sys.argv[1:]
a = yaml.safe_load(open(app_yml)) or {}
target, secrets = "", ""
for f in sorted(glob.glob(f"{src}/.github/workflows/*.y*ml")):
    try:
        wf = yaml.safe_load(open(f)) or {}
    except yaml.YAMLError:
        continue
    for job in (wf.get("jobs") or {}).values():
        if "workflows/app-build.yml@" in str((job or {}).get("uses", "")):
            w = job.get("with") or {}
            if str(w.get("image", name)) == name:
                target, secrets = str(w.get("target") or ""), str(w.get("build_secrets") or "")
m = a.get("migrate")
print(a.get("dir") or ".", a.get("context") or a.get("dir") or ".",
      "image" if m is True else "no", target or "-", ",".join(secrets.split()) or "-")
PY
)
[ "$TARGET" = - ] && TARGET=""
[ "$BUILD_SECRETS" = - ] && BUILD_SECRETS=""
for v in "$APPDIR" "$CONTEXT"; do
  [[ $v =~ ^[A-Za-z0-9._/-]+$ && $v != *..* && $v != /* ]] || fail "$(L "carpeta inválida en app.yml: $v" "invalid folder in app.yml: $v")"
done
APPDIR=${APPDIR%/}; CONTEXT=${CONTEXT%/}
DOCKERFILE=$SRC/$APPDIR/Dockerfile
[ -f "$DOCKERFILE" ] || fail "$(L "no hay $APPDIR/Dockerfile en el repo" "there's no $APPDIR/Dockerfile in the repo")"

# Los nombres de imagen, los mismos del compose de la app (los que deploy-app.sh arranca).
IMAGES=$(cd "$DIR" && TAG=$SHA docker compose --profile migrate config --images 2> /dev/null) \
  || fail "$(L "no pude leer el compose de $APP" "couldn't read $APP's compose")"
IMAGE=$(grep -v -- '-migrate:' <<< "$IMAGES" | grep -m1 ":$SHA$" || true)
MIGRATE_IMAGE=$(grep -m1 -- "-migrate:$SHA$" <<< "$IMAGES" || true)
[ -n "$IMAGE" ] || fail "$(L "el compose de $APP no usa una imagen con TAG" "$APP's compose doesn't use an image with TAG")"

step "$(L "Secretos en el código (gitleaks, todo el historial)" "Secrets in the code (gitleaks, the whole history)")"
GL=${XDG_CACHE_HOME:-$HOME/.cache}/andamio-build/bin/gitleaks-$GITLEAKS_VERSION
if [ ! -x "$GL" ]; then
  install -d "$(dirname "$GL")"
  tmp=$(mktemp -d)
  f="gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz"
  curl -fsSL -o "$tmp/$f" "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/$f" \
    || fail "$(L "no pude bajar gitleaks" "couldn't download gitleaks")"
  (cd "$tmp" && echo "$GITLEAKS_SHA256  $f" | sha256sum -c --quiet -) || fail "$(L "gitleaks no coincide con su hash" "gitleaks doesn't match its hash")"
  tar xzf "$tmp/$f" -C "$tmp" gitleaks && install -m 755 "$tmp/gitleaks" "$GL"
  rm -rf "$tmp"
fi
(cd "$SRC" && "$GL" git --no-banner --redact .) || fail "$(L "gitleaks encontró secretos en el código (arriba)" "gitleaks found secrets in the code (above)")"

# Secretos de build: de los secretos de la app en el servidor (andamio app secret set), a
# archivos privados que BuildKit monta solo en el RUN que los pide.
SECRET_FLAGS=()
if [ -n "$BUILD_SECRETS" ]; then
  install -m 700 -d "$SECRETS"
  for n in ${BUILD_SECRETS//,/ }; do
    [[ $n =~ ^[A-Z][A-Z0-9_]*$ ]] || fail "$(L "nombre de secreto de build inválido: $n" "invalid build secret name: $n")"
    grep -q "^$n=" "$DIR/.env" || fail "$(L "falta el secreto de build $n en el servidor: andamio app secret set $APP $n" "build secret $n is missing on the server: andamio app secret set $APP $n")"
    grep "^$n=" "$DIR/.env" | tail -n 1 | cut -d= -f2- | tr -d '\n' > "$SECRETS/$n"
    chmod 600 "$SECRETS/$n"
    SECRET_FLAGS+=(--secret "id=$n,src=$SECRETS/$n")
  done
fi

# El builder: BuildKit en un contenedor con límites. Se crea la primera vez; si cambian los
# límites en andamio.env, se recrea (la caché vive en su volumen y se pierde: un build lento).
MEM=$(conf ANDAMIO_BUILD_MEMORY); MEM=${MEM:-2560m}
CPUS=$(conf ANDAMIO_BUILD_CPUS); CPUS=${CPUS:-2}
[[ $MEM =~ ^[0-9]+[mg]$ ]] || fail "ANDAMIO_BUILD_MEMORY $(L "inválido" "invalid"): $MEM"
[[ $CPUS =~ ^[1-9][0-9]*$ ]] || fail "ANDAMIO_BUILD_CPUS $(L "inválido" "invalid"): $CPUS"
want="$BUILDKIT_IMAGE $MEM $CPUS"
if [ "$(cat "${WORK%/*}/builder" 2> /dev/null)" != "$want" ] || ! docker buildx inspect "$BUILDER" > /dev/null 2>&1; then
  step "$(L "Builder (BuildKit, $MEM de memoria, $CPUS CPU)" "Builder (BuildKit, $MEM memory, $CPUS CPU)")"
  docker buildx rm "$BUILDER" > /dev/null 2>&1 || true
  docker buildx create --name "$BUILDER" --driver docker-container \
    --driver-opt "image=$BUILDKIT_IMAGE" --driver-opt "memory=$MEM" --driver-opt "memory-swap=$MEM" \
    --driver-opt "cpu-period=100000" --driver-opt "cpu-quota=$(( CPUS * 100000 ))" > /dev/null \
    || fail "$(L "no pude crear el builder" "couldn't create the builder")"
  echo "$want" > "${WORK%/*}/builder"
fi
build() { docker buildx build --builder "$BUILDER" --progress plain --build-arg "GIT_SHA=$SHA" \
            "${SECRET_FLAGS[@]}" -f "$DOCKERFILE" "$@" "$SRC/$CONTEXT"; }
oom_hint() {
  echo "💡 $(L "Si el log dice 'killed' o 'exit code: 137', al build le faltó memoria: súbela con ANDAMIO_BUILD_MEMORY en /etc/andamio/andamio.env (hoy $MEM)." \
              "If the log says 'killed' or 'exit code: 137', the build ran out of memory: raise ANDAMIO_BUILD_MEMORY in /etc/andamio/andamio.env (now $MEM).")"
}

if grep -qiE '^[[:space:]]*FROM[[:space:]].+[[:space:]]AS[[:space:]]+test[[:space:]]*$' "$DOCKERFILE"; then
  step "$(L "Etapa \"test\" del Dockerfile" "Dockerfile \"test\" stage")"
  build --target test --output type=cacheonly || { oom_hint; fail "$(L "los tests fallaron" "the tests failed")"; }
fi

step "$(L "Imagen de la app" "App image") (${IMAGE##*/})"
build ${TARGET:+--target "$TARGET"} --load -t "$IMAGE" || { oom_hint; fail "$(L "el build falló" "the build failed")"; }

step "$(L "Vulnerabilidades (Trivy)" "Vulnerabilities (Trivy)")"
trivy() { docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$HOME/.cache/trivy:/root/.cache/trivy" \
            "$TRIVY_IMAGE" image --severity CRITICAL,HIGH --ignore-unfixed --scanners vuln --no-progress "$@"; }
if ! trivy --exit-code 1 "$IMAGE"; then
  docker image rm "$IMAGE" > /dev/null 2>&1 || true
  echo "💡 $(L "Si vienen del gestor de paquetes de la imagen base (npm, pip, ...), quítalo de la etapa final del Dockerfile. Si vienen de tus dependencias, actualízalas." \
              "If they come from the base image's package manager (npm, pip, ...), remove it from the Dockerfile's final stage. If they come from your dependencies, update them.")"
  fail "$(L "la imagen tiene vulnerabilidades CRITICAL/HIGH con arreglo (tabla de arriba)" "the image has CRITICAL/HIGH vulnerabilities with a fix (table above)")"
fi

if [ "$MIGRATE" = image ] && [ -n "$MIGRATE_IMAGE" ]; then
  step "$(L "Imagen de migraciones" "Migrations image")"
  build --target migrate --load -t "$MIGRATE_IMAGE" || { oom_hint; fail "$(L "el build de migraciones falló" "the migrations build failed")"; }
  trivy --exit-code 0 "$MIGRATE_IMAGE" || true   # informativo, como en el pipeline
fi

# Que la caché no crezca para siempre (se quedan las capas más usadas). Antes de cleanup, que
# apaga el builder (la poda lo volvería a prender).
KEEP=$(conf ANDAMIO_BUILD_CACHE); KEEP=${KEEP:-10gb}
docker buildx prune --builder "$BUILDER" -f --max-used-space "$KEEP" > /dev/null 2>&1 \
  || docker buildx prune --builder "$BUILDER" -f --keep-storage "$KEEP" > /dev/null 2>&1 || true
cleanup

step "$(L "Deploy" "Deploy") ($(L "build listo en" "build done in") $(( SECONDS - STARTED ))s)"
trap - ERR
if ANDAMIO_LOCAL_BUILD=1 "$INFRA/scripts/deploy-app.sh" "$APP" "$SHA" "${SHA:0:7}"; then
  echo ok > "$WORK/status"
else
  echo failed > "$WORK/status"; exit 1
fi
