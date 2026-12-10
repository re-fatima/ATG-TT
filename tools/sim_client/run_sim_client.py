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
import argparse, os, re, signal, socket, subprocess, sys, tempfile, time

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

    if args.build or not os.path.exists(os.path.join(BIN, "SimClient.exe")):
        subprocess.run(["bash", os.path.join(ROOT, "tools", "sim_client", "build.sh")],
                       check=True, cwd=ROOT)

    env = dict(os.environ)
    env["ATG_PORT"] = str(args.port)
    env["ATG_BIND_HOST"] = "127.0.0.1"
    env["ATG_ADVERTISE_IP"] = "127.0.0.1"
    if not args.no_fresh:
        env["ATG_FRESH_DB"] = "1"

    srv = subprocess.Popen(
        [sys.executable, "-m", "server.main"],
        cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        if not wait_server(args.port):
            out = srv.stdout.read().decode("utf-8", "replace")[-4000:]
            raise SystemExit("server failed to start:\n" + out)
        cmd = ["mono", "SimClient.exe", "127.0.0.1", str(args.port),
               str(args.timeout), args.scenario]
        r = subprocess.run(cmd, cwd=BIN, capture_output=True, text=True, timeout=120)
        text = r.stdout + r.stderr
        # drop mono's harmless BCL-version warnings
        clean = "\n".join(l for l in text.splitlines()
                          if "out of sync" not in l.lower()
                          and "do not report this as a bug" not in l.lower()
                          and "cant resolve internal call" not in l.lower())
        print(clean)
        m = re.search(r"=== PASSED=(\d+) FAILURES=(\d+) PUSHES=(\d+)", clean)
        if r.returncode != 0 or not m:
            raise SystemExit(1)
        passed, failed, pushes = (int(x) for x in m.groups())
        if failed != 0:
            raise SystemExit(f"sim client FAILURES={failed}")
        print(f"\n[ok] original-client sim: PASSED={passed} FAILURES={failed} PUSHES={pushes}")
        return 0
    finally:
        srv.terminate()
        try: srv.wait(timeout=10)
        except subprocess.TimeoutExpired: srv.kill()
        # allow the server's sqlite file to be removed by next fresh run

if __name__ == "__main__":
    sys.exit(main())
