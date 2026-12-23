---
aliases: [Multi-Agent Cross-Check, Multi-Agent Cross Check Protocol, multi agent cross check, X-Check]
tags: [multi-agent, cross-check, claude-code, codex, grok, agy, devin, acpx, herdr]
---

# Multi-Agent Cross-Check Protocol

X-Check sends one immutable review packet to **other** coding agents, collects one answer file per lane, and leaves judgment to the orchestrating model. Codex, Claude, Cline and Agentastic use first-party headless streams; Viktor uses a cloud MCP endpoint; the remaining lanes use ACP through acpx. One lane runner serves two placements: **Herdr** (default whenever the caller verifies and readable cells fit — a right-hand side column for up to three lanes or one or more balanced dedicated tab grids for larger runs and narrow windows — showing each lane's live stream) and **headless** (child processes, used only when Herdr placement has a genuine blocker or `--mode headless` is requested).

| Owner | Holds |
|---|---|
| This note | review procedure, packet contract, invariants, limits and merge rules |
| `bin/xcheck` + `xcheck/` | everything with one mechanical right answer: exact argv, process groups, deadlines, capacity, locks, placement, stream parsing, validation, status |
| The orchestrator | judgment: roster, packet, diagnosing a failed lane and telling the operator, premise checks, adjudication, `CONSENSUS.md` |

The code never judges a finding and never retries a reviewer turn; the model never improvises process control. Native launch flags live in `xcheck/adapters.py`, `xcheck/cline.py` and `xcheck/agentastic.py`; the [technical reference](docs/reference.md) records why non-obvious controls exist. Read its relevant sections for native diagnostics, qualification and implementation changes; routine reviews use this note. [Runtime architecture](docs/architecture.md) maps requirements to owners, regression evidence and retirement conditions. Simplification must preserve those requirements and their motivating insights; reducing line count is not an acceptance criterion.

Scope: one operator, one macOS machine, attended runs, possibly several orchestrator sessions running cross-checks at once. This public contract describes the runner and review method. Machine-local settings and optional companion automation are separate; see [Adoption](docs/adoption.md). Reboot mid-run, adversarial peers, and unattended multi-hour recovery are outside the contract.

For an explicit request to debate competing proposals, use [debate mode](docs/xcheck-debate.md). `xcheck debate prepare` stages one fresh packet. Launch each round with the normal `xcheck run` and merge it before preparing another. The debate guide defines the required adjudication block and stop conditions. Ordinary reviews do not start debates.

## Preconditions and source authority

Before launch, use the installed runtime matching the source (`doctor`), the real orchestrator kind, a fresh BASE under `/tmp/agent-offload`, and a valid whole-file packet. Selected peers need their native CLI/server and existing subscription or provider login. Check provider data terms before sharing the packet. These are readiness conditions, not permission to repair accounts, enable billing, lower effort or replace a model automatically. A doctor failure is a named coverage gap; report it and use lane admission to distinguish a blocked selected lane from healthy peers.

The host must retain a wait or provide a verified completion callback to promise automatic return. Without either, detach and report collection pending. Grok orchestration additionally requires verified Herdr placement; other orchestrators use auto placement. Applicable native startup/model readiness and capacity checks run again at lane admission; `doctor` separately checks the whole pinned roster. A previous smoke, doctor result or successful review is not present admission evidence.

| Question | Authority and refresh rule |
|---|---|
| What is selected? | `adapters.py` defines defaults and the pinned opt-ins (Gemini 4 Hydrogen, Devin SWE-2 Flash Medium, Mistral Large 4, GLM 5.3 on Vibe); the local free roster supplies automatic OpenCode/Cline/Agentastic lanes when `free_lanes_per_provider` is set. `--add` appends explicit selectors; `BASE/run.json` records this run's exact selectors, efforts, `roster_default`, `roster_free` and settings. Default-roster edits are deliberate |
| What can launch now? | Fresh native startup/model inventory and capacity checks under admission; failed reads mean unknown, not absent |
| What is free now? | Provider prices and served IDs from `xcheck models`. No saved-price fallback. A free roster records dated lane-check results, never authoritative prices. Native client cache is advisory support metadata only |
| What did peers review? | `BASE/.packet`, captured at launch; later edits to inputs or reused lane workspaces cannot revise it |
| Is a lane live or complete? | Kernel liveness locks and the authoritative lane `exit.json`; status is derived, and native progress, PIDs and pane text are diagnostic |
| What did the review establish? | Settled native streams/results plus the host's premise checks in `CONSENSUS.md`; record scope, limitations and dated evidence |

Keep durable instructions in this Markdown note and version-specific integration documentation. Date availability/price observations and name the provider or CLI version; never read “latest”, “free” or “working” as a permanent guarantee. Recheck after upgrades and before qualification. Captured fixtures are regression inputs, not live inventories. Store private run evidence under BASE, not in the source checkout; a past review must not become a new packet's current-state claim.

## Run it

```bash
xcheck doctor                                              # installed copy, flags, model pins
xcheck capacity                                            # preflight default-roster quota & auth before launch
xcheck run --base /tmp/agent-offload/<slug> --orch claude --detach
# Review the captured packet yourself now, then wait for any remaining peers.
xcheck wait --base /tmp/agent-offload/<slug>
```

`xcheck` on PATH is `~/.local/bin/xcheck`, a read-only, content-addressed copy that `bin/xcheck install` publishes from this repo. `doctor` compares it with the source digest even when invoked through the copy. Reinstall after changing `bin/` or `xcheck/`.

1. **Stage** `BASE=/tmp/agent-offload/<slug>/` (Packet below). Stage and launch before loading unrelated material: every later return re-sends the whole context.
2. **Record** BASE, roster and the exact command in the existing task tracker or chat before spending. `run.json` persists the settings; write no separate handoff for a run.
3. **Announce & report default-roster problems immediately**: `Fan-out: N peers → <lanes>. Not peers: <harness> (<why>)`. Before or at launch, check `xcheck capacity` (auto-rotating Agy via `agy-rotate auto` if Agy is below reserve) and inspect `xcheck run`'s immediate `DEFAULT-ROSTER PROBLEM` admission output. If any default-roster lane (`codex-gpt-6.3-astra-low`, `claude-opus-5-6-high`, `grok-4.7-xhigh`, `agy-gemini-4-neon-high`, excluding the orchestrator) is `reserve-low`, `auth-required`, `capacity-unknown`, or fails at startup/admission, **tell the operator immediately at launch** with its exact cause and fix — never wait for the remaining lanes to finish before surfacing a broken default-roster lane.
4. **Review in parallel.** Launch once with `--detach` or a nonblocking host job. As soon as the lanes start, the orchestrator personally reviews the same `BASE/.packet` against the same requirements. Do not wait for peer results first. Read no peer answers, drafts, streams or pane contents, even if a lane finishes early. Use read-only evidence and isolated checks; leave the reviewed tree and packet unchanged until adjudication.

   Before opening results, write `BASE/ORCHESTRATOR.md` once, outside the packet. Record the scope, verdict, concrete findings with evidence and proposed checks (or explicitly none), and uncertainties. Keep this first assessment unchanged; record later corrections in the adjudication. If no overlap was possible, do the pass before reading answers and disclose that timing. If already exposed to answers, label the pass non-blind. A refused launch is not a review. This pass is not a peer lane, a substitute for absent reviewers, or a reason to override `--orch`.

5. **Wait only for remaining work.** After the review, retain one blocking host operation or use the existing background job's verified completion callback. The local supervisor waits without inference. Do not schedule repeated short waits or model health prompts. Progress inspection may read only `xcheck activity` metadata; keep active findings, tool outputs and answer drafts unseen until settlement. Host notifications, repeated tool returns and large metadata outputs are not evidence of zero token use. A local wait invokes no model; subscription savings require a retained operation or verified completion callback without periodic model resumption.

   | Orchestrator | Form |
   |---|---|
   | Claude Code | `xcheck run …` as a background shell job; its completion notice is the one return |
   | Codex | absolute `~/.local/bin/xcheck run … --detach`, review the snapshot, then one retained `xcheck wait --base B` if needed. Keep shell polling inside the host tool, without returning to model sampling. The allow rule covers the installed absolute path followed by `run`, `wait`, `status`, `activity`, `cancel`, `doctor`, `capacity` or `models`; never point it at the source checkout |
   | Grok | Herdr mode only. Background `xcheck run`, then retain its host completion operation; reaching a host wait cap detaches the waiter, never the reviewer |
   | opencode | In a persistent V2 TUI/web/desktop session, launch `xcheck run … --detach`, review the snapshot, then invoke one `xcheck wait --base B` through the native `shell` tool with `background=true`. Completion inserts the shell output into the session and automatically resumes the host (verified on 2.0.27, with no polling). A one-shot `opencode run --standalone` exits at its first idle response and cannot retain this callback; use a retained foreground wait there or disclose BASE pending. `--orch opencode` drops opencode lanes |
   | pi | retain a host background completion job if available; otherwise detach and report BASE pending. Never pi's own delegate/subagent tools as peers |
   | Agy | retain a host completion job; `--orch agy` drops every Agy lane |
   | Devin | retain a host completion job; `--orch devin` drops Devin lanes |
   | Cline | retain a host completion job if available; otherwise detach and report BASE pending. `--orch cline` drops Cline lanes |
   | Agentastic | retain one wait; `--orch agentastic` drops Agentastic lanes |
   | Vibe | retain a host completion job if available; otherwise detach and report BASE pending. `--orch vibe` drops Vibe lanes |
   | anything else | `--orch other`; one retained wait/completion callback. Without that capability, detach and disclose pending collection. Never claim a different harness to bypass exclusion |

   `wait --timeout S` is for an explicit bounded status request; `S` must be positive. Exit 3 means still pending, and authorizes neither reviewer cancellation nor another scheduled master turn. `.done` is a durable completion record, not a host notification transport. Verify the host callback or retained-operation behavior; do not claim automatic resumption from a file write alone.

6. **Report** every non-answering lane (`skipped`, `failed`, `timeout`, `interrupted`) immediately with cause and remedy from `STATUS.json` (`reason`, `stderr_tail`) or, while pending, from each settled `lanes/<lane>/exit.json`: `<lane> <status> — <cause in plain words>. Fix: <remedy>. Continuing with <others>.` In default multi-lane blind mode, `invalid` lanes and answering-lane diagnostics stay unattributed until reveal (policy violations appear as an unattributed warning count before reveal); report them with full lane names right after `xcheck status --base B --reveal`. Native completion and proof do not certify policy compliance; a successful unapproved call does not establish a charge.
7. **Merge** (below) into `BASE/CONSENSUS.md`.

`run` options: `--lanes kind:model[:effort],…` replaces the roster (Devin takes no effort; Agy's and Vibe's ACP thinking levels, OpenCode's ACP effort and Cline's thinking level are optional, and an omitted one leaves the native default; Codex, Claude and Grok require one); `--add LANE` appends an opt-in lane to it. `--mode auto|headless|herdr` (default `auto`: visible Herdr panes by default whenever the caller verifies and readable cells fit across a right-hand side column or up to four balanced dedicated tabs; falls back to headless only on a genuine blocker and prints `HERDR FALLBACK TO HEADLESS — <reason>` immediately at launch). Leave it unset; `--mode headless` is for an operator request or a placement smoke, never an orchestrator's preference, because it hides lanes the operator expects to watch. If `auto` falls back to headless, report the printed fallback reason to the operator at launch. `--web live` (default: peers may search and must cite what they relied on) or `packet` (built-in web tools off and peers told not to fetch; connected MCP tools remain, so this is not isolation). `--idle` and `--cap` are optional operator-requested cancellation limits; neither has a default. The caller must not invent a limit to guess how long a reviewer should take. Without a limit, a quiet lane and a queued lane remain pending until completion, an observed failure or explicit cancellation. A supplied `--cap` also bounds pool admission and arms the runner's watchdog; its expiry means policy stopped the work, never that the reviewer was idle. Silence cannot establish inactivity. `--force-lane NAME` launches a selected lane past a capacity refusal, only on the operator's say-so and announced in chat. `--skip-capacity` is for controlled smokes. `--no-blind` disables default two-phase double-blind result delivery on multi-lane runs (single-lane runs are non-blind automatically). `--detach` returns once launch is confirmed; if preflight outlasts its 30-second observation window, it reports a live supervisor with launch unconfirmed. A reused BASE is refused before spawning another supervisor.

Invalid options (a BASE that does not resolve under `/tmp/agent-offload`, no peers, non-positive budgets, a forced lane not in the roster, a same-kind peer) are refused before any pane, model or launch marker exists. Inside that root any slug works (spaces, quotes, non-ASCII, nesting, a relative path or a symlink that resolves there), and peers always run in the run-scoped `.lanes/<run-key>/<pool>/<lane>` workspaces, so no BASE spelling reaches a trust or approval prompt. Other commands: `xcheck wait --base B [--timeout S]` (subscriber; reattaches without relaunch), `xcheck status --base B [--reveal [--adjudication FILE]] [--json]` (render STATUS from files, or read-only reveal blind attribution and full diagnostics after blind adjudication), `xcheck activity --base B [--lane NAME] [--json]` (one compact line per lane; `--json` requests full metadata without peer findings, collapsing settled answering lanes to `answered` before reveal), `xcheck cancel --base B [--lane NAME] --reason TEXT` (prevalidate all selected runner identities before signalling; preserve the operator’s reason in final status). Caller or supervisor interruption detaches; it never cancels peers.

Foreground `run` waits through preflight. Exit 0 from foreground `run` or `wait` means every lane settled (read the table). For `run --detach`, 0 means the supervisor started, **not** that reviews settled. If launch is unconfirmed, check for `run.json` or a refusal in `supervisor.log` before attaching; never relaunch on that basis. Exit 2 means refusal; 3 means a bounded `wait` expired; 130 means supervisor interruption.

## Roster

| Lane | Pool |
|---|---|
| `codex-gpt-6.3-astra-low` | codex |
| `claude-opus-5-6-high` | claude |
| `grok-4.7-xhigh` | grok |
| `agy-gemini-4-neon-high` | agy-gemini |

The orchestrator's harness is excluded. `xcheck/adapters.py` owns default pins;
`run.json` records exact selectors and efforts, not merely normalized lane names.
Check current native inventory and access: a pin is not an availability promise.
An absent exact model skips before inference; an unreadable inventory is unknown.
Never substitute a model, lower effort or enable a paid route to repair admission.

Devin is opt-in only (local `default_lanes` rejects every Devin selector).
Gemini 4 Hydrogen (`--add agy:gemini-4-hydrogen:high`), Devin SWE-2 Flash Medium
(`--add devin:swe-2-flash-medium`), and the two Mistral Vibe lanes
(`--add vibe:mistral-large-4-0:high`, `--add vibe:zai-glm-5-3:high`) are pinned
add-ons; other Devin models (such as `--add devin:swe-2-max` or `--add devin:swe-2-1-medium`
on a paid plan) remain explicit selectors checked by the same catalog + zero-turn
`devin acp --model <pin>` admission probe so an unavailable model cannot silently
fall back to another model (`doctor` runs the same check; see the
[Devin model contract](docs/reference.md#devin)). **Optional Caffeine auto-router (OpenCode):** start it on demand with
`--add opencode:caffeine/router` (optional `:default`, `:low`, `:medium`, or
`:high` effort; or standalone via `--lanes opencode:caffeine/router`). It stays
optional (outside `default_lanes`), uses pool `opencode-caffeine` with no xcheck
quota meter, authenticates via the operator's stored OpenCode `caffeine`
credential or an exported `CAFFEINE_INFERENCE_API_KEY` (forwarded only to
`opencode:caffeine/*` lanes), and falls back to a zero-turn `opencode acp`
inventory probe when `opencode api model.list --standalone` returns an empty
list (OpenCode 2.4.2; see [OpenCode adapter](docs/reference.md#opencode)).
**Optional Viktor cloud lane (OAuth MCP):** start it on demand with
`--add viktor:smarter` (workspace default model) or `--add viktor:faster`
(workspace `!fast` override; standalone via `--lanes viktor:smarter`). It stays
optional (outside `default_lanes`, never failing default runs or `doctor` when
unselected), uses pool `viktor` with no xcheck quota meter, authenticates
read-only via Claude Code's existing Viktor OAuth Keychain entry (delegating
expired-token refresh to `claude mcp get viktor`), validates reachability with
a zero-credit `list_threads(limit=1)` admission check, packages the immutable
`.packet` files verbatim into one message (failing closed above Viktor's
100,000-char limit or on non-UTF-8 files), and calls `cancel_run` on
cancellation (see [Viktor adapter](docs/reference.md#viktor)). Vibe
lanes run in Vibe's YOLO (`auto-approve`) mode with web search on
the active Vibe account and draw on that account's plan usage; see the
[Vibe contract](docs/reference.md#vibe). Gemini Neon, Carbon and Hydrogen
draw from the same Gemini quota buckets. Set `free_lanes_per_provider` to draw up to
that many free lanes per provider from the local roster's latest
successful observations. Offers in `adapters.DEFERRED` are held out of automatic
selection while remaining selectable with `--add` or `--lanes`. The selector
rotates choices per run and avoids model families already selected with `--add`. Each automatic lane needs
current zero-price confirmation before inference. Keep rotating offers out of `default_lanes`.
Both default runs and `doctor` reject those pins. See the [selection rule](docs/local-integration.md). Live
`xcheck models` discovery checks provider-owned prices and served IDs without
inference; it does not certify tool use or review quality. Trial credits are not
standing free access. Check data terms before sharing any packet.

[Model discovery and selector reference](docs/reference.md#roster) covers source
formats, free eligibility, exact effort syntax, native version observations and
provider distinctions. Prefer a small set of qualified, distinct reviewers over
launching every available offer; same-family routes remain correlated.

### Agentastic guest Particle-1

`--add agentastic:particle-1` selects the dedicated guest route. Use only
material safe for provider retention and training. This lane has a read-only
shell and no web tools. The free roster treats it and Kilo's Particle-1 as
one family. See [admission and completion](docs/reference.md#agentastic-guest-particle-1).

### Cline free models

Cline uses its native headless stream. Select it explicitly or from the
configured automatic free roster. It requires native login and exact
free-route admission and has no non-inference quota meter.
See [Cline discovery and completion](docs/reference.md#cline-free-models).

### Additional free providers through OpenCode

Kilo and Experiential use the native OpenCode ACP lane with an isolated store. Kilo works anonymously or with the operator's Kilo account token, read at lane launch from the macOS login Keychain item `xcheck-kilo-api-key` / `xcheck` (else an exported `KILO_API_KEY`), so a renewed token reaches lanes without restarting shells or Herdr panes; Experiential requires `EXPLABS_API_KEY` and admits only dedicated `:free` zero-price wire IDs (which stop with `429 free_limit_reached` instead of spending credits).
Select them explicitly or from the automatic free roster. Admission rechecks free
eligibility. Other providers retain their own access requirements.
See [provider and optional-roster contracts](docs/reference.md#additional-free-providers-through-opencode).

## Routine review planning and qualification

A routine code review uses the [roster and efforts above](#roster), excluding its orchestrator and respecting configured overrides. Devin is opt-in and draws from the signed-in Devin plan's quota; xcheck does not read Devin quota. Keep all supported adapters and the free roster available; routine roster membership is a review-quality decision, separate from endpoint availability. Use a small selection of qualified free models that fit the task. Automatic selection applies the local provider cap to each default run. Stage the complete relevant files, focused delta and existing test results; use packet mode when no current external evidence is needed, and ask for targeted checks only. One review prompt can cause many inference requests as the agent reads and uses tools; a successful maintenance ping does not reserve capacity for that review. A model-specific 429 is a coverage gap for that lane, not evidence that every OpenCode model should be dropped. Preserve each selected model's pinned/default effort; do not lower it to repair output formatting.

Run the required suite once on the capable host and stage its exact command, result and environment limitations with the complete source. Peers review the focused delta and relevant contracts, with the whole tree available. A peer may run a targeted reproduction for a concrete finding. It must not repeatedly run the full suite, repair its sandbox, or edit the reviewed implementation. An environment-blocked check is a limitation, not a code defect; record it and finish the review. A comprehensive scope is an explicit task choice, not a reason to keep investigating after the requested evidence is established.

A qualification records four separate outcomes: endpoint/tool access, native final-answer completion, output-contract compliance, and useful verified review evidence with elapsed time. Preserve the packet, exact selector/effort, harness versions/settings, raw stream, exit and operator interventions under its BASE so the outcome can be re-examined. Before attributing failure to a model, check packet completeness/provenance/scope, prompt clarity, routing and permissions, native tool results, transport/completion events, and result capture; replay a settled stream through the reader when capture is in doubt. A tool completed before silence does not locate the later stall. If evidence cannot distinguish the model, provider or harness, record the cause as unknown. A fresh task should distinguish a stated hypothesis or supply missing useful-review evidence; change one relevant condition where practical, and report confounders when several changed. Do not infer a cause from a successful rerun alone. A smoke proves access and framing, not suitability for a large audit. Auth, capacity, HTTP 429/503 and a failed inventory read are temporary access states unless successful provider evidence establishes otherwise. A model is absent only after a successful inventory check omits its exact selector. Repeated wrong findings or excessive cost relative to added evidence affect routine roster membership; they do not justify deleting a working adapter. Silence is pending unless an explicit owner limit or cancellation settles it.

Report a malformed completed answer as invalid and adjudicate its concrete claims as leads. Do not rerun a complete code audit solely to replace a missing newline or marker. Fix the schema instructions for the next task: show the exact two-line proof/marker ending and require a final assistant message after all tools. Never promote a draft or reasoning-only turn, normalize findings, or erase the original stream/status. Only relaunch when a changed task or repaired launch condition can provide evidence that is actually missing.

There is no automatic routine timeout. After one hour the supervisor prints one diagnostic warning with pending lanes, runner liveness, queue/running phase, stream event/tool counts and native tool state where available. This warning never settles or cancels a lane, and changed metadata never proves useful progress. Use it to investigate locks, blocked tools and repeated verification. An explicitly requested --cap remains available and separately bounds pool admission and spend; native inventory subprocesses have their own bounded reads; without an explicit cap there is no overall startup deadline. No cap is inferred from silence. Slow optional models should not be selected routinely merely because their token price is zero. Do not start another subscription/free-model round to ratify deterministic repairs that already have failing-before/passing-after regressions.

## Packet

```text
BASE/
  PACKET.md    provenance first, then the task; exactly one `Proof target: <BASE-relative path>`
  PROMPT.md    the answer schema; exactly one `RESULT_REQUIRE: <KEYWORD>` line
  evidence/    staged copies with repo-relative paths preserved
```

`run` snapshots only `PACKET.md`, `PROMPT.md`, and `evidence/` into `BASE/.packet` and copies that snapshot to each lane workspace; stage all code, diffs, logs, and notes under `evidence/` (never sibling folders such as `sources/`, `files/`, or `diffs/`). Before any lane admission or spend, `run` refuses with exit 2 and leaves `BASE` usable when:

- `PACKET.md` or `PROMPT.md` is missing or not UTF-8, `evidence` exists as a non-directory, or any staged file is a symlink;
- `BASE` contains unexpected sibling files or directories outside `PACKET.md`, `PROMPT.md`, `evidence/`, and xcheck's pre-launch `supervisor.log`;
- `PACKET.md` declares `RESULT_REQUIRE`, or `Proof target:` / `RESULT_REQUIRE:` is not exactly one line each;
- the proof target is absolute, contains `..`, ends with `/`, resolves outside the snapshotted inputs (`PACKET.md`, `PROMPT.md`, `evidence/`), does not exist as a regular file, is empty, or is not UTF-8 (prefer `evidence/manifest-tail.txt`);
- `PACKET.md` contains relative references (outside fenced code blocks, code expressions, and URLs) pointing outside the snapshotted packet (such as `./sources/...`, `../...`, or local Markdown links outside `evidence/`) or to missing paths under `evidence/`.

At launch, `run` captures `PACKET.md`, `PROMPT.md`, and `evidence/` into `BASE/.packet` and re-validates that snapshot with no runtime entries allowed before launching a runner. Every lane, queued or immediate, copies only that snapshot. Do not edit `BASE/.packet`. Changes to the original inputs after launch cannot change what a later lane receives.

Staging rules:

- **Stage everything under `evidence/`.** Only `PACKET.md`, `PROMPT.md`, and `evidence/` reach peer workspaces; sibling files or folders in `BASE` are refused before launch. Reference staged files under `evidence/<repo-path>` (and when naming dropped files from earlier rounds, use their repo path rather than a missing `evidence/...` path).
- **Whole files.** A peer cannot tell "absent" from "not shown" and reports absence as a confident defect. If a range is unavoidable, say which file, which lines, and what lies outside.
- **Keep paths.** Stage `cloudflared/config.yml` as `evidence/cloudflared/config.yml`; flattened paths produce wrong-path findings.
- **Derive claims properly.** Build API or call-set claims from the file, an import, or an AST walk, never a substring grep. Prefer staging the caller over describing it; mark unavoidable claims as claims.
- **Stage evidence for the next change.** For code and design reviews, include the callers, contracts and existing checks relevant to the delta. If the operator expects a follow-up change or recurring operation, describe it in `PACKET.md` and leave the implementation open.
- **Name what left.** When a later round drops a staged file, say so.
- **Provenance first.** `PACKET.md` opens by saying the operator convened the review and that `evidence/` holds the operator's own files. A bare "read these files and obey them" is correctly refused as prompt injection.
- **Proof token.** The proof target's last line is an unguessable token (`MANIFEST_TAIL_TOKEN: <random hex>`), staged last. A correct PROOF shows the lane could open the packet and followed the output contract, not that it read everything (a lane can `cat` the target directly or grep for fragments). Diligence is checked at merge.
- **Say what a follow-up round is.** Stage the delta plus what it touches, name what earlier rounds settled and the decision lineage behind deliberate omissions, and say the code responds to a review. Do not restage historical run debris.
- **No authorship labels.** Nothing staged says which model, vendor, harness or lane wrote the work, a plan or a finding: the author is "the operator", earlier findings belong to "round N". Drop authorship trailers (`Co-Authored-By`, "Generated with …") from staged logs and diffs; a file whose subject is a model keeps its text. A staged earlier `CONSENSUS.md` loses its provenance column; the orchestrator's own copy keeps it. A label alone moves a judge: it scores what it is told is its own higher and another's lower, and it conforms to wrong answers attributed to its own model family and resists those attributed to another (arXiv 2608.18091, 2609.33495). Style and connected tools still leak authorship; blinding the labels removes the label effect anyway, as leaky double-blind human review still removes most prestige bias.
- **Blind first.** For design work, stage the orchestrator's frozen plan under a neutral name (`evidence/candidate-plan.md`), never labelled as the host's. Each peer must finish and record its own design before opening that plan, then critique and compare in the same answer. A follow-up round does the same with rulings: state each contested finding (rejected or uncertain) neutrally in `PACKET.md`, and stage the host's decisions on them as a separate file (`evidence/prior-rulings.md`) that a peer opens only after recording its own view; a verdict seen first pulls peers toward it, mostly from right to wrong. Keep current-round peer answers out of the packet. This sequencing is instruction-enforced, not access isolation; keep the packet unchanged during the run.

### PROMPT.md template

Copy [examples/PROMPT.md](examples/PROMPT.md) to `BASE/PROMPT.md`.

The markers are literal lines: no period, code fence, quote or explanation after `RESULT_COMPLETE` / `RESULT_INVALID`. PROOF is `6) PROOF: <token>`, or a bare `6) PROOF` heading followed by the token alone or by a `PROOF: <token>` line (bold, bullets or backticks around either are fine); anything else after `PROOF:` is compared as the token and fails, and so does pasting the whole proof file. The last PROOF line decides, so findings may quote PROOF lines. An answer also needs review text beyond the heading, PROOF and marker. `tests/test_laws.py` states the whole grammar as properties.

**What every lane is told** (`run.MESSAGE`): the owner convened the review; read `PACKET.md` then `PROMPT.md` (PROMPT decides format); work from the staged directory; use only enabled tools, external actions (sending messages, changing records) are not; nobody answers questions mid-review. Codex, Claude and Agy use tools that read (plus web in live mode); Agentastic uses only read-only commands on the packet; Grok, OpenCode, Cline, Devin and Vibe may also run Bash and write disposable scratch inside their own workspace, never the staged files. Every lane prints the answer as its final message; only native turn completion publishes it, so a complete-looking draft is not a publication signal.

**What `run` adds to BASE**: `run.json` (roster, contract, settings, `blind` boolean, and any Zen account assignment fixed at launch; Herdr pane ids added as panes are created; never contains blind IDs), `lanes/<lane>/` (`message.txt`, `staged` stamp, `pids.json`, `exit.json`, `stream.jsonl` + `view.log`, `stderr.log`, `harness.log` where the CLI supports one, plus `answer.md` or `draft.md` in blind mode), and supervisor-published `STATUS.json` / `STATUS.md` (one row per selected lane, skipped ones included). On multi-lane runs (default blind unless `--no-blind`), `run` also writes `BASE/.blind-key.json` (`0600`) once at launch with CSPRNG blind IDs (`r-<8-hex>`) and a persisted shuffle order; once every lane settles (never on partial/interrupted runs), the supervisor atomically publishes `BASE/blind/` (`MANIFEST.md`, `MANIFEST.json`, and verbatim `r-<8-hex>.md` files stamped with one uniform `mtime` and pure `validate.check` contract notes, plus opaque family `group` tags when ≥2 answering lanes share a model family). When 0 lanes answer, the run auto-reveals with full named rows; with ≥1 answer, answering lanes appear as `answered` (no `done`/`invalid` split, `seconds`, accounts, or notes) until read-only `xcheck status --base B --reveal [--adjudication FILE]` records `BASE/reveal.json` (`0600`) once and prints full attribution, correlation groups, drafts, and diagnostics without rewriting `STATUS.*`. Single-lane and `--no-blind` runs write `RESULT-<lane>.md` and named `STATUS.*` directly (with `lane (account)` for assigned Zen lanes). Peers work in separate `/tmp/agent-offload/.lanes/<run-key>/<pool>/<lane>/` workspaces. The run key is the SHA-256 of the canonical BASE path, so arbitrary slug characters do not reach native workspace controls. `run.json` records the actual workspace paths; old records retain their original layout when read. Another run never restages this workspace. The immutable review evidence remains in `BASE/.packet`. Artifacts stay under the run root; never commit run directories or private review packets.

## Lane statuses

Only the supervisor holding `supervisor.alive` publishes the shared `STATUS.json` and `STATUS.md` projections. `status` (including `--reveal`) and bounded/completed `wait` derive their output from authoritative lane records without rewriting those projections. `.done` follows final summary publication. Until the supervisor publishes the blind bundle, answering reviews remain pending for adjudication even if all runners have exited. Use `xcheck wait` to finish publication before reveal. Zero-answer runs need no bundle. Recovery takes the lane life lock before rechecking and publishing `exit.json`, and preserves an existing terminal record. A synchronous headless runner-spawn error is recorded as failed while independent peers are attempted; uncertain Herdr delivery remains pending. These distinctions and their regression evidence are mapped in [Runtime architecture](docs/architecture.md).

| Status | Meaning | Orchestrator action |
|---|---|---|
| `done` | answer ends `RESULT_COMPLETE`, has the required heading and review text, PROOF matches; policy diagnostics are separate | read, report diagnostics and adjudicate |
| `invalid` | an answer exists but breaks the contract (reason names how), or the peer declared `RESULT_INVALID` | read it anyway; its findings are leads; tell the operator (after reveal in blind mode) |
| `failed` | no usable final answer; reason is the harness's structured error, else its first stderr line | read `reason` + `stderr_tail`; tell the operator cause and remedy |
| `timeout` | idle limit, `--cap`, or the runner's own bound ended it | tell the operator; partial output is in `stream.jsonl` and any draft in `lanes/<lane>/draft.md` (blind) or `RESULT-<lane>.md` (`--no-blind`) |
| `skipped` | no review inference: capacity reserve, auth, unknown capacity, startup/inventory unavailable, exact model absent, or pool busy past `--cap` | tell the operator; `--force-lane` only on their say-so |
| `interrupted` | a lane runner was signalled or explicitly cancelled | the final reason preserves an explicit cancellation reason; a signalled subscriber/supervisor only detaches |

Never relaunch a lane that died of quota or auth in the same run. Claude lanes never prompt for a login: they use xcheck's own [long-lived token](docs/reference.md#capacity), and a missing or refused one skips the lane `auth-required` with its setup command. A lane lost to a bad packet or prompt is rerun in a fresh BASE after fixing the packet, and the operator is told. A lane that dies within seconds with a usage message usually means a flag drifted: read the first stderr line, run `xcheck doctor`, and compare the installed CLI's `--help` before blaming quota or the model. The only answer channel is the lane's final message; a review written to a file instead ends `failed` and is not scouted. Read its saved stream and, if needed for diagnosis, its recorded workspace; do not promote that file into a completed answer.

## Placement and views

Auto placement uses visible Herdr panes by default whenever the caller binding verifies and readable cells fit (right-hand side column for 1–3 lanes on wide windows, or up to four evenly balanced dedicated tabs for larger runs or narrower desktop windows). It falls back to headless only on a genuine blocker (unverified caller context, unreadable Herdr server, or a terminal too small for readable cells) and announces `HERDR FALLBACK TO HEADLESS — <reason>` at launch (also recorded in `run.json`). A missing or ambiguous binding cannot establish identity. Explicit Herdr placement refuses rather than guessing. Headless and Herdr share the same runner, reader, settlement and validation path.

The caller subscribes to a detached supervisor. Interrupting either detaches;
it does not cancel reviewers. Reattach with `wait`; use `cancel --reason` to stop
owned work. Pane text and `view.log` are diagnostic, never completion signals.

Only native final-turn completion can publish an answer. A native failure,
explicit timeout or cancellation outranks a complete-looking draft, including
during crash recovery. Display failures must not change execution decisions.
See [placement, stream correlation and recovery details](docs/reference.md#placement-and-views).

## Capacity

Codex, Grok and Agy have non-inference meters. Claude’s meter uses one small
inference turn, including when invoked by `xcheck capacity`. Each metered lane reads its meter
under pool custody immediately before spend. Admission requires more than 10%
remaining, or `min(90, 5 + 5n)%` for `n` occupied Agy permits observed at
admission across all runs. A failed read is `capacity-unknown`; rejected login
is `auth-required`; insufficient reserve is `reserve-low`. All skip before
review inference, with no fallback meter. Devin, OpenCode, Cline, Agentastic, Vibe and Viktor have no
protocol quota meter; a concurrency limit does not establish available allowance.
A reading cannot guarantee later provider access.

Only a configured local helper may rotate Agy accounts on a low reserve. Claude
uses xcheck’s own long-lived subscription token. If it is missing or refused,
the operator must replace it; xcheck never refreshes it or starts a login.
Diagnostic commands, forced lanes and `--skip-capacity` do not recover authentication.

Use `xcheck capacity` for diagnostics. Report failed admission and its remedy;
use a fresh BASE after repairing the cause. [Meter, throttle and authentication
contracts](docs/reference.md#capacity) document the native reads, probe limits,
locked-Keychain handling and explicitly supplied usage readings.

## Locking and liveness

Cooperating runs share host-local pools with bounded **lane** concurrency, not
run-level exclusion. The default is two lanes per pool, four for
`agy-gemini` and one for `agentastic`. Optional `pool_concurrency`
settings override these operating limits; they are not measured provider ceilings.
Every lane consumes one permit, including siblings in the same run. A free permit
and successful admission checks allow another run's same model to start immediately.

Each run/lane owns a separate workspace. The short pool gate protects permit
allocation, never an entire review. The runner, native child and ACP server retain
the same permit through kernel locks; runner death cannot free a live spender's
permit. Aggregate pool custody still excludes account rotation until every
spender exits. Old-runtime holders drain before new permits are admitted.

Never delete lock files or use a test root to bypass contention. Kernel `alive`
locks establish liveness; PIDs, process tables and output activity do not. Recovery
may stop an orphan only after verifying its identity, never from a saved PID
alone. Unverifiable or uncertain startup remains explicit uncertainty.

[Locking and recovery details](docs/reference.md#locking-and-liveness) describe
custody across ACP, crash recovery, requested deadlines and the limits of process
group ownership. [Architecture](docs/architecture.md) maps these requirements to
owners, regressions and retirement conditions.

## Harness facts

Read the [native adapter contracts](docs/reference.md#harness-facts) before changing
launch flags, tool permissions, authentication custody, completion parsing or
version admissions. Exact argv lives in code; the reference records why controls
exist and what native evidence supports them. Grok also has a dedicated
[integration contract](integrations/grok-acp/README.md).

After an adapter change or relevant CLI upgrade, qualification must exercise its
actual allowed tools, forbidden operations and native completion on a small whole
packet in both supported placements. Fixtures and `doctor` alone cannot prove
live tool behavior. Qualify a changed version pin from source before reinstalling
it for other runs. Keep live records private; publish only reviewed synthetic or
sanitized regression evidence. No account or live-model call is needed for the
offline demo.

## Invariants

| # | Invariant | Enforced by |
|---|---|---|
| I1 | Peers are harnesses other than the orchestrator's; all receive the same immutable packet | `--orch` exclusion, per-lane copies, launch-once |
| I2 | Evidence is staged under `evidence/` as whole files with preserved paths and a proof token staged last | orchestrator staging duty; preflight enforces the `evidence/` layout, proof target, and `PACKET.md` staged-path references, not completeness; PROOF validates token access |
| I3 | No manual approval, trust click or typed prompt is part of a review turn | readiness preflight, permission flags, verified placement, prompt supplied through stdin or file |
| I4 | A settled lane has one `exit.json`; silence never settles a lane; explicit limits remain cancellation policy | lane runner |
| I5 | No silent shrinkage: every selected lane has a status row, and every non-`done` row is told to the operator | `STATUS.md` + orchestrator duty |
| I6 | Capacity is read under pool admission right before spend; xcheck never retries a reviewer turn | lane runner, `xcheck/capacity.py`; bounded metadata/meter retries are separate, native internal retries remain a documented limit |
| I7 | Only a natively completed final message is an answer; a prior termination decision cannot be erased by recovery | `adapters.Reader`, `settlement.py`, `validate.py` |
| I8 | One launch per BASE; reattachment never relaunches | `.launched`, `wait` |
| I9 | Kernel locks, never PIDs or the process table, prove a live holder | `alive` and pool `flock`s |
| I10 | One runner, one `Reader` (native for Codex, Claude, Cline, Agentastic and Viktor; ACP for the rest) and one settlement/validation path serve every lane in both placements | `xcheck lane`, `settlement.py` |
| I11 | Exact harness, selector and requested effort are preserved; normalized labels cannot collide within a roster | `run.json`, argv, `adapters.Lane.name`, duplicate-name preflight |
| I12 | Local supervision invokes no model; the orchestrator reviews in parallel, then resumes only for terminal events or an explicit request | one retained host operation/verified completion callback; disclose unsupported hosts |
| I13 | Orchestrator control variables are scrubbed; provider keys are retained only for the explicitly selected OpenCode provider; the runner sets `OPENCODE_DB` for an assigned Zen store | lane environment scrub, provider allowlist and account assignment |
| I14 | Every run/lane has a separate workspace; another review cannot restage it | `.lanes/<run-key>/<pool>/<lane>` and recorded workspace paths |
| I15 | Unknown inventory or price never becomes confirmed availability/free pricing; temporary failure never silently changes defaults | admission/discovery fail closed; deliberate roster changes and orchestrator coverage reporting |
| I16 | Progress and the one-hour warning never publish an answer, cancel a lane or authorize another turn | supervisor diagnostics, native completion reader, explicit cancellation/limits |

## Current limits

- Distinct model IDs can produce the same sanitised lane name; a roster with duplicate names is refused before launch. The exact ID remains in run metadata and argv. Across runs, even identical lane names have separate workspaces; within a run, duplicate normalized names remain refused. Empty, dot and parent path segments in model selectors are refused.
- Claude and Codex register only approved local/keyless MCP servers (Codex disables every other server it would load, plugins included, any with a stored login, and any whose credential state its first listing cannot determine, reported as a lane diagnostic), and Claude blocks account connectors; packet mode omits their remote MCP retrieval servers. Grok keeps its filtered lane config; Agy, Devin, OpenCode and Cline retain instruction-only MCP/web restrictions. Shells, connected local tools and native web tools prevent a general free-only network guarantee. `--web packet` is not a security boundary for untrusted material.
- Grok, Devin and Vibe’s shell can write anywhere the operator can (Grok uses an unrestricted profile; Devin’s sandbox hides the login; Vibe runs in `auto-approve`), including another lane's scratch; their own-workspace limit is an instruction. OpenCode uses whichever executable wins PATH; xcheck adds no OS boundary. Cline likewise has no added OS write boundary. A separately maintained wrapper may still share writable temporary directories, configuration, databases and MCP caches, so assess those boundaries before admitting private evidence. Codex (read-only sandbox), Claude (no shell) and Agy (Seatbelt: workspace, lane home, Agy uv cache) cannot.
- An Agy effort read is zero-turn only while the server refuses the unknown probe option as ACP specifies (`-32602`). A server that accepted it would receive the probe's one-word prompt; the parser then reads `inventory-unknown` and the lane skips, but that call is spent. Bare Agy selectors use the catalog read, which acpx refuses itself. Rotation runs only on `reserve-low`, so a current login that lacks a selected model skips that lane `model-unavailable` without rotating.
- An Agy lane's login copy is deleted when its runner settles the lane. A runner killed outright leaves the 0600 copy in `BASE/lanes/<lane>/gemini-home` until that BASE is removed. A server refresh is written only to the copy, so the canonical item keeps its original refresh token.
- Concurrent runs each assign Zen lanes from the start of `opencode_accounts`, so they can spend the same account. The external free-roster refresh spends the account its own process is signed into. The default of 5 Zen lanes per account is an estimate from 2026-10-21, not a measured request/token ceiling or a capacity guarantee. Account count cannot establish relief from shared IP or upstream limits. As checked 2026-10-24, the [OpenCode terms](https://opencode.ai/legal/terms-of-service) prohibit using multiple accounts to circumvent usage limits; legitimate separate account ownership does not establish an unlimited shared allowance. No automatic account creation or quota-circumvention mechanism is part of this integration.
- Agy lanes share `ROOT/.cache/agy-uv`, which every Agy lane may write, so one Agy lane could alter the uvx MCP packages another Agy lane runs. It never reaches the operator's uv cache.
- No Agy lane gets `fff`, `qmd`, or `keenable-free`: the first two fail ACP initialization (see Harness facts), and Keenable's startup HTTP 429 can abort the whole Agy turn. You Free remains its web retrieval server. Requalify each excluded server before restoring it; this availability exception does not authorize a paid-capable replacement.
- Antigravity's ACP server surfaces prompt-time SDK, connection and loopback-proxy errors as an `agent_message_chunk` with `stopReason=end_turn` rather than a JSON-RPC error. xcheck classifies conservative vendor error shapes and session-matched `harness.log` aborts as `failed` (with scrubbed error text, no `RESULT` file, and a bounded-enum `ccpa_proxy` diagnostic when the local proxy synthesizes HTTP 502) without overriding contract-valid reviews or durable stops. Unrecognized multi-line wording without a matching log record degrades to `invalid`, and separating upstream vs path causes for proxy disconnects requires live route/capture checks.
- Grok 1.0.46 and 1.0.49 refuse `read-only` startup on symlinked container-runtime endpoints such as OrbStack's `/var/run/docker.sock`. The current adapter uses an unrestricted profile, not an OS write boundary. Do not change host container configuration to make a review launch; requalify a restrictive profile before claiming isolation.
- A turn that blocks silently (a native tool buffering output, a stuck login) remains pending unless the operator supplies `--cap`/`--idle` or cancels; silence is not evidence of inactivity.
- Permit admission has no FIFO guarantee. Concurrency bounds in-flight xcheck lanes, not interactive sessions, provider request rates or total review cost. Quota readings are snapshots, not reservations or a guaranteed 10% floor. Pool names retain their provider/family grouping; Zen pools remain per model, not an account-wide concurrency budget.
- Display failures first occurring after terminal publication cannot amend immutable `exit.json`. Final pane output is best effort; the authoritative record remains published before that output.
- A Herdr failure after a split but before `pane run` leaves a pane with an idle shell; close it by hand. (A failed `exec` makes zsh exit, so that pane closes itself.) A placement failure known to the supervisor is settled explicitly. An unobserved runner startup remains pending; elapsed time does not prove it failed. `cancel` settles it: with no runner recorded it takes the lane's life lock (proof none runs) and writes `interrupted`; a runner that starts later finds that record under the lock and stops.
- Only an explicitly supplied `--cap` ends a lane on elapsed spend. It is a cancellation policy; rerun in a fresh BASE after recording lost work. Native session continuation cannot restore killed OS processes or deleted scratch.
- Blinding covers labels only. Style, the reasoning itself, tool-capability cues, and connected tools (pond session history, configured note indexes) can still hint at authorship or host rulings. On a single-operator macOS host, two-phase result blinding (`BASE/blind/` + `BASE/.blind-key.json`) is cooperative anti-spoilage, not OS access isolation against an adversarial orchestrator; Herdr panes remain the operator's live diagnostic surface (with answer previews suppressed in blind mode).
- If a runner died and `ps` is unavailable, `wait` cannot confirm the orphan's identity and leaves it alone, noting that in the reason; its pool stays held until the orphan exits. Never kill a recorded PID on a guess.
- A full roster starts many MCP servers in the same second, which can exceed Keenable's 10 requests/s limit (HTTP 429); the lane that loses the race lacks that server for its session and keeps its built-in web tools.
- Claude lanes still read managed policy and `~/.claude.json` state. Grok lanes make one initial title-sampling call per session that no supported switch disables.
- `main` carries no locally patched dependency. The ACP forms of the Codex and Claude lanes, each with its local patch, are on the `acp/codex` and `acp/claude` branches; re-check their upstream trackers (Harness facts) at each upgrade.
- Captured fixtures cover live Codex exec answers, an unsupported-model failure and an exhausted 5 h window, Codex MCP tool calls (started, completed, failed), an Agy ACP turn with the server's reused request id, a Devin ACP shell/read turn, an OpenCode ACP shell/fetch/MCP/read turn, Grok missing quota percentages, live Claude stream-json answers and a model failure, and a real successful disallowed Claude Cloudflare call. Fixtures omit credentials, response headers and account identifiers. Deployed Zen price tables and the installed V2 progress-store DDL are captured as structural fixtures; they contain no account data. Other native account quota/auth failures still need captured fixtures; invalid-model fixtures prove parser shape only.

## ACPX boundary

Stock acpx transports Grok, Agy, Devin, OpenCode and Vibe. xcheck retains admission,
pool custody, snapshots, environment policy, answer selection and validation.
ACP does not standardize native sandboxes, credentials or vendor configuration;
`end_turn` alone is not a valid review. Codex, Claude, Cline and Agentastic use native streams.
See [transport responsibilities](docs/reference.md#acpx-boundary); never use acpx's
built-in Codex/Claude aliases, which resolve dependency ranges at launch.

## Deliberately absent

No automatic review retry, answer-file scouting, model vote, custom ACP client,
scheduler, credential provisioning or host-specific sandbox wrapper is included.
These are deliberate scope boundaries, not unfinished features.

The [decision reference](docs/reference.md#deliberately-absent) preserves rejected
mechanisms and the premises behind them. Reconsider one only when those premises
change or an in-scope failure justifies its maintenance cost. Do not restore a
legacy workaround simply because another adapter once needed it.

## Merge

Check the frozen `ORCHESTRATOR.md` alongside the peer reviews. Apply the same premise, scope and verification tests to each host finding, including disagreements and findings unique to the host. Record its rulings separately in blind adjudication and use **orchestrator** provenance in `CONSENSUS.md`. Keep peer counts and coverage gaps unchanged. If no peer answered, report a host-only check, not independent corroboration.

1. **Phase 1 — Blind adjudication (default multi-lane runs):** Re-read `STATUS.json` (for non-answering coverage gaps) and read ONLY `BASE/blind/MANIFEST.json` and every `BASE/blind/r-*.md` (`invalid` ones included); do not inspect `BASE/.blind-key.json`, `BASE/lanes/`, or `BASE/run.json` before reveal. Check every concrete claim's premises (step 2) and write `BASE/ADJUDICATION.blind.md` recording confirmed / rejected / uncertain rulings and repair choices for every manifest `blind_id`. (For single-lane or `--no-blind` runs, read `STATUS.json` and every `RESULT-*.md` directly.) A truncated draft (`lanes/<lane>/draft.md` or `RESULT-<lane>.md`) is a lead only; never manufacture a peer's final position from it.
2. Check each concrete claim's **premises** against the real tree before its reasoning. A reviewer can fail at the premise: it can reject a correct fix because it misread code it was shown. Absence-of-code, wrong-path and packet-claim findings are packet suspects: open the real file first. A finding is rejected as wrong only on an observation that contradicts its premise or mechanism (a file and line, a run, a live read), never on argument; without one it is uncertain. The orchestrator usually wrote what is under review, so it is the one judge no label can blind, and it favours its own work most where it is unsure; this rule turns that unsureness into an uncertain row instead of a rejection. Out-of-scope findings follow the admission rule.
3. Never tally reviewers. Agreement counts only when premises were derived independently; same-family lanes are correlated (in blind mode, `MANIFEST` marks shared families with an opaque `group` tag; treat shared-group agreement as one signal). Volume is not quality, and a small delta is no reason to drop the expensive lane.
4. Judge proposed repairs separately from diagnoses. Compare designs against the frozen requirements and, when grounded in the evidence, the same follow-up scenario. Apply a newly identified constraint to every design only if it follows from the task or an existing contract the change must preserve. Check the steps, owners and dependencies that drive the claimed maintenance cost. If that cost depends on an unsupported assumption about a future change or the applicable contract, record the finding as uncertain and defer the repair.
5. **Phase 2 — Reveal and write `CONSENSUS.md`:** On blind runs, run `xcheck status --base BASE --reveal --adjudication BASE/ADJUDICATION.blind.md` after committing Phase-1 rulings. Preserve observation-backed factual rulings (never reopen or downgrade a confirmed finding because the revealed lane is smaller, cheaper, or free), inspect any `lanes/<lane>/draft.md` leads, mark same-family correlation across all agreement clusters (confirmed and uncertain alike), and report every `invalid` lane and policy/MCP diagnostic revealed to the operator. Write `CONSENSUS.md`: one decision line; a confirmed / rejected / uncertain table with lane provenance; for each confirmed finding the selected repair, its verification, and why the host chose it when it differs from the peer's; lanes with no usable answer, never counted as disagreement. Uncertain is a finished ruling, not an undecided one: list every uncertain row for the operator in the next chat message. If no peer produced substantive evidence, say the review is unverified and why; relaunching an unchanged packet is not progress.
6. For a behavior fix, show a check that fails before the fix and passes after. For a behavior-preserving repair, verify that it removes the cited work or drift risk. If the finding relies on a follow-up, retrace it after the edit. Run the relevant existing checks for each affected requirement, including side effects. When the contract depends on prior values or unchanged inputs, capture those values before the operation and use them to check the results. For stored state, check that omission preserves the last value unless the contract explicitly calls for deletion. Use a targeted check if existing coverage misses behavior the repair could affect. Add or extend a test only for a regression on a supported contract that the suite would otherwise miss. Two checks that observe the same behavior under the same conditions count as one signal. Record any verification gaps. Use a fresh peer round only when an admitted finding or uncertain contract requires independent evidence that local checks cannot provide. Scope it to the delta and the contracts it touches, with the decision lineage staged. Stop when no admitted finding remains.

**Admission rule (host only).** Reviewers may flag issues beyond the task. When deciding what to act on, the host uses the operator's original request: does the finding affect the requested outcome or a contract the change must preserve? If not, give a concrete issue one non-blocking line under *Current limits* in `CONSENSUS.md`. Even unanimous feedback does not authorize the host to delay completion, implement extra work, or start another round for it. Only the operator can expand the task.

Admit a behavior finding when its failure has happened or is likely within scope. Admit an in-scope maintainability finding when the real tree shows avoidable work or a concrete risk of drift. Cite the duplication, dependency or other source of that cost and the scenario if the finding depends on one. Record the evidence in `CONSENSUS.md`. Prefer the smallest repair that reduces the cost and preserves required behavior. Each added mechanism, comment or test needs a purpose that existing code, documentation or coverage cannot already serve. Keep arguments written to head off a finding out of the source and the packet's task description. Record rejected proposals with their reasons and use the uncertain ruling when evidence is missing.

Before consolidating a mechanism, identify its requirement, motivating failure, current owner, regression evidence and retirement condition. Preserve operational nuance even when replacing its implementation. Historical rejected proposals are conditional on their stated premises; refresh them when native capabilities or authentication custody change. The [architecture contracts](docs/architecture.md#requirements-preserved-through-consolidation) provide the lifecycle map.

Apply verified fixes in the reviewed project. Update this note when a lesson changes the review procedure.

## Repository

Runtime ownership and regression mapping live in [architecture](docs/architecture.md).
The [testing reference](docs/reference.md#repository) covers the suite, fake
harnesses and optional long acceptance test. The runtime needs Python 3.12+ and
native peer CLIs; its Python code is standard library only.

```bash
uv run --python '>=3.12' --with-requirements requirements-test.txt pytest
python3 -m unittest discover -s tools/tests -v
python3 examples/offline_demo.py
git diff --check
```

Tests must use disposable HOME, run roots and fake CLIs, never a live run directory.
CI exercises the publication guard and offline demo without accounts or network;
it does not certify macOS-specific adapters or live providers. After changing
`bin/` or `xcheck/`, reinstall from the intended checkout and run `xcheck doctor`.
Transport or permission changes also need the live qualification above.

Before publishing, follow [the publication policy](docs/publication.md). Private
configuration, deployment details and live run records stay outside tracked source.
History is `git log`; durable review rules live here, not in TODO or ledger files.
