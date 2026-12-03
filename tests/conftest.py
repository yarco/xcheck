"""One disposable home for the whole test session, set before xcheck is imported.

xcheck reads the operator's ~/.claude.json, ~/.acpx/config.json,
~/.config/devin/config.json, ~/.codex and ~/.grok, and the Agy server under
~/.local, some of them at import time. Tests must neither depend on nor touch
the real ones, so every worker gets an empty home holding only a Grok login
stub, the fake Agy server and a fake `security` for Keychain lookups."""

import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

if sys.version_info < (3, 12):  # xcheck needs 3.12+; bin/xcheck would re-exec and replace the worker
    sys.exit(f"tests need Python 3.12+ (this is {sys.version.split()[0]}): uv run --python '>=3.12' ...")

HOME = Path(tempfile.mkdtemp(prefix="xcheck-test-home-"))
atexit.register(shutil.rmtree, HOME, True)
os.environ["HOME"] = str(HOME)
for name in ("XCHECK_GROK_HOME", "XCHECK_AGY_ACP_DIR", "XCHECK_ROOT", "XCHECK_CONFIG"):
    os.environ.pop(name, None)
os.environ["XCHECK_ROOT"] = str(HOME / "runs")
# Keychain lookups (xcheck's Claude token, the Agy login) run `security`: tests
# get the fake on PATH, never the operator's login Keychain.
fakebin = HOME / "fake-bin"
fakebin.mkdir()
(fakebin / "security").symlink_to(Path(__file__).resolve().parent / "fake" / "harness")
os.environ["PATH"] = f"{fakebin}{os.pathsep}{os.environ.get('PATH', '')}"
(HOME / ".grok").mkdir()
(HOME / ".grok" / "auth.json").write_text("{}")
agy = HOME / ".local" / "lib" / "antigravity-acp"
agy.mkdir(parents=True)
(agy / "agy_acp_server.par").symlink_to(Path(__file__).resolve().parent / "fake" / "harness")
# A fixed free roster in place of the daily refresh's file (adapters.FREE_ROSTER).
roster = HOME / ".local" / "state" / "xcheck"
roster.mkdir(parents=True)
(roster / "free-roster.json").write_text(json.dumps({"lanes": [
    "opencode:opencode/space-bunny-free", "opencode:opencode/cat-jam-free",
    "opencode:opencode/muse-spark-1.3-contributor-free",
    "opencode:openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"]}))
