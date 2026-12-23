# Runtime ownership and change contracts

The [protocol](../Multi-Agent%20Cross-Check%20Protocol.md) defines review behavior.
This document defines the boundaries used to maintain that behavior. Simplifying
a mechanism must preserve its requirements and the evidence that motivated them.
Line count is not an acceptance criterion.

## Execution and authority

```text
CLI → supervisor → lane runner → native harness / acpx → native ACP server
                      │                    │
                      │                    └─ raw stream → Reader
                      │                                      │
                      └─ Outcome + Reader + packet contract → settlement
                                                               │
                                                    RESULT, then exit.json
```

Herdr changes where the runner executes, not this ownership chain. The runner
holds the lane life lock, one concurrency permit and aggregate pool custody.
Its harness inherits both custody descriptors; `xcheck hold` rejoins that exact
lane's permit across acpx's stdio-only child boundary. The process group is
settled before the runner releases its permit.

| Module | Responsibility | Must not decide |
|---|---|---|
| `types.py` | Lane identity, pool identity, launch value | Availability, liveness, review validity |
| `environment.py` | Scrub inherited control/routing; apply deliberate launch environment | Account recovery or process lifetime |
| `adapters.py`, `agentastic.py`, `cline.py`, `viktor.py` | Explicit native launch policy, roster, stream semantics, Viktor OAuth MCP transport and remote packet packaging | Supervisor lifecycle or review merit |
| `acp_probe.py` | Bounded raw-stdio JSON-RPC probe and process-group teardown shared by ACP admission checks | Vendor semantics or lane execution |
| `grok.py`, `agy.py`, `devin.py`, `vibe.py` | Vendor-specific, inference-free admission observations, lane homes and pure native error parsers | Generic lane termination |
| `models.py` | Provider-owned price/access observations and client metadata | Reviewer quality or stale-price authorization |
| `capacity.py`, `claude_token.py` | Quota admission; xcheck's own long-lived Claude credential | Retrying a reviewer turn, refreshing or prompting for a login |
| `lane.py` | Stage after pool admission, own child, read stream, enforce requested cancellation policy | Pane text as completion |
| `settlement.py` | Outcome precedence and the single terminal publication implementation | Killing processes or changing native evidence |
| `run.py` | Snapshot, place, supervise, recover, cancel; publish summary | Native protocol interpretation |
| `blind.py` | CSPRNG blind IDs, atomic `BASE/blind/` bundle, blind status projection, read-only `status --reveal` | Review validity or rewriting supervisor summaries |
| `doctor.py` | Report readiness using the same native checks as admission | Repairing credentials or launching inference |
| `view.py`, `activity.py` | Transcript and progress diagnostics | Success, cancellation or retry |

Vendor differences remain explicit. A shared execution mechanism does not imply
that native permission flags, credentials, model identity or retry behavior are
interchangeable. There is no plugin framework or custom replacement ACP client.

## One settlement policy

`Outcome` carries the process result and any explicit termination decision.
Normal completion, runner exceptions and dead-runner replay use the same policy:

1. Preserve an existing `exit.json`.
2. A recorded timeout, interruption, admission refusal or native terminal failure
   wins over a complete-looking answer.
3. Otherwise a native error fails the lane.
4. Without native completion, output remains a diagnostic draft.
5. Native completion needs final text; validate that text against the immutable
   packet contract to obtain `done` or `invalid`.

An incidental runner failure can recover a genuinely completed answer. It cannot
erase a prior termination decision. The runner persists that decision in
`termination.json` before cleanup, so abrupt death cannot make stream replay
forget it. This is recovery input, not a second completion signal. The reader's
raw stream remains unchanged. `cancel.json` also retains an explicit operator
request before the runner can acknowledge it.

The lane life lock serializes runner, recovery and cancellation publication.
The initial runner waits out any observer/recovery custody and then checks for
an existing terminal record; observers cannot make its initial lock acquisition
fail. Recovery and cancellation remain nonblocking and report pending custody
honestly. Exception recovery defers further stop signals through publication
and credential cleanup. Every publication path consults durable stop records
when it has no earlier in-memory decision, including cancellation requests that
arrive before their signal is delivered.
Recovery acquires it, checks `exit.json` again, verifies any orphan's identity,
settles the owned process group where possible, and only then publishes. A
recorded PID alone never grants kill authority. Unverifiable orphan identity
remains an explicit limitation; inherited custody keeps its permit occupied.

Result bytes are written before `exit.json`; terminal records are immutable.
Failure of the storage itself can still prevent publication. Reattachment can
reconstruct a result once storage is usable; no system can promise a durable
record while its filesystem refuses writes.

## Observers and summary ownership

`status` and completed `wait` derive their output from lane records. They do not
write shared summaries. Only the supervisor holding `supervisor.alive` publishes
`STATUS.json` and `STATUS.md`, then `.done` when every lane has settled.

The two summary files are convenient projections, not an atomic multi-file
transaction. `.done` is written after both final projections. A concurrent
observer cannot overwrite them with an earlier view. A completed waiter reads
the authoritative records even if an old or external writer left stale summary
files. A bounded pending wait renders current state without taking publication
ownership.

Display and progress are best effort. A display exception disables that display
and records a diagnostic; the review continues. Authentication progress and
header formatting use the same guarded display. A failure first occurring in
the final post-publication display cannot be added to immutable `exit.json`;
publication remains ahead of presentation. Process cleanup is in an
unconditional nested `finally`, even if final transcript flushing fails. The
Reader computes native state only; the old discarded display-return interface
is removed. Raw stream parsing, transcript rendering and text-free activity have
different jobs and do not certify one another.

## Known failure versus uncertainty

A synchronous headless spawn refusal proves no child was created: record that
lane as failed and attempt independent peers. A Herdr delivery failure may occur
after the command was submitted: retain uncertainty until a runner appears or
the operator cancels. Silence and elapsed time cannot convert that uncertainty
into failure unless the operator requested a cancellation limit.

## Requirements preserved through consolidation

| Requirement / motivating failure | Current mechanism | Regression evidence | Retirement condition |
|---|---|---|---|
| A draft can look complete before tools finish | Native Reader completion + final-message selection | `test_runtime_e2e.py`, native captured fixtures | Only an equally authoritative native publication channel |
| Timeout and salvage must not contradict | Shared settlement precedence + durable termination decision | `test_settlement.py`, `CapBeforeCompletion` | A replacement preserves precedence across both exceptions and process death |
| Renderer failures must not affect spending | Best-effort Display + unconditional cleanup | `test_settlement.py` display failure; spawn/setup tests | Diagnostics remain outside execution decisions |
| Concurrent observers can publish stale state | Supervisor-only summary publication; read-only observers | `test_settlement.py` status tests | A stronger single-authority projection mechanism, not more writers |
| Failed spawn is different from uncertain delivery | Per-lane headless failure settlement; explicit Herdr delivery state | `test_settlement.py`, Herdr ownership tests | Native placement supplies an equally precise result |
| Runner death must not release a live spender's permit or allow account rotation | Inherited slot + aggregate flocks and exact-lane ACP hold wrapper | `test_pools.py`, native custody and orphan runtime tests | Verified native descriptor custody across every launch layer |
| Unrelated reviews must overlap without overwriting evidence | Bounded per-lane permits; run-scoped workspaces recorded in `run.json` | `test_pools.py`, same-model two-run overlap / third-run queue regression | Equivalent bounded concurrency and disjoint ownership |
| Queued lanes must see the launched packet | Launch snapshot; run/lane-owned staging | `test_final_repairs.py` queued snapshot regression | Another immutable shared input contract |
| Misnamed staging folders (e.g. `sources/`) or broken `PACKET.md` paths must not silently drop evidence | Fail-closed `validate.preflight` on `BASE` and `.packet`: refuses unexpected siblings outside `PACKET.md`/`PROMPT.md`/`evidence/` (excluding pre-launch `supervisor.log`), validates `Proof target` inside the snapshot, and checks non-fenced `PACKET.md` relative references against the snapshot | `test_packet_preflight.py`, `test_xcheck.py` `Preflight` | Only if packet snapshotting ceases to filter top-level entries or paths are machine-generated |
| Model/harness labels bias premise adjudication against smaller or free models, while permanent anonymization loses provenance and correlation | Default multi-lane two-phase delivery (`blind.py`): `0600` `BASE/.blind-key.json` (outside `run.json`), lane-local `answer.md`/`draft.md`, all-settled atomic `BASE/blind/` bundle with uniform mtimes and pure `validate.check` notes, named immediate alerts for non-answering lanes only, and read-only `xcheck status --reveal [--adjudication]` preserving single-supervisor `STATUS` ownership | `test_blind.py`, `examples/offline_demo.py` | Only if OS-isolated judging sessions replace cooperative single-UID runs |
| An unattended Claude lane must never wait on an expiring interactive login | xcheck's one-year `claude setup-token` token passed only to the lane and its native meter probe; no refresh or attended login path | `test_claude.py` admission and capacity runs, `test_models.py` `ClaudeMeter` | Claude Code offers a non-interactive subscription credential with a zero-inference quota read |
| Unknown inventory/price is not absence or free access | Explicit provider observations and admission checks | `test_models.py`, `test_agy_acp.py`, `test_cline.py`, `test_vibe_acp.py` | A provider-owned replacement with the same distinctions |
| An Agy effort must not silently fall back to another level | `agy.admission` (shared by admission and doctor): catalog read for bare selectors, strict effort read for named levels; server refusal before the prompt | `test_agy_acp.py` parser, admission, effort and launch tests; `test_runner_issues.py` doctor effort check | ACP `session/options` reports per-model levels without a session, in acpx and the server |
| Codex re-probes MCP OAuth discovery on each read, so an unchanged keyless server can read `unknown` | The first read decides the selection; the proof read checks overrides, kept transports and credential statuses; a dropped `unknown` server is a lane diagnostic | `test_codex.py` probe-flip, unknown-first-read and proof-read refusal tests | Codex reports credential state separately from discovery reachability |
| A hardcoded free lane outlives the refresh that dropped it | `freeroster.default_lanes` selects from one roster snapshot and refuses recognized free pins. `doctor` uses the same pin check. Lane admission rechecks zero pricing | `test_freeroster.py` eligibility, matching, rotation and doctor tests | The roster producer and runner share one admission service |
| Grok renamed tool IDs fail its allowlist open | Zero-turn resolved-toolset contract | `test_runner_issues.py` Grok probes | Native allowlists fail closed and their result remains observable |
| Agy's server rewrites Keychain ACLs | Canonical read, isolated 0600 file credential, cleanup | `test_agy_acp.py`; protocol Agy facts | Verified native Keychain custody no longer causes prompts |
| Agy's server reports prompt errors as `agent_message_chunk` + `end_turn` | Pure `agy.stream_error` on completed `Reader.finish()` plus `agy.log_abort` in shared `settlement.publish()` only after contract validation fails and with no durable stop; scrubbed errors and bounded-enum `ccpa_proxy` diagnostics | `test_agy_acp.py` end-turn, privacy, precedence, log-abort and fake-harness e2e tests | The ACP server reports prompt failures as JSON-RPC errors or a non-`end_turn` stop reason |
| `devin acp --model` silently falls back to `agent.model` or the account default on plan-gated/unavailable models (unlike interactive `devin`, which errors out) | `devin.admission` (shared by lane admission and doctor): catalog check and zero-turn `devin acp` `initialize` + `session/new` probe checking `configOptions` model/effort/mode and stderr fallback warning; overlay strips `agent.model` | `test_devin_acp.py` fallback, collapsed-family, speed, mode and grouped-options tests; `test_audit_doctor.py` ACP fallback doctor test | `devin acp --model` fails closed on unavailable models instead of silently substituting another model |
| Cline ≥3.0.76 defaults non-interactive `--auto-approve true` to `yolo` mode (forcing `submit_and_exit` and wrapping `run_result.text` with `"Submission recorded (...): "`), while `--data-dir` overrides `CLINE_PROVIDER_SETTINGS_PATH` and breaks OAuth | `cline.launch()` passes `--act` (exact-token checked in `cline.FLAGS` via `--help`) with `--auto-approve true`, `CLINE_SESSION_BACKEND_MODE=local`, `CLINE_DATA_DIR`, isolated `global-settings.json` (`autoUpdateEnabled: false`, `telemetryOptOut: true`) and `CLINE_PROVIDER_SETTINGS_PATH`; `freeroster.load()` skips `adapters.DEFERRED` while preserving explicit `--add` (act mode retains wider native tools; packet limits stay instructions) | `test_cline.py` `--act`/token-check/local-backend/global-settings tests; `test_freeroster.py` deferred exclusion & doctor tests | Cline headless `--act --auto-approve true` with `CLINE_SESSION_BACKEND_MODE=local` is no longer needed because headless defaults return plain final-message completion in-process without `submit_and_exit` |
| Viktor MCP/API runs deliver `result.markdown` exclusively via an internal terminal response tool that ends the run immediately (`list_messages` exposes no assistant text), so local-CLI `"final message after all tools"` instructions can make Viktor submit a stub pointer and terminate without printing the review | `run.VIKTOR_DELIVER` omits local-CLI `"after all tools"` phrasing and overrides `PROMPT.md`; `viktor.package_packet()` appends `DELIVERY_REMINDER` after `--- END OF STAGED PACKET FILES ---` and defaults `preamble` to `run._message(..., "viktor", ...)`; `viktor.exec_lane()` retries read-only `get_run_result` on transient transport errors and fails closed on empty markdown without retrying turns or promoting `list_messages`/artifacts | `test_viktor.py` delivery/packaging/nested-wait/stub tests; sanitized `tests/fixtures/viktor-wait-*.json` | Viktor MCP exposes plain post-tool assistant completion in `get_run_result.markdown` without terminating on a response tool call |
| Fixed right-column Herdr splits crush panes when `N > 3`, single-tab caps forced ordinary multi-provider runs silently into headless, sequential split+run causes `SIGWINCH` storms, cosmetic `pane rename` errors aborted unlaunched panes, stale bindings could drift before split, and pane shells could inherit orchestrator env/secrets | `herdr.plan_layout` selects `side_column` (`N <= 3` on `>= 176x14` when cells `>= 66x12`), balanced multi-tab `tab_grid` (1–4 tabs on `>= 100x14`, `<= 3` rows/tab, cells `>= 72x12`, zero empty panes), or `headless` (recording `herdr_fallback` in `run.json` and emitting `HERDR FALLBACK TO HEADLESS — <reason>` at launch); `herdr.verify_live_binding` re-checks `pane_id + terminal_id` via `pane get` right before Phase-1 creation; Phase 1 creates all panes with `--env XCHECK_LANE=1` before Phase 2 runs `pane run` ahead of best-effort cosmetic `pane rename`; `close_unlaunched_orphan` closes only strictly unlaunched, unlocked panes lacking `launched.json`/`exit.json`; `clean_shell_command` wraps runners in `/usr/bin/env -i` with a non-secret allowlist and `lane.run_lane` scrubs `os.environ` and records `launched.json` under the life lock | `test_herdr_layout.py`, `test_xcheck.py` `HerdrOwnership` | Herdr provides native atomic multi-pane transaction and clean-env launch primitives with equivalent fail-closed invariants |
| Leading `PACKET.md` phrasing biases reviewers toward confirmation, majority-voting drops high-value singleton findings, and fixed evidence ordering introduces position bias in packaged remote packets | Non-blocking `validate.lint_packet_neutrality` on `PACKET.md` prose (ignoring code blocks/spans); optional fenced `xcheck-findings` extraction (`validate.extract_findings`) aggregated by `blind.summarize_findings` with same-family deduplication, explicit singleton preservation, and pairwise family Jaccard diversity (opaque pre-reveal, attributed on reveal); deterministic per-lane `order_seed` evidence permutation in `viktor.package_packet` keeping `proof_target` strictly last | `test_packet_preflight.py`, `test_blind.py` `StructuredFindingsAndDiversity`, `test_viktor.py` | Reviewers and remote packagers are demonstrably invariant to prompt framing and document ordering |

For changes, identify the affected rows and native fixtures first. Preserve the
requirements even when deleting the mechanisms. Run focused failing-before
regressions, then the full suite. A changed transport or permission contract also
needs the protocol's live qualification in both placements; fixture success is
not proof of current vendor behavior. Do not repeat a model review merely to
ratify a deterministic repair.
