#!/usr/bin/env bash
# Migrate the legacy single-instance Postgres (db/postgres-0, NFS) to the
# CloudNativePG cluster db/postgres-ha. Read README.md first.
#
# Usage: migrate.sh <phase>
#   preflight  read-only checks of both servers and local disk space
#   backup-ha  save what postgres-ha holds now (safety net before restore)
#   dump       dump globals and every database from the legacy server
#   restore    restore into postgres-ha (DESTRUCTIVE to postgres-ha; needs gates)
#   verify     compare per-table row counts between legacy and postgres-ha
#
# Freeze (scale apps to 0) and repoint/thaw are manual steps, see README.md.

set -euo pipefail

NS=db
SRC_POD=postgres-0            # legacy single instance
SRC_USER=jac                  # legacy superuser (its POSTGRES_USER from postgres-secret)
DST_POD=postgres-ha-1         # CNPG primary (verify with: kubectl get cluster postgres-ha -n db)
DST_CONT=postgres
DST_USER=postgres             # CNPG superuser (local socket, peer/trust inside the pod)
CLUSTER=postgres-ha

DUMP_DIR=${DUMP_DIR:-$HOME/pg-migration/dumps}   # outside the repo on purpose: dumps hold data

# Every user database on the legacy server (templates excluded). `postgres` is the
# default database; it is restored in place because it cannot be dropped.
DBS=(
  appsmith authentik bazarr facilmap gatus gitea grafana guacamole hass immich
  knightcrawler nextcloud ntfy postgres prowlarr-log prowlarr-main radarr-log radarr-main
  sonarr-log sonarr-main vaultwarden zigbee
)

src() { kubectl exec -n "$NS" "$SRC_POD" -- "$@"; }
dst() { kubectl exec -i -n "$NS" "$DST_POD" -c "$DST_CONT" -- "$@"; }

log()  { printf '\n==> %s\n' "$*"; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# Table-row-count query, used on both servers so the output can be diffed.
COUNT_SQL="select table_schema || '.' || table_name, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text from information_schema.tables where table_type='BASE TABLE' and table_schema not in ('pg_catalog','information_schema') order by 1;"

preflight() {
  log "CNPG cluster"
  kubectl get cluster "$CLUSTER" -n "$NS" -o jsonpath='phase={.status.phase} ready={.status.readyInstances}/{.spec.instances} primary={.status.currentPrimary}{"\n"}'
  local phase
  phase=$(kubectl get cluster "$CLUSTER" -n "$NS" -o jsonpath='{.status.phase}')
  [[ "$phase" == "Cluster in healthy state" ]] || die "postgres-ha is not healthy ($phase)"

  log "Streaming replicas from the primary"
  dst psql -U "$DST_USER" -d postgres -tAc "select count(*) from pg_stat_replication where state='streaming';"

  log "Legacy server"
  src psql -U "$SRC_USER" -d postgres -tAc "select version();" | head -1

  log "Local disk for dumps"
  mkdir -p "$DUMP_DIR"
  chmod 700 "$DUMP_DIR"
  df -h "$DUMP_DIR"
  local avail_gb
  avail_gb=$(df -BG --output=avail "$DUMP_DIR" | tail -1 | tr -dc '0-9')
  (( avail_gb >= 12 )) || die "need at least 12 GB free in $DUMP_DIR, have ${avail_gb} GB"

  log "Preflight OK"
}

dump() {
  mkdir -p "$DUMP_DIR"
  chmod 700 "$DUMP_DIR"

  log "Dumping roles (globals) to $DUMP_DIR/globals.sql"
  src pg_dumpall -U "$SRC_USER" --globals-only > "$DUMP_DIR/globals.sql"
  chmod 600 "$DUMP_DIR/globals.sql"   # contains password hashes
  [[ -s "$DUMP_DIR/globals.sql" ]] || die "globals dump is empty"

  for db in "${DBS[@]}"; do
    log "Dumping $db"
    src pg_dump -U "$SRC_USER" -Fc -d "$db" > "$DUMP_DIR/$db.dump"
    [[ -s "$DUMP_DIR/$db.dump" ]] || die "dump of $db is empty"
    chmod 600 "$DUMP_DIR/$db.dump"
    ls -lh "$DUMP_DIR/$db.dump"
  done
  log "Dump finished. Files in $DUMP_DIR"
}

backup_ha() {
  # Safety net: save what postgres-ha holds now, before restore replaces it.
  local out="$DUMP_DIR/ha-partial"
  mkdir -p "$out"
  chmod 700 "$out"
  local dbs
  dbs=$(dst psql -U "$DST_USER" -d postgres -tAc "select datname from pg_database where not datistemplate and datname not in ('postgres','app');")
  dst pg_dumpall -U "$DST_USER" --globals-only > "$out/globals.sql"
  for db in $dbs; do
    log "Saving current postgres-ha copy of $db"
    dst pg_dump -U "$DST_USER" -Fc -d "$db" > "$out/$db.dump"
    [[ -s "$out/$db.dump" ]] || die "backup of postgres-ha $db is empty"
    chmod 600 "$out/$db.dump"
  done
  chmod 600 "$out/globals.sql"
  log "Saved postgres-ha state to $out"
}

restore() {
  # Gates: the apps must be scaled to 0, and the partial data already in
  # postgres-ha is replaced by the legacy copy.
  [[ "${CONFIRM_FROZEN:-}" == "yes" ]] || die "set CONFIRM_FROZEN=yes once all apps using the DBs are scaled to 0"
  [[ "${CONFIRM_REPLACE_HA:-}" == "yes" ]] || die "set CONFIRM_REPLACE_HA=yes to drop the existing partial data in postgres-ha"
  [[ -s "$DUMP_DIR/globals.sql" ]] || die "run 'dump' first"
  [[ -s "$DUMP_DIR/ha-partial/globals.sql" ]] || die "run 'backup-ha' first"

  log "Restoring roles (errors for roles that already exist are expected)"
  dst psql -U "$DST_USER" -d postgres < "$DUMP_DIR/globals.sql" || true

  local done_file="$DUMP_DIR/restored.txt"
  touch "$done_file"
  for db in "${DBS[@]}"; do
    # ONLY_DBS="a b c" restricts the run, e.g. to resume after an interruption.
    if [[ -n "${ONLY_DBS:-}" && " $ONLY_DBS " != *" $db "* ]]; then continue; fi
    [[ -s "$DUMP_DIR/$db.dump" ]] || die "missing dump $DUMP_DIR/$db.dump"

    local owner active
    owner=$(src psql -U "$SRC_USER" -d postgres -tAc "select pg_get_userbyid(datdba) from pg_database where datname='$db';")
    [[ -n "$owner" ]] || die "could not read owner of $db on legacy"

    active=$(dst psql -U "$DST_USER" -d postgres -tAc "select count(*) from pg_stat_activity where datname='$db' and backend_type='client backend' and pid<>pg_backend_pid();")
    [[ "$active" == "0" ]] || die "$active client connections still open to $db on postgres-ha; freeze the apps first"

    log "Restoring $db (owner $owner)"
    # Piping the dump into kubectl exec's stdin hangs, so copy the file into the
    # pod first (/controller has room; the container's /tmp is read-only).
    dst sh -c 'cat > /controller/restore.dump' < "$DUMP_DIR/$db.dump"
    if [[ "$db" == "postgres" ]]; then
      # The default database can't be dropped; replace its objects in place.
      # Its dump needs the pgvecto.rs `vectors` extension (leftover from the old
      # Immich setup), which the CNPG image doesn't ship. Skip only those three
      # entries: the schema, the extension and its comment. Nothing else refers to them.
      dst sh -c 'pg_restore -l /controller/restore.dump | grep -v -E "(SCHEMA - vectors|EXTENSION - vectors|COMMENT - EXTENSION vectors)" > /controller/restore.list'
      dst pg_restore -U "$DST_USER" -d postgres --clean --if-exists --exit-on-error -L /controller/restore.list /controller/restore.dump
    else
      dst psql -U "$DST_USER" -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE);"
      dst psql -U "$DST_USER" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$db\" OWNER \"$owner\";"
      dst pg_restore -U "$DST_USER" -d "$db" --exit-on-error /controller/restore.dump
    fi
    dst rm -f /controller/restore.dump
    echo "$db" >> "$done_file"
    log "Restored $db"
  done
  log "Restore finished. Run: $0 verify"
}

# Roles, role memberships and database metadata. Password hashes are compared
# as md5 digests so the secrets never appear in the output.
ROLES_SQL="select rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, rolbypassrls, rolconnlimit, coalesce(rolvaliduntil::text,''), md5(coalesce(rolpassword,'')) from pg_authid where rolname !~ '^pg_' and rolname not like 'cnpg_%' and rolname <> 'streaming_replica' order by 1;"
MEMBERS_SQL="select m.rolname, r.rolname from pg_auth_members am join pg_roles m on m.oid=am.member join pg_roles r on r.oid=am.roleid where m.rolname !~ '^pg_' and m.rolname not like 'cnpg_%' order by 1,2;"
DBMETA_SQL="select datname, pg_get_userbyid(datdba), pg_encoding_to_char(encoding), datcollate, datctype from pg_database where not datistemplate and datname not in ('app') order by 1;"

verify_meta() {
  local out="$DUMP_DIR/verify"
  mkdir -p "$out"
  src psql -U "$SRC_USER" -d postgres -tAc "$ROLES_SQL" > "$out/roles.src"
  dst psql -U "$DST_USER" -d postgres -tAc "$ROLES_SQL" > "$out/roles.dst"
  src psql -U "$SRC_USER" -d postgres -tAc "$MEMBERS_SQL" > "$out/members.src"
  dst psql -U "$DST_USER" -d postgres -tAc "$MEMBERS_SQL" > "$out/members.dst"
  src psql -U "$SRC_USER" -d postgres -tAc "$DBMETA_SQL" > "$out/dbmeta.src"
  dst psql -U "$DST_USER" -d postgres -tAc "$DBMETA_SQL" > "$out/dbmeta.dst"
  local what ok=0
  for what in roles members dbmeta; do
    if diff -q "$out/$what.src" "$out/$what.dst" >/dev/null; then
      printf 'OK    %-16s (%s lines)\n' "$what" "$(wc -l < "$out/$what.src")"
    else
      printf 'DIFF  %s\n' "$what"
      diff "$out/$what.src" "$out/$what.dst" | head -40 || true
      ok=1
    fi
  done
  return $ok
}

verify() {
  mkdir -p "$DUMP_DIR/verify"
  local failed=0
  log "Roles, memberships and database owners"
  verify_meta || failed=1
  log "Per-table row counts"
  local restored_file="$DUMP_DIR/restored.txt"
  touch "$restored_file"
  for db in "${DBS[@]}"; do
    src psql -U "$SRC_USER" -d "$db" -tAc "$COUNT_SQL" > "$DUMP_DIR/verify/$db.src"
    dst psql -U "$DST_USER" -d "$db" -tAc "$COUNT_SQL" > "$DUMP_DIR/verify/$db.dst"
    local tag="restored"
    grep -qx "$db" "$restored_file" || tag="NOT RESTORED"
    if diff -q "$DUMP_DIR/verify/$db.src" "$DUMP_DIR/verify/$db.dst" >/dev/null; then
      printf 'OK    %-16s %-13s %s tables\n' "$db" "$tag" "$(wc -l < "$DUMP_DIR/verify/$db.src")"
    else
      printf 'DIFF  %-16s %s\n' "$db" "$tag"
      diff "$DUMP_DIR/verify/$db.src" "$DUMP_DIR/verify/$db.dst" | head -20 || true
      failed=1
    fi
  done
  (( failed == 0 )) || die "row counts differ for at least one database; do not repoint apps"
  log "All row counts match"
}

case "${1:-}" in
  preflight) preflight ;;
  backup-ha) backup_ha ;;
  dump)      dump ;;
  restore)   restore ;;
  verify)    verify ;;
  *) echo "usage: $0 {preflight|backup-ha|dump|restore|verify}" >&2; exit 2 ;;
esac
