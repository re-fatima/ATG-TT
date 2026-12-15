# Auto Theft Gangsters — Client Test Tool (ATG-TT)

Run the **original** Auto Theft Gangsters v1.19 client code headlessly against a
reconstructed backend, and test **any** server feature from the real client's
own networking and serialization code — no Android device, no emulator, no
reimplemented client logic.

This repository is a testing tool for the ATG revival project. When you
implement a new feature on the server, you validate it here by executing the
**original client `Assembly-CSharp.dll`** under Mono on x86_64: every request is
generated and every response/push is decoded by the client's own sproto code,
so a green run proves the server speaks bytes the shipped client can handle
(and vice versa). The original client is the behavioral reference — nothing is
guessed or stubbed on the protocol path.

The reconstructed backend under test lives in [`server/`](server/).

## Why this exists

- **No device / emulator needed.** No KVM on this box → a full Android emulator
  is impossible. Instead the *managed* client binary (the same
  `Assembly-CSharp.dll` shipped inside the APK) is executed directly by Mono.
- **The client is the contract.** Hand-writing requests against a guessed wire
  format hides mismatches. Here the server must satisfy the **actual client
  code path** (`SocketAPI` → `NetLogic.ProcessNet` → `NetSender`/`NetReceiver`
  → `Protocol.GenResponse`/`GenRequest` → every `SprotoType.*` class).
- **Test any feature, lazily.** A data-driven JSON scenario runner means a new
  server feature is tested by writing a small `.json` file — no C# changes.

## How it works

What runs **original, unmodified** from the APK's `Managed/` directory:

- `SocketAPI`, `SocketInstance`, `SocketReciveStream`, `SocketSendStream`
- `NetLogic.ProcessNet/ProcessPack/SendInternal` (SprotoPack + `Package`
  framing, the send/receive pump)
- `NetSender` session dispatch and `NetReceiver` handler registry
- `Protocol.Instance.Protocol` — `GenRequest`/`GenResponse` (the real
  `SprotoTypeDecoder` path, all 406 MetaInfo tags)
- every `SprotoType.*` request/response/overview class

The only pieces substituted (because there is no Android/Unity *runtime*) are
pure I/O glue, so no game protocol logic is replaced:

- a `UnityEngine` shim (`UnityShim.cs`) — real `Debug`/`Time`, plus 255 type
  skeletons auto-generated from the real assembly; only `Debug.Log*` and
  `Time.deltaTime` are ever invoked by the networking path
- a functional `System.Net.Sockets` facade (`AtgSystemFacade.cs`) that
  masquerades as the Unity BCL `System, Version=2.0.5.0` (identity patched
  into the metadata) and drives real libc sockets

## Requirements

- Linux x86_64 (the configured build/boot paths are for a POSIX host)
- Python 3.10+ — server + test runner
- Mono (`mono-complete`) — `mcs`, `mono`, `python3` for the asset shim; the
  harness is skipped automatically by the test suite when `mono` is absent
- **The original game assemblies.** The tool compiles against the real client
  DLLs. They are NOT bundled in this repo. Obtain them from a copy of the ATG
  v1.19 APK (`com.doodlemobile.vicecity`, Unity 4.7 armeabi-v7a):
  `unzip com.doodlemobile.vicecity.apk 'assets/bin/Data/Managed/*'`, then point
  `MAN` at that directory for the build (it must contain `Assembly-CSharp.dll`,
  `Assembly-CSharp-firstpass.dll`, `DOTween.dll`, `UnityEngine.dll`).

## Quickstart

```bash
# 0. extract the original game assemblies from the APK once
MAN=/path/to/Managed

# 1. build the harness (compiles the shim + facade + driver against the
#    ORIGINAL assemblies, copies them into tools/sim_client/bin)
MAN=$MAN bash tools/sim_client/build.sh
```

# 2. boot the server + run the original client through the full login &
#    world-entry flow
python3 tools/sim_client/run_sim_client.py --scenario spawn

# 3. run the generic scenario files (login + playback, fire-and-forget
#    gameplay requests, etc.)
python3 tools/sim_client/run_sim_client.py --scenario-file tools/sim_client/scenarios/play.json

# 4. unit tests (boot a server per test)
python3 -m pytest tests/test_sim_client.py -v
```

`run_sim_client.py` starts a fresh server (`ATG_FRESH_DB=1`) on an ephemeral
port, executes `SimClient.exe` under Mono, and asserts the summary line.
Non-zero exit on any `[FAIL]` or decoder crash; the output is machine-parseable
(`[PASS]`/`[FAIL]` + a final `=== PASSED=n FAILURES=m PUSHES=k`).

### Running the server standalone

```bash
ATG_FRESH_DB=1 python3 -m server.main        # fresh DB, port ATG_PORT (default 13103)
python3 tools/reset_db.py                     # also resets the DB
```

## Testing ANY server feature — the scenario runner

`ScenarioRunner.cs` executes a **data-driven scenario file** through the original
client code. Write one small JSON file per feature:

```jsonc
{
  "name": "my feature",
  "timeout": 8.0,
  "steps": [
    { "rpc": "login", "request": {"session": "$sessionId", "id": "$accountId",
                                  "logintype": 1, "version": "1.012.017",
                                  "unityVersion": "Unity4.7", "serverId": 1,
                                  "time": "$now"},
      "expect": {"dataVersionCode": "235"} },
    { "rpc": "move", "mode": "fb",          // server never replies -> fire-and-forget
      "request": {"pos": {"x": 100, "y": 5, "z": 200, "o": 90}, "moving": true} },
    { "wait_pushes": 4.0,
      "see": [ {"tag": "enter_map", "expect": {"mapInfoId": 11}} ] }
  ]
}
```

Supported step keys:

| key | meaning |
| --- | --- |
| `rpc` | protocol name, e.g. `move`, `character_pick`, `equip_item` — resolved against the client's own `Protocol+<name>` / `SprotoType.<name>.request` types |
| `request` | object of fields; nested `{…}` build nested sproto objects, `[…]` build lists, `"$var"` substitutes a saved value, `"$now"` = Unix time |
| `expect` | object of `path → value` asserted on the decoded response/push. Nested `{…}`/`[…]` values are compared field-by-field (dictionary keys, list indices). A missing path (`no such field`), a `null`, and a wrong value are reported distinctly, and every response/push is dumped to the console so the **actual** server payload is visible next to each assertion. Value equality is numeric (int/long/float and numeric-looking strings the client decodes, e.g. `mapInfoId`); when the types differ a `note:` line is printed. Non-numeric strings never match numbers. |
| `save` | `[{"path": "…", "var": "…"}]` capture response/push fields (e.g. `character.id`) for later steps. Fails loudly if the path is missing or null. |
| `mode` | `"fb"` = fire-and-forget (type-only frame, like the real client for chat/move/etc.). A fire-and-forget step **cannot** carry `expect`/`save` — there is no response to assert against; the runner fails with a clear, actionable message instead of silently skipping (and `"sync"`/`"req"` are accepted as legacy "await a reply" spellings). |
| `wait_pushes` | seconds to pump; `"see": [{"tag": "…", "expect"/"save": …}]` waits for and asserts server pushes (e.g. `enter_map` after `character_pick`). Matching is **consume-on-match**: each `see` entry claims one buffered push which is then removed, so the same push can't satisfy a repeated tag nor a later step; pushes a step didn't claim stay buffered, which lets a burst from one command be consumed one-per-step across consecutive `wait_pushes` steps. Use `{"drain":true}` to discard an unwanted burst (e.g. world-entry). A typo'd push name and a frame that could not be decoded into an object are both reported explicitly. |

Concrete examples: [`tools/sim_client/scenarios/login_and_spawn.json`](tools/sim_client/scenarios/login_and_spawn.json)
(full login → create → pick → world-entry burst, asserting `enter_map.mapInfoId == 11`)
and [`tools/sim_client/scenarios/play.json`](tools/sim_client/scenarios/play.json).

The embedded JSON parser is dependency-free, so the **same scenario files** also
run inside a real Unity Editor via `-batchmode -nographics -executeMethod`
(see the Unity driver in `tools/sim_client/unity/`).

Everything the client *receives* is also logged through the original decoders —
all 406 push tags — so server pushes are validated against the real client code,
not a Python mirror.

## Tests

```bash
python3 -m pytest tests/test_sim_client.py -v
```

5 tests (skipped automatically when `mono` is unavailable):

- `login` flow, `spawn` (world-entry burst), `play` (gameplay requests)
- `capture` → **golden client-wire fixtures**: the exact bytes the original
  client emits (`[TX]` hex) are pinned and the server's `REQUEST_SPECS` must
  decode them to the fields the client intended
- a generic `.json` scenario (`play.json`) through the scenario runner

Full suite: `python3 -m pytest tests/ -q`.

## Project layout

```
server/                 reconstructed ATG backend (the system under test)
  sproto.py             wire encoder/decoder (spec-checked against the client)
  protocol.py           REQUEST_SPECS/RESPONSE_SPECS for every tag
  handlers.py           RPC handlers (140 client tags)
  economy.py            ItemData-driven item/economy logic
  data/                 real tables extracted from the APK's Data.bundle
tools/sim_client/       THE TEST TOOL
  src/SimClient.cs      bootstraps the ORIGINAL code + built-in scenarios
  src/ScenarioRunner.cs generic JSON scenario driver (embedded JSON parser)
  src/AtgSystemFacade.cs System.Net.Sockets facade (libc-backed)
  src/UnityShim.cs      UnityEngine shim
  scenarios/*.json      runnable example scenarios
  unity/                Unity -batchmode -executeMethod driver (extension)
  build.sh              harness build (needs the original Managed assemblies)
  run_sim_client.py     server + Mono client runner/asserter
tests/test_sim_client.py  pytest integration
```

## Limitations & roadmap

- **Unity-dependent client logic is not executed under Mono.** GameManager /
  ObjManager / scene loading / data-table parsing are Unity-runtime features;
  in this tool they are the server integration boundary only. When a Unity
  Editor is available, the same `ScenarioRunner` can be driven through
  `-batchmode -nographics -executeMethod` (`tools/sim_client/unity/`) to also
  exercise the full in-engine client.
- A full Android emulator is impractical here (no KVM); the Mono route is the
  working vehicle.
- The harness compiles against the original assemblies you supply; it does not
  bundle the game APK.

## Related

- The full reverse-engineering project (protocol notes, decompiled sources,
  asset audit, live-device Frida redirect): the ATG revival repository this
  tool was extracted from.