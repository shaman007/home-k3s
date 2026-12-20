# AGENTS.md

## Kubernetes and Helm approval policy

- Run read-only `kubectl` and `helm` diagnostics without asking, subject to the active sandbox.
- Common approved `kubectl` examples: `get`, `describe`, `logs`, `top`, `events`, `explain`, `exec` for diagnostic/read-only commands, `api-resources`, `api-versions`, `cluster-info`, `version`, `auth can-i`, `config get-contexts`, `config current-context`, `config view`.
- Common approved `helm` examples: `list`, `status`, `history`, `get`, `show`, `search`, `template`, `version`, `repo list`.
- Keep approvals scoped to verifiably read-only commands. Ask before any `kubectl` or `helm` command that creates, updates, patches, deletes, rolls back, installs, upgrades, uninstalls or otherwise changes live cluster state, unless it is listed under Never run. If mutability is unclear, ask first.

### Never run in this repository

- `git push`
- `kubectl apply`
- `docker push`
- `docker build`
- `docker compose up`
- `docker run`

Keep Docker usage scoped to diagnostics/read-only operations. General Git and Docker diagnostic rules are in the global `AGENTS.md`.

## Autonomous documentation, tools and tests commits

- Standing authorization: stage and commit your own verified task changes without another question when the entire proposed commit consists only of documentation (including README/AGENTS Markdown files and runbooks), `tools/` and/or `tests/`.
- Inspect the worktree and index first, preserve unrelated changes and never include someone else's staged work. Run checks appropriate to the change and review the exact staged diff before committing.
- This exception does not authorize commits containing application/runtime manifests, charts, policies or other files outside those categories. Obtain explicit authorization for such Git mutations. It does not authorize pushes, pull requests or live changes; the Never run restrictions still apply.
- Outside this exception, do not stage repository changes without explicit authorization.

## GitOps working conventions

- `lenka` is a personal sandbox. When it has zero Pods, exclude it from general cluster audits, security findings and remediation recommendations; do not flag its inactive configuration as outstanding work. Recheck Pod count when relevant. Inspect or change the inactive sandbox only when explicitly requested.

- Set every container's memory request to at least `32Mi`, including sidecars and init containers. Never use `16Mi`: namespace LimitRanges reject it and prevent pods from being created. Honor a higher namespace minimum when configured.

- Before authorized live maintenance, create time-limited Alertmanager silences only for the alerts and resource labels affected by that work. Record the reason, expiry and silence IDs; remove them after verification or rollback. Renew only while work continues. Do not disable alert rules, silence unrelated resources or hide unexpected failures. Local preparation/read-only diagnosis does not require a silence. Creating and removing these narrowly scoped maintenance silences is included in authorization for the live maintenance itself.

- Before a Talos or Kubernetes cluster upgrade, temporarily suspend Alertmanager notifications with a time-limited silence covering all alerts, before stopping workloads or draining the first node. This is the user's explicit exception to the scoped-maintenance rule above. Keep Alertmanager and alert evaluation running so failures remain observable; record the reason, expiry and silence ID, renew only while the upgrade continues, and remove the silence after verification or rollback. Do not leave notifications muted after maintenance.

- The default Talos upgrade procedure is `docs/cluster-upgrade.md`: scale all applications to zero before the first drain, including CPU ComfyUI. Keep RIPE Atlas, Harbor, OpenBao, cluster infrastructure and monitoring running. Restore original counts after all nodes return. Upgrade/drain one node at a time with PDBs and healthy usable Longhorn copies outside the target. Relocate Harbor and verify registry reads on remaining nodes before reboot. Keep RIPE Atlas running until its host is last, migrate the single probe once and verify resumed measurements before rebooting its old host. Never duplicate its identity. Use full cluster shutdown only when explicitly requested. Preserve and restore original controls; keep External Secrets webhook distributed across nodes rather than restoring an obsolete hostname pin.

- For repeatable Argo CD, backup-freshness and maintenance-baseline checks, run `python3 tools/ops/verify.py` with one subcommand: `argocd`, `backups` or `baseline`, following `docs/operational-procedures.md`. These read-only reports do not prove application functionality, recoverability or readiness to upgrade; respect their exit codes and stated scope.
- This repository is a GitOps-based Kubernetes home-lab. Prefer inspecting the app-specific manifest in its folder and the matching Argo CD application manifest before suggesting changes.
- When troubleshooting a deployment, inspect the manifest, related ConfigMaps/Secrets, persistent volumes, and pod logs/events before proposing a fix. Do not print or persist secret values.

## Project memory fallback

- Follow the global MemPalace lookup and checkpoint policy.
- Prefer MemPalace MCP. If MCP is unavailable, the MemPalace pod paths `/data/.mempalace`, `/data/imports`, and `/data/projects` are a project-specific fallback, subject to the same permissions and secret-handling rules.
- Store repository checkpoints in the project's structured MemPalace context or under `/data/projects` when using the pod fallback.

## Project skills

- grafana-operator: Use for Grafana health, datasource/dashboard/folder/alert inventories and targeted troubleshooting or changes. (file: /home/shaman007/.codex/skills/grafana-operator/SKILL.md)
- k8s-readonly-ops: Use for read-only Kubernetes and Helm diagnostics and approval boundaries for live changes. (file: /home/shaman007/.codex/skills/k8s-readonly-ops/SKILL.md)

## Quiet monitoring diagnostics

- Use `python3 tools/ops/monitoring_api.py alertmanager` for all-replica read-only
  Alertmanager checks through Kubernetes API proxy. Do not use Pod exec or
  port-forward for ordinary monitoring diagnostics.
- Use `bao-desktop exec grafana -- python3 tools/ops/monitoring_api.py grafana /api/health`
  and the same consumer for dashboard/datasource queries. The dedicated Viewer
  token lives only in OpenBao `kv/desktop/grafana`, field `token`; do not read
  `monitoring/logs-check-grafana-token` with an administrative Kubernetes context
  to authenticate diagnostics. See `docs/monitoring-diagnostics.md`.
- Preserve audit detection for `admin`; do not whitelist broad administrative
  reads or execs to hide diagnostic noise.
