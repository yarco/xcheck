"""Provider-owned free offers. Metadata only: no inference or configuration edits.

Prices and availability come from providers, never Models.dev. OpenCode's local
metadata supplies client support and Zen capabilities/release dates only.
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import agentastic
from .adapters import FREE_KINDS, NATIVE_FREE_PROVIDERS, parse_lane
from .environment import lane_env

# Zen's live model list and deployed documentation. No source-branch prices.
ZEN = "https://opencode.ai/inference/v1/models"
ZEN_DOCS = "https://opencode.ai/v2/docs/console/models/"
OPENROUTER = "https://openrouter.ai/api/v1/models"
KILO = "https://api.kilo.ai/api/gateway/models"
EXPERIENTIAL = "https://api.experientiallabs.ai/api/v1/models"
CLINE = "https://api.cline.bot/api/v1/ai/cline/recommended-models"
SOURCES = {
    "agentastic": {"format": "agentastic", "models_url": agentastic.OFFER,
                   "docs_url": agentastic.DOCS, "auth_env": []},
    "cline": {"format": "cline", "models_url": CLINE,
              "docs_url": "https://docs.cline.bot/getting-started/free-models", "auth_env": []},
    "opencode": {"format": "zen", "models_url": ZEN, "docs_url": ZEN_DOCS,
                 "auth_env": ["OPENCODE_API_KEY"]},
    "openrouter": {"format": "priced-json", "models_url": OPENROUTER,
                   "docs_url": "https://openrouter.ai/docs/guides/routing/model-variants/free",
                   "auth_env": ["OPENROUTER_API_KEY"]},
    "cerebras": {"format": "priced-json",
                 "models_url": "https://api.cerebras.ai/public/v1/models?format=openrouter",
                 "docs_url": "https://inference-docs.cerebras.ai/support/rate-limits",
                 "auth_env": ["CEREBRAS_API_KEY"]},
    "kilo": {"format": "kilo", "models_url": KILO,
             "docs_url": "https://kilo.ai/docs/gateway/models-and-providers", "auth_env": []},
    "experiential": {"format": "experiential", "models_url": EXPERIENTIAL,
                     "docs_url": "https://docs.experientiallabs.ai/kb/free-models",
                     "auth_env": ["EXPLABS_API_KEY"]},
}


def price_state(cost: dict, required: tuple[str, str]) -> str:
    """zero | nonzero | unknown. A missing row or key, an unparsed value, or a
    non-finite number is `unknown` — evidence of no price, not of a nonzero one."""
    if not isinstance(cost, dict) or any(k not in cost for k in required):
        return "unknown"
    nonzero = False
    for value in cost.values():
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return "unknown"
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            return "unknown"
        if not number.is_finite():
            return "unknown"
        if number != 0:
            nonzero = True
    return "nonzero" if nonzero else "zero"


def zero_cost(cost: dict, required: tuple[str, str]) -> bool:
    """Known input/output and every reported charge must be exactly zero."""
    return price_state(cost, required) == "zero"


class PriceTables(HTMLParser):
    """Read the deployed provider's table cells; no scripts or browser needed."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.table, self.row, self.cell = [], None, None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.table is not None:
                raise ValueError("nested Zen table")
            self.table = []
        elif self.table is not None and tag == "tr":
            if self.row is not None:
                raise ValueError("incomplete Zen table row")
            self.row = []
        elif self.row is not None and tag in ("td", "th"):
            if self.cell is not None or any(k in ("colspan", "rowspan") and v != "1" for k, v in attrs):
                raise ValueError("ambiguous Zen table cell")
            self.cell = []
        elif self.cell is not None and tag == "br":
            self.cell.append(" ")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.cell is not None:
                raise ValueError("incomplete Zen table cell")
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            if self.row is not None:
                raise ValueError("incomplete Zen table row")
            self.tables.append(self.table)
            self.table = None


def html_tables(text: str) -> list[list[list[str]]]:
    parser = PriceTables()
    parser.feed(text)
    parser.close()
    if parser.table is not None:
        raise ValueError("incomplete Zen table")
    return parser.tables


def data_rows(payload: dict) -> list[dict]:
    """The provider's `data` array: entries with unique nonblank string ids.
    Anything else is a malformed primary structure — a failed read, not a
    successful empty inventory."""
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("provider model list is not an array")
    seen = set()
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) \
                or not item["id"].strip():
            raise ValueError("provider model entry is malformed")
        if item["id"] in seen:
            raise ValueError("provider serves a duplicate model id")
        seen.add(item["id"])
    return data


def zen_join(payload: dict, docs: str) -> list[dict]:
    """The Zen provider read: documented endpoints joined to live IDs,
    each row flagged by whether the documented price is exactly zero. These
    are the pre-filter rows a pin verdict reads; a documented model that is
    not served does not appear here at all."""
    tables = html_tables(docs)
    endpoints = [t for t in tables if t and t[0] == ["Model", "Model ID", "Endpoint", "AI SDK Package"]]
    pricing = [t for t in tables if t and t[0][:5] == ["Model", "Input", "Output", "Cached Read", "Cached Write"]]
    if len(endpoints) != 1 or len(pricing) != 1:
        raise ValueError("Zen documentation tables changed; no prices confirmed")
    if len(set(pricing[0][0])) != len(pricing[0][0]):
        raise ValueError("ambiguous Zen pricing headers")
    live = {m["id"] for m in data_rows(payload)}
    prices = {}
    for row in pricing[0][1:]:
        if len(row) != len(pricing[0][0]) or not row[0].strip():
            raise ValueError("incomplete Zen pricing row")
        if row[0] in prices:
            raise ValueError("ambiguous Zen pricing row")
        # '-' is only a missing optional charge, never a free input/output price.
        charges = {h: ("0" if v == "Free" or (i > 2 and v == "-") else v.removeprefix("$"))
                   for i, (h, v) in enumerate(zip(pricing[0][0], row)) if i}
        prices[row[0]] = charges
    result = []
    names, identifiers = set(), set()
    for row in endpoints[0][1:]:
        if len(row) != 4 or not row[0].strip():
            raise ValueError("incomplete Zen endpoint row")
        name, model, endpoint, _ = row
        if name in names or model in identifiers:
            raise ValueError("ambiguous Zen endpoint row")
        names.add(name)
        identifiers.add(model)
        if model not in live:
            continue
        state = price_state(prices.get(name), ("Input", "Output"))
        result.append({"model": model, "name": name, "endpoint": endpoint,
                       "free": state == "zero", "price": state})
    return result


def zen_offer(row: dict) -> dict:
    """One joined read row as an offer, before the client capability check."""
    return {"model": row["model"], "name": row["name"], "release_date": "",
            "date_source": "", "tool_call": None, "pricing_source": ZEN_DOCS,
            "model_key": "catalog-id/" + row["model"].removesuffix("-free")}


def zen_candidates(payload: dict, docs: str) -> list[dict]:
    """Join documented free prices and chat endpoints to live IDs. No ID pins."""
    return zen_offers(zen_join(payload, docs))


def zen_offers(rows: list[dict]) -> list[dict]:
    return [zen_offer(row) for row in rows if row["free"]
            and row["endpoint"].endswith(("/chat/completions", "/responses", "/messages"))]


def text_review(inputs, outputs, tools) -> bool:
    return (tools is True and isinstance(inputs, list) and all(isinstance(x, str) for x in inputs)
            and "text" in inputs and isinstance(outputs, list) and all(isinstance(x, str) for x in outputs)
            and set(outputs) == {"text"})


def priced_candidates(payload: dict, source_url: str) -> list[dict]:
    result = []
    for item in payload["data"]:
        architecture = item.get("architecture", {})
        if not isinstance(architecture, dict):
            raise ValueError("model architecture is not an object")
        inputs = architecture.get("input_modalities", item.get("input_modalities", []))
        outputs = architecture.get("output_modalities", item.get("output_modalities", []))
        features = item.get("supported_parameters", item.get("supported_features", []))
        # Review packets use text and tools. Extra input modalities are harmless;
        # non-text outputs and offers with an announced end date are excluded.
        if (not text_review(inputs, outputs, isinstance(features, list) and "tools" in features)
                or architecture.get("tokenizer") == "Router" or item.get("router") is True
                or item.get("deprecated") or item.get("expiration_date")
                or not zero_cost(item.get("pricing"), ("prompt", "completion"))):
            continue
        created = item.get("created")
        released = ""
        if isinstance(created, (int, float)) and not isinstance(created, bool) and created > 0:
            try:
                released = datetime.fromtimestamp(created, timezone.utc).date().isoformat()
            except (ValueError, OverflowError, OSError):
                pass
        result.append({"model": item["id"], "name": item.get("name", item["id"]),
                       "release_date": released, "date_source": source_url if released else "",
                       "tool_call": True, "pricing_source": source_url})
    return result


def kilo_rows(payload: dict) -> list[dict]:
    """Anonymous access requires both isFree and known zero charges."""
    rows = []
    for item in data_rows(payload):
        state = price_state(item.get("pricing"), ("prompt", "completion"))
        access = item.get("isFree")
        rows.append({"model": item["id"], "price": state,
                     "free": access is True and state == "zero", "free_access": access})
    return rows


def kilo_candidates(payload: dict) -> list[dict]:
    allowed = {r["model"] for r in kilo_rows(payload) if r["free"]}
    filtered = {"data": [item for item in payload["data"] if item["id"] in allowed
                         and "autoRouting" not in item]}
    return [{**row, "model_key": f"kilo/{row['model']}"} for row in priced_candidates(filtered, KILO)]


def experiential_rows(payload: dict) -> list[dict]:
    """Free-only Experiential access requires a dedicated `:free` wire ID and
    known zero charges. Plain slugs may continue on credits past an allowance
    and are never admitted as free."""
    rows = []
    for item in data_rows(payload):
        ident = item["id"]
        state = price_state(item.get("pricing"), ("prompt", "completion"))
        free_route = ident.endswith(":free")
        rows.append({"model": ident, "price": state,
                     "free": free_route and state == "zero", "free_access": free_route})
    return rows


def experiential_candidates(payload: dict) -> list[dict]:
    allowed = {r["model"] for r in experiential_rows(payload) if r["free"]}
    filtered = {"data": [item for item in payload["data"] if item["id"] in allowed]}
    return [{**row, "model_key": f"experiential/{row['model']}"}
            for row in priced_candidates(filtered, EXPERIENTIAL)]


def native_rows(provider: str, payload: dict) -> list[dict]:
    if provider == "kilo":
        return kilo_rows(payload)
    if provider == "experiential":
        return experiential_rows(payload)
    raise ValueError(f"unsupported native free provider: {provider}")


def native_candidates(provider: str, payload: dict) -> list[dict]:
    if provider == "kilo":
        return kilo_candidates(payload)
    if provider == "experiential":
        return experiential_candidates(payload)
    raise ValueError(f"unsupported native free provider: {provider}")


def native_config(provider: str, payload: dict, *, authenticated: bool = False) -> dict:
    """Native V2 configuration, generated only from this live free inventory.

    Kilo is anonymous by default; with `authenticated`, it reads KILO_API_KEY
    from the environment. Experiential always authenticates via EXPLABS_API_KEY
    from the environment (never embedded in the configuration) and admits only
    dedicated `:free` zero-price wire IDs.
    """
    items = {item["id"]: item for item in data_rows(payload)}
    definitions = {}
    for offer in native_candidates(provider, payload):
        ident = offer["model"]
        # Invalid selectors must not enter either the client config or roster.
        try:
            lane = parse_lane(f"opencode:{provider}/{ident}")
        except ValueError:
            continue
        if lane.model != f"{provider}/{ident}" or lane.effort:
            continue
        item = items[ident]
        architecture = item.get("architecture") or {}
        model = {"modelID": ident, "name": offer["name"],
                 "capabilities": {"tools": True,
                                  "input": architecture.get("input_modalities", item.get("input_modalities")),
                                  "output": ["text"]}, "cost": {"input": 0, "output": 0}}
        limits = {"context": item.get("context_length"),
                  "output": (item.get("top_provider") or {}).get("max_completion_tokens")}
        limits = {k: v for k, v in limits.items() if type(v) is int and v > 0}
        if limits:
            model["limit"] = limits
        definitions[ident] = model
    base = SOURCES[provider]["models_url"].removesuffix("/models")
    if provider == "kilo":
        env = ["KILO_API_KEY"] if authenticated else SOURCES[provider]["auth_env"]
        settings = {"baseURL": base} if authenticated else {"baseURL": base, "apiKey": ""}
    else:
        env = list(SOURCES[provider]["auth_env"])
        settings = {"baseURL": base}
    return {"providers": {provider: {"name": f"{provider} verified free",
            "env": env,
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": settings,
            "models": definitions}}}


EXPERIENTIAL_KEYCHAIN = ("xcheck-experiential-api-key", "xcheck")
KILO_KEYCHAIN = ("xcheck-kilo-api-key", "xcheck")


def _keychain_experiential_key() -> str | None:
    return _keychain_secret(*EXPERIENTIAL_KEYCHAIN)


def _keychain_kilo_key() -> str | None:
    return _keychain_secret(*KILO_KEYCHAIN)


def _keychain_secret(service: str, account: str) -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        p = subprocess.run(["security", "find-generic-password", "-a", account, "-w", "-s", service],
                           capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    token = p.stdout.strip()
    return token if token and not any(c.isspace() for c in token) else None


def experiential_key() -> str | None:
    """Resolve Experiential's API key from EXPLABS_API_KEY or macOS login Keychain."""
    env_val = os.environ.get("EXPLABS_API_KEY", "").strip()
    if env_val:
        return env_val
    return _keychain_experiential_key()


def kilo_key() -> str | None:
    """Resolve the Kilo account token from the macOS login Keychain, else KILO_API_KEY.

    Kilo account tokens expire and are replaced by a new sign-in. The Keychain
    item holds the current token; an inherited environment (a long-lived Herdr
    pane or shell) keeps whichever token existed when it started, so it is only
    a fallback for hosts without the item."""
    return _keychain_kilo_key() or os.environ.get("KILO_API_KEY", "").strip() or None


def _fetch_native(provider: str, key: str | None = None):
    if provider == "experiential":
        token = (key if key is not None else (experiential_key() or "")).strip()
        if not token:
            raise ValueError("EXPLABS_API_KEY is required for experiential")
        return fetch(SOURCES[provider]["models_url"], bearer=token)
    return fetch(SOURCES[provider]["models_url"])


def native_env(model: str, key: str | None = None) -> dict[str, str]:
    """Lane environment for a native free provider; `key` is its account key, if any."""
    provider, ident = model.split("/", 1)
    key_env = {"kilo": "KILO_API_KEY", "experiential": "EXPLABS_API_KEY"}.get(provider)
    if provider == "experiential" and not key:
        raise ValueError("EXPLABS_API_KEY is required for experiential lanes")
    payload = _fetch_native(provider, key)
    config = native_config(provider, payload, authenticated=bool(key) or provider == "experiential")
    if ident not in config["providers"][provider]["models"]:
        raise ValueError(f"{model} is not currently an eligible zero-price {provider} offer")
    selection = {"providerID": provider, "model": ident}
    config.update(model=selection, agents={"title": {"model": selection}})
    return {"OPENCODE_CONFIG_CONTENT": json.dumps(config), **({key_env: key} if key and key_env else {})}


def roster_price_problem(lane) -> str | None:
    """Require fresh provider-owned zero pricing for automatic OpenCode lanes."""
    provider, _, ident = lane.catalog_model.partition("/")
    if provider in NATIVE_FREE_PROVIDERS:
        return None  # launch builds the provider config from its live free inventory
    source = SOURCES.get(provider)
    if source is None or source["format"] in ("cline", "agentastic"):
        return "inventory-unknown: no trusted price source for this OpenCode provider"
    try:
        payload = fetch(source["models_url"])
        if source["format"] == "zen":
            rows = zen_join(payload, fetch(source["docs_url"], as_json=False))
            free = any(row["model"] == ident for row in zen_offers(rows))
        else:
            data_rows(payload)
            free = any(row["model"] == ident for row in priced_candidates(payload, source["models_url"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "inventory-unknown: could not verify live free pricing"
    return None if free else "free-offer-unconfirmed: provider did not confirm an eligible zero-price offer"


def fetch(url: str, *, as_json: bool = True, bearer: str | None = None):
    headers = {"User-Agent": "xcheck-models/2", "Cache-Control": "no-cache"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as response:
        body = response.read().decode("utf-8")
    return json.loads(body) if as_json else body


def serve_metadata(*, env: dict | None = None, cwd: Path | None = None, timeout: float = 20.0,
                   required_provider: str | None = None) -> dict:
    """Wait for the requested provider, not an unrelated model.updated batch."""
    exe = shutil.which("opencode")
    if not exe:
        return {}
    work = Path(cwd or Path.cwd()).resolve()
    password = secrets.token_hex(16)
    proc_env = {**(os.environ if env is None else env), "OPENCODE_SERVER_PASSWORD": password}
    try:
        proc = subprocess.Popen(
            [exe, "serve", "--hostname", "127.0.0.1", "--port", "0", "--print-logs"],
            cwd=str(work), env=proc_env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
        )
    except OSError:
        return {}
    url_box: list[str] = []
    ready, hydrated = threading.Event(), threading.Event()

    def _drain():
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                if not url_box:
                    if match := re.search(r"http://127\.0\.0\.1:\d+", line):
                        url_box.append(match.group(0))
                        ready.set()
                if "event.type=model.updated" in line:
                    hydrated.set()
        except OSError:
            pass

    threading.Thread(target=_drain, daemon=True).start()
    try:
        deadline = time.monotonic() + timeout
        if not ready.wait(timeout=min(10.0, max(0.5, deadline - time.monotonic()))):
            return {}
        auth = base64.b64encode(f"opencode:{password}".encode()).decode()
        endpoint = f"{url_box[0]}/api/model?{urlencode({'directory': str(work)})}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _fetch_models() -> list[dict]:
            req = urllib.request.Request(endpoint, headers={"Authorization": f"Basic {auth}"})
            with opener.open(req, timeout=10) as response:
                data = json.loads(response.read().decode("utf-8")).get("data")
            if not isinstance(data, list):
                raise ValueError("expected a model array")
            return data

        data = _fetch_models()
        while not data or (required_provider and not any(item["providerID"] == required_provider for item in data)):
            left = deadline - time.monotonic()
            if left <= 0 or proc.poll() is not None:
                return {}
            hydrated.wait(timeout=min(left, 0.5))
            hydrated.clear()
            data = _fetch_models()
        return {f"{item['providerID']}/{item['id']}": item for item in data}
    except (OSError, KeyError, TypeError, ValueError):
        return {}
    finally:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                proc.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                continue


def _acp_config_options(result: dict | None) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    if not isinstance(result, dict):
        return found
    for option in result.get("configOptions") or []:
        if not isinstance(option, dict) or not isinstance(option.get("id"), str):
            continue
        values = [o.get("value") for o in option.get("options") or [] if isinstance(o, dict)]
        found[option["id"]] = [v for v in values if isinstance(v, str)]
    return found


def acp_metadata(*, env: dict | None = None, cwd: Path | None = None, model: str | None = None,
                 timeout: float = 30.0) -> dict:
    """Zero-turn OpenCode ACP fallback when `opencode api model.list --standalone`
    returns an empty data array before async provider hydration completes."""
    import shutil
    from . import acp_probe

    exe = shutil.which("opencode")
    if not exe:
        return {}
    work = Path(cwd or Path.cwd()).resolve()
    probe_env = dict(os.environ) if env is None else dict(env)
    try:
        with acp_probe.Probe([exe, "acp"], work, probe_env, timeout) as rpc:
            if rpc.call(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}) is None:
                return {}
            session = rpc.call(2, "session/new", {"cwd": str(work), "mcpServers": []})
            if not isinstance(session, dict):
                return {}
            opts = _acp_config_options(session)
            models_list = opts.get("model") or []
            if not models_list:
                return {}
            target_efforts: list[str] | None = None
            if model and model in models_list:
                chosen = rpc.call(3, "session/set_config_option", {
                    "sessionId": session.get("sessionId"), "configId": "model", "value": model})
                if not isinstance(chosen, dict):
                    return {}
                cur = next((o.get("currentValue") for o in chosen.get("configOptions") or []
                            if isinstance(o, dict) and o.get("id") == "model"), None)
                if cur != model:
                    return {}
                target_efforts = _acp_config_options(chosen).get("effort") or []
            catalog = {}
            for full_id in models_list:
                if "/" not in full_id:
                    continue
                provider_id, model_id = full_id.split("/", 1)
                entry: dict = {"providerID": provider_id, "id": model_id}
                if model and full_id == model and target_efforts is not None:
                    entry["variants"] = [{"id": v} for v in target_efforts if v != "default"]
                catalog[full_id] = entry
            return catalog
    except OSError:
        return {}


def client_metadata(*, env: dict | None = None, cwd: Path | None = None, model: str | None = None,
                    required_provider: str | None = None) -> dict:
    # Serialize local snapshots, and use a private server so no shared service
    # escapes a lane's process group or workspace sandbox.
    # A cold `serve --stdio` can answer GET /api/model with 503 while plugins
    # and MCP are still loading, and the CLI then exits 1. The next boot
    # succeeds; that happened to the Space Bunny lane on 2026-10-12 while the
    # following lane's listing worked. Retry the startup. A model that is
    # absent is a zero exit whose list does not contain it, not this error.
    from .files import ROOT
    ROOT.mkdir(parents=True, exist_ok=True)
    command = ["opencode", "api", "model.list", "--standalone",
               "--param", f"directory={Path(cwd or Path.cwd()).resolve()}"]
    with open(ROOT / ".opencode-models.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for attempt in range(3):
            # Retry a returned startup failure, not a missing executable,
            # denied execution, or a full 60-second subprocess timeout.
            listing = subprocess.run(command, env=env, cwd=cwd, capture_output=True,
                                     text=True, timeout=60)
            if listing.returncode == 0:
                break
            if attempt == 2:
                detail = " ".join((listing.stderr or "").split())[:300] or "no stderr"
                raise ValueError(
                    f"`opencode api model.list --standalone` failed (exit {listing.returncode}: {detail})")
            time.sleep(1)
        try:
            data = json.loads(listing.stdout)["data"]
            if not isinstance(data, list):
                raise ValueError("expected a model array")
            catalog = {f"{item['providerID']}/{item['id']}": item for item in data}
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError("OpenCode model API format changed") from error
        # A generated provider can arrive after the built-in catalog. Absence
        # of the whole configured provider isn't evidence against a single pin.
        if model and (provider := model.partition("/")[0]) in NATIVE_FREE_PROVIDERS:
            required_provider = provider

        def ready(rows: dict) -> bool:
            return bool(rows) and (not required_provider or any(k.startswith(required_provider + "/") for k in rows))

        if not ready(catalog):
            if model:
                catalog = acp_metadata(env=env, cwd=cwd, model=model)
            else:
                catalog = serve_metadata(env=env, cwd=cwd, required_provider=required_provider)
            if not ready(catalog):
                raise ValueError("OpenCode client catalog unavailable after startup probe")
        return catalog


def review_metadata(provider: str, config: dict | None = None, *, model: str | None = None) -> dict:
    """The catalog in a neutral directory under the selected lane's environment."""
    from .adapters import Launch, _opencode_env
    lane = parse_lane(f"opencode:{provider}/model")
    with tempfile.TemporaryDirectory(prefix="xcheck-opencode-models-") as tmp:
        work = Path(tmp).resolve()
        if provider in NATIVE_FREE_PROVIDERS:
            config = config if config is not None else native_config(provider, _fetch_native(provider))
            env = {"OPENCODE_CONFIG_CONTENT": json.dumps(config), "OPENCODE_DB": str(work / "opencode.db")}
        else:
            env = _opencode_env(lane)
        spec = Launch([], None, env_set=env, kind="opencode")
        return client_metadata(env=lane_env(spec, work), cwd=work, model=model,
                               required_provider=provider if provider in NATIVE_FREE_PROVIDERS else None)


def sources(path: Path | None = None) -> dict:
    result = dict(SOURCES)
    if path is not None:
        extra = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(extra, dict):
            raise ValueError("sources file must map provider IDs to source definitions")
        result.update(extra)
    for provider, source in result.items():
        if provider == "agentastic" or source["format"] == "agentastic":
            if provider != "agentastic" or source != SOURCES["agentastic"]:
                raise ValueError("Agentastic requires its canonical primary source")
            continue
        if parse_lane(f"opencode:{provider}/model").model != f"{provider}/model" or "/" in provider:
            raise ValueError("invalid source provider ID")
        if source["format"] not in ("zen", "priced-json", "cline", *NATIVE_FREE_PROVIDERS):
            raise ValueError("unsupported discovery source format")
        if source["format"] == "cline" and (provider != "cline" or source["models_url"] != CLINE):
            raise ValueError("Cline requires its canonical primary source")
        if source["format"] in NATIVE_FREE_PROVIDERS and (provider != source["format"] or source["models_url"] != SOURCES[provider]["models_url"]):
            raise ValueError("native free providers require their canonical primary source")
        for field in ("models_url", "docs_url"):
            url = urlsplit(source[field])
            if url.scheme != "https" or not url.hostname or url.username or url.password:
                raise ValueError(f"{field} must be a public HTTPS URL without credentials")
        env = source.get("auth_env", [])
        if not isinstance(env, list) or any(not isinstance(v, str) or not v.isidentifier() for v in env):
            raise ValueError("auth_env must contain variable names only")
    return result


def discover(providers: set[str] | None = None, source_file: Path | None = None) -> dict:
    definitions = sources(source_file)
    if providers and (unknown := providers - definitions.keys()):
        raise ValueError(f"no primary discovery source for: {', '.join(sorted(unknown))}; add a --sources file")
    warnings, result = [], []
    reads = {}
    for provider, source in definitions.items():
        if providers and provider not in providers:
            continue
        # The provider read pin verdicts rely on: status plus the pre-filter
        # rows (exact served ids and whether each provider price is zero).
        read = reads[provider] = {"status": "failed", "rows": []}
        try:
            if provider == "agentastic":
                offers, observation = agentastic.discover(fetch(agentastic.OFFER, as_json=False))
                read.update(observation)
                result.extend(offers)
                continue
            if source["format"] == "experiential":
                bearer = experiential_key()
                if not bearer:
                    warnings.append("experiential primary source skipped; set EXPLABS_API_KEY to discover free offers")
                    continue
                payload = fetch(source["models_url"], bearer=bearer)
            else:
                payload = fetch(source["models_url"])
            if source["format"] == "cline":
                from . import cline
                offers, observation = cline.discover(payload)
                read.update(observation)
                result.extend(offers)
                if read.get("client_error"):
                    warnings.append(f"cline native catalog unavailable: {read['client_error']}")
                continue
            if source["format"] == "zen":
                joined = zen_join(payload, fetch(source["docs_url"], as_json=False))
                # Absence from the documentation join is not absence from the
                # live inventory. Keep that evidence even when prices lag.
                read["served_ids"] = [item["id"] for item in payload["data"]]
                rows = zen_offers(joined)
            elif source["format"] in NATIVE_FREE_PROVIDERS:
                joined = native_rows(provider, payload)
                rows = native_candidates(provider, payload)
                read["client_config"] = native_config(provider, payload)
            else:
                joined = []
                for item in data_rows(payload):
                    state = price_state(item.get("pricing"), ("prompt", "completion"))
                    joined.append({"model": item["id"], "free": state == "zero", "price": state})
                rows = priced_candidates(payload, source["models_url"])
            read["rows"] = joined
            read["status"] = "ok" if joined else "empty"
            if not joined:
                warnings.append(f"{provider} primary source returned no rows; offers omitted")
                continue
            if not rows:
                continue
            try:
                metadata = (review_metadata(provider, read["client_config"]) if source["format"] in NATIVE_FREE_PROVIDERS
                            else review_metadata(provider))
                if not isinstance(metadata, dict):
                    raise ValueError("model API returned a non-mapping catalog")
            except (OSError, subprocess.SubprocessError, ValueError) as error:
                metadata = {}
                read["client_error"] = type(error).__name__
                warnings.append(f"{provider} OpenCode metadata unavailable; client support unconfirmed: {type(error).__name__}")
            else:
                # The pin-catalog check reuses this listing instead of booting
                # the standalone model API a second time for the same provider.
                read["client_ids"] = sorted(k for k in metadata if k.startswith(f"{provider}/"))
            confirmed = []
            for row in rows:
                selector = f"opencode:{provider}/{row['model']}"
                try:
                    lane = parse_lane(selector)
                except ValueError:
                    warnings.append(f"{provider} has a model ID unsupported by the lane selector; omitted")
                    continue
                if lane.model != f"{provider}/{row['model']}" or lane.effort:
                    warnings.append(f"{provider} has a model ID unsupported by the lane selector; omitted")
                    continue
                # Malformed client metadata is unconfirmed support, never a
                # provider-read failure: the provider's own row still governs.
                local = metadata.get(lane.model)
                local = local if isinstance(local, dict) else {}
                caps = local.get("capabilities")
                caps = caps if isinstance(caps, dict) else {}
                if source["format"] == "zen":
                    row["pricing_source"] = source["docs_url"]
                    row["tool_call"] = caps.get("tools")
                    if row["tool_call"] is False:
                        continue
                    inputs, outputs = caps.get("input"), caps.get("output")
                    modalities_known = all(isinstance(parts, list) and parts
                                           and all(isinstance(part, str) for part in parts)
                                           for parts in (inputs, outputs))
                    if (row["tool_call"] is True and modalities_known
                            and not text_review(inputs, outputs, True)):
                        continue
                    try:
                        row["release_date"] = datetime.fromtimestamp(local["time"]["released"] / 1000, timezone.utc).date().isoformat()
                        row["date_source"] = "OpenCode client metadata (Models.dev); advisory"
                    except (KeyError, ValueError, TypeError, OverflowError, OSError):
                        pass
                client_tools = text_review(caps.get("input"), caps.get("output"), caps.get("tools"))
                ready = bool(local) and local.get("status") != "deprecated" and local.get("enabled", True) and row["tool_call"] is True and client_tools
                confirmed.append({**row, "provider": provider, "selector": selector,
                               "source": source["models_url"], "provider_docs": source["docs_url"],
                               "auth_env": source.get("auth_env", []), "client_available": bool(local),
                               "state": ("client-disabled" if local.get("enabled") is False else
                                         "client-deprecated" if local.get("status") == "deprecated" else
                                         "client-unsupported" if local and not client_tools else
                                         "ready" if ready else "needs-client-setup"),
                               "access": "verify account quota and provider data policy"})
            result.extend(confirmed)
        except Exception as error:
            warnings.append(f"{provider} primary source failed; offers omitted: {type(error).__name__}")
    # Undated new offers must survive the default display limit despite lagging
    # client metadata. Dated offers retain newest-first order after them.
    result.sort(key=lambda r: (not r["release_date"], r["release_date"], r["provider"], r["model"]), reverse=True)
    return {"checked_at": datetime.now(timezone.utc).isoformat(), "models": result, "warnings": warnings,
            "providers": reads,
            "sources": {k: v for k, v in definitions.items() if not providers or k in providers},
            "notice": "Provider-confirmed zero-price offers. Verify account quota and data policy; connect before opting in. Dates are advisory. No inference or config changes."}


def pin_status(report: dict, pins) -> dict:
    """free | gone | unknown for each opencode pin, from the provider reads.

    `unknown` while the provider was not queried or its read is `failed` or
    `empty`. `gone` needs an `ok` read whose live inventory omits the exact
    served id or whose row shows a parsed non-zero price. `free` means the rows
    hold that id at a parsed zero price; client capability gaps
    (`tools: false`, missing metadata, `needs-client-setup`) never turn
    `free` into `gone`. A served id whose price is missing or unparseable is
    `unknown` for that pin only — siblings on the same read keep theirs. A
    row carrying only `free` without `price` keeps the boolean's meaning.
    """
    reads = report.get("providers") or {}
    verdicts = {}
    for lane in pins:
        if lane.kind not in FREE_KINDS:
            continue
        provider, _, ident = lane.catalog_model.partition("/") if lane.kind == "opencode" else (lane.kind, "", lane.model)
        read = reads.get(provider) or {}
        verdict = "unknown"
        if read.get("status") == "ok":
            row = next((r for r in read.get("rows") or [] if r.get("model") == ident), None)
            if row is None:
                verdict = "unknown" if ident in read.get("served_ids", []) else "gone"
            elif "price" in row:
                verdict = {"zero": "free", "nonzero": "gone"}.get(row["price"], "unknown")
                if "free_access" in row:
                    verdict = "gone" if row["free_access"] is False else verdict if row["free_access"] is True else "unknown"
            else:
                verdict = "free" if row.get("free") else "gone"
        verdicts[f"{lane.kind}:{lane.model}"] = verdict
    return verdicts


def classify_roster(report: dict, pins, deferred) -> dict:
    """Mark ready offers against the integrated pins.

    A ready row is `pinned`, `deferred`, or `--add`. `--add` is the only
    unclassified offer. `missing` is a `gone` pin: its provider read is `ok`
    and the live inventory omits its exact id or shows a non-zero price.
    A provider read that failed, returned no rows, or was never queried is
    `unknown` and prints no missing line; neither may delete a pin. The
    `verdicts` map is the `pin_status` result callers print per pin.
    """
    pin_set = {f"{lane.kind}:{lane.catalog_model}" for lane in pins if lane.kind in FREE_KINDS}
    deferred_set = {f"{lane.kind}:{lane.catalog_model}" for lane in deferred if lane.kind in FREE_KINDS}
    marks = {}
    for row in report.get("models") or []:
        selector = row["selector"]
        if row.get("state") != "ready":
            marks[selector] = row["state"]
        elif selector in deferred_set:
            marks[selector] = "deferred"
        elif selector in pin_set:
            marks[selector] = "pinned"
        else:
            marks[selector] = "--add"
    verdicts = pin_status(report, pins)
    missing = sorted(s for s, verdict in verdicts.items() if verdict == "gone")
    return {"marks": marks, "missing": missing, "verdicts": verdicts}
