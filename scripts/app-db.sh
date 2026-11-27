#!/usr/bin/env bash
# La base PostgreSQL de una app: traerla de otro lado y el baseline de Prisma.
#
#   app-db.sh <app> import [--replace]   la URL de la base de origen por stdin (una línea)
#   app-db.sh <app> baseline             "nombre checksum" por línea, por stdin
#
# import: pg_dump de la base de origen (Railway, Render, Supabase, otro servidor) y pg_restore en
#   la de la app, como su propio rol (las tablas quedan suyas). Después cuenta las filas de cada
#   tabla en las dos y muestra las que no coinciden. Si la base de la app ya tiene tablas, no la
#   toca sin --replace; con --replace guarda antes una copia en /srv/andamio/archive (entra al
#   backup) y reemplaza. La URL nunca va en la línea de comandos (no se ve en ps ni en el historial).
# baseline: crea _prisma_migrations y marca como aplicadas las migraciones recibidas, para una
#   base que ya tiene el esquema (importada, o creada con prisma db push). Lo mismo que
#   "prisma migrate resolve --applied" por cada una, sin necesitar el CLI de Prisma en la imagen.
#   Si la tabla ya tiene migraciones, no hace nada.
#
# Lo llaman `andamio app db import` y `andamio app migrate-baseline` desde tu máquina, por SSH.
# Lo corre el usuario de andamio (grupo docker). No necesita sudo.
set -euo pipefail

LNG=$(sed -n 's/^ANDAMIO_LANG=//p' /etc/andamio/andamio.env 2> /dev/null || true)
L() { if [ "${LNG:-en}" = es ]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }
die() { echo "✗ $*" >&2; exit 1; }
PG_IMAGE=postgres:18.6-alpine

APP=${1:?uso: app-db.sh <app> import [--replace] | baseline}
MODE=${2:-}
[[ $APP =~ ^[a-z][a-z0-9-]{1,28}[a-z0-9]$ ]] || die "$(L "App inválida: $APP" "Invalid app: $APP")"
DIR=/srv/andamio/infra/apps/$APP
[ -f "$DIR/compose.yaml" ] || die "$(L "App desconocida: $APP" "Unknown app: $APP")"
DST=$(grep '^DATABASE_URL=' "$DIR/.env" 2> /dev/null | cut -d= -f2- || true)
[ -n "$DST" ] || die "$(L "$APP no tiene base de datos (db: true en su app.yml)" "$APP has no database (db: true in its app.yml)")"
export DST
# psql como el rol de la app, en la red interna (la URL va por variable de entorno, no en argv).
dst_psql() { docker run --rm -i --network data -e DST "$PG_IMAGE" sh -c 'psql -X -q -v ON_ERROR_STOP=1 "$DST" "$@"' psql "$@"; }

# Filas por tabla (exactas), "esquema.tabla filas" ordenado. Para comparar origen y destino.
count_sql="SELECT format('SELECT %L || '' '' || count(*) FROM %I.%I;',n.nspname || '.' || c.relname, n.nspname, c.relname)
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
             AND n.nspname NOT LIKE 'pg_toast%' AND NOT c.relispartition ORDER BY 1"

case $MODE in
  import)
    REPLACE=${3:-}
    [ -z "$REPLACE" ] || [ "$REPLACE" = --replace ] || die "$(L "Opción desconocida: $REPLACE" "Unknown option: $REPLACE")"
    IFS= read -r SRC || true
    [[ $SRC =~ ^postgres(ql)?://[^[:space:]]+$ ]] || die "$(L "URL de origen inválida (postgresql://usuario:clave@host:puerto/base)" "Invalid source URL (postgresql://user:password@host:port/db)")"
    export SRC
    # El origen, por internet: un contenedor en la red por defecto (la red data es interna).
    src_psql() { docker run --rm -i -e SRC "$PG_IMAGE" sh -c 'psql -X -q -v ON_ERROR_STOP=1 "$SRC" "$@"' psql "$@"; }

    echo "==> $(L "Origen" "Source")"
    src_psql -At -c "SELECT current_database() || ' · ' || split_part(version(), ' ', 2) || ' · ' || pg_size_pretty(pg_database_size(current_database()))" < /dev/null \
      || die "$(L "No pude conectar al origen (¿la URL es la pública? ¿acepta conexiones de afuera?)" "Couldn't connect to the source (is it the public URL? does it accept outside connections?)")"
    srcmajor=$(( $(src_psql -At -c "SHOW server_version_num" < /dev/null) / 10000 ))
    [ "$srcmajor" -le 18 ] || die "$(L "El origen es PostgreSQL $srcmajor: más nuevo que el del servidor (18). pg_dump 18 no lo lee." "The source is PostgreSQL $srcmajor: newer than the server's (18). pg_dump 18 can't read it.")"

    tables=$(dst_psql -At -c "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')" < /dev/null)
    clean=()
    if [ "$tables" != 0 ]; then
      [ "$REPLACE" = --replace ] || die "$(L "La base de $APP ya tiene $tables tablas: no la toco. Para reemplazarla (guardo antes una copia): andamio app db import $APP --replace" \
                                             "$APP's database already has $tables tables: not touching it. To replace it (a copy is saved first): andamio app db import $APP --replace")"
      ARCHIVE=/srv/andamio/archive
      [ -w "$ARCHIVE" ] || ARCHIVE=$HOME
      keep=$ARCHIVE/$APP-db-$(date +%Y%m%d-%H%M%S)-antes-de-import.dump
      echo "==> $(L "Copia de la base actual" "Copy of the current database"): $keep"
      docker run --rm --network data -e DST "$PG_IMAGE" sh -c 'pg_dump --format=custom "$DST"' > "$keep" \
        || { rm -f "$keep"; die "$(L "No pude copiar la base actual: no la reemplazo" "Couldn't copy the current database: not replacing it")"; }
      clean=(--clean --if-exists)
    fi

    echo "==> $(L "Copiando (pg_dump | pg_restore)" "Copying (pg_dump | pg_restore)")"
    set +e
    docker run --rm -e SRC "$PG_IMAGE" sh -c 'pg_dump --format=custom --no-owner --no-acl "$SRC"' \
      | docker run --rm -i --network data -e DST "$PG_IMAGE" sh -c 'pg_restore --no-owner --no-acl "$@" -d "$DST"' pg_restore "${clean[@]}"
    rc=("${PIPESTATUS[@]}")
    set -e
    [ "${rc[0]}" = 0 ] || die "$(L "pg_dump falló (arriba): la base de $APP puede haber quedado a medias" "pg_dump failed (above): $APP's database may be half-copied")"
    [ "${rc[1]}" = 0 ] || echo "⚠ $(L "pg_restore terminó con avisos (arriba). Lo típico: extensiones o permisos del origen que aquí no aplican. Revisa la comparación de abajo." \
                                    "pg_restore finished with warnings (above). Typically: source extensions or permissions that don't apply here. Check the comparison below.")"

    echo "==> $(L "Comparando filas por tabla" "Comparing rows per table")"
    a=$(src_psql -At -c "$count_sql" < /dev/null | src_psql -At | sort)
    b=$(dst_psql -At -c "$count_sql" < /dev/null | dst_psql -At | sort)
    diffs=$(diff <(echo "$a") <(echo "$b") || true)
    if [ -z "$diffs" ]; then
      echo "✓ $(L "IGUALES" "IDENTICAL"): $(grep -c . <<< "$a") $(L "tablas" "tables"), $(awk '{s += $2} END {print s + 0}' <<< "$a") $(L "filas" "rows")"
    else
      L "✗ Distintas (< origen, > $APP):" "✗ Different (< source, > $APP):"; echo
      grep -E '^[<>]' <<< "$diffs"
      L "  Si el origen sigue recibiendo escrituras, es normal: vuelve a importar al cortar." \
        "  If the source is still being written to, that's expected: import again at cutover."; echo
      exit 1
    fi
    ;;

  baseline)
    have=$(dst_psql -At -c "SELECT CASE WHEN to_regclass('public._prisma_migrations') IS NULL THEN -1 ELSE (SELECT count(*) FROM _prisma_migrations) END" < /dev/null)
    [ "$have" -le 0 ] || die "$(L "$APP ya tiene $have migraciones en _prisma_migrations: no hace falta el baseline" "$APP already has $have migrations in _prisma_migrations: no baseline needed")"
    values="" n=0
    while read -r name sum; do
      [ -n "$name" ] || continue
      [[ $name =~ ^[A-Za-z0-9_.-]{1,200}$ && $sum =~ ^[0-9a-f]{64}$ ]] || die "$(L "Migración inválida: $name" "Invalid migration: $name")"
      values+="${values:+,}(gen_random_uuid()::text, '$sum', now(), '$name', now(), 1)"
      n=$(( n + 1 ))
    done
    [ -n "$values" ] || die "$(L "No llegó ninguna migración" "No migrations received")"
    # El mismo esquema de tabla que crea Prisma.
    dst_psql <<SQL
CREATE TABLE IF NOT EXISTS "_prisma_migrations" (
  "id"                  VARCHAR(36) PRIMARY KEY NOT NULL,
  "checksum"            VARCHAR(64) NOT NULL,
  "finished_at"         TIMESTAMPTZ,
  "migration_name"      VARCHAR(255) NOT NULL,
  "logs"                TEXT,
  "rolled_back_at"      TIMESTAMPTZ,
  "started_at"          TIMESTAMPTZ NOT NULL DEFAULT now(),
  "applied_steps_count" INTEGER NOT NULL DEFAULT 0
);
INSERT INTO "_prisma_migrations" (id, checksum, finished_at, migration_name, started_at, applied_steps_count)
VALUES $values;
SQL
    echo "✓ $(L "Baseline listo: $n migraciones marcadas como aplicadas. Ya puedes poner migrate en app.yml." "Baseline done: $n migrations marked as applied. You can now set migrate in app.yml.")"
    ;;

  *) die "$(L "uso: app-db.sh <app> import [--replace] | baseline" "usage: app-db.sh <app> import [--replace] | baseline")" ;;
esac
