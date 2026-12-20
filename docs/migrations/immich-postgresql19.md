# Immich PostgreSQL 19

## PostgreSQL 18 retirement

The cutover is complete. Production uses `data-immich-postgres19-lh`.
The original PostgreSQL 18 volume was retired. Argo CD recreated an empty
`data-immich-postgres18-lh` claim under a different UID. The retention and
rollback steps below describe the original migration only.

After Argo CD syncs the revision removing the old manifest, verify that the
claim is still unused and bound to the empty, detached Longhorn volume
`pvc-b896f068-82e9-48ac-8e0f-0311c5cfb146` before deleting the claim manually.
Automatic pruning is disabled for this PVC. Preserve the original PostgreSQL 18
backups and verify PostgreSQL 19 and backup coverage after cleanup.

## Original migration

Scope: migrate Immich v4 from PostgreSQL 18.7 / VectorChord 1.1.1 to the
published vendor image `19-vectorchord1.5.0-pgvector0.8.7`. Keep all other
applications and their database compatibility caps unchanged.

Use a full logical restore into `data-immich-postgres19-lh` (20Gi Longhorn),
with the old `data-immich-postgres18-lh` retained. Both claims have
`Prune=false,Delete=false`. The PostgreSQL 19 image is initialized on the new
claim only. Its data-directory path must match the rehearsed deployment; never
point the new server at the PostgreSQL 18 files.

## Rehearsal

1. Check actual PostgreSQL/extension versions, database size, invalid indexes,
   unvalidated constraints and recent successful backups. Preserve the existing
   Argo and external-writer CronJob controls.
2. Start an isolated PostgreSQL 19 Pod and internal Service against the new PVC.
   Neither may select the production `app=immich-postgres` label.
3. Use a one-shot PostgreSQL 19 client Job: complete `pg_dump -Fc` of the source
   to a mode-0600 archive on the new PVC, verify its table of contents, then
   `pg_restore --create --clean --if-exists --exit-on-error` into the isolated
   candidate only. Never direct this clean restore at the production Service.
4. Verify PostgreSQL 19.0, VectorChord 1.5.0, pgvector 0.8.7, valid indexes and
   constraints. Start the same Immich v4 API against that database with a separate
   ephemeral Valkey, API-only workers, no GPU, and emptyDir media/cache paths.
   Check its actual HTTP API and database startup logs.

## Final cutover

1. After rehearsal, pause reconciliation of only the `immich` Application before
   publishing the image/PVC switch and its Renovate cap. Keep production running
   on PostgreSQL 18 while publication and exact-commit CI are verified.
2. Create narrowly scoped, time-limited maintenance silences for affected Immich
   availability alerts. Suspend the Mastodon `bookmarked-media-sync` CronJob and
   wait for any active run to finish; stop `immich-server` writers.
3. Delete the API rehearsal Pod. Take a final complete dump from the frozen source
   and restore the isolated candidate. Compare exact row counts of every user
   table and every sequence's `last_value`/`is_called`. Exclude extension-owned
   catalogs, whose contents legitimately change between extension versions.
   Check invalid indexes and unvalidated constraints again.
4. Scale the old database StatefulSet to zero; stop the candidate Pod and wait for
   both to exit. Atomically switch the StatefulSet image and PVC with JSON-patch
   tests of the old image and claim. Start the new database and restore normal
   Argo reconciliation.
5. Verify the actual server version, production PVC binding, Immich API,
   microservices and logs. Restore the original external-writer suspension flag.
   Create a fresh Longhorn backup of the new volume and wait for Completed/100%
   without errors. Confirm its existing daily backup and trim assignments.
6. Remove only migration-owned Jobs, Pods and Service, expire the maintenance
   silences, verify exact Argo revision and CI, and inspect all Alertmanager
   replicas. Preserve the source PVC and backup artifacts.

Before new writes, rollback can select the untouched PostgreSQL 18 claim and
matching image together. After new writes, the old PVC alone is not a lossless
rollback: reconcile the new data or restore a suitable backup first.

Credentials stay in the existing Kubernetes Secret references supplied from
OpenBao, only inside the migration consumers. No dump, password or user rows
are copied to the workstation or repository. Workstation comparison files
contain table names, aggregate counts and sequence metadata only.

## Rehearsal evidence — 2026-12-20

The complete archive restored successfully into an isolated PostgreSQL 19.0
server with VectorChord 1.5.0 and pgvector 0.8.7. It contained 129,633 assets
and three users; no invalid indexes or unvalidated constraints were found.
The same Immich v4.0.0 API started against it and returned HTTP 200 for
`/api/server/ping`, `/api/server/version` and `/api/server/config`.
The API fixture used private Valkey and emptyDir media/cache paths with local
test mount markers; it did not mount the production photo or external library.
These are rehearsal results; final frozen counts and production cutover must
still be verified after publication.

The rehearsed image digest is
`sha256:a1c18549fff597b92a7b7dbe25aac3f0a284195b2ca49d89a5fb15a1a226e0c3`.
With the explicit `PGDATA` setting used here, PostgreSQL 19 reported
`/var/lib/postgresql/data` as its data directory. Keep that setting and the
`data` PVC subPath together during cutover.

The upstream in-place `-upgrade` image is an alternative, not the method used by
this migration. References:

- [Immich v4 migration guide](https://immich.app/blog/v4-migration)
- [Immich PostgreSQL and vector-extension compatibility](https://docs.immich.app/administration/postgres-standalone/)
- [PostgreSQL major upgrades](https://www.postgresql.org/docs/19/upgrading.html)
