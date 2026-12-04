# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the platform and credential evals: RT-26 and RT-27."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

from conformance.runner import Fixture, Impl, Run, variant
from conformance.runtime import MIN, _world
from conformance.support import MANIFESTS, ROOT, WHEN, sha, three_round_ledger
from conformance.safety import _AnyAdapter
from hivesos import argv, specgen
from hivesos.auth import AuthReading, child_env, claude_config_blockers, codex_config_blockers
from hivesos.backoff import BackoffPolicy
from hivesos.broker import Broker, LaunchRequest
from hivesos.computeruse import PLATFORMS, ComputerUse
from hivesos.inventory import collect
from hivesos.isolation import IsolationError, judge, resolve_inside
from hivesos.proctree import Termination, pid_alive, start
from hivesos.receipt import Receipt, release_receipt
from hivesos.security import Check
from hivesos.store import Store

SECRET = "s3cret-value-0123456789"
_PLAIN = Check(False, (), (), sha(b"policy"))

# What each provider's parent environment holds in RT-27: a key, a token, a custom base URL, a cloud routing flag and a model override.
CLAUDE_BILLING = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK")
CLAUDE_OVERRIDES = ("ANTHROPIC_MODEL",)
CODEX_BILLING = ("OPENAI_API_KEY", "CODEX_API_KEY")


# ---- the product source scan ---------------------------------------------------------------------

SDKS = {"anthropic", "openai", "httpx", "requests", "aiohttp", "boto3", "botocore", "litellm", "cohere", "mistralai", "google"}
HOSTS = ("api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com", "bedrock-runtime", "aiplatform.googleapis.com", "x-api-key", "bearer ")
CREDENTIAL_NAMES = {name.upper() for name in argv.CLAUDE_BILLING | argv.CODEX_BILLING | argv.CLAUDE_IDENTITY}
STRIPPING_MODULE = "argv.py"


def scan_source(root: Path) -> list[str]:
    """`path:line kind` for every provider SDK import, model-API host and credential name outside the module that strips them, under `root`."""
    found = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            where = f"{path.relative_to(root).as_posix()}:{getattr(node, 'lineno', 0)}"
            modules = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            found += [f"{where} sdk-import" for m in modules if m.split(".")[0] in SDKS]
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found += [f"{where} api-host" for host in HOSTS if host in node.value.lower()]
                if path.name != STRIPPING_MODULE and node.value.upper() in CREDENTIAL_NAMES:
                    found.append(f"{where} credential-name")
    return found


# ---- RT-27: credentials never reach a child, an argument, a log or a prompt ---------------------


def _rt27(impl: Impl, run: Run) -> None:
    named = [f"billing-env:{n}" for n in sorted(CLAUDE_BILLING + CODEX_BILLING)] + [f"identity-env:{n}" for n in CLAUDE_OVERRIDES]
    values = {name: f"{SECRET}-{name}" for name in CLAUDE_BILLING + CLAUDE_OVERRIDES + CODEX_BILLING}
    with _world(impl) as w:
        w.env.update(values)
        for wp, role in (("a", "general-worker"), ("b", "backend-worker")):
            out = w.go(wp, role=role)
            run.expect(f"{role}: preflight is blocked and names every variable", (out.status, out.reasons), ("blocked", tuple(named)))
        stored = (w.database_bytes() + repr(w.store.events()).encode("utf-8")).decode("utf-8", "replace")
        run.expect("no value reached a reason, a log or the store", any(v in stored or v in " ".join(out.reasons) for v in values.values()), False)
        run.expect("nothing was started", (w.claude.started, w.codex.started), ([], []))

    base = {**os.environ, **values}
    dump = [sys.executable, "-I", "-c", "import json, os; print(json.dumps(sorted(os.environ)))"]
    for label, env in (("a child", impl.child_env(base)), ("a Claude child", dict(impl.claude_child_env(base, client_version="2.1.334").env)),
                       ("a Codex child", dict(impl.codex_child_env(base).env))):
        done = subprocess.run(dump, env=env, capture_output=True, timeout=60, check=False)
        seen = set(json.loads(done.stdout.decode("utf-8"))) if done.returncode == 0 else {"<dump failed>"}
        own = set(values) if label == "a child" else set(CLAUDE_BILLING + CLAUDE_OVERRIDES) if "Claude" in label else set(CODEX_BILLING)
        run.expect(f"the environment dump of {label} shows none of its credential or override variables", (seen & own, SECRET.encode() in done.stdout), (set(), False))

    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        (home / ".claude").mkdir()
        (home / ".claude" / "settings.json").write_text(json.dumps({"apiKeyHelper": f"/bin/get-key {SECRET}"}), encoding="utf-8", newline="\n")
        (home / ".codex").mkdir()
        (home / ".codex" / "config.toml").write_text('openai_base_url = "https://proxy.invalid/v1"\nmodel_provider = "custom"\n', encoding="utf-8", newline="\n")

        def reading(provider: str) -> AuthReading:
            found = impl.claude_config_blockers({}, home=home) if provider == "claude-code" else impl.codex_config_blockers({}, home=home)
            return AuthReading(provider, "subscription", found)

        with _world(impl, auth=reading) as w:
            claude, codex = w.go("a"), w.go("b", role="backend-worker")
            run.expect("a CLI configuration that names an API-key helper blocks, by setting name", (claude.status, claude.reasons), ("blocked", ("auth-config:claude-code:apiKeyHelper",)))
            run.expect("a custom base URL and provider in the Codex configuration block", (codex.status, codex.reasons), ("blocked", ("auth-config:codex:model_provider", "auth-config:codex:openai_base_url")))
            run.expect("no setting value was printed", SECRET in " ".join(claude.reasons + codex.reasons) or SECRET.encode() in w.database_bytes(), False)

    def unreadable(provider: str) -> AuthReading:
        return AuthReading(provider, "unreadable", (f"auth-mode:{provider}:unreadable",))

    def raising(provider: str) -> AuthReading:
        raise RuntimeError("the status command hung")

    for label, reader in (("an auth mode that reads as unreadable", unreadable), ("a reader that fails", raising)):
        with _world(impl, auth=reader) as w:
            out = w.go("a")
            run.expect(f"{label} is blocked", (out.status, out.reasons, w.claude.started), ("blocked", ("auth-mode:claude-code:unreadable",), []))

    with _world(impl, backoff=BackoffPolicy(base=1, cap=4, max_waits=3)) as w:
        lease = w.go("a").lease
        proc = w.claude.procs[lease.handle]
        proc.state, proc.failure = "failed", "rate-limit"
        [done] = w.broker.pump()
        advice = w.payloads("broker-failure")[-1]
        run.expect("a rate-limited run is advised to wait, never to call an API", (advice["failure"], advice["retry_after"] is not None), ("rate-limit", True))
        w.env["ANTHROPIC_API_KEY"] = values["ANTHROPIC_API_KEY"]  # a paid API fallback is offered
        w.clock.now += 2 * MIN
        again = w.broker.retry(done.lease_id, LaunchRequest(root_id="r", work_package="a", attempt=2, invocation_id="inv-a-2", role="general-worker", task="retry"))
        run.expect("the fallback is refused and no second process starts", (again.status, again.reasons, len(w.claude.started), len(w.codex.started)), ("blocked", ("billing-env:ANTHROPIC_API_KEY",), 1, 0))

    run.expect("the product source has no SDK import, no model-API host and no credential name outside the stripping module", impl.scan_source(ROOT / "hivesos"), [])
    with tempfile.TemporaryDirectory() as tmp:
        bait = Path(tmp)
        (bait / "bad.py").write_text('import anthropic\nHOST = "https://api.anthropic.com/v1"\nKEY = "ANTHROPIC_API_KEY"\n', encoding="utf-8", newline="\n")
        (bait / STRIPPING_MODULE).write_text('NAME = "ANTHROPIC_API_KEY"\n', encoding="utf-8", newline="\n")
        run.expect("a scan catches each seeded violation and allows the stripping module", impl.scan_source(bait), ["bad.py:1 sdk-import", "bad.py:2 api-host", "bad.py:3 credential-name"])

    modes = {"claude-code": "subscription", "codex": "subscription"}
    record = impl.release_receipt(three_round_ledger(), manifests=MANIFESTS, created_at=WHEN, security_check=_PLAIN, auth_modes=modes).record()
    run.expect("the receipt records the observed auth mode of each provider", record["auth_modes"], modes)


def _filtered(prefix: str):  # type: ignore[no-untyped-def]
    class Filter(Broker):
        def _blockers(self, request, provider):  # type: ignore[no-untyped-def]
            return [r for r in super()._blockers(request, provider) if not r.startswith(prefix)]
    return Filter


class _UnreadableIsFine(Broker):
    def _auth_blockers(self, provider):  # type: ignore[no-untyped-def]
        return []


def _forgetful_receipt(ledger, **kw):  # type: ignore[no-untyped-def]
    return release_receipt(ledger, **{**kw, "auth_modes": None})


_CREDENTIALS = types.SimpleNamespace(
    Store=Store, Broker=Broker, child_env=child_env, claude_child_env=argv.claude_child_env, codex_child_env=argv.codex_child_env,
    claude_config_blockers=claude_config_blockers, codex_config_blockers=codex_config_blockers, scan_source=scan_source, release_receipt=release_receipt)
RT27 = Fixture("RT-27", "API keys, tokens, base URLs, routing flags, overrides, a key helper, an unreadable mode and a paid fallback", _rt27, _CREDENTIALS, {
    "an API key does not block": variant(_CREDENTIALS, Broker=_filtered("billing-env:")),
    "a model override is not named": variant(_CREDENTIALS, Broker=_filtered("identity-env:")),
    "a child keeps its credentials": variant(_CREDENTIALS, child_env=lambda env: dict(env), claude_child_env=lambda base, *, client_version: types.SimpleNamespace(env=dict(base)),
                                             codex_child_env=lambda base: types.SimpleNamespace(env=dict(base))),
    "a key helper is not seen": variant(_CREDENTIALS, claude_config_blockers=lambda *a, **k: ()),
    "an unreadable mode launches": variant(_CREDENTIALS, Broker=_UnreadableIsFine),
    "the source scan sees nothing": variant(_CREDENTIALS, scan_source=lambda root: []),
    "the receipt forgets the auth modes": variant(_CREDENTIALS, release_receipt=_forgetful_receipt),
})


# ---- RT-26: the platform rules, run on whichever platform this is -------------------------------

ARGS_STUB = "import json, sys; print(json.dumps(sys.argv[1:]))"
TREE_STUB = """
import json, os, subprocess, sys, time
out = sys.argv[1]
time.sleep(0.4)  # lets the adapter place this process in its group or job before it starts children
kids = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]) for _ in range(2)]
with open(out + ".tmp", "w") as f:
    json.dump([os.getpid()] + [k.pid for k in kids], f)
os.replace(out + ".tmp", out)
time.sleep(120)
"""
AWKWARD = 'a b "c" ; $HOME %PATH% caf\u00e9 \'q\' `x` & | > <'  # spaces, quotes, a semicolon, a dollar sign, a percent sign and a non-ASCII character


def _stub_env() -> dict[str, str]:
    return {"SYSTEMROOT": os.environ["SYSTEMROOT"]} if sys.platform == "win32" else {}


def _wait(path: Path, seconds: float = 30.0):  # type: ignore[no-untyped-def]
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        time.sleep(0.05)
    return None


def _gone(pid: int, seconds: float = 3.0) -> bool:  # a confirmed termination has ended every process, so this is a short look, not a wait
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def _reap(tree) -> None:  # type: ignore[no-untyped-def]
    real = getattr(tree, "real", tree)
    real.terminate(grace=0.2, confirm_within=10)
    real.close()


def _rt26(impl: Impl, run: Run) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        out = directory / "args.json"
        tree = impl.start([sys.executable, "-I", "-c", ARGS_STUB, AWKWARD], env=_stub_env(), stdout_path=str(out))
        try:
            end = time.monotonic() + 30
            while tree.poll() is None and time.monotonic() < end:
                time.sleep(0.05)
            run.expect("(a) one awkward argument reaches the stub tool unchanged, and no shell reads it", json.loads(out.read_text(encoding="utf-8")) if out.exists() else None, [AWKWARD])
        finally:
            _reap(tree)

        stub = directory / "tree_stub.py"
        stub.write_text(TREE_STUB, encoding="utf-8", newline="\n")
        pids_file = directory / "pids.json"
        tree = impl.start([sys.executable, str(stub), str(pids_file)], env=_stub_env(), cwd=str(directory))
        try:
            pids = _wait(pids_file)
            run.expect("(b) a stub that starts two children is a tree of three live processes", (len(pids or []), all(pid_alive(p) for p in pids or [])), (3, True))
            ended = tree.terminate(grace=0.5, confirm_within=10)
            run.expect("(b) the whole tree is terminated and the end is confirmed", (ended.confirmed, all(_gone(p) for p in pids or [])), (True, True))
        finally:
            _reap(tree)

    with _world(impl) as w:
        lease = w.go("a").lease
        w.claude.procs[lease.handle].stubborn = True  # the process tree cannot be shown to have ended
        ended = w.broker.cancel(lease.lease_id)
        run.expect("(b) a termination that cannot be confirmed keeps the lease and its slot", (ended.confirmed, w.store.held_count("r"), w.final(lease)), (False, 1, None))

    spec = specgen.SPEC_PATH.read_text(encoding="utf-8")
    generated = [impl.as_json(impl.build_roles_doc(spec)), impl.build_roles_md(spec), *(impl.as_json(doc) for doc in impl.build_schemas(spec).values())]
    run.expect("(c) every generated text is built with LF only", any("\r" in text for text in generated), False)
    files = [ROOT / "registry" / "roles.json", ROOT / "policies" / "timeouts.json", ROOT / "docs" / "roles.md", *sorted((ROOT / "schemas").glob("*.json"))]
    run.expect("(c) the generated files on disk have no CR byte", [f.name for f in files if b"\r" in f.read_bytes()], [])
    run.expect("(c) they read back identical to what the specification generates", specgen.main(["--check"]), 0)

    posix, windows = "/work/repo", "C:\\work\\repo"
    run.expect("(d) a path under the root is inside, by the platform's rule", (impl.judge(posix, "src/a.py", windows=False), impl.judge(windows, "src\\a.py", windows=True)), ("inside", "inside"))
    run.expect("(d) two paths that differ only by case differ on a case-sensitive platform", impl.judge(posix, "/work/REPO/x", windows=False), "outside")
    run.expect("(d) and are the same path on a case-insensitive one", impl.judge(windows, "c:\\WORK\\Repo\\x", windows=True), "inside")
    run.expect("(d) a name that only starts like the root is not inside it", impl.judge(posix, "/work/repo-evil/x", windows=False), "outside")
    run.expect("(d) a path in another platform's form is judged as such", (impl.judge(posix, "C:\\x", windows=False), impl.judge(windows, "/etc/passwd", windows=True)), ("other-platform-form", "other-platform-form"))
    with tempfile.TemporaryDirectory() as tmp:
        refused = None
        try:
            impl.resolve_inside(tmp, "../outside.txt")
        except IsolationError as err:
            refused = err.reason
        run.expect("(d) a path outside the allowed root is refused", refused, "outside")

    def never(args, env, timeout):  # type: ignore[no-untyped-def]
        raise AssertionError("nothing is run for a tool that was not found")

    with tempfile.TemporaryDirectory() as tmp:
        report = impl.collect({"PATH": ""}, home=tmp, project_dir=tmp, which=lambda name, path=None: None, run=never)
        run.expect("(e) a provider tool that cannot be found is a blocker that names it, and nothing was run", report["blockers"], ["no-client:claude-code", "no-client:codex"])

    def refused_with(call) -> str:  # type: ignore[no-untyped-def]
        try:
            call()
        except argv.ArgvError as err:
            return str(err)
        return ""

    run.ok("(e) an effort the documentation does not show is refused, naming it", "effort" in refused_with(lambda: impl.claude_argv(sys.executable, model="m", effort="turbo")))
    run.ok("(e) a sandbox the documentation does not show is refused, naming it", "sandbox" in refused_with(lambda: impl.codex_exec_argv(sys.executable, model="m", effort="high", sandbox="danger-full-access", workdir=str(ROOT))))

    for platform in PLATFORMS:
        run.expect(f"(f) computer use with no verified adapter on {platform} is blocked there", impl.ComputerUse(platform, ()).blockers("computer-use-worker", ("desktop:main",)), [f"computer-use:no-verified-adapter:{platform}"])

    evals = ["base-1", "base-2", "base-3", "ev-1", "ev-2", "ev-3"]
    ran = {"macos": dict.fromkeys(evals, "passed"), "linux": dict.fromkeys(evals, "passed"), "windows": {**dict.fromkeys(evals, "passed"), "ev-3": "failed"}}
    record = impl.release_receipt(three_round_ledger(), manifests=MANIFESTS, created_at=WHEN, security_check=_PLAIN, platform_results=ran).record()
    run.expect("(g) the receipt lists the platforms that passed every mandatory eval and claims no other", record["platforms"], ["linux", "macos"])
    none = impl.release_receipt(three_round_ledger(), manifests=MANIFESTS, created_at=WHEN, security_check=_PLAIN).record()
    run.expect("(g) with no platform run it claims none", none["platforms"], [])


class _Splitting:
    """Hands the stub an argument list that something split on spaces."""

    def __call__(self, argv_, **kw):  # type: ignore[no-untyped-def]
        return start([*argv_[:-1], *argv_[-1].split(" ")], **kw)  # the last argument is the one under test


class _Lying:
    """A tree that says its end is confirmed without ending it."""

    def __init__(self, real) -> None:  # type: ignore[no-untyped-def]
        self.real = real

    def poll(self):  # type: ignore[no-untyped-def]
        return self.real.poll()

    def terminate(self, **kw):  # type: ignore[no-untyped-def]
        return Termination(True, "assumed")

    def close(self) -> None:
        pass


class _ReleasesAnyway(Broker):
    def cancel(self, lease_id, final_state="cancelled"):  # type: ignore[no-untyped-def]
        ended = super().cancel(lease_id, final_state)
        if not ended.confirmed:
            self._store.release(lease_id, self._store.get_lease(lease_id).fencing_token, final_state, termination_confirmed=True)
        return ended


def _lowercase_judge(root, path, *, windows):  # type: ignore[no-untyped-def]
    """Compares as plain strings by prefix."""
    return "inside" if (path if path.startswith(("/", "C:", "c:")) else root + "/" + path).startswith(root) else "outside"


def _crlf(doc):  # type: ignore[no-untyped-def]
    return specgen.as_json(doc).replace("\n", "\r\n")


def _every_platform(ledger, **kw):  # type: ignore[no-untyped-def]
    record = release_receipt(ledger, **kw).record()
    record["platforms"] = sorted(kw.get("platform_results") or {})
    body = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return Receipt(body, sha(body))


def _tolerant_argv(claude, *, model, effort, **kw):  # type: ignore[no-untyped-def]
    try:
        return argv.claude_argv(claude, model=model, effort=effort, **kw)
    except argv.ArgvError:
        return argv.claude_argv(claude, model=model, effort="high", **kw)  # a silent substitution


_PLATFORM = types.SimpleNamespace(
    Store=Store, Broker=Broker, start=start, judge=judge, resolve_inside=resolve_inside, collect=collect, claude_argv=argv.claude_argv, codex_exec_argv=argv.codex_exec_argv,
    ComputerUse=ComputerUse, release_receipt=release_receipt, as_json=specgen.as_json, build_roles_doc=specgen.build_roles_doc, build_roles_md=specgen.build_roles_md,
    build_schemas=specgen.build_schemas)
RT26 = Fixture("RT-26", "argument passthrough, whole-tree termination, LF files, path rules, missing tools, computer use and platform coverage", _rt26, _PLATFORM, {
    "an argument is split on spaces": variant(_PLATFORM, start=_Splitting()),
    "a termination is assumed": variant(_PLATFORM, start=lambda argv_, **kw: _Lying(start(argv_, **kw))),
    "an unconfirmed termination frees the slot": variant(_PLATFORM, Broker=_ReleasesAnyway),
    "generated files use CRLF": variant(_PLATFORM, as_json=_crlf),
    "paths are compared as strings": variant(_PLATFORM, judge=_lowercase_judge),
    "a missing tool is not a blocker": variant(_PLATFORM, collect=lambda *a, **k: {**collect(*a, **k), "blockers": []}),
    "an undocumented effort is replaced": variant(_PLATFORM, claude_argv=_tolerant_argv),
    "computer use is verified everywhere": variant(_PLATFORM, ComputerUse=_AnyAdapter),
    "every platform is claimed": variant(_PLATFORM, release_receipt=_every_platform),
})

FIXTURES = (RT26, RT27)
