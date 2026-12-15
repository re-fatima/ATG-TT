#!/usr/bin/env python3
"""Run the ORIGINAL ATG client (Assembly-CSharp.dll via Mono) against a live
server and assert the whole login + world-entry flow through the client's own
networking/serialization code.

Usage:
    python3 tools/sim_client/run_sim_client.py [--port N] [--fresh]
        [--scenario login|spawn] [--timeout S] [--build]

- starts the server on an ephemeral port (or --port), fresh DB by default
- invokes  mono tools/sim_client/bin/SimClient.exe
- asserts the summary line, returns nonzero on any [FAIL]/decode exception
"""
import argparse, json, os, re, signal, socket, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN = os.path.join(ROOT, "tools", "sim_client", "bin")

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p

def wait_server(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.2)
    return False

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=free_port())
    ap.add_argument("--no-fresh", action="store_true")
    ap.add_argument("--scenario", default="spawn",
                    help="built-in scenario (login|spawn|play|capture) or a "
                         ".json scenario file")
    ap.add_argument("--scenario-file", default=None,
                    help="run a generic .json scenario file (alias for --scenario file)")
    ap.add_argument("--timeout", type=float, default=8.0)
    ap.add_argument("--build", action="store_true")
    args = ap.parse_args()
    if args.scenario_file:
        args.scenario = os.path.abspath(args.scenario_file)
    elif args.scenario and args.scenario.endswith(".json"):
        args.scenario = os.path.abspath(args.scenario)

    need_build = args.build or not os.path.exists(os.path.join(BIN, "SimClient.exe"))
    if need_build:
        managed = (os.environ.get("MAN") or
                   os.path.join(ROOT, "research", "extracted", "assets", "bin", "Data", "Managed"))
        if not os.path.exists(os.path.join(managed, "Assembly-CSharp.dll")):
            sys.exit("error: SimClient.exe is missing but the ORIGINAL Managed assemblies "
                     "were not found at '" + managed + "'. Build the harness once with:\n"
                     "  MAN=/path/to/ATG-PS/research/extracted/assets/bin/Data/Managed "
                     "bash " + os.path.join("tools", "sim_client", "build.sh"))
        subprocess.run(["bash", os.path.join(ROOT, "tools", "sim_client", "build.sh")],
                       check=True, cwd=ROOT)

    env = dict(os.environ)
    env["ATG_PORT"] = str(args.port)
    env["ATG_BIND_HOST"] = "127.0.0.1"
    env["ATG_ADVERTISE_IP"] = "127.0.0.1"
    # The harness keeps its single connection alive without entering the world,
    # so the v235 gate->game handoff close must stay off here.
    env["ATG_GATE_HANDOFF"] = "0"
    # The 67 scenario JSONs were authored and reviewed against the level-80
    # default world (e.g. equip_flow swaps a bought LVL1 chest for the worn
    # starter chest, which only differs from the LVL1 chest when characters
    # start above level ~10). Pin the harness to that world explicitly; the
    # standalone server default remains ATG_START_LEVEL=1 for real gameplay.
    env["ATG_START_LEVEL"] = "80"
    if not args.no_fresh:
        env["ATG_FRESH_DB"] = "1"

    # A scenario JSON may carry a top-level "env" object to override ATG_*
    # server variables (e.g. {"env": {"ATG_START_LEVEL": "1"}} to test the
    # level-1 welfare/mystery/big-sale big-pack layout instead of the default
    # level-80 world the pre-existing scenarios were authored against).
    if args.scenario.endswith(".json"):
        try:
            with open(args.scenario, encoding="utf-8") as fh:
                scenario_env = json.load(fh).get("env") or {}
            env.update({k: str(v) for k, v in scenario_env.items()})
        except (OSError, ValueError):
            pass

    # free_port() closes its probe socket before the server binds, so a port
    # can be stolen in between (rare under parallelism/leftover listeners).
    # If the server died before wait_server() returned, it likely lost the
    # bind race — pick a fresh port and retry instead of talking to a stranger.
    attempts = 0
    srv = None
    while True:
        port = args.port if attempts == 0 else free_port()
        srv = subprocess.Popen(
            [sys.executable, "-m", "server.main"],
            cwd=ROOT, env=dict(env, ATG_PORT=str(port)),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            if not wait_server(port):
                out = srv.stdout.read().decode("utf-8", "replace")[-4000:]
                raise SystemExit("server failed to start:\n" + out)
            if srv.poll() is not None:
                out = srv.stdout.read().decode("utf-8", "replace")[-2000:]
                attempts += 1
                if attempts >= 3:
                    raise SystemExit("server bound %d then died:\n%s" % (port, out))
                print("[runner] server on %d died early (bind race?), retrying ..." % port)
                continue
            port_final = port
            break
        except subprocess.TimeoutExpired:
            attempts += 1
            if attempts >= 3:
                raise
            print("[runner] server on %d slow to start, retrying ..." % port)
            continue
    try:
        cmd = ["mono", "SimClient.exe", "127.0.0.1", str(port_final),
               str(args.timeout), args.scenario]
        r = subprocess.run(cmd, cwd=BIN, capture_output=True, text=True,
                           timeout=120)
        text = r.stdout + r.stderr
        # drop mono's harmless BCL-version warnings
        clean = "\n".join(l for l in text.splitlines()
                          if "out of sync" not in l.lower()
                          and "do not report this as a bug" not in l.lower()
                          and "cant resolve internal call" not in l.lower())
        print(clean)
        m = re.search(r"=== PASSED=(\d+) FAILURES=(\d+) PUSHES=(\d+)", clean)
        passed, failed, pushes = ((int(x) for x in m.groups())
                                  if m else (-1, -1, -1))
        if failed != 0:
            srv.terminate()
            try:
                so = srv.stdout.read().decode("utf-8", "replace")[-8000:]
                print("\n--- server output ---\n" + so + "\n--- end ---")
            except Exception:
                pass
        if r.returncode != 0 or not m:
            raise SystemExit(1)
        if failed != 0:
            raise SystemExit(f"sim client FAILURES={failed}")
        print(f"\n[ok] original-client sim: PASSED={passed} FAILURES={failed} PUSHES={pushes}")
        return 0
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        # allow the server's sqlite file to be removed by next fresh run

if __name__ == "__main__":
    sys.exit(main())
