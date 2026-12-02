# Mastodon 4.7.6 → 5.0.0

## Execution record — 2026-12-02

The user authorized the build and live migration, accepting downtime. Dockerfiles
commit `798467209c0b31bf0491848ab30600d87d1a800f` produced signed AMD64 image
`harbor.andreybondarenko.com/library/mastodon:v5.0.0-798467209c0b@sha256:8e46d19c0978c925be239464a4ea4845f56d058e9a5f04f515f284817bc4d32a`.
Build Job completed; Cosign verification and registry digest read-back passed.
Actual container checks confirmed 5.0.0, Ruby 4.0.10 and both customizations.

After draining all old application Pods and suspending both CronJobs, final
PostgreSQL and Valkey backups were age-encrypted using the existing recovery
recipient. Full PostgreSQL restore into an isolated RAM-only Pod passed, with
matching counts: users=1, accounts=77188, statuses=837178,
media_attachments=355010, bookmarks=18232. The archive had 1204 catalog entries.
Valkey 9 RDB authentication and `VALKEY080` header checks passed. Cilium isolation
was verified by a blocked TCP connection to the production database IP.

All 20 pending migrations (including both post-deployment migrations) passed on
the restored copy. Production migration ran once through a temporary Job using
the existing startup-gate lock and full migration command, with `backoffLimit=0`.
It completed in approximately four seconds. All 635 required image migration IDs
are present in production. Canonical web init retains
`MASTODON_ALLOW_PENDING_MIGRATIONS=false`; this separate-Job execution avoided a
temporary Git setting that would permit future unattended migrations.

Web, Sidekiq and streaming now run 5.0.0, Ready with zero restarts. Web init
reports `already_applied`. Public health, streaming health, login page, six
JS/CSS assets, public timeline, existing media and OIDC discovery passed. Actual
web and Sidekiq versions were checked; OpenSearch ping passed, Sidekiq heartbeat
was fresh and all six checked queues were empty. Both Prometheus scrapes were
up. Spam importer preview passed without writes; bookmarked-media's one-day
query and attachment associations passed. Authenticated SSO, authenticated
streaming and test post/mail/federation writes were not exercised.

Both CronJob suspend flags were restored to false. Four Mastodon-scoped one-hour
silences were removed. The RAM restore Pod, its Cilium policy and migration Job
were removed; production PVCs were unchanged. Private encrypted backups and
validation records are retained at
`~/.local/state/mastodon-upgrade/2026-12-02-5.0.0/`.

GitOps handoff: the reviewed image changes still require user publication in
home-k3s. Until that revision is available, both Mastodon Applications must stay
paused to prevent reversion to 4.7.6. Restore their original automation and remove
temporary pause controls only after checking the exact published image diff.
Do not roll old Rails processes back onto the migrated schema automatically.

## Original preparation

Preparation on 2026-12-02; short downtime accepted. This document and the offline
generator do not authorize a build, registry publication or live maintenance.
Runtime manifests remain on 4.7.6 until a signed custom image exists.

## Baseline and requirements

Both Argo Applications (`mastodon`, `mastodon-custom`) were Healthy/Synced at
`ed518571c4d004ad5bd2db3feec64a0f7bbee74a`. All three app Deployments have one
replica, zero restarts. PostgreSQL 19.0 and Valkey 9 already satisfy upstream
PostgreSQL >=14 and Redis-compatible >=7.2 requirements. Keep their images, PVCs
and Secrets unchanged. OpenSearch, S3, OIDC, SMTP and existing networking remain.

Upstream requires Ruby 4.0, Node >=24, libvips >=8.13 and FFmpeg >=5.1. Use the
upstream 5.0.0 container to supply these dependencies and precompiled assets;
do not compile assets in a production Pod. Rebuild the custom Rails image for
web, Sidekiq, exporter, all Ruby init containers and the spam-list CronJob.
The bookmarked-media importer uses its separate image; leave it unchanged but
verify its Rails/database integration after upgrading.

Sources: [5.0.0 release and upgrade instructions](https://github.com/mastodon/mastodon/releases/tag/v5.0.0),
[upstream Dockerfile](https://github.com/mastodon/mastodon/blob/v5.0.0/Dockerfile).

## Images

`../Dockerfiles/mastodon/Dockerfile` is prepared with upstream and downstream
release tags `v5.0.0`. Retain both customizations: configurable `MAX_TOOT_CHARS`
(5000 in this instance) and exclusive-list exclusion for followed hashtags.
Its guarded replacements must pass against the actual 5.0.0 source and image.

After the user publishes the Dockerfiles change, generate a one-off signed,
AMD64-only build Job from the existing builder, pinned to that full commit SHA:

```sh
python3 tools/bootstrap/prepare_mastodon_5.py \
  --dockerfiles-ref FULL_PUBLISHED_DOCKERFILES_SHA --output /tmp/mastodon-500-build
```

Review `/tmp/mastodon-500-build/build-job.yaml`. It builds only `mastodon`, uses
the existing OpenBao-backed registry/signing Secret mounts and publishes tag
`v5.0.0-<first 12 source SHA characters>`. Starting this privileged Job and
publishing its image require authorization. Do not start the general CronJob,
which would build every image. Never use a guessed digest or reuse 4.7.6's digest.
Require build success, Cosign read-back verification and actual version/patch
checks before accepting the custom image.

Streaming uses upstream 5.0.0 through Harbor's GHCR proxy. The upstream AMD64
manifest was verified as
`sha256:e98c09cd31801742ef7ec0ffd3ef2ffe62aae21bbbab773a45ba0f828758cb73`.
The same manifest was read successfully through Harbor by digest. Before
maintenance verify an actual pull of all layers on the target nodes; manifest
availability alone does not prove a complete image pull.

Generate a reviewable candidate after obtaining the signed Rails image digest:

```sh
python3 tools/bootstrap/prepare_mastodon_5.py \
  --image harbor.andreybondarenko.com/library/mastodon:v5.0.0-SOURCE12@sha256:VERIFIED_DIGEST \
  --output /tmp/mastodon-500-runtime
```

Output is outside Argo's watched directories. It includes all native resources
and the aligned spam-list CronJob. It deliberately enables pending migrations
only in web's `migrate-schema` init. Never copy/publish this candidate as an
ordinary unattended image update. Legacy `mastodon-values.yaml` remains the
4.7.6 rollback/comparison baseline; it is not the active application source.

## Authorized maintenance sequence

1. Recheck health, replica counts, queue backlog, controller settings, running
   Jobs, storage capacity and backup freshness. Confirm both exact image digests
   and signatures where applicable. Record the current Git revision and settings.
2. Create time-limited, Mastodon-scoped maintenance alert silences; record IDs
   and expiry. Pause reconciliation of both Mastodon Applications and ensure the
   parent Argo controller cannot undo the pause. Record original controls.
3. Suspend both namespace CronJobs and let active Jobs finish. Stop web, Sidekiq
   and streaming; verify no old app Pods or other database writers remain.
   Keep PostgreSQL and Valkey up. Do not discard queues or delete storage.
4. Take a final encrypted PostgreSQL dump with writers stopped. Verify the dump
   catalog and an isolated restore with representative row counts. Confirm a
   suitable Valkey persistence/backup recovery point. Do not treat a successful
   dump or Longhorn snapshot alone as proof of restorability.
5. Review the exact runtime candidate diff, then publish through the normal
   user-controlled Git process. Both Applications must remain paused throughout.
   Copy candidate `native/*` into `mastodon/native/` and its CronJob into
   `mastodon/`; run the native generator check and focused tests before publication.
6. Manually sync only the reviewed revision, without prune/force/Replace. With
   all old processes stopped, web init runs the existing full `db:migrate`
   (including post-deployment migrations), protected by its advisory lock. This
   is intentionally a downtime upgrade. Upstream's pre-migrate → restart →
   post-migrate split is for rolling operation; our gate checks both sets and
   cannot release new processes after pre-migrations alone.
7. Require migration completion and no pending main/post migration IDs. If init
   fails, stop its retrying writer before diagnosis; do not assume a failed
   migration rolled back all effects. Schema gates release web, Sidekiq and
   streaming only after all expected schema versions exist.
8. Verify actual Mastodon 5.0.0 in web AND Sidekiq, streaming health and an actual
   streaming connection, public instance API with max characters 5000, timeline,
   existing media, new JS/CSS assets, OIDC login, OpenSearch and metrics scrapes.
   Require a fresh Sidekiq heartbeat and queue progress, not just Ready Pods.
   Verify spam-list preview and bookmarked-media read integration before resuming
   scheduled writes. Authenticated checks need an authorized session; test posts,
   registration and mail/federation writes need their own authorization.
9. Reset `MASTODON_ALLOW_PENDING_MIGRATIONS=false` in canonical web init and run
   `python3 tools/bootstrap/prepare_mastodon_native.py --write-source`, then
   `--check`. Publish and sync that reviewed follow-up. Confirm init now logs
   `already_applied`. Restore original CronJob suspend flags and both Argo
   controllers, verify exact accepted revisions Healthy/Synced, remove silences.

## Recovery boundary

Before schema changes, restore the recorded 4.7.6 manifests/images and original
controls. After any migration, an image rollback alone is not established safe:
stop writers, inspect the applied migrations and prefer a forward fix. Database
restore needs separate explicit authorization for the target and data-loss
window. Restore the matching queue state deliberately to avoid replay against
incompatible/restored data. Never run automatic down migrations or delete PVCs.

## Preparation checks and remaining evidence

Offline native tests cover full main/post schema gating, pending-write denial,
migration locking and child failure/timeout cleanup. These do not prove that the
5.0.0 migrations succeed on this production database. Actual custom image build,
signature, Harbor pull, isolated migration rehearsal, backup/restore and all
post-upgrade functional checks remain required before execution/acceptance.

Preparation validation: both exact Dockerfile RUN patch commands succeeded on
the tagged 5.0.0 source files and both patched Ruby files passed syntax checks.
The Mastodon test selection ran 18 tests: 17 passed and the live Dovecot test was
skipped. Native source/checksum validation, Ruff lint/format and diff whitespace
checks passed. No image was built or published and no live workload was changed.
