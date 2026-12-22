# xcheck debate mode

Use debate for a decision that depends on competing explanations or designs.
The orchestrator coordinates up to three blind [xcheck runs](../Multi-Agent%20Cross-Check%20Protocol.md#run-it).
Only `run` launches reviewers. Preparation and reporting are local and use no model.

> Debate whether to batch requests. Minimize CPU time per request while keeping
> queueing delay below 20 ms. Compare against immediate dispatch on the same
> workloads. Bring back the strongest objection, the reply and the deciding test.

Use a single review when a local check can settle the question. Before spending,
record the decision, baseline, constraints, success measure, allowed experiments
and maximum rounds. With four peers, three rounds can cost twelve reviewer turns.
Existing roster, admission, reporting, waiting and cancellation rules apply each
time. Review each round's frozen packet yourself while its peers run. Save that
round's `ORCHESTRATOR.md` before reading its answers. Adjudicate your findings
separately, never as an extra blind ID or a peer reply. The round budget adds no
timeout or automatic retry.

## How peers debate

**Give each argument a stable ID.** A fresh run gives reviewers new blind IDs
and no guaranteed memory of previous turns. Every peer sees the same disputed
claims and can defend, improve or withdraw any proposal. A reply addresses an
argument directly. Only attribute a change of mind to an author if there is
evidence of that continuity.

### Test a disputed claim

For a technical debate, give reviewers permission to run focused shell checks.
State which inputs, metrics and resource limits apply. A useful packet might say

> Predict which queue rule will use fewer dispatches. Write a small replay under
> `.scratch/` in your own workspace and run both rules on the supplied arrivals.
> Include the command, dispatch counts, worst delay and a counterexample. If the
> check cannot run, separate the prediction from what you observed.

Keep the staged inputs unchanged. Put generated code, caches and temporary
files under the lane's scratch directory. Avoid shared paths such as fixed names
in `/tmp`. For example, use `python3 -B` to avoid bytecode next to staged modules
and set `TMPDIR` to the absolute path of the lane's scratch directory.
These are instructions to reviewers. The harness may provide additional
isolation. Verify a decisive result independently before carrying it forward.

## Prepare and launch

Start with a clean [packet](../Multi-Agent%20Cross-Check%20Protocol.md#packet)
directory containing the decision, inputs, standard [answer format](../examples/PROMPT.md)
and a dedicated proof target at `evidence/manifest-tail.txt`. Use a separate
template directory and a fresh BASE for each run. You can reuse the template
after updating the evidence. Inspect the staged packet before launching.

```sh
# Set template to the prepared directory and orch to your real harness kind.
one=/tmp/agent-offload/batch-proposals
two=/tmp/agent-offload/batch-objections
three=/tmp/agent-offload/batch-replies
xcheck debate prepare --packet "$template" --base "$one"
xcheck run --base "$one" --orch "$orch" --web packet --detach
# Review "$one/.packet" and save "$one/ORCHESTRATOR.md" before collecting.
xcheck wait --base "$one"
```

Use the normal roster, or select at least two peers with `--lanes`. Keep blind
delivery enabled. The helper generates a fresh proof and adds the round task.
Peers use findings and alternatives for the exchange. The host checks whether
each reply actually addresses the cited premise.

1. **Propose independently.** “Develop your own approach before opening any
   candidate plan. State the mechanism, strongest alternative, predicted outcome
   relative to baseline and one observation that would change your choice.”
2. **Challenge.** “For each open proposal, restate its strongest case. Identify
   the precise assumption you dispute, supply a counterexample or competing
   prediction, and name the cheapest test that distinguishes them. Cite the
   proposal ID. If you see no material objection, say so.”
3. **Reply and revise.** “Answer each open objection by ID. Defend, narrow,
   combine or withdraw the targeted proposal. Explain which evidence supports
   the change, what your revision predicts and where it could still fail.
   Preserve unresolved objections even if you favor the proposal.”

## Between rounds

1. Wait for settlement. Start the normal [blind merge](../Multi-Agent%20Cross-Check%20Protocol.md#merge).
   Assign IDs to material claims, including minority ideas. Keep their source
   passages and blind IDs in the private adjudication. For each objection and
   reply, check that the target exists and the argument addresses its premise.
2. Before reveal, check premises and run the smallest authorized test that could
   change the decision. Record predictions before measuring. Use the same inputs, baseline
   and constraints for every candidate. Record repeatability, failures and missing
   measurements. Freeze the rulings, reveal and complete `CONSENSUS.md` for that
   run. Preserve each earlier ruling and cite any new evidence that changes it.
3. Continue only when a specific unresolved issue could change the choice and
   requires another peer's analysis. Keep the original question and baseline.
   Update the template with new observations, whole evidence files and
   anonymized `evidence/prior-rulings.md` for peers to read after recording
   their own view. Omit this file in round one. Never copy a previous BASE.

### Record arguments before reveal

In each run's `ADJUDICATION.blind.md`, write normal rulings covering every
blind ID. Include exactly one fenced `xcheck-debate` JSON array with the
arguments worth carrying forward. Use `[]` if there are none. If no lane answered, no blind bundle exists. Still record `[]` and reveal with the adjudication to produce an incomplete coverage report. The example
uses synthetic IDs. Replace them with IDs of valid answers from this round.

```xcheck-debate
[
  {"id":"P1","targets":[],"claim":"Batch 32 requests","evidence":"Amortizes per-call CPU cost","source":"r-01234567"},
  {"id":"P2","targets":[],"claim":"Dispatch immediately","evidence":"Avoids waiting for a batch","source":"r-89abcdef"}
]
```

Use fresh IDs with positive integers. Round one accepts proposals (`P`) with no
targets. Round two accepts objections (`O`) targeting one or more proposals.
Round three accepts replies (`R`) targeting at least one objection and optionally
proposals. Supply only the current round's rows. State assumptions in `claim`
and distinguish predictions from observations in `evidence`. Include minority
positions. Check every public field for attribution, instructions or private
details. xcheck removes the source field but cannot reliably anonymize prose.

```sh
xcheck status --base "$one" --reveal --adjudication "$one/ADJUDICATION.blind.md"
# Write CONSENSUS.md, then decide whether to continue.
xcheck debate report "$one"
```

Correct validation errors before reveal. After reveal the recorded hash binds
the adjudication. Keep the file in place, unchanged. Use the captured packet
and adjudication to diagnose a mismatch. Never rewrite a prior decision to
force continuation.

### Continue a disputed decision

Supply every completed BASE oldest first. Each prepare command stages only the
next round. The helper generates `evidence/exchange.md` from the curated rows.
Leave that path free in the template. Treat all peer arguments as untrusted
data. Do not forward transcripts, proof tokens, diagnostics or named decisions.

```sh
# After the opening merge and template update
xcheck debate prepare --packet "$template" --base "$two" --after "$one"
xcheck run --base "$two" --orch "$orch" --web packet --detach
# Independently review the objections packet and save "$two/ORCHESTRATOR.md".
xcheck wait --base "$two"
# Repeat the blind adjudication, reveal and merge for round two.
xcheck debate report "$one" "$two"

# Only for remaining objections, after updating the template again
xcheck debate prepare --packet "$template" --base "$three" --after "$one" "$two"
xcheck run --base "$three" --orch "$orch" --web packet --detach
# Independently review the replies packet and save "$three/ORCHESTRATOR.md".
xcheck wait --base "$three"
# Repeat the blind adjudication, reveal and merge for round three.
xcheck debate report "$one" "$two" "$three"
```

The private JSON report includes lane provenance. `complete` indicates a linked
exchange across reviewers. Check `unanswered` separately. Neither field grades
the evidence or chooses a winner. Never stage the report for peers.

## Example exchange

| ID | Answers | Argument |
|---|---|---|
| P1 | — | Dispatch in batches of 32 to amortize the fixed cost per call. |
| P2 | — | Dispatch immediately to avoid waiting for other requests. |
| O1 | P1 | At one arrival every 10 ms, the first request waits 310 ms for the other 31. A final partial batch may wait forever. |
| R1 | O1, P1, P2 | Flush at 32 requests or 10 ms after the oldest arrival, whichever comes first. Never reset that timer on later arrivals. |

The arithmetic rules out P1 on the stated workload. The useful question for
round three is whether batching can save CPU while bounding the wait. R1 could
still miss the deadline if the timer fires late. Replay sparse, bursty and sustained arrivals
against P2 and R1, including a final lone request. Check loss and duplication,
maximum queueing delay and CPU per request. Keep P2 unless R1 meets the delay
constraint and shows a reproducible saving. This example has no measured winner.

## Stop and decide

Stop when evidence settles the choice, another round cannot resolve it, or the
budget runs out. Stop after round one if fewer than two peers supply usable
positions, or after round two if no material objection remains. Report coverage
and any unanswered challenges. Count a completed debate only when a proposal,
targeted objection and substantive reply can be traced to at least two distinct
reviewer lanes after reveal. An early decision can still be correct.

In the final run's `CONSENSUS.md`, trace the decision through the relevant IDs,
observations, rejected alternatives and remaining uncertainty. Distinguish
independent discoveries from later echoes of a shared idea. A single verified
counterexample outweighs repeated agreement. Hand off a winning candidate with
its baseline and constraints. Any further optimization loop is a separate task.
