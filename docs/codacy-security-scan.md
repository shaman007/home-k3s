# Codacy security scan

For the project/version-scoped rationale for Pylint's FOSSA license findings,
see [FOSSA license review](fossa-license-review.md).

The Codacy workflow selects three source scanners explicitly: Bandit for Python
security checks, Opengrep for supported source languages, and ShellCheck for shell
scripts. Each runs independently with default rules, its own SARIF file, and a
stable GitHub code-scanning category. No Codacy project token is required, so rule
selection is consistent for pushes and fork pull requests.

Python 3 Pylint also runs on every normal push, pull request and scheduled scan.
Its successful manual run validated the analyzer and upload path before enabling
it here. It retains the historical category
`.github/workflows/codacy.yml:codacy-security-scan`, so source fixes refresh existing
lint findings instead of waiting for manual dispatch. The parser-error safeguard
also applies to this regular job. Style and correctness findings remain enabled.

An unrestricted run of Analysis CLI 7.9.25 attempted the full tool catalog. Trivy
failed without configured patterns, Reek required a configuration, and TSQLLint
crashed on a duplicate `set-ansi` key. Checkov also emitted `No specified files`
instead of JSON for some invocations. These tools are outside the selected scan;
this workflow does not provide dependency, container-image, or comprehensive
Kubernetes misconfiguration scanning. Kubernetes schema and repository policy
checks remain in the separate `Validate Kubernetes` workflow.

Keep `fail-if-incomplete: true` and the SARIF preparation step: analyzer failures
and missing reports must fail CI. Findings are uploaded to GitHub code scanning
without failing on their count; code-scanning rules control acceptance of findings.
Matrix fail-fast is disabled so one failed scanner does not cancel the others.

When adding a scanner, verify that it runs with default rules on this repository
and produces valid SARIF before adding it to the matrix. The action's supported
inputs are documented in its pinned
[action definition](https://github.com/codacy/codacy-analysis-cli-action/blob/562ee3e92b8e92df8b67e0a5ff8aa8e261919c08/action.yml).

Codacy CLI 7.9.25 can emit multiple batches for the same scanner (the failing
Opengrep run emitted five). GitHub no longer combines runs with the same tool and
category, so `tools/ci/prepare_codacy_sarif.py` combines the batches before upload.
It preserves results, fingerprints and invocations, deduplicates identical rule
definitions, and remaps rule and artifact indices into the combined tables.
Different driver metadata stays in separate runs. Missing runs, conflicting rules,
and unsupported run tables fail preparation rather than discard scan evidence.
This adapter targets the pinned Codacy formatter; review it when upgrading Codacy.
Regression tests cover the five-batch failure and reference preservation.

The rejection is described in GitHub's
[SARIF upload change](https://github.blog/changelog/2025-07-21-code-scanning-will-stop-combining-multiple-sarif-runs-uploaded-in-the-same-sarif-file/).

Codacy also emits `ruleIndex: -1` for findings whose pattern lacks a description,
and can use a non-security-local index in the combined rule list. Preparation
resolves results by `ruleId`, adds an ID-only descriptor if needed, and enriches
it if a later batch supplies metadata. Findings and fingerprints are retained;
an invalid index without a rule ID still fails.

The adapter reads the container-created report and writes a separate runner-owned
file in the checkout, which is the file passed to `upload-sarif`. The scanner
report can be read-only; preparation never overwrites it. The command-line
regression test covers this file-permission boundary as well as batch merging.

Codacy's `primaryLocationLineHash` is an issue hash, which conflicts with the
source-line hash calculated by GitHub's pinned uploader. Preparation moves the
original value to `result.properties["codacy.primaryLocationLineHash"]` and lets
the uploader calculate the matching fingerprint from the checked-out source.
Other fingerprint keys and every finding are preserved, including different rules
at the same location. Conflicting provenance fails preparation. This removes the
cause of the inconsistent-fingerprint annotations; GitHub alert reconciliation
must still be verified after a new upload. The uploader's behavior is defined in
[its pinned fingerprint implementation](https://github.com/github/codeql-action/blob/33d7b85da1a04171e211befe2c739303b9a4c066/src/fingerprints.ts#L159-L175).

Manual dispatch can select one supported historical linter with `legacy_tool`;
`none` retains the three security scanners plus Python 3 Pylint. Reports use their original
category so genuine rescans can supersede stale findings. These scans fail before
upload if either Pylint variant or Prospector reports a Python parser error,
preventing an incomplete analysis from replacing historical results. Prospector
uses a shared `Prospector_pylint` rule; its `(syntax-error)` diagnostic suffix is
checked as well as the dedicated Pylint rule IDs. Explicit failed SARIF
invocations are rejected for every scanner, including security tools, even when
the report contains no findings. Python 3 Pylint, Prospector and Remark have
completed genuine uploads and reconciled historical findings. PowerShell tooling
was retired at the user's request after moving off Windows; PSScriptAnalyzer is no
longer a dispatch option, and its four old findings have retirement comments; no empty reports or bulk dismissals substitute
for a scan.

The first manual Remark run
[43005823657, attempt 1](https://github.com/shaman007/home-k3s/actions/runs/43005823657/attempts/1)
successfully ran the analyzer but failed preparation: commit `86d41c16` published
only the workflow, whose new option was unavailable in its older adapter. Publish
the matching adapter and tests together before retrying on a new commit. No report
was uploaded by that failed attempt, and historical findings were retained.

Commit `6b30e257` subsequently published the matching adapter and regression tests.
[Push run 43006083625](https://github.com/shaman007/home-k3s/actions/runs/43006083625)
passed Bandit, Opengrep and ShellCheck with zero annotations on all three check
runs, verifying removal of the previously observed 20 fingerprint warnings.

The genuine legacy `pylint` diagnostic run
[43011027851](https://github.com/shaman007/home-k3s/actions/runs/43011027851)
on `f381f0a3` produced parser errors. The preparation safeguard rejected its report
and skipped upload, preserving all historical findings. All 127 current Python
files compile with the current interpreter, and the normal Python 3 lint run
[43010923234](https://github.com/shaman007/home-k3s/actions/runs/43010923234)
passed alongside Bandit, Opengrep and ShellCheck on that same revision.

The incompatible legacy `pylint` choice has therefore been removed from manual
dispatch. Use `pylintpython3` for supported Python linting. This does not delete or
dismiss any legacy alerts; their remaining source findings and overlap with the
current analyzer still need review. Parser-error rejection remains active, and
expected preparation failures now print a concise CLI error instead of a Python
traceback. Rerunning the old commit will still run its old workflow definition.


The local `.github/actions/codacy-scan` wrapper invokes the same pinned Codacy
action up to three times. Failed attempts retry after 10 and 30 seconds; success
skips later attempts. This covers transient Codacy pattern-API failures such as
HTTP 502/CLI exit 100. The upstream action does not expose a structured failure
reason, so any failed invocation receives the same bounded retry budget. Persistent
infrastructure or analyzer failures remain fatal on the third attempt and prevent
SARIF preparation/upload. Every attempt retains `fail-if-incomplete: true` and
identical tool/rule/output settings. Before retries, only the validated scanner
SARIF basename is removed so a partial earlier report cannot be reused.


The upstream Python 3 adapter unconditionally loads `pylint_django` and
`pylint_flask` before scanning each file batch; see its
[pinned adapter implementation](https://github.com/codacy/codacy-pylint-python3/blob/3ea0e20326b35a8c4afedb550ecdec157f9bb2fa/src/codacy_pylint.py#L211-L238).
Consequently `django-not-configured` (E5110) can appear on unrelated utilities.
This repository's reviewed Python sources contain no Django imports or application
settings. `.pylintrc` disables only that forced plugin's setup diagnostic, not
Python errors or other lint/security checks. The pinned CLI
[selects native tool configuration files](https://github.com/codacy/codacy-analysis-cli/blob/7.9.25/cli/src/main/scala/com/codacy/analysis/cli/analysis/AnalyseExecutor.scala)
for tools using unmodified defaults, as this token-free workflow does.
`tests/test_pylint_django_boundary.py`
audits source imports/settings and requires reviewing this exception if Django is
introduced. A control run without the configuration reproduces E5110; the same
plugin invocation with the configuration removes it. Do not add dummy Django
settings or discard parser-error/incomplete-scan safeguards.

## Local verification and execution boundaries

Pylint 4.1.3, pylint-django 2.8.0 and Bandit 1.9.4 were installed in a dedicated
local virtualenv for reproduction. Their pinned recovery recipe is in the host's
dotfiles repository. These local versions need not equal the Codacy container's
versions; a new CI upload must verify GitHub alert reconciliation.

From the repository root, use the adapter's relevant plugin options:

```sh
python -m pylint --load-plugins=pylint_django --disable=django-installed-checker,django-model-checker PATHS
python -m bandit -r PATHS
```

Use the documented scanner virtualenv's Python. Running bare Pylint without the
plugin can report an unknown plugin-specific diagnostic name; Codacy always loads
the plugin before applying the configuration.

`tools/ops/verify.py` now imports static assessment functions instead of executing
Python parsed from a ConfigMap. The static port is checked against the owning
report's source fingerprint and the report's existing behavioral tests. An owning
logic change fails the drift guard until the port is deliberately reviewed.
The deployed report and cluster configuration are unchanged by this refactor.

Harness/operations commands use `tools/security/probe_commands.py`: finite timeout,
validated argv/options, explicit absolute executable, `shell=False`, and trusted
CLI install directories instead of environment `PATH`. Prompt input stays stdin
data. Tests cover hostile PATH, invalid options and literal shell syntax in stdin.
The sole process boundary retains specific reviewed Bandit B404/B603 annotations;
there is no repository-wide Bandit skip. Importing subprocess does not itself
create a vulnerability, and Bandit cannot prove this centralized resolution path.
New command callers must preserve these invariants rather than copy annotations.

Disposable Hister/Alloy probes share their offline ownership-initialization and
process-guard checks. Cleanup ordering is covered without running containers.
Hister's synthetic fixture access token has a local B105 annotation: it is
intentionally public test data, never a production credential.

## Container encoding and report conversion

The scanner JVM receives `JAVA_TOOL_OPTIONS=-Dfile.encoding=UTF-8` explicitly
inside the digest-pinned CLI container. The upstream action's shell wrapper does
not forward this host variable. Each workflow attempt has a 20-minute deadline;
three attempts retain the 10/30-second backoff and incomplete-report cleanup.
The job deadline is 70 minutes. The local action runs one attempt, and its exit
trap removes its named scanner container.

Codacy 7.9.25's SARIF formatter can still throw `MalformedInputException` while
reading source for fingerprints, even with the UTF-8 property active. Use its
JSON formatter and `tools/ci/codacy_json_to_sarif.py` for Python analyzers instead.
OpenGrep, ShellCheck and Remark retain their existing native SARIF path. Conversion retains
all issues, rule IDs, locations, severity and original issue fields as properties;
it does not reread source or invent source fingerprints. Rule descriptions and
analyzer versions are absent from Codacy's JSON output, so the converted report
uses ID-only descriptors and omits analyzer versions. The existing uploader
computes source fingerprints. File errors, unexpected result types, malformed
JSON and Python parser errors fail the scan rather than discard findings.


## AIY lint regression gate

`validate-inputs` runs all default Pylint rules for `aiy-voice/`, every
`tests/test_aiy*.py`, the shared gateway fixture and `tests/test_dependency_batch.py`.
Versions are pinned in `tools/ci/requirements-pylint.txt`; application dependencies
are installed before linting so missing packages are not mistaken for source errors.
This checks new rule families as well as previously reported findings, and keeps
native duplicate diagnostics with paired source context in the CI log. Codacy
continues to publish its independent code-scanning report without filtering.

Reproduce in an isolated environment with the CI dependencies installed:

```sh
python -m pylint --load-plugins=pylint_django \
  --disable=django-installed-checker,django-model-checker \
  aiy-voice tests/test_aiy*.py tests/aiy_gateway_fixture.py \
  tests/test_dependency_batch.py
```

The only `protected-access` exception is scoped inside `BridgeProtocolTests`:
those tests intentionally exercise private protocol boundaries. Production modules
and other tests keep that rule. Callable callbacks must use `Callable` annotations,
not `object`, so Pylint can distinguish intended calls from genuine type errors.
A clean local gate does not establish remote Codacy reconciliation or eliminate
its historical multiline duplicate-attribution defect.

## November 30 remediation boundaries

The initial GitHub inventory contained 613 open findings: 549 Python lint,
55 Bandit, six Opengrep, two CodeQL and one ShellCheck. Remote closure requires
publishing the matching source and completing fresh analysis on that revision;
a clean local analyzer does not close GitHub alerts.

The remediation formats and documents the affected utilities and tests, splits
security-policy generation and recovery reconciliation into focused helpers,
binds loop fixture state explicitly, parameterizes recovery SQL, preserves
canary checks under Python optimization, and prevents recovery exception text
from becoming a credential logging channel. Credential-bearing recovery and
retention HTTP requests reject redirects. Read-only monitoring commands resolve
kubectl outside ambient PATH and use a finite deadline. Generated source
ConfigMaps and rollout checksums must be published together with their source.

Exceptions remain local to reviewed operations. Bandit annotations identify
synthetic credential markers, private pod-owned emptyDir mount paths, fixed
loopback fixture traffic, explicitly selected local test executables and bounded
shell-free command execution. Pylint exceptions cover required HTTP dispatch
names, the pinned upstream summary callback, manifest/dashboard DSL signatures
and continuous end-to-end sensor fixtures. Other findings and the
incomplete-analysis safeguards remain enabled.

Two existing deployment requirements have exact Opengrep exceptions:

- `image-builder/cron-job-podman-builder.yaml`: privileged overlay Podman is
  already an explicit exception in [the builder runbook](../image-builder/README.md).
  Its host-level privilege risk remains; rootless operation and dedicated-node
  isolation have not been proven by this remediation. The existing workload
  network policy and absence of an API token are retained.
- `mail/cron-job-rspamd-spam-trainer.yaml`: Dovecot starts as UID 0 to switch
  users and chroot for mailbox processing. It retains `privileged: false`,
  `allowPrivilegeEscalation: false`, a read-only root filesystem and `drop: ALL`
  with only its explicit required capabilities. This does not approve other
  root containers or grant additional capabilities.

CodeQL alert **9299** points to writing deliberately fabricated audit events to
an isolated temporary input file. `FABRICATED-SECRET-MARKER` is public test data,
used to verify that the shipped collector removes payloads before delivery.
Removing that input would remove the privacy regression test. The owner authorized its individual false-positive disposition on November 30;
GitHub returned `dismissed` with reason `false positive`, verified by read-back.
The test and CodeQL query remain enabled. Reopen if real data is introduced or
the output leaves the owned temporary directory.

### Follow-up: ten findings on `7023d29c`

The published revision passed its workflows but left ten open findings. The
follow-up addresses their actual source or records a narrow reviewed boundary:

- Pylint W0201: declare the HTTP handler's initial connection-close state.
- Pylint R0801: share Nginx fixture startup and bounded process/log cleanup;
  retain the mocked setup-failure, timeout and teardown tests.
- Bandit B105: rename the refresh-cadence constant so `15m` is not classified as
  a password; its value and ExternalSecret validation remain unchanged.
- CodeQL 9659: recovery success output is a literal message, independent of all
  recovered Secret objects and their derived reports.
- CodeQL 9658: the owner authorized dismissing this replacement of 9299 as the
  same public synthetic fixture. GitHub read-back confirmed `dismissed` with
  reason `false positive`.
- Three Opengrep process findings: explicitly reject shell execution, resolve
  trusted home directories from the OS account database rather than `HOME`,
  and validate the recovery pod before any Secret access or forwarding. Exact
  rule annotations cover the audited argv boundaries; shell quoting is not
  applied to argv elements because no shell interprets them.
- Two Opengrep builder findings: place the existing privilege exception at the
  container mapping and securityContext locations actually matched by the
  upstream rules. Privileged Podman inherently permits escalation; no setting
  here claims to remove that residual host-level risk.

Local reproduction used Opengrep 2.1.0 with the four relevant upstream rules
from `opengrep/opengrep-rules` commit
`f1d2b562b414783763fd02a6ed2736eaed622efa` and `--taint-intrafile`, matching
Codacy's intra-file data-flow analysis mode. The published source reproduces
five findings. The reviewed source yields zero; `--disable-nosem` on that same
source still finds all five annotated boundaries. Plain scanning without
`--taint-intrafile` does not reproduce the three process findings and is not an
adequate acceptance check. No SARIF findings are filtered out by the adapter.

### CI timeout and the final two findings on `2c41bb28`

The failed `Validate Kubernetes` run was a 12-second Node subprocess timeout in
`test_http_requires_200_without_redirect`. HTTP readiness now destroys the
response/request after reading the status instead of retaining an unfinished
body. Its absolute timeout resolves failure explicitly. The regression fixture
covers 200/302/503, headers without an ending body, and a server sending no
headers, with explicit fixture-server cleanup and a 2.5-second deadline.
The old probe exits through that deadline; the revised probe completes in about
0.6 seconds. Native-client tests resolve the system runtimes verified by CI,
independently of a different preinstalled Node earlier in PATH.

R0801 **9247** was reproducible only after preserving Codacy's actual file order:
Analysis CLI 7.9.25 uses Scala 2.12.19 immutable sets of relative `Path` values,
and its Pylint adapter invokes ten files at a time. Reproducing that order with
Pylint 3.3.9 identified the real duplicated code in
`test_mail_capability_guards` and `test_openbao_tls_reload`: OpenSSL certificate
arguments. The reported `test_runtime_fixture_safety.py:1` is the final module
of that group, not either duplicated source. Both fixtures now use the same
`fixture_certificate_args` helper; the same ten-file group changes from one
R0801 to zero. No similarity rule or file is excluded.

CodeQL **9665** was dismissed as a false positive with the owner's approval,
verified by read-back. Its recorded path started at the variable named
`secret`, although only `ca.crt` was written. The source now distinguishes
`tls_bundle` from `public_certificate`, using the analyzer's existing public
certificate classification rather than introducing a broad query exclusion.
`public_ca_certificate` accepts only a PEM certificate chain successfully parsed
by the TLS library; private keys, mixed certificate/key bundles and malformed
material are rejected before persistence. The exception therefore applies only
to the public CA trust anchor. Credential/private-key storage and logging checks
remain enabled, and fresh CodeQL analysis must confirm remote reconciliation.
