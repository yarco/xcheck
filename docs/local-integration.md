# Local integration without a private fork

Keep machine configuration outside the repository, or under the gitignored `local/` directory. The public repository contains only placeholder examples. Runtime snapshots contain executable Python files, never local settings, transcripts, native credentials or caller-verification scripts.

## Configuration

Optional `~/.config/xcheck/config.json` is read at each command invocation. `XCHECK_CONFIG=/absolute/path/config.json` selects another file, including a file in `local/`. A missing default file keeps the established defaults. An explicitly selected missing file, malformed JSON, unknown key or invalid value refuses with exit 2 before launch.

```json
{
  "default_lanes": [
    "codex:gpt-6.2-sol:high",
    "claude:claude-opus-5-5:high"
  ],
  "caller_context_helper": "~/.local/libexec/xcheck-caller-context",
  "free_roster": "~/.local/state/xcheck/free-roster.json",
  "agy_rotate_command": "~/.local/bin/agy-rotate",
  "claude_login_command": "~/.local/libexec/xcheck-claude-login",
  "vibe_account_command": "~/.local/bin/vibe-accounts",
  "opencode_accounts": {
    "a": "/absolute/path/to/opencode-a.db",
    "b": "/absolute/path/to/opencode-b.db"
  },
  "opencode_lanes_per_account": 5,
  "free_lanes_per_provider": 2
}
```

All keys are optional. Path values must be absolute or start with `~/`; a helper is an executable path, not a shell command. Lane selectors use the ordinary parser; duplicate normalized names and empty lists are refused. `devin:swe-2-flash-medium` is the Devin selector accepted in `default_lanes` and requires a current Free listing at admission. Select other Devin models explicitly with `--add` or `--lanes`. An explicit `--lanes` replaces the configured default roster for that run; `--orch` exclusion still applies. `--add` appends normally. The selected lanes/efforts are frozen in `run.json`. Do not change local integration settings while a run is active.

`pool_concurrency` optionally maps pool names to positive integer lane limits,
for example `{"grok": 3, "claude": 2}`. Omitted pools allow two simultaneous
lanes, except `agy-gemini`, which allows four.
These limits apply across runs, not separately to each run. They are operating
policy, not a provider quota guarantee. Same-run siblings consume permits too.
Capacity still fails closed on unknown or insufficient quota; providers without a quota meter use their documented admission rules. Do not use account changes or extra pools to evade
provider limits.

Every permit retains the existing aggregate `gate`/`busy` maintenance contract.
Account-switch helpers must hold the gate and take `busy` exclusively before
changing a shared login. Native refresh recovery retains its separate auth lock.
Never delete slot or lock files. Old runtimes keep their immutable code and
workspace layout: new permit admission waits for their aggregate custody to
drain. Prefer installing between runs, and do not relaunch pending work.

The helper path and optional roster path preserve the existing default locations when omitted. Existing `XCHECK_AGY_ACP_DIR` and `XCHECK_GROK_HOME` overrides remain supported; they are local installation/test settings, not credentials. Native login stores remain native. Do not put tokens in this JSON or commit an environment dump.

`free_roster` points to an optional JSON file with a `lanes` array of exact
selectors. The default path is `~/.local/state/xcheck/free-roster.json`.
An external qualification job owns that file. A missing or unreadable file
contributes zero automatic lanes.

`free_lanes_per_provider` sets the maximum number of automatic free lanes per
provider in a run without `--lanes`. The default is `0`. Selection reads one
snapshot at launch and requires a ready entry in `client_readiness.states` and a
matching record in `models`. The record must have zero `ping_strikes` and a
`last_probe_at` matching `updated_at`, plus an answered `last_ping` or first
qualification (`onboarded`) in that refresh. A file with only the `lanes` array
still supplies explicit roster suggestions.

Selection gives each provider a slot before offering it a second and
rotates candidate order using the canonical run path. Maximum matching fills as
many slots as possible without repeating a model family across providers.
Families compare the final model ID segment after dropping the free-route
suffix. Explicit `--add` lanes are kept and reserve their families before
automatic selection. The exact selectors, default-roster lane names (`roster_default`) and automatic lane names
(`roster_free`) are frozen in `run.json`.

Keep free offers out of `default_lanes`. Default runs and `doctor` reject
recognizable free selectors and pins present in the current free roster.
`doctor` reports eligible counts and fails when automatic selection is enabled
but the file supplies no eligible lanes. Price admission uses current
provider-owned metadata. An automatic lane whose zero-price offer cannot be
confirmed skips before inference. The qualification roster does not establish
current price, local account capacity, or review quality.

`agy_rotate_command` names an optional executable that owns the operator's Antigravity accounts. When a run reads any selected, non-forced Agy lane below its reserve, the supervisor calls it once, before any lane is admitted, as `<cmd> auto --need <bucket,…> --above <pct>`. The needed buckets are the union over every selected Agy lane (Argon's weekly bucket plus the Gemini 5 h and weekly buckets that Neon, Carbon and Hydrogen share), and the threshold is the run's Agy reserve. The command keeps the current account when it already covers them, otherwise switches the whole account. It receives buckets, not models, so a helper that serves Neon, Hydrogen or Argon lanes must itself qualify only accounts that advertise them (see the [reference](reference.md#capacity)); lane admission re-verifies each model and level after any rotation. The switch covers both logins: the ACP server's Keychain login and the `agy` CLI login that answers `/usage` must change together. Exit 0 means a qualifying account is current. Its exit status and last output lines go to `BASE/agy-rotation.json`. Each lane still reads its own pool at admission, so a rotation that failed, found no account, or was refused because another run's Agy lane held the pool leaves the ordinary `reserve-low` skip. `--skip-capacity` never rotates. Without the key nothing rotates.

`vibe_account_command` names an optional executable that owns the operator's Mistral Vibe accounts. Vibe lane admission, launch and `doctor` run it as `<cmd> env`; it must print the active account's launch environment as NUL-separated `KEY=value` items: that account's `VIBE_HOME` and its provider binding (a `VIBE_PROVIDERS` entry naming the keyring slot its key lives in) and endpoints, never a secret. xcheck keeps only the binding keys in `vibe.ACCOUNT_KEYS` (`VIBE_HOME`, `VIBE_PROVIDERS`, `VIBE_CONSOLE_BASE_URL`, `VIBE_VIBE_BASE_URL`, `VIBE_CLI_OIDC_ENABLED`) and drops any other `VIBE_*` key, which would be Vibe config outranking the lane's review config; it reads the command once per lane process, requires `VIBE_HOME`, gives the lane its own home seeded from that one's caches (see the [reference](reference.md#vibe)), and settles the lane `startup-unavailable` when the command fails. Switching accounts is the command's own job; xcheck never switches. Without the key, lanes use Vibe's default account and home, authenticating only through Vibe's keyring entry (`$VIBE_HOME/.env` is never copied).

`claude_login_command` names an existing executable file, with no arguments or shell expansion. Only a selected, non-forced Claude lane with capacity checking enabled may invoke it, once after the bounded native refresh still leaves `auth-required`. The helper receives the scrubbed subscription environment and no input; its stdout/stderr are discarded. It must own an attended native `claude --safe-mode auth login --claudeai`, wait for completion, exit 0 only on success, and terminate its login when canceled. It must never print or persist OAuth URLs/codes in review artifacts or implement its own token exchange. Success only permits another capacity and native subscription-source check. No helper runs for healthy, reserve-low or unknown capacity, for diagnostic commands, or for inference-stage provider errors (including safeguard refusals). Omission disables attended login, while retaining the one native refresh attempt. An explicit lane `--cap` shares one deadline across pool waiting, Claude capacity probes and authentication, then retains the existing separate review-spend cap; an authentication deadline ends `timeout` before inference. Otherwise sign-in remains pending until completion, observed failure or cancellation. Human authentication is still required, including any native code prompt, in the dedicated window.

The optional macOS example `examples/claude-login-macos.py` is a stdlib-only PEP 723 script run by `uv`. Install a reviewed copy at a stable owned location, for example `install -m 700 examples/claude-login-macos.py ~/.local/libexec/xcheck-claude-login` (create that directory first), then set the key above. It binds the native `do script` result by tty to a newly created Terminal window, refusing an existing window or an unobservable binding, and directs Claude's native browser launcher to Firefox Developer Edition using a private `BROWSER` executable; it never changes the system default browser. Firefox Developer Edition and Terminal automation access must already be available. Native `--safe-mode` keeps custom browser/routing settings out of login, while managed policy still applies. With `XCHECK_AUTH_PARENT_LEASE=1`, the helper also watches stdin for EOF from a dead runner; it must not consume that descriptor as an authentication prompt. An owned watchdog inherits the pool and authentication locks through shutdown, including abrupt runner death, and independently enforces the native refresh limit. A private Unix socket leases the native child to the waiting helper: cancellation, a closed window or parent death ends the owned login without reading PID files or killing another session. A worker arriving after cancellation cannot start a login. Temporary files contain only the browser wrapper and socket, never credentials; they are removed on normal exit/cancellation. An uncatchable kill may leave that scratch directory until OS temporary cleanup. The Terminal profile controls whether a completed window stays visible; a success arriving as the window closes is drained before failure is reported. Headless/SSH hosts without an attended desktop should omit this setting or provide their own reviewed helper. Recheck native browser dispatch and cancellation after CLI/OS upgrades; fixtures cannot certify a live OAuth exchange.

`opencode_accounts` maps account names to OpenCode store paths. Each path is absolute or starts with `~/`. Insertion order is the round-robin order for that machine's Zen lanes (a bare model or `opencode/…`). OpenRouter and Z.ai lanes are not assigned. `opencode_lanes_per_account` is an optional positive integer (default 5) capping how many Zen lanes of one run share an account. Omit `opencode_accounts` to keep the native default store and apply no cap. An empty object is refused, as are two paths that resolve to the same file. A run that needs more Zen lanes than the accounts allow, or whose assigned store file is missing, exits 2 before anything starts: a missing file would be created empty and the lane would run anonymously. The assignment is fixed in `run.json` and shown on that lane's status row. Sign each store in once with `OPENCODE_DB=<store> opencode auth login opencode --standalone --method device`. `opencode auth switch` is machine-global and does not pin a lane. These values are store paths, not tokens. Do not put credentials in this file. `doctor` prints one line per configured account.

## Dedicated free API provider

Kilo is keyless. `xcheck models --provider kilo --json` discovers current eligibility without credentials. Its native configuration and isolated database are generated for each invocation; it does not consume a configured Zen account-store slot. The qualification job alone writes the free roster. AnyRouter was removed on 2026-11-02 because access after its trial requires a paid plan or donated key.

## Herdr caller-context adapter

The helper takes no arguments and writes one JSON object. An unverified result may be as small as:

```json
{"state":"unconfirmed"}
```

A verified binding must have this shape, with identities established from current native-session/topology evidence:

```json
{
  "state": "verified",
  "binding": {
    "pane_id": "example-pane",
    "socket_path": "/absolute/path/to/herdr.sock",
    "session": "example-session",
    "terminal_id": "example-native-terminal"
  }
}
```

Exit 0 is required for a verified result. Other states/exit codes, missing fields, malformed output or a helper timeout cannot establish identity. xcheck then reads that exact socket/session/pane's layout and requires at least 176×14. Auto mode falls back to headless; explicit Herdr mode refuses with the observed reason.

The adapter owns identity verification. A static JSON script is not a valid live verifier. Do not infer identity from focus, titles, cwd, an inherited `HERDR_ENV=1`, or a root session ID shared by a fork. Publish your own verifier separately only after reviewing its machine assumptions. The public runner intentionally does not copy an operator's private verifier.

## Shell and sandbox adapters

A wrapper on PATH must preserve process ownership and inherited pool descriptors, and should `exec` the vendor CLI. Validate cancellation and pool release with the fake/acceptance suite after changing it. A wrapper does not automatically isolate shared configuration or `/tmp` records. xcheck cannot certify a third-party wrapper's sandbox.

The lane environment removes orchestrator identity, routing overrides and general API-key variables, with a narrow selected-provider allowlist for OpenCode. Shell startup files can reintroduce credentials; independently check the environment peers actually receive without printing secret values. Keep private shell-loading rules and host permissions in your own configuration.

## Preserve an existing installation

A clone and `examples/offline_demo.py` do not switch the real installed runtime. Tests set disposable HOME and run roots. To adopt a release privately:

1. Review and merge only the intended runtime changes into your canonical source, preserving concurrent work.
2. Keep local files excluded; check `git status --ignored` and audit the explicit staged file list.
3. Install from that canonical source and run `xcheck doctor`.
4. Qualify changed native adapters with a small complete packet and actual tools in each supported placement. Do not infer live tool compatibility from fixtures alone.

If another session owns uncommitted source changes, leave its installation/source record alone until those changes can be integrated deliberately. Source digest mismatch is a readiness gap, not permission to overwrite them.

### Cline account for free reviewers

Install `cline` through npm and run `cline auth cline` for a native OAuth login. The adapter uses `~/.cline/data/settings/providers.json` for authentication and native refresh, with lane-local sessions/configuration. Custom API keys/base URLs are refused. Cline's free feed is public; no login is needed to discover offers. Discovery does not enable billing. The optional free-roster producer also discovers Cline offers and requires each route's own native file-read/proof check.

If qualification runs on another host, provision a separate attended native login there rather than copying or sharing refresh tokens. Keep credential storage, encryption and service lifecycle in your private host runbook. A qualification host's native proof does not establish the consumer's CLI/login readiness; validate those separately before updating its local roster.

## Publishing local changes

The [publication policy](publication.md) separates reusable interfaces from private deployment and account state. `local/` is ignored convenience storage, not a secret store or a guarantee against force-adding files. Keep credentials in native stores and private backups outside the public checkout.
