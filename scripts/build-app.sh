#!/usr/bin/env bash
# Build en el servidor, sin GitHub Actions: lo que hace app-build.yml, pero aquí.
#
#   build-app.sh <app> <sha> < repo.bundle   recibe el código (git bundle) y arranca el build
#                                            en segundo plano; vuelve enseguida
#   build-app.sh --follow <app> [--full]     muestra el resumen del último build (con --full, el
#                                            log completo) y lo sigue si corre
#   build-app.sh --foreground <app> <sha> < repo.bundle   igual, pero espera a que termine
#                                            (lo usa autobuild.sh, el deploy al hacer push)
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
# Dos logs: build.log es el resumen (una línea por paso; si uno falla, lo que explica el fallo)
# y build-full.log tiene todo lo que escriben las herramientas (BuildKit, jest, Trivy, ...).
#
# Construye con un builder propio ("andamio", BuildKit en contenedor) con memoria y CPU
# limitadas, para que un build no le quite el servidor a las apps que ya corren. Su caché queda
# entre builds (el segundo build es de segundos si cambió poco). Límites en /etc/andamio/andamio.env:
#   ANDAMIO_BUILD_MEMORY=2560m   ANDAMIO_BUILD_CPUS=2   ANDAMIO_BUILD_CACHE=10gb
# Las imágenes quedan solo en el servidor (no en GHCR): deploy-app.sh no las baja, y rollback
# vuelve a la anterior mientras siga en el disco (deploy-app.sh guarda la actual y la anterior).
set -euo pipefail
# Siempre la misma umask: los permisos de los archivos del clon entran en la clave de caché de
# cada COPY. Por ssh es 002 (664) y en el servicio de autobuild 022 (644): el primer build por
# push no reusó ni el pnpm install del build a mano (2026-11-27).
umask 022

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

MODE=start FOREGROUND=0
case ${1:-} in
  --follow) MODE=follow; shift ;;
  --run) MODE=run; shift ;;
  --foreground) FOREGROUND=1; shift ;;
esac
APP=${1:?uso: build-app.sh <app> <sha> < repo.bundle | build-app.sh --follow <app> [--full]}
[[ $APP =~ ^[a-z0-9-]+$ ]] || die "$(L "App inválida" "Invalid app")"
DIR=$INFRA/apps/$APP
[ -f "$DIR/compose.yaml" ] || die "$(L "App desconocida: $APP" "Unknown app: $APP")"
WORK=${XDG_CACHE_HOME:-$HOME/.cache}/andamio-build/$APP
LOG=$WORK/build.log
FULL=$WORK/build-full.log
install -m 700 -d "$WORK"

# --follow: el resumen del último build (--full: el log completo); si sigue corriendo, hasta que
# termine. Sale con 0 solo si terminó bien (así `andamio app deploy --build` sabe cómo acabó).
#
# En una terminal, el paso en curso (la línea del resumen que aún no termina) lleva una animación
# y lo que lleva corriendo. No va en el archivo: el log, el journal y Telegram quedan limpios.
follow_live() {  # follow_live <archivo> <pid>
  local f=$1 pid=$2 shown=0 size spin=0 i=0 s frames=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)
  while :; do
    size=$(stat -c %s "$f" 2> /dev/null || echo 0)
    if [ "$size" -gt "$shown" ]; then
      [ "$spin" = 0 ] || printf '\e[K'   # borra la animación antes de lo nuevo
      tail -c +$(( shown + 1 )) "$f" | head -c $(( size - shown ))
      shown=$size spin=0
    fi
    kill -0 "$pid" 2> /dev/null || break
    if [ "$shown" -gt 0 ] && [ -n "$(tail -c 1 "$f")" ]; then
      s=$(( $(date +%s) - $(stat -c %Y "$f") ))   # el archivo cambió por última vez al empezar el paso
      if [ "$s" -ge 60 ]; then s="$(( s / 60 ))m $(printf '%02d' $(( s % 60 )))s"; else s="${s}s"; fi
      # \e7/\e8: guarda y vuelve a la posición del cursor, así la animación no queda en la línea.
      printf '\e7\e[2m%s %s\e[0m\e8' "${frames[i % 10]}" "$s"
      spin=1 i=$(( i + 1 ))
    fi
    sleep 0.2
  done
  [ "$spin" = 0 ] || printf '\e[K'
  size=$(stat -c %s "$f" 2> /dev/null || echo 0)
  [ "$size" -le "$shown" ] || tail -c +$(( shown + 1 )) "$f"
}
if [ "$MODE" = follow ]; then
  f=$LOG; [ "${2:-}" = --full ] && f=$FULL
  [ -f "$f" ] || die "$(L "$APP no tiene builds en el servidor" "$APP has no builds on the server")"
  pid=$(cat "$WORK/pid" 2> /dev/null || true)
  if [ -n "$pid" ] && kill -0 "$pid" 2> /dev/null && [ -t 1 ] && [ "$f" = "$LOG" ]; then
    follow_live "$f" "$pid"
  elif [ -n "$pid" ] && kill -0 "$pid" 2> /dev/null; then
    tail -n +1 -f --pid="$pid" "$f"
  else
    cat "$f"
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
  # --foreground (el timer de autobuild.sh): el build corre aquí mismo y el log sale también por
  # stdout (al journal). En segundo plano, systemd lo mataría al terminar el servicio.
  if [ "$FOREGROUND" = 1 ]; then
    echo $$ > "$WORK/pid"
    "$0" --run "$APP" "$SHA" < /dev/null 2>&1 | tee "$LOG"
    exit "${PIPESTATUS[0]}"
  fi
  setsid "$0" --run "$APP" "$SHA" > "$LOG" 2>&1 < /dev/null &
  echo $! > "$WORK/pid"
  echo "✓ $(L "Build de $APP (${SHA:0:7}) en curso en el servidor" "Build of $APP (${SHA:0:7}) running on the server")"
  exit 0
fi

# --- De aquí en adelante corre en segundo plano (--run): stdout es el resumen ($LOG). ---
SRC=$WORK/src
SECRETS=$WORK/secrets
STARTED=$SECONDS
LC_CTYPE=C.UTF-8   # ${#nombre} cuenta letras y no bytes: "Código" se alinea con "Tests"
: > "$FULL"; chmod 600 "$FULL"

dur() { if [ "$1" -ge 60 ]; then printf '%dm %02ds' $(( $1 / 60 )) $(( $1 % 60 )); else printf '%ss' "$1"; fi; }
# El avance, para el dashboard (scripts/build-report.py). Nunca frena ni hace fallar un build.
report() { timeout 10 "$INFRA/scripts/build-report.py" "$WORK/report.json" "$@" > /dev/null 2>&1 || true; }
# Un paso: su nombre sin salto de línea (quien sigue el log ve en qué va) y, al terminar, ✓ o ✗
# con lo que tardó. Lo que escriben las herramientas va a $FULL con q.
STEP='' STEP_T0=$SECONDS STEP_FROM=1
step() {
  STEP=$1 STEP_T0=$SECONDS STEP_FROM=$(( $(wc -l < "$FULL") + 1 ))
  printf '\n==> %s\n' "$1" >> "$FULL"
  local pad=$(( 26 - ${#1} )); [ "$pad" -ge 1 ] || pad=1
  printf '  %s%*s' "$1" "$pad" ''
  report step "$1" ${WAITING:+--wait}
}
ok() { printf '✓ %s\n' "${1:+$1 · }$(dur $(( SECONDS - STEP_T0 )))"; STEP=; report "done" "${1:-}"; }
q() { "$@" >> "$FULL" 2>&1; }
# La salida del paso en curso, sin colores ni el prefijo de BuildKit ("#23 151.9 ").
step_out() { tail -n +"$STEP_FROM" "$FULL" | sed -E 's/\x1b\[[0-9;]*m//g; s/^#[0-9]+ [0-9.]+ //'; }

# Lo que explica un fallo, según el paso (lo usa fail).
detail_tail() { step_out | grep -vE '^==> |^[[:space:]]*$' | tail -n 25; }
detail_build() {  # el extracto de BuildKit: el paso del Dockerfile que falló y sus últimas líneas
  local out n; out=$(step_out)
  n=$(grep -n '^ > \[' <<< "$out" | tail -n 1 | cut -d: -f1)
  if [ -n "$n" ]; then
    tail -n +"$n" <<< "$out" | sed -E 's/^[0-9]+\.[0-9]+ //' | grep -vE '^[[:space:]]*$|^-+$' | head -n 40
  else
    detail_tail
  fi
}
detail_tests() {  # errores de tipos, o el resumen de jest de los tests que fallaron
  local out; out=$(step_out | grep -v '\[Nest\]')
  if grep -qE 'error TS[0-9]+' <<< "$out"; then
    grep -E 'error TS[0-9]+' <<< "$out" | sort -u | head -n 30
  elif grep -q 'Summary of all failing tests' <<< "$out"; then
    sed -n '/Summary of all failing tests/,/^Tests: /p' <<< "$out" | sed 1d \
      | grep -vE '^[[:space:]]*$|^[[:space:]]*at .*(node_modules|node:internal)' | head -n 80
  else
    detail_build
  fi
}
detail_trivy() {  # la tabla, sin los mensajes INFO/WARN
  step_out | grep -vE '^==> |^[0-9]{4}-[0-9]{2}-[0-9]{2}T[^ ]+[[:space:]]+(INFO|WARN)|^[[:space:]]*$'
  echo "💡 $(L "Si vienen del gestor de paquetes de la imagen base (npm, pip, ...), quítalo de la etapa final del Dockerfile. Si vienen de tus dependencias, actualízalas." \
              "If they come from the base image's package manager (npm, pip, ...), remove it from the Dockerfile's final stage. If they come from your dependencies, update them.")"
}
ran_out_of_memory() { step_out | grep -qiE 'exit code: 137|signal: killed|^Killed$|heap out of memory|cannot allocate memory'; }

# El builder se apaga al terminar: prendido ocupa ~400 MB de RAM sin hacer nada. Su caché vive
# en un volumen y queda para el próximo build, que lo vuelve a prender solo.
cleanup() {
  rm -rf "$SRC" "$SECRETS" "$WORK/src.bundle"
  # El builder es de todas las apps: solo lo apaga quien tiene el turno (si no, cortaría otro build).
  if [ "$TURN" = 1 ]; then
    docker buildx stop "$BUILDER" > /dev/null 2>&1 || true
    TURN=0; exec 8>&-
  fi
}
# Un build a la vez en todo el servidor: comparten el builder y sus límites. Lanzar otro no falla:
# espera su turno. El candado se suelta solo si el proceso muere.
TURN=0
take_turn() {
  exec 8>> "${WORK%/*}/builder.lock"
  if ! flock -n 8; then
    local who; who=$(cat "${WORK%/*}/builder.app" 2> /dev/null || true)
    WAITING=1 step "$(L "En espera de ${who:-otra app}" "Waiting for ${who:-another app}")"
    flock -w 7200 8 || fail "$(L "otro build lleva más de 2 horas en el servidor" "another build has been running on the server for over 2 hours")"
    ok
  fi
  TURN=1
  echo "$APP" > "${WORK%/*}/builder.app"
}
notify() {
  [ -r /etc/andamio/telegram.env ] || return 0
  ( set -a; . /etc/andamio/telegram.env; set +a; echo "$1" | "$INFRA/scripts/telegram-send.sh" ) > /dev/null 2>&1 || true
}
fail() {  # fail <motivo> [función que explica el fallo, detail_tail si no se da]
  trap - ERR
  local why=$1 detail=${2:-detail_tail} d
  [ -z "$STEP" ] || printf '✗ %s\n' "$(dur $(( SECONDS - STEP_T0 )))"
  d=$("$detail" 2> /dev/null || true)
  if ran_out_of_memory; then
    d+=$'\n'"💡 $(L "Al build le faltó memoria: súbela con ANDAMIO_BUILD_MEMORY en /etc/andamio/andamio.env (hoy ${MEM:-2560m})." \
                    "The build ran out of memory: raise ANDAMIO_BUILD_MEMORY in /etc/andamio/andamio.env (now ${MEM:-2560m}).")"
  fi
  if [ -n "$d" ]; then echo; sed 's/^/    /' <<< "$d"; fi
  echo
  echo "❌ $why. $(L "Sigue corriendo la versión anterior." "The previous version keeps running.")"
  echo "   $(L "Log completo" "Full log"): andamio app build-log $APP --full"
  echo failed > "$WORK/status"
  head -n 25 <<< "$d" | report end failed "$why"
  local msg; msg="❌ $(L "Build de $APP (${SHA:0:7}) falló" "Build of $APP (${SHA:0:7}) failed")${STEP:+ (${STEP})}: $why. $(L "Sigue corriendo la versión anterior." "The previous version keeps running.")"
  [ -z "$d" ] || msg+=$'\n\n'$(head -n 25 <<< "$d")
  notify "$msg"
  cleanup; exit 1
}
trap 'fail "$(L "error inesperado en la línea $LINENO" "unexpected error at line $LINENO")"' ERR

echo "$APP @ ${SHA:0:7} · $(date -u '+%F %H:%M') UTC" | tee -a "$FULL"
echo
report start "$APP" "$SHA"
# El servidor tiene la configuración al día (app.yml, compose) antes de leerla.
q flock "$INFRA/.git/andamio-pull.lock" git -C "$INFRA" pull --ff-only --quiet origin main \
  || fail "$(L "no pude poner al día $INFRA" "couldn't update $INFRA")"

step "$(L "Código" "Code")"
rm -rf "$SRC"
q git clone -q "$WORK/src.bundle" "$SRC" || fail "$(L "no pude abrir el código recibido" "couldn't open the received code")"
q git -C "$SRC" -c advice.detachedHead=false checkout -q "$SHA" \
  || fail "$(L "el commit ${SHA:0:7} no está en lo que llegó" "commit ${SHA:0:7} isn't in what arrived")"
report title "$(git -C "$SRC" log -1 --format=%s "$SHA")"

# Qué construir: dir/context/migrate de app.yml (como en el workflow de la app) y, del workflow
# del repo, target y build_secrets (lo que app-build.yml recibe en with:).
read -r APPDIR CONTEXT MIGRATE TARGET BUILD_SECRETS < <(python3 - "$DIR/app.yml" "$SRC" "$APP" 2>> "$FULL" <<'PY'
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
HAS_TESTS=0
grep -qiE '^[[:space:]]*FROM[[:space:]].+[[:space:]]AS[[:space:]]+test[[:space:]]*$' "$DOCKERFILE" && HAS_TESTS=1
# Los pasos que vienen, con los mismos nombres de abajo: el dashboard los enseña de antemano.
PLAN=("$(L "Código" "Code")" "$(L "Secretos (gitleaks)" "Secrets (gitleaks)")")
[ "$HAS_TESTS" = 0 ] || PLAN+=("Tests")
PLAN+=("$(L "Imagen de la app" "App image")" "$(L "Vulnerabilidades (Trivy)" "Vulnerabilities (Trivy)")")
if [ "$MIGRATE" = image ] && [ -n "$MIGRATE_IMAGE" ]; then PLAN+=("$(L "Imagen de migraciones" "Migrations image")"); fi
report plan "${PLAN[@]}" "Deploy"
ok

step "$(L "Secretos (gitleaks)" "Secrets (gitleaks)")"
GL=${XDG_CACHE_HOME:-$HOME/.cache}/andamio-build/bin/gitleaks-$GITLEAKS_VERSION
if [ ! -x "$GL" ]; then
  install -d "$(dirname "$GL")"
  tmp=$(mktemp -d)
  f="gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz"
  q curl -fsSL -o "$tmp/$f" "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/$f" \
    || fail "$(L "no pude bajar gitleaks" "couldn't download gitleaks")"
  (cd "$tmp" && echo "$GITLEAKS_SHA256  $f" | sha256sum -c --quiet -) >> "$FULL" 2>&1 || fail "$(L "gitleaks no coincide con su hash" "gitleaks doesn't match its hash")"
  tar xzf "$tmp/$f" -C "$tmp" gitleaks && install -m 755 "$tmp/gitleaks" "$GL"
  rm -rf "$tmp"
fi
# Todo el historial (git, no solo los archivos), con los valores tapados (--redact).
(cd "$SRC" && q "$GL" git --no-banner --redact .) || fail "$(L "gitleaks encontró secretos en el código" "gitleaks found secrets in the code")"
ok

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
take_turn
want="$BUILDKIT_IMAGE $MEM $CPUS"
if [ "$(cat "${WORK%/*}/builder" 2> /dev/null)" != "$want" ] || ! docker buildx inspect "$BUILDER" > /dev/null 2>&1; then
  step "Builder ($MEM, $CPUS CPU)"
  docker buildx rm "$BUILDER" > /dev/null 2>&1 || true
  q docker buildx create --name "$BUILDER" --driver docker-container \
    --driver-opt "image=$BUILDKIT_IMAGE" --driver-opt "memory=$MEM" --driver-opt "memory-swap=$MEM" \
    --driver-opt "cpu-period=100000" --driver-opt "cpu-quota=$(( CPUS * 100000 ))" \
    || fail "$(L "no pude crear el builder" "couldn't create the builder")"
  echo "$want" > "${WORK%/*}/builder"
  ok
fi
# BUILD_DAY cambia una vez al día: un Dockerfile que lo declara (ARG BUILD_DAY) antes de su
# "apt-get upgrade" rehace esa capa cada día. Sin eso, la caché guarda el upgrade del primer
# build para siempre y Trivy frena por un parche que Debian ya publicó (2026-11-28: libzstd1).
build() { docker buildx build --builder "$BUILDER" --progress plain --build-arg "GIT_SHA=$SHA" \
            --build-arg "BUILD_DAY=$(date -u +%F)" \
            "${SECRET_FLAGS[@]}" -f "$DOCKERFILE" "$@" "$SRC/$CONTEXT"; }

if [ "$HAS_TESTS" = 1 ]; then
  step "Tests"
  q build --target test --output type=cacheonly || fail "$(L "los tests fallaron" "the tests failed")" detail_tests
  # "Tests:       2090 passed, 2090 total" de jest; sin esa línea, la etapa salió de la caché.
  t=$(step_out | grep -E '^Tests: ' | tail -n 1 || true)
  if [ -n "$t" ]; then
    ok "$(grep -oE '[0-9]+ passed' <<< "$t" | cut -d' ' -f1)/$(grep -oE '[0-9]+ total' <<< "$t" | cut -d' ' -f1)"
  else
    ok "$(L "sin cambios (caché)" "unchanged (cache)")"
  fi
fi

step "$(L "Imagen de la app" "App image")"
q build ${TARGET:+--target "$TARGET"} --load -t "$IMAGE" || fail "$(L "el build falló" "the build failed")" detail_build
ok

step "$(L "Vulnerabilidades (Trivy)" "Vulnerabilities (Trivy)")"
trivy() { docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$HOME/.cache/trivy:/root/.cache/trivy" \
            "$TRIVY_IMAGE" image --severity CRITICAL,HIGH --ignore-unfixed --scanners vuln --no-progress "$@"; }
if ! q trivy --exit-code 1 "$IMAGE"; then
  docker image rm "$IMAGE" > /dev/null 2>&1 || true
  fail "$(L "la imagen tiene vulnerabilidades CRITICAL/HIGH con arreglo" "the image has CRITICAL/HIGH vulnerabilities with a fix")" detail_trivy
fi
ok "$(L "nada que frene" "nothing blocking")"

if [ "$MIGRATE" = image ] && [ -n "$MIGRATE_IMAGE" ]; then
  step "$(L "Imagen de migraciones" "Migrations image")"
  q build --target migrate --load -t "$MIGRATE_IMAGE" || fail "$(L "el build de migraciones falló" "the migrations build failed")" detail_build
  q trivy --exit-code 0 "$MIGRATE_IMAGE" || true   # informativo, como en el pipeline
  ok
fi

# Que la caché no crezca para siempre (se quedan las capas más usadas). Antes de cleanup, que
# apaga el builder (la poda lo volvería a prender).
KEEP=$(conf ANDAMIO_BUILD_CACHE); KEEP=${KEEP:-10gb}
docker buildx prune --builder "$BUILDER" -f --max-used-space "$KEEP" > /dev/null 2>&1 \
  || docker buildx prune --builder "$BUILDER" -f --keep-storage "$KEEP" > /dev/null 2>&1 || true
cleanup

# deploy-app.sh avisa por Telegram (bien o mal) y deja la versión anterior si falla.
step "Deploy"
trap - ERR
if ANDAMIO_LOCAL_BUILD=1 q "$INFRA/scripts/deploy-app.sh" "$APP" "$SHA" "${SHA:0:7}"; then
  ok
  echo ok > "$WORK/status"
  report end success
  echo
  echo "✅ $APP ${SHA:0:7} $(L "en producción" "in production") · $(dur $(( SECONDS - STARTED )))"
else
  printf '✗ %s\n\n' "$(dur $(( SECONDS - STEP_T0 )))"
  why=$(step_out | grep -vE '^==> |^[[:space:]]*$|^[[:space:]]*(Container|Network|Volume) ' | tail -n 40 || true)
  sed 's/^/    /' <<< "$why"
  tail -n 25 <<< "$why" | report end failed "$(L "el deploy falló" "the deploy failed")"
  echo
  echo "   $(L "Log completo" "Full log"): andamio app build-log $APP --full"
  echo failed > "$WORK/status"; exit 1
fi
