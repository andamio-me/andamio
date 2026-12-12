#!/usr/bin/env bash
# Deploy al hacer push, sin GitHub Actions. Lo corre andamio-autobuild.timer cada minuto.
#
# Para cada app con "build: server" en su app.yml (lo pone `andamio app autobuild on <app>`):
#  1. Pregunta a la forja por el último commit de su rama (git ls-remote: unos bytes, sin clonar),
#     con una llave de SOLO LECTURA propia de esa app (~/.ssh/id_ed25519_app_<app>), generada aquí.
#  2. Si hay uno nuevo, lo baja a un espejo local (solo lo que cambió) y mira si toca la app: su
#     carpeta (dir), lo de watch: y, si se construye desde la raíz, los manifiestos de la raíz. Las
#     mismas reglas que el workflow de Actions.
#  3. Si la toca, lo construye y lo despliega con build-app.sh (gitleaks, test, Trivy, deploy sin
#     caída). Si no, lo anota como visto y sigue.
#
# Sondear y no recibir un webhook: nada escucha desde internet y no hay un secreto más que cuidar.
# El precio es hasta un minuto de espera. Un build por vez: el próximo minuto sigue con el resto.
# Un build que falla no se reintenta solo (se avisa por Telegram): el próximo push, o
# `andamio app deploy <app> --build`.
set -euo pipefail

INFRA=/srv/andamio/infra
BASE=${XDG_CACHE_HOME:-$HOME/.cache}/andamio-build
ROOT_FILES="package.json pnpm-lock.yaml package-lock.json yarn.lock pnpm-workspace.yaml .nvmrc .node-version go.work"

# ¿Alguno de estos archivos (uno por línea) toca la app?
touches() {  # touches <dir> <context> <watch...> < archivos
  local dir=${1%/} context=${2%/} file w; shift 2
  [ -z "$dir" ] || [ "$dir" = . ] && return 0   # la app es todo el repo
  while IFS= read -r file; do
    [[ $file == "$dir"/* ]] && return 0
    for w in "$@"; do
      w=${w%/}
      [[ $file == "$w" || $file == "$w"/* ]] && return 0
    done
    if [ "$context" = . ]; then
      for w in $ROOT_FILES; do [ "$file" = "$w" ] && return 0; done
    fi
  done
  return 1
}

check() {  # check <app>
  local app=$1 f=$INFRA/apps/$1/app.yml
  local work=$BASE/$app key=$HOME/.ssh/id_ed25519_app_$app
  grep -qx 'stopped: true' "$f" && return 0
  [ -f "$key" ] && [ -s "$work/remote" ] || { echo "! $app: build: server sin llave; andamio app autobuild on $app"; return 0; }
  local url br dir context watch head seen mirror
  url=$(cat "$work/remote")
  read -r br dir context watch < <(python3 - "$f" <<'PY'
import sys, yaml
a = yaml.safe_load(open(sys.argv[1])) or {}
print(a.get("branch") or "main", a.get("dir") or ".", a.get("context") or a.get("dir") or ".",
      " ".join(str(w) for w in a.get("watch") or []))
PY
)
  [[ $br =~ ^[A-Za-z0-9._/-]+$ && $br != *..* ]] || { echo "! $app: rama inválida: $br"; return 1; }
  # La llave de la app SOLO para hablar con su repo (ls-remote y fetch), nunca exportada: el
  # build-app.sh de abajo actualiza /srv/andamio/infra con la llave del servidor, y con esta
  # GitHub responde "Repository not found" (2026-11-27: así falló el primer build por push).
  local ssh_app="ssh -i $key -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15"
  head=$(GIT_SSH_COMMAND=$ssh_app timeout 60 git ls-remote "$url" "refs/heads/$br" | cut -f1)
  [[ $head =~ ^[0-9a-f]{40}$ ]] || { echo "! $app: no pude leer la rama $br de $url"; return 1; }
  seen=$(cat "$work/seen" 2> /dev/null || sed -n 's/^TAG=//p' "$INFRA/apps/$app/.env" 2> /dev/null || true)
  [ "$head" = "$seen" ] && return 0
  # Un build de esta app en curso (este u otro, a mano): se ve el próximo minuto.
  if [ -e "$work/lock" ] && ! flock -n "$work/lock" true; then return 0; fi

  mirror=$work/mirror.git
  [ -d "$mirror" ] || git init -q --bare "$mirror"
  GIT_SSH_COMMAND=$ssh_app timeout 600 git -C "$mirror" fetch -q "$url" "+refs/heads/$br:refs/heads/$br" \
    || { echo "! $app: no pude bajar $br"; return 1; }

  # Qué cambió desde lo último visto. Si eso ya no está en la rama (force push) o no se sabe, se
  # construye: mejor un build de más que un deploy de menos.
  if [[ $seen =~ ^[0-9a-f]{40}$ ]] && git -C "$mirror" merge-base --is-ancestor "$seen" "$head" 2> /dev/null; then
    # La lista completa primero, y no "git diff | touches": touches contesta sin leerla toda, git
    # muere por SIGPIPE y con pipefail el "sí" se lee como "no" (2026-12-12: un push sin desplegar).
    local changed
    changed=$(git -C "$mirror" diff --name-only "$seen" "$head") \
      || { echo "! $app: no pude comparar ${seen:0:7} con ${head:0:7}"; return 1; }
    # shellcheck disable=SC2086   # watch: varias rutas a propósito
    if ! touches "$dir" "$context" $watch <<< "$changed"; then
      echo "$app: ${head:0:7} no toca la app (${dir}): no despliego"
      echo "$head" > "$work/seen"
      return 0
    fi
  fi

  echo "$app: ${seen:0:7} → ${head:0:7} «$(git -C "$mirror" log -1 --format=%s "$head" | cut -c1-80)»: build en el servidor"
  # Visto antes de construir: si falla, no se reintenta cada minuto (avisa build-app.sh).
  echo "$head" > "$work/seen"
  git -C "$mirror" bundle create - "$br" 2> /dev/null \
    | "$INFRA/scripts/build-app.sh" --foreground "$app" "$head" || echo "✗ $app: el build o el deploy de ${head:0:7} falló"
}

for f in "$INFRA"/apps/*/app.yml; do
  [ -f "$f" ] && grep -qx 'build: server' "$f" || continue
  app=$(basename "$(dirname "$f")")
  [[ $app =~ ^[a-z0-9-]+$ ]] || continue
  ( check "$app" ) || true
done
