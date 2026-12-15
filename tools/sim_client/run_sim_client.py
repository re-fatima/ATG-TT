#!/usr/bin/env python3
"""Run the ORIGINAL ATG client (Assembly-CSharp.dll via Mono) against a live
server and assert the whole flow through the client's own networking and
serialization code.

Usage:
    python3 tools/sim_client/run_sim_client.py [--scenario NAME|FILE]
        [--port N] [--no-fresh] [--timeout S] [--build]
        [--server-root PATH] [--managed PATH] [--jobs N]
        [--all] [--filter GLOB] [--report report.json] [--fail-fast]
        [--list-scenarios]

- starts the server under test on an ephemeral port (fresh DB by default)
- invokes  mono tools/sim_client/bin/SimClient.exe
- asserts the summary line, exits nonzero on any [FAIL]/decode exception

Server under test
-----------------
By default the server in this repository (`<repo>/server`) is booted. Point
`--server-root` (or env `ATG_SERVER_ROOT`) at another checkout to test that
server with this tool, for example the full ATG-PS backend:

    python3 tools/sim_client/run_sim_client.py \
        --server-root ../ATG-PS --scenario login_and_spawn

Scenario lookup order (for a bare name or NAME.json):
  1. the path as given (relative to the current directory)
  2. <this repo>/tools/sim_client/scenarios
  3. <server-root>/tools/sim_client/scenarios

Batch mode (`--all`, `--jobs N`) runs every scenario JSON with isolated
ports and temporary databases, then prints a summary table and (optionally)
writes a JSON report (`--report`). Exit codes: 0 = all green, 1 = at least
one failure, 2 = setup error (missing mono / binary / server / scenario).
"""
import argparse
import concurrent.futures
import difflib
import fnmatch
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOL_DIR = os.path.join(ROOT, "tools", "sim_client")
BIN_DIR = os.path.join(TOOL_DIR, "bin")
BUILTINS = ("login", "spawn", "play", "capture")
SUMMARY_RE = re.compile(r"=== PASSED=(\d+) FAILURES=(\d+) PUSHES=(\d+)")

_print_lock = threading.RLock()


def out(msg=""):
    with _print_lock:
        print(msg, flush=True)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_server(port, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.02)
    return False


# --- path resolution ---------------------------------------------------------

def resolve_server_root(explicit):
    """Return (server_root, source) for the backend to boot."""
    cand = explicit or os.environ.get("ATG_SERVER_ROOT")
    if cand:
        root = os.path.abspath(cand)
        return root, "--server-root" if explicit else "ATG_SERVER_ROOT"
    return ROOT, "repo default"


def server_entry_ok(server_root):
    return os.path.isfile(os.path.join(server_root, "server", "main.py"))


def managed_candidates(server_root):
    rel = os.path.join("research", "extracted", "assets", "bin", "Data", "Managed")
    cands = []
    for base in (ROOT, server_root,
                 os.path.dirname(ROOT), os.path.dirname(server_root)):
        if not base:
            continue
        p = os.path.abspath(os.path.join(base, rel))
        if p not in cands:
            cands.append(p)
    # also accept a sibling ATG-PS checkout next to either repo
    for base in (ROOT, server_root):
        sib = os.path.abspath(os.path.join(os.path.dirname(base), "ATG-PS", rel))
        if sib not in cands:
            cands.append(sib)
    return cands


def resolve_managed(explicit, server_root):
    """Return (managed_dir, searched_paths) or (None, searched)."""
    if explicit or os.environ.get("MAN"):
        p = os.path.abspath(explicit or os.environ.get("MAN"))
        if os.path.isfile(os.path.join(p, "Assembly-CSharp.dll")):
            return p, [p]
        return None, [p]
    cands = managed_candidates(server_root)
    for p in cands:
        if os.path.isfile(os.path.join(p, "Assembly-CSharp.dll")):
            return p, cands
    return None, cands


def scenario_dirs(server_root):
    """Scenario search directories, most specific first."""
    dirs = []
    tool_dir = os.path.join(TOOL_DIR, "scenarios")
    dirs.append(tool_dir)
    if os.path.abspath(server_root) != os.path.abspath(ROOT):
        d = os.path.join(server_root, "tools", "sim_client", "scenarios")
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    # sibling ATG-PS scenarios as a fallback (the tool can test the subset
    # server while still reaching the full scenario library)
    for base in (ROOT, server_root):
        d = os.path.abspath(os.path.join(os.path.dirname(base),
                            "ATG-PS", "tools", "sim_client", "scenarios"))
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    return dirs


def all_scenario_files(server_root, explicit_dir=None, patterns=None):
    """Ordered list of scenario JSON files for --all."""
    dirs = []
    if explicit_dir:
        dirs = [os.path.abspath(explicit_dir)]
    elif os.path.abspath(server_root) != os.path.abspath(ROOT):
        d = os.path.join(server_root, "tools", "sim_client", "scenarios")
        dirs = [d if os.path.isdir(d) else os.path.join(TOOL_DIR, "scenarios")]
    else:
        dirs = [os.path.join(TOOL_DIR, "scenarios")]
    seen = []
    for d in dirs:
        for f in sorted(glob.glob(os.path.join(d, "*.json"))):
            if f not in seen:
                seen.append(f)
    if patterns:
        def ok(f):
            base = os.path.basename(f)
            return any(fnmatch.fnmatch(base, p) or p in base
                       for p in patterns)
        seen = [f for f in seen if ok(f)]
    return seen


def resolve_scenario(value, server_root):
    """Resolve --scenario/positional value to a built-in name or JSON path."""
    if value in BUILTINS:
        return value
    if value.endswith(".json"):
        if os.path.isfile(value):
            return os.path.abspath(value)
        base = os.path.basename(value)
        for d in scenario_dirs(server_root):
            p = os.path.join(d, base)
            if os.path.isfile(p):
                return p
        return None
    for d in scenario_dirs(server_root):
        for cand in (os.path.join(d, value + ".json"), os.path.join(d, value)):
            if os.path.isfile(cand):
                return cand
    return None


def available_scenario_names(server_root):
    names = set(BUILTINS)
    for d in scenario_dirs(server_root):
        for f in glob.glob(os.path.join(d, "*.json")):
            names.add(os.path.splitext(os.path.basename(f))[0])
    return sorted(names)


def scenario_env(path):
    """Read a scenario's top-level {"env": {...}} block (if any)."""
    if not path or not path.endswith(".json"):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        env = data.get("env") or {}
        return {str(k): str(v) for k, v in env.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def scenario_name(path):
    return os.path.splitext(os.path.basename(path))[0]


# --- build -------------------------------------------------------------------

def ensure_binary(args, server_root, managed):
    """Build bin/SimClient.exe when missing or --build was given."""
    exe = os.path.join(BIN_DIR, "SimClient.exe")
    if not args.build and os.path.isfile(exe):
        return True
    if not managed:
        searched = "\n  ".join(managed_candidates(server_root))
        sys.stderr.write(
            "error: SimClient.exe is missing and the ORIGINAL client Managed "
            "assemblies (Assembly-CSharp.dll ...) were not found.\n"
            "Search path:\n  %s\n"
            "Point --managed / MAN at the directory that holds Assembly-CSharp.dll "
            "(for example ATG-PS/research/extracted/assets/bin/Data/Managed), then "
            "build once with:\n  MAN=/path/to/Managed bash %s\n"
            % (searched, os.path.join("tools", "sim_client", "build.sh")))
        return False
    env = dict(os.environ)
    env["MAN"] = managed
    r = subprocess.run(["bash", os.path.join(TOOL_DIR, "build.sh")],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write("error: harness build failed (exit %d)\n%s\n%s\n"
                         % (r.returncode, r.stdout[-3000:], r.stderr[-3000:]))
        return False
    return os.path.isfile(exe)


# --- one scenario run --------------------------------------------------------

def clean_client_output(text):
    """Drop mono's harmless BCL-version warnings."""
    return "\n".join(l for l in text.splitlines()
                     if "out of sync" not in l.lower()
                     and "do not report this as a bug" not in l.lower()
                     and "cant resolve internal call" not in l.lower())


def parse_output(text):
    """Extract (passed, failures, pushes, fail_lines, has_summary)."""
    m = SUMMARY_RE.search(text)
    fail_lines = [ln.strip() for ln in text.splitlines()
                  if "[FAIL]" in ln]
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)),
                fail_lines, True)
    return (-1, -1, -1, fail_lines, False)


def read_tail(path, limit=8000):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode("utf-8", "replace")[-limit:]
    except OSError:
        return ""


def boot_server(server_root, env, log_path, preferred_port=None):
    """Start `python -m server.main` on a free port, retrying bind races.

    Returns (proc, port, logfh). Raises RuntimeError with server output on
    failure.
    """
    attempts = 0
    while True:
        port = preferred_port if (attempts == 0 and preferred_port) else free_port()
        logfh = open(log_path, "wb")
        srv = subprocess.Popen(
            [sys.executable, "-m", "server.main"],
            cwd=server_root, env=dict(env, ATG_PORT=str(port)),
            stdout=logfh, stderr=subprocess.STDOUT)
        try:
            if not wait_server(port):
                srv.poll()
                tail = read_tail(log_path, 4000)
                try:
                    srv.kill()
                except OSError:
                    pass
                logfh.close()
                raise RuntimeError("server failed to start:\n" + tail)
            if srv.poll() is not None:
                tail = read_tail(log_path, 2000)
                logfh.close()
                attempts += 1
                if attempts >= 3:
                    raise RuntimeError("server bound %d then died:\n%s" % (port, tail))
                continue
            return srv, port, logfh
        except Exception:
            raise


def run_scenario(spec, args, server_root, base_env, quiet=False):
    """Boot a fresh server and run ONE scenario through the real client.

    Returns a result dict:
      {scenario, path, ok, passed, failures, pushes, duration_s,
       fail_lines, error, output}
    Never raises for a scenario failure; raises only on internal misuse.
    """
    result = {
        "scenario": spec, "path": None, "ok": False,
        "passed": -1, "failures": -1, "pushes": -1,
        "duration_s": 0.0, "fail_lines": [], "error": None, "output": "",
    }
    started = time.time()
    resolved = resolve_scenario(spec, server_root)
    if resolved is None:
        result["error"] = ("unknown scenario %r (no built-in and no .json file "
                           "found in: %s)" % (spec, ", ".join(scenario_dirs(server_root))))
        result["duration_s"] = time.time() - started
        return result
    result["scenario"] = spec if spec in BUILTINS else scenario_name(resolved)
    result["path"] = None if spec in BUILTINS else resolved

    tmp_db = None
    log_path = None
    logfh = None
    srv = None
    try:
        env = dict(base_env)
        if not args.no_fresh:
            env["ATG_FRESH_DB"] = "1"
            fd, tmp_db = tempfile.mkstemp(prefix="atg_sim_", suffix=".db")
            os.close(fd)
            os.unlink(tmp_db)
            env["ATG_DB_PATH"] = tmp_db
        env.update(scenario_env(result["path"]))

        fd, log_path = tempfile.mkstemp(prefix="atg_srv_", suffix=".log")
        os.close(fd)
        pref = args.port if (args.port and not args.all) else None
        srv, port, logfh = boot_server(server_root, env, log_path, pref)

        cmd = ["mono", "SimClient.exe", "127.0.0.1", str(port),
               str(args.timeout), resolved]
        try:
            r = subprocess.run(cmd, cwd=BIN_DIR, capture_output=True, text=True,
                               timeout=args.client_timeout)
            raw = r.stdout + r.stderr
            rc = r.returncode
            timed_out = False
        except subprocess.TimeoutExpired as e:
            raw = ((e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes)
                   else (e.stdout or "")) + \
                  ((e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes)
                   else (e.stderr or ""))
            rc = -1
            timed_out = True

        clean = clean_client_output(raw)
        result["output"] = clean
        passed, failures, pushes, fail_lines, has_summary = parse_output(clean)
        result.update(passed=passed, failures=failures, pushes=pushes,
                      fail_lines=fail_lines)
        if timed_out:
            result["error"] = "client timed out after %ss" % args.client_timeout
        elif not has_summary:
            result["error"] = "no summary line (client exit %s)" % rc
        elif rc != 0 or failures != 0:
            result["error"] = "FAILURES=%d (exit %s)" % (failures, rc)
        else:
            result["ok"] = True

        if not result["ok"] and not quiet:
            srv_tail = read_tail(log_path, 8000)
            if clean:
                out(clean)
            else:
                out("(no client output)")
            out("\n--- server output ---\n" + srv_tail)
            if not srv_tail.endswith("\n"):
                out("")
            out("--- end ---")
        elif not quiet:
            out(clean)
        return result
    except Exception as e:  # server boot failure etc.
        result["error"] = "%s: %s" % (type(e).__name__, e)
        if not quiet and log_path:
            tail = read_tail(log_path, 4000)
            if tail:
                out("\n--- server output ---\n" + tail + "\n--- end ---")
        return result
    finally:
        result["duration_s"] = round(time.time() - started, 3)
        if srv is not None:
            try:
                srv.terminate()
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    srv.kill()
                    srv.wait(timeout=5)
                except Exception:
                    pass
            except Exception:
                pass
        if logfh is not None:
            try:
                logfh.close()
            except Exception:
                pass
        for p in (log_path, tmp_db,
                  (tmp_db + "-wal") if tmp_db else None,
                  (tmp_db + "-shm") if tmp_db else None):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass


# --- CLI ---------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(
        description="Run the ORIGINAL ATG client (Assembly-CSharp.dll under "
                    "Mono) against a live server and assert the flow.",
        epilog="Exit codes: 0 all green, 1 scenario failure(s), 2 setup error.")
    ap.add_argument("scenarios", nargs="*",
                    help="one or more scenario names/files (built-ins: login, "
                         "spawn, play, capture). With --all, these are ignored.")
    ap.add_argument("--port", type=int, default=None,
                    help="fixed server port (default: ephemeral)")
    ap.add_argument("--no-fresh", action="store_true",
                    help="keep the server database between runs")
    ap.add_argument("--scenario", default=None,
                    help="built-in scenario or .json scenario file/name")
    ap.add_argument("--scenario-file", default=None,
                    help="run a generic .json scenario file (alias for --scenario)")
    ap.add_argument("--scenario-dir", default=None,
                    help="directory used to discover scenarios for --all")
    ap.add_argument("--timeout", type=float, default=8.0,
                    help="default RPC wait timeout in seconds (default 8)")
    ap.add_argument("--client-timeout", type=float, default=120.0,
                    help="hard timeout for the mono client process (default 120s)")
    ap.add_argument("--build", action="store_true",
                    help="rebuild the harness before running")
    ap.add_argument("--server-root", default=None,
                    help="checkout whose server/ is booted (default: this repo; "
                         "env ATG_SERVER_ROOT); e.g. ../ATG-PS for the full server")
    ap.add_argument("--managed", default=None,
                    help="directory holding the original Managed DLLs (env MAN)")
    ap.add_argument("--all", action="store_true",
                    help="run every scenario JSON in the scenario directory")
    ap.add_argument("--filter", action="append", default=None, metavar="GLOB",
                    help="with --all: only run scenarios whose file name matches "
                         "GLOB (substring or glob); repeatable")
    ap.add_argument("--jobs", type=int, default=None,
                    help="parallel scenario runs (default 1; --all defaults to 4)")
    ap.add_argument("--fail-fast", action="store_true",
                    help="stop launching new scenarios after the first failure")
    ap.add_argument("--report", default=None,
                    help="write a JSON report of the run to this path")
    ap.add_argument("--list-scenarios", action="store_true",
                    help="list discoverable scenarios and exit")
    return ap


def write_report(path, report):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, sort_keys=True)
            fh.write("\n")
        out("[report] wrote " + os.path.abspath(path))
    except OSError as e:
        sys.stderr.write("warning: could not write report %s: %s\n" % (path, e))


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)

    server_root, root_src = resolve_server_root(args.server_root)
    if not server_entry_ok(server_root):
        sys.stderr.write(
            "error: no server found at %s (need server/main.py).\n"
            "Use --server-root PATH (or env ATG_SERVER_ROOT) to point at a "
            "checkout such as ATG-PS.\n" % server_root)
        return 2

    if args.list_scenarios:
        for d in scenario_dirs(server_root):
            if not os.path.isdir(d):
                continue
            out("# " + d)
            for f in sorted(glob.glob(os.path.join(d, "*.json"))):
                try:
                    with open(f, encoding="utf-8") as fh:
                        name = json.load(fh).get("name", "")
                except (OSError, ValueError):
                    name = ""
                out("  %-28s %s" % (scenario_name(f), name))
        out("# built-ins: " + ", ".join(BUILTINS))
        return 0

    managed, searched = resolve_managed(args.managed, server_root)
    if not ensure_binary(args, server_root, managed):
        return 2
    if shutil.which("mono") is None:
        sys.stderr.write(
            "error: 'mono' was not found in PATH. Install Mono (Debian/Ubuntu: "
            "mono-devel / mono-complete) to run the original-client harness.\n")
        return 2

    base_env = dict(os.environ)
    base_env["ATG_BIND_HOST"] = "127.0.0.1"
    base_env["ATG_ADVERTISE_IP"] = "127.0.0.1"
    # The harness keeps its single connection alive without entering the world,
    # so the v235 gate->game handoff close must stay off here.
    base_env["ATG_GATE_HANDOFF"] = "0"
    # The scenarios were authored against the level-80 default world. Pin the
    # harness to that world explicitly; a scenario's top-level "env" block may
    # override any ATG_* server variable.
    base_env["ATG_START_LEVEL"] = "80"

    out("[runner] server root: %s (%s)" % (server_root, root_src))
    out("[runner] tool root:   %s" % ROOT)

    # ---- select scenarios --------------------------------------------------
    specs = []
    if args.all:
        files = all_scenario_files(server_root, args.scenario_dir, args.filter)
        if not files:
            sys.stderr.write("error: no scenario .json files found for --all\n")
            return 2
        specs = files
    else:
        if args.scenario_file:
            args.scenario = args.scenario_file
        chosen = []
        if args.scenario:
            chosen.append(args.scenario)
        chosen.extend(args.scenarios)
        if not chosen:
            chosen.append("spawn")
        specs = chosen

    # Fail early, with suggestions, when a requested scenario does not exist.
    for s in specs:
        if resolve_scenario(s, server_root) is None:
            names = available_scenario_names(server_root)
            close = difflib.get_close_matches(str(s), names, n=5, cutoff=0.5)
            sys.stderr.write("error: unknown scenario %r\n" % (s,))
            if close:
                sys.stderr.write("  did you mean: %s\n" % ", ".join(close))
            sys.stderr.write("  available (%d): %s\n" % (len(names), ", ".join(names)))
            return 2

    jobs = args.jobs if args.jobs is not None else (4 if args.all else 1)
    jobs = max(1, min(jobs, len(specs)))
    batch = args.all or len(specs) > 1
    started = time.time()
    results = []

    if not batch:
        res = run_scenario(specs[0], args, server_root, base_env)
        results.append(res)
    else:
        out("[runner] running %d scenario(s) with %d job(s), timeout %ss each"
            % (len(specs), jobs, args.timeout))
        stop = threading.Event()
        done = [0]
        total = len(specs)

        def work(spec):
            if stop.is_set():
                return None
            r = run_scenario(spec, args, server_root, base_env, quiet=True)
            with _print_lock:
                done[0] += 1
                idx = done[0]
                status = "PASS" if r["ok"] else "FAIL"
                out("[%3d/%d] %s %-30s passed=%-3s failed=%-3s pushes=%-3s "
                    "%.2fs%s" % (
                        idx, total, status, r["scenario"], r["passed"],
                        r["failures"], r["pushes"], r["duration_s"],
                        "" if r["ok"] else "  <-- " + (r["error"] or "failed")))
                if not r["ok"]:
                    for ln in (r["fail_lines"] or [])[:12]:
                        out("          " + ln)
                    if len(r["fail_lines"]) > 12:
                        out("          ... %d more [FAIL] lines" %
                            (len(r["fail_lines"]) - 12))
                if not r["ok"] and args.fail_fast:
                    stop.set()
            return r

        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
            futs = [ex.submit(work, s) for s in specs]
            for f in futs:
                r = f.result()
                if r is not None:
                    results.append(r)

    elapsed = time.time() - started
    failed = [r for r in results if not r["ok"]]

    # ---- summary -----------------------------------------------------------
    if batch:
        out("")
        out("[runner] %d scenario(s): %d passed, %d failed in %.1fs"
            % (len(results), len(results) - len(failed), len(failed), elapsed))
        if failed:
            out("[runner] failed scenarios:")
            for r in failed:
                out("  - %s: %s" % (r["scenario"], r["error"] or "failed"))
                for ln in (r["fail_lines"] or [])[:8]:
                    out("      " + ln)
    else:
        r = results[0] if results else None
        if r and r["ok"]:
            out("\n[ok] original-client sim: PASSED=%s FAILURES=%s PUSHES=%s "
                "(%.2fs)" % (r["passed"], r["failures"], r["pushes"],
                             r["duration_s"]))
        elif r:
            out("\n[fail] original-client sim: %s (%s)"
                % (r["scenario"], r["error"] or "failed"))
            for ln in (r["fail_lines"] or [])[:20]:
                out("  " + ln)

    report = {
        "tool": "atg-sim-client",
        "server_root": server_root,
        "server_root_source": root_src,
        "tool_root": ROOT,
        "managed": managed,
        "scenario_dir": (os.path.dirname(specs[0]) if specs and
                         os.path.isabs(specs[0]) else None),
        "jobs": jobs,
        "duration_s": round(elapsed, 3),
        "total": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": [{
            "scenario": r["scenario"],
            "path": r["path"],
            "ok": r["ok"],
            "passed": r["passed"],
            "failures": r["failures"],
            "pushes": r["pushes"],
            "duration_s": r["duration_s"],
            "fail_lines": r["fail_lines"],
            "error": r["error"],
        } for r in results],
    }
    if args.report:
        write_report(args.report, report)

    if failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
