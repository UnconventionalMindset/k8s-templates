# Postgres and vector extension upgrade plan

Status: **planned, nothing changed yet.** Each step needs your go-ahead.

## What the check found (2026-12-11, read-only)

| Item | Current state |
|------|---------------|
| Legacy server `db/postgres-0` | PostgreSQL 16.10, image `ghcr.io/immich-app/postgres:16-vectorchord0.4.3-pgvectors0.3.0` |
| `immich` database | `vchord` 0.4.3, `vector` (pgvector) 0.8.0 |
| Vector columns in `immich` | `face_search.embedding`, `smart_search.embedding`, both pgvector `vector` type |
| pgvecto.rs (`vectors`) | Installed only in the default `postgres` database (0.2.0). No table columns depend on it. Only `pg_vector_index_stat` (extension-owned) |
| Legacy `shared_preload_libraries` | `vchord.so, vectors.so` |
| `postgres-ha` (CNPG, 3 instances) | PostgreSQL 16, `vchord` 0.4.3, `vector` 0.8.0, image `ghcr.io/tensorchord/cloudnative-vectorchord:16-0.4.3` |
| Immich app | v3.3.6 (see commit `9527574`) |

## Key facts (from the Immich docs, read 2026-12-11)

- **pgvecto.rs is no longer supported.** Immich dropped it in 3.0. Upgrading `pgvectors` is therefore the wrong move. The correct move is to remove it.
- Immich accepts VectorChord `>= 0.3, < 2.0` and checks the version at startup. It refuses to start if the version is out of range.
- Immich needs pgvector `>= 0.7, < 0.9`. The current 0.8.0 is fine.
- Immich works with PostgreSQL `>= 14, < 20`.
- VectorChord updates need `ALTER EXTENSION vchord UPDATE;` then `REINDEX INDEX face_index;` and `REINDEX INDEX clip_index;` in the `immich` database. The Immich image may do this itself at startup, but check the logs.
- Postgres **major** upgrades (16 to 17 or 18) are not covered by the image-tag change. They need a separate dump/restore or `pg_upgrade` procedure.
- After switching to VectorChord, do not downgrade Immich below 1.133.0.

## Available images (from GHCR tag listing, third-party read, verify before pinning)

- PostgreSQL 16, newest: `16-vectorchord1.5.0` (no pgvectors)
- `16-vectorchord1.1.1` and `16-vectorchord1.1.1-pgvector0.8.7`
- Older pgvectors builds exist only as `16-vectorchord0.4.3-pgvector0.8.1-pgvectors0.3.0` (about 1 year old)

## Plan

Each phase is separate, and each one needs a backup and a check before the next.

### Phase 0: Backup and preflight (no change to the running system)

1. Run `docs/postgres-ha-migration/migrate.sh preflight` and `dump` to get fresh dumps of every database on the legacy server.
2. Confirm the dumps restore: list their contents with `pg_restore -l`. Keep the dumps outside the repo.
3. Check the Immich logs for the current VectorChord and pgvector versions at startup.
4. Check the release notes for VectorChord 1.x for index format changes. Decide whether a reindex is needed.

### Phase 1: Remove pgvecto.rs from the legacy server (downtime: one restart)

1. Confirm nothing uses the `vectors` schema or types (done: no column depends on it). Recheck just before the change.
2. Change `shared_preload_libraries` on `postgres-0` from `vchord.so, vectors.so` to `vchord.so`. This needs a restart.
3. In the `postgres` database: `DROP EXTENSION vectors;` (no CASCADE; it must fail if anything depends on it).
4. Keep the legacy pod and image unchanged for now. Immich keeps running on pgvector and vchord.

### Phase 2: Move the legacy server to a VectorChord-only image (downtime: one restart)

1. Change the image in `apps/storage/postgres/postgres.yaml` from `ghcr.io/immich-app/postgres:16-vectorchord0.4.3-pgvectors0.3.0` to `ghcr.io/immich-app/postgres:16-vectorchord1.5.0`. Pin the exact tag after checking it exists on GHCR.
2. Restart. Check that the image starts and that `shared_preload_libraries` still includes `vchord.so`.
3. In the `immich` database: `ALTER EXTENSION vchord UPDATE;`. Then `REINDEX INDEX face_index;` and `REINDEX INDEX clip_index;` (check the logs first; the Immich image may already do this).
4. Start Immich and confirm it starts without a version error.
5. Verify: search, face recognition, and smart search return results.

### Phase 3: Bring `postgres-ha` (CNPG) in line (only after Phase 2 works)

1. The CNPG cluster uses the `tensorchord/cloudnative-vectorchord` image, which is a different image family. Check that a matching tag exists for PG16 and VectorChord 1.x.
2. Update `apps/storage/postgres/cnpg-cluster.yaml` only as part of the existing cutover plan (`docs/postgres-ha-migration/README.md`). Do not change it on its own.

### Phase 4: Postgres major upgrade (separate project, not part of this plan)

- Move from 16 to 17 or 18 only after Phase 3. Do it as a planned dump/restore into a new cluster, or with `pg_upgrade`, with its own backup and rollback steps.
- Immich supports PostgreSQL 14 through 19, so the target major version is available.

## Rollback

- Phase 1: restore `shared_preload_libraries` to `vchord.so, vectors.so`, restart, and reinstall the `vectors` extension from the dump if needed.
- Phase 2: revert the image tag in `postgres.yaml`, restart. Do not run `ALTER EXTENSION vchord UPDATE` on a restored older image.
- Before any destructive step, the Phase 0 dumps are the restore source.

## Open questions

1. Do you want to do Phase 1 and Phase 2 now, or wait until the CNPG cutover?
2. Downtime: both restarts will stop Immich briefly. Is a short window acceptable?
3. Is the tag `16-vectorchord1.5.0` acceptable, or should we pin the `1.1.1` line?
