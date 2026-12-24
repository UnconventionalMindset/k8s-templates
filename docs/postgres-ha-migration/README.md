# Migrating Postgres to the CNPG cluster (`postgres-ha`)

From the legacy single instance `db/postgres-0` (NFS, `postgres-pvc`) to the
CloudNativePG cluster `db/postgres-ha` (3 instances, Longhorn, PG 16 with VectorChord).

`migrate.sh` does the dump, restore and verify steps. Freezing the apps and
repointing them are manual, because the apps are defined in git manifests and
you should check each change.

## Status before starting

- `postgres-ha` is healthy: 3/3 ready, `postgres-ha-1` primary, two streaming replicas.
- `postgres-ha` already contains a **partial copy** of the app databases, smaller than
  the legacy ones (authentik 727 MB vs 5.1 GB, hass 643 MB vs 1.5 GB, immich 1.5 GB vs
  1.7 GB). Its origin is unknown. The `restore` phase replaces it, so confirm that
  first.
- The legacy server is live, and the apps are writing to it now.

## Open decisions

1. **Partial data in `postgres-ha`:** replace it (the plan assumes yes), or keep it
   and tell me why.
2. **The `postgres` database on the legacy server** (owner `jac`, about 8 MB; this is
   one database inside the server, not the server itself): not migrated by default.
   Check what's in it, then add it to `DBS` in `migrate.sh` if it matters.
3. **Connections from node IPs:** bazarr and radarr connect from `192.168.31.191` and
   `.192`, which are node addresses. They probably arrive through the NodePort (30432)
   or the `pg` LoadBalancer (`192.168.31.229`). Check which path each app uses before
   repointing.

## Steps

Set `DUMP_DIR` to a local disk with at least 12 GB free. The default is
`~/pg-migration/dumps`. The dumps contain the data and password hashes, so the script
keeps them outside the repo and sets file permissions to 600.

1. **Preflight** (read-only):
   ```bash
   docs/postgres-ha-migration/migrate.sh preflight
   ```
2. **Dump** (read-only on the legacy server):
   ```bash
   docs/postgres-ha-migration/migrate.sh dump
   ```
   You can run it now, while the apps are still up, to measure how long it takes.
   The data is only consistent for the final cutover if you run it again after the
   freeze (step 4).
3. **Freeze:** scale every app that uses these databases to 0. Look them up with
   `kubectl get deploy -A`. From the current connections, that includes authentik
   (server and worker), bazarr, gatus, grafana, hass, immich, ntfy, prowlarr, radarr,
   sonarr and vaultwarden. Also check appsmith, facilmap, gitea, guacamole, nextcloud,
   knightcrawler and zigbee. Record the replica counts so they can be restored.
4. **Dump again** (step 2), now that nothing is writing.
5. **Restore** (destructive to `postgres-ha`):
   ```bash
   CONFIRM_FROZEN=yes CONFIRM_REPLACE_HA=yes docs/postgres-ha-migration/migrate.sh restore
   ```
   The script refuses to drop a database that still has client connections.
6. **Verify:** compares per-table row counts between the two servers:
   ```bash
   docs/postgres-ha-migration/migrate.sh verify
   ```
   Do not repoint anything until every database reports `OK`.
7. **Repoint** the apps to `postgres-ha-rw.db.svc.cluster.local` (port 5432). Find the
   references with:
   ```bash
   grep -rn "postgres.db.svc\|192.168.31.229\|30432\|postgres-secret" apps --include='*.yaml'
   ```
   Commit the manifest changes, let Argo or Flux sync them, or apply them, then
   scale the apps back up.
8. **Thaw:** restore the replica counts recorded in step 3.
9. **Keep the legacy `postgres-0` for a few days** as a rollback. Only remove it, along
   with the NFS PV and PVC, after the apps have run cleanly on `postgres-ha`.
10. **Set up backups on `postgres-ha`** before calling the migration done. The cluster
    has none yet, so this is a required step.

## Rollback

Until step 9, rollback is to scale the apps back to the legacy `postgres` service
and revert the repointing commits. Writes made to `postgres-ha` after cutover are not
copied back.

## Notes

- Replication: the restore runs on the primary, so the two replicas get the data
  through normal streaming replication.
- Extensions: `vchord`, `vector`, `cube`, `earthdistance`, `pg_trgm`, `unaccent`
  and `uuid-ossp` exist on both servers, and the target image preloads `vchord.so`.
