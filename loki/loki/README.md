Managed by the Argocd

## Oversize Immich entries

On 2026-12-02, Alloy dropped a batch after Loki rejected a 1,033,801-byte
Immich entry (262,144-byte limit, HTTP 400). The pod-log pipeline now truncates
only namespace `immich`, app/container `immich-server` lines to 240KiB,
including the explicit `... [truncated by alloy]` suffix. Normal lines and other
workloads are unchanged; the tail of oversized entries is intentionally omitted.
Loki limits and ingestion-loss alerts remain unchanged. Monitor
`loki_process_truncated_fields_total` for truncation and verify no new
`loki_write_dropped_entries_total{reason="ingester_error"}` increases after rollout.
Already dropped entries are not recovered by this change.

Validate with `ALLOY_NODE_NAME=fixture alloy validate CONFIG` after extracting
`data.config.alloy`, and run
`ALLOY_BINARY=/path/to/alloy python3 -m unittest tests.test_alloy_pod_logs`.
The latter runs a loopback-only copy of the shipped processing pipeline, checks
a 1MiB entry becomes exactly 245,760 bytes, and protects the namespace/app/container
boundary. Use `sys.env` for the node name; Alloy 1.22 validation rejects deprecated
`env` usage. Publication and runtime checks are separate from these local checks.
