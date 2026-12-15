"""Original-client simulated harness test.

Runs the ORIGINAL Assembly-CSharp.dll (the actual ATG client networking +
sproto serialization code) under Mono against a live server and asserts the
full login + world-entry flow decodes through the client's own code path with
zero wire/type failures. Acts as the behavioural reference: the server must
produce bytes the real client can decode.

Requires mono (Debian: mono-complete). Skipped automatically when unavailable.
"""

import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, "tools", "sim_client", "run_sim_client.py")
BIN_DIR = os.path.join(ROOT, "tools", "sim_client", "bin")

pytestmark = pytest.mark.skipif(
    shutil.which("mono") is None or not os.path.exists(BIN_DIR),
    reason="mono and/or built sim_client not available")


def _run(scenario):
    r = subprocess.run(
        [sys.executable, RUNNER, "--scenario", scenario],
        cwd=ROOT, capture_output=True, text=True, timeout=180)
    return r


def test_original_client_login_flow():
    r = _run("login")
    # decoder errors crash the process; assert on the summary line
    assert "=== PASSED=" in r.stdout, "missing summary\n" + r.stdout + r.stderr
    assert "FAILURES=0" in re_summary(r.stdout), r.stdout
    assert r.returncode == 0, (r.stdout + r.stderr)


def test_original_client_spawn_world_entry():
    r = _run("spawn")
    out = r.stdout
    assert "critical world-entry pushes arrived" in out, out
    assert "FAILURES=0" in re_summary(out), out
    assert "PUSHES=10" in re_summary(out), "expected the world-entry burst\n" + out
    assert r.returncode == 0, (out + r.stderr)


def test_original_client_gameplay_requests():
    r = _run("play")
    out = r.stdout
    assert "connection alive after gameplay requests" in out, out
    assert "FAILURES=0" in re_summary(out), out
    assert r.returncode == 0, (out + r.stderr)

def re_summary(text):
    import re
    m = re.search(r"=== PASSED=\d+ FAILURES=\d+ PUSHES=\d+", text)
    return m.group(0) if m else "<no summary>"


# --- Golden client wire capture --------------------------------------------
# The EXACT bytes the ORIGINAL client emits for these three requests (from a
# Mono capture run of the ORIGINAL SocketAPI/NetSender path). Any change to
# these bytes means the client encoder changed (or the harness broke) — they
# pin the real client's wire format as a regression fixture. The server must
# decode each to the fields the client intended.

GOLDEN_FRAMES = {
    # unlock_function_complete(268): {0:"109", 1:1}
    268: "000C1D011A0202C5040331300139",
    # move(101): {0: position{x=100,y=5,z=200,o=90}, 1:true}
    101: "000E1501CC0245040A0475CA0C9201B6",
    # chat(120): {2:"hello from the original client (sim)", 3:0}
    120: "002F5501F20303140224FF0368656C6C6F2066726F6D20746865206F726967696E616C20636C69656E7420280F73696D29",
}

POSITION_SPEC = {0: "i", 1: "i", 2: "i", 3: "i"}


def test_original_client_wire_golden():
    r = _run("capture")
    out = r.stdout
    assert "FAILURES=0" in re_summary(out), out
    assert r.returncode == 0, (out + r.stderr)

    tx = [ln.split("[TX] ", 1)[1].strip() for ln in out.splitlines()
          if ln.startswith("[TX] ")]
    assert len(tx) == 3, "expected 3 captured frames, got %d\n%s" % (len(tx), out)

    sys.path.insert(0, ROOT)
    from server import protocol as P
    from server import sproto

    by_tag = {}
    for hexframe in tx:
        frame = bytes.fromhex(hexframe)
        length = (frame[0] << 8) | frame[1]
        raw = sproto.sproto_unpack(frame[2:2 + length])
        msg = P.parse_frame(raw, response=False)
        by_tag[msg.type] = hexframe
        assert msg.session is None, "golden requests are fire-and-forget"

    # golden byte-level stability of the original client encoder
    for tag, want in GOLDEN_FRAMES.items():
        assert by_tag.get(tag) == want, (
            "client wire changed for tag %d:\n  gold %s\n  got  %s"
            % (tag, want, by_tag.get(tag)))

    # server decodes each captured client body to the intended fields
    def decoded(tag):
        frame = bytes.fromhex(by_tag[tag])
        length = (frame[0] << 8) | frame[1]
        raw = sproto.sproto_unpack(frame[2:2 + length])
        return P.parse_frame(raw, response=False).body

    unlock = decoded(268)
    assert unlock == {0: "109", 1: 1}, unlock

    move = decoded(101)
    assert move[1] is True, move
    pos = sproto.decode_typed(move[0], POSITION_SPEC)
    assert pos == {0: 100, 1: 5, 2: 200, 3: 90}, pos

    chat = decoded(120)
    assert chat[2] == "hello from the original client (sim)" and chat[3] == 0, chat


# --- Generic JSON scenario runner -------------------------------------------
# The same scenario files that drive Unity batchmode also drive the Mono
# harness: any server feature can be tested by writing a small .json scenario
# (original client request classes + decoders do the work).
SCENARIOS = os.path.join(ROOT, "tools", "sim_client", "scenarios")


def test_generic_scenario_runner():
    r = _run(os.path.join(SCENARIOS, "play.json"))
    out = r.stdout
    assert "FAILURES=0" in re_summary(out), out
    assert "rpc move [101] sent (fire-and-forget)" in out, out
    assert "push main_player_create [504] decoded=request" in out, out
    assert "saved charId = 1" in out, out
    assert "rpc character_list [103] decoded=response" in out, out
    assert r.returncode == 0, (out + r.stderr)


# --- runner CLI, batch mode, reports and diagnostics -------------------------

def _run_cli(*extra, timeout=240):
    return subprocess.run([sys.executable, RUNNER] + list(extra),
                          cwd=ROOT, capture_output=True, text=True,
                          timeout=timeout)


def test_runner_lists_scenarios():
    r = _run_cli("--list-scenarios")
    out = r.stdout
    assert r.returncode == 0, out + r.stderr
    assert "login_and_spawn" in out and "play" in out, out
    assert "# built-ins: login, spawn, play, capture" in out, out


def test_runner_scenario_name_resolution():
    r = _run_cli("--scenario", "login_and_spawn")
    out = r.stdout
    assert r.returncode == 0, out + r.stderr
    assert "FAILURES=0" in re_summary(out), out
    assert "[ok] original-client sim:" in out, out
    assert "-- step 1/" in out and "-- scenario timing:" in out, out


def test_runner_json_report_and_single_scenario():
    import json as _json
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        rp = os.path.join(td, "report.json")
        r = _run_cli("--scenario", os.path.join(SCENARIOS, "play.json"),
                     "--report", rp)
        assert r.returncode == 0, r.stdout + r.stderr
        assert os.path.isfile(rp), "report not written"
        rep = _json.load(open(rp, encoding="utf-8"))
    assert rep["tool"] == "atg-sim-client"
    assert rep["total"] == 1 and rep["passed"] == 1 and rep["failed"] == 0
    res = rep["results"][0]
    assert res["scenario"] == "play" and res["ok"] is True
    assert res["failures"] == 0 and res["passed"] > 0
    assert res["duration_s"] > 0


def test_runner_batch_all_parallel():
    import json as _json
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        rp = os.path.join(td, "batch.json")
        r = _run_cli("--all", "--jobs", "2", "--report", rp)
        out = r.stdout
        assert r.returncode == 0, out + r.stderr
        assert "[runner] 2 scenario(s): 2 passed, 0 failed" in out, out
        rep = _json.load(open(rp, encoding="utf-8"))
    assert rep["total"] == 2 and rep["failed"] == 0 and rep["jobs"] == 2
    assert sorted(x["scenario"] for x in rep["results"]) == \
        ["login_and_spawn", "play"]


def test_runner_unknown_scenario_exits_2_with_suggestion():
    r = _run_cli("--scenario", "playy")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "unknown scenario" in r.stderr, r.stderr
    assert "did you mean: play" in r.stderr, r.stderr


def test_runner_diagnostics_typos_and_failures():
    """Broken scenarios produce actionable findings: unknown RPC/push names
    with suggestions, unknown request fields, unknown keys, wrong values, and
    a final failure summary with step context."""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        bad = os.path.join(td, "bad.json")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("""{
  "name": "diagnostics",
  "timeout": 2.0,
  "steps": [
    {"rpc": "visitor", "request": {},
     "save": [{"path": "id", "var": "accountId"},
              {"path": "key", "var": "accountKey"}],
     "expect": {"state": 0}},
    {"rpc": "verfiy", "request": {"id": "$accountId", "key": "$accountKey",
                                  "verfiyCode": "x"},
     "expect": {"state": 9, "nofield": 1}},
    {"rpc": "charcter_list"},
    {"pump": 0.1, "expcet": {"x": 1}},
    {"wait_pushes": 0.3, "see": [{"tag": "entr_map"}]}
  ]
}
""")
        r = _run_cli("--scenario", bad)
        broken = os.path.join(td, "broken.json")
        with open(broken, "w", encoding="utf-8") as fh:
            fh.write('{"name":"broken",\n "steps":[\n {"rpc":"visitor",}\n ]\n}\n')
        r2 = _run_cli("--scenario", broken)
    out = r.stdout
    assert r.returncode == 1, out + r.stderr
    assert "did you mean 'character_list'?" in out, out
    assert "did you mean 'enter_map'?" in out, out
    assert "unknown key 'expcet'" in out, out
    assert "no field 'verfiyCode'" in out, out
    assert "expect state == 9" in out and "got 0" in out, out
    assert "--- failed assertions (" in out, out
    assert "step 3/5" in out, out
    assert r2.returncode == 1, r2.stdout + r2.stderr
    assert "line 3, column 19" in r2.stdout, r2.stdout


def test_runner_against_full_atg_ps_server():
    """The ATG-TT tool can target the full sibling ATG-PS server with
    --server-root and run one of its own scenarios (dance). Skipped when the
    sibling checkout is not present next to this repo."""
    ps = os.path.abspath(os.path.join(os.path.dirname(ROOT), "ATG-PS"))
    dance = os.path.join(ps, "tools", "sim_client", "scenarios", "dance.json")
    if not (os.path.isfile(os.path.join(ps, "server", "main.py")) and
            os.path.isfile(dance)):
        pytest.skip("sibling ATG-PS checkout not available")
    r = _run_cli("--server-root", ps, "--scenario", "dance")
    out = r.stdout
    assert r.returncode == 0, out + r.stderr
    assert "FAILURES=0" in re_summary(out), out
    assert "ATG-PS" in out, out
