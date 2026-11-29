# Application inference with Qwen3.5 4B

Bastioncam, Karakeep and logs-check use the Ollama automation port, `11435`.
The original Ollama port, `11434`, remains available to existing consumers.
The adapter runs beside Ollama, talks to its loopback port, and accepts only
generation, embedding and metadata requests. Its NetworkPolicy admits only the
three application workload selectors (plus the existing Ollama namespace policy).

## Request and response handling

- Qwen3.5 generation always sends top-level `think: false`. Existing context,
  output-token limits, prompts, images, keep-alive and JSON schema are preserved.
- Karakeep uses `INFERENCE_OUTPUT_SCHEMA=structured`. Its native Ollama client
  does not provide a thinking control. The adapter validates the complete answer
  before returning one final NDJSON event to its streaming SDK. It does not
  expose intermediate reasoning or a partial answer as a successful response.
- Structured answers must be valid JSON without fences, reasoning tags or NaN.
  The applications remain responsible for their schema validation. Bastioncam's
  existing summary schema and JSON parser are unchanged.
- Logs-check final synthesis uses a JSON object with nonempty `observations` and
  `next_action` strings. The application renders Markdown and the unverified
  user-impact label; recurrence remains the deterministic history comparison.
  Invalid final schemas leave analysis incomplete instead of claiming success.
- Backend errors, empty answers, truncated answers and malformed JSON trigger
  one text retry using `gpt-oss:20b` with `think: low`. GPT-OSS does not accept
  boolean `think: false`. The original context and token limits are preserved.
  Explicitly selecting GPT-OSS at the adapter is also supported.
- GPT-OSS cannot process images: failed image requests return an error and stay
  eligible for the application's normal retry, rather than dropping the image.
- Embedding requests pass through unchanged, including `nomic-embed-text`,
  dimensions, input and truncation settings. No vectors are migrated/reindexed.
- Only two requests are admitted concurrently; excess callers receive 503.
  Request and response bodies are bounded to 16 MiB. The primary backend timeout
  is 90 seconds; the fallback timeout is 240 seconds. A cold fallback can be slow
  and can exceed an application's deadline. Karakeep's job/fetch budgets are
  600 seconds; Bastioncam retains its existing 300-second request timeout.
- Adapter logs contain model/route/outcome metadata, never prompts, images,
  embedding vectors or full exceptions. Logs-check records requested and actual
  models in `analyst_execution.model_calls`, including fallback use.

Regenerate the adapter's ConfigMap and Deployment checksum after editing source:

```sh
python3 tools/ollama/render_automation_adapter.py
python3 tools/bootstrap/prepare_cron_gate.py --job logs-check --check
python3 -m unittest discover -s tests -p 'test_ollama*.py'
python3 -m unittest discover -s tests -p 'test_logs_check*.py'
```

## Isolated application canary

Render the canary without contacting the cluster:

```sh
python3 tools/ollama/render_application_canary.py --out /tmp/ollama-canary.json
```

Use `--only logs` or `--only fallback` with a distinct `--name` for a focused
rerun after a failed check. This avoids repeating already verified application
checks or competing for the same model runner.

With authorization to run cluster canaries, create that Job using `kubectl create`.
It uses the application's pinned images, synthetic input and an in-memory
Bastioncam database. It mounts no production PVC, application credentials or
service-account token, and sends no email. The namespace/labels reuse the
logs-check egress permission to Ollama. The adapters are native sidecars and the
application checks run sequentially. The Job has a 30-minute deadline, no retry,
and a 10-minute TTL after termination.

Checks cover:

1. Bastioncam episode enrichment and period summaries, including JSON parsing,
   durable state within its isolated DB, and 768-dimensional embeddings.
2. Karakeep's actual inference factory, streaming SDK and Zod schema for text
   and images; plain summaries; unchanged embedding dimensions. Its existing
   32K context allocation is retained, although these synthetic prompts are short.
3. Logs-check preflight, batch and final analysis without report/history writes
   or delivery. The evidence test requires unverified user impact to be labelled
   explicitly rather than inventing a sustained outage from one connection error.
4. A separate adapter whose configured primary model does not exist: the real
   Ollama backend must return a structured answer from GPT-OSS at a 400-token cap.

Save each container's output and Job completion status before its TTL expires.
All `ok` results are required. An HTTP 200 or an adapter health probe alone is
insufficient. Canary results cover the clients and parsing boundaries; they do
not replay production queues or prove broad model accuracy.

## Publication and verification

Local edits and isolated canaries do not switch production configuration. Publish
through the normal user-controlled Git workflow; no direct configuration patch
is required. Ollama must acquire its adapter port before the consumers can use
it. When staging the rollout, sync Ollama first, then the three consumers;
independent automatic Argo applications can otherwise briefly race at cutover.
Verify all four applications against the published revision, inspect container
readiness and adapter metadata, then check one new application result per consumer.
Use `python3 tools/ops/verify.py argocd` for the repeatable reconciliation report.

The original models remain cached for rollback. To return a consumer to its
previous model, restore its original URL on port `11434`, model and output-mode
configuration through GitOps. Restore the matching egress port as well. Do not
change embedding configuration. Keep the adapter/model files until all consumers
have moved away from port `11435`.

## Validation on 2026-11-29

The deployed Bastioncam image `2026-11-23-022908` passed episode/period enrichment,
JSON parsing and embeddings. Karakeep `0.35.0` passed its actual streaming Ollama
client, Zod text/image schemas, plain summaries and embeddings at its configured
32K context allocation. Both checks passed in `ollama-application-canary-v2`.

The initial plain-text logs-check synthesis overstated impact. A stricter prompt
alone did not satisfy the canary, so final synthesis was changed to validated
JSON with application-rendered certainty labels. `ollama-logs-json-canary`
completed successfully with both model calls recorded as `qwen3.5:4b`.
`ollama-fallback-canary` completed with a valid structured GPT-OSS response after
an actual missing-model error, at a 400-token cap. The earlier combined canary
failure is retained as evidence, not counted as a successful Job.

Local checks passed: 63 focused tests, Kubernetes schema validation, runtime
contracts, generated dependency-gate consistency and diff whitespace checks.
Adapter source/ConfigMap/checksum and tested canary source provenance matched.
The adapter requests 128Mi, matching the live Ollama LimitRange minimum.

These results do not constitute a permanent rollout or production queue replay.
No application data, credentials or embedding configuration were changed by the
canaries. Git publication and Argo verification of the resulting revision remain
pending. Canary Jobs terminate their sidecars and expire by TTL; no continuous
test service is left behind.
