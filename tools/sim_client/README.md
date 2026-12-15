# Original ATG client simulated harness (Mono, no device)

Runs the **original** `Assembly-CSharp.dll` (Auto Theft Gangsters v1.19, Unity 4.7)
under Mono on x86_64 and drives it against the reconstructed backend. The client
is treated as the **behavioral reference**: every request is generated and every
response/push is decoded by the client's own networking + sproto code, so a
passing run proves the server speaks bytes the real client can handle (and vice
versa). Nothing is reimplemented on the client side.

## What runs original vs what is substituted

Runs the ORIGINAL, unmodified code from the APK (`.../bin/Data/Managed/`):

- `SocketAPI`, `SocketInstance`, `SocketReciveStream`, `SocketSendStream`
- `NetLogic` (frame packing `SprotoPack`/`Package`, send–receive pump,
  `ProcessNet`/`ProcessPack`/`SendInternal`)
- `NetSender` session dispatch, `NetReceiver` handler registry
- `Protocol.Instance.Protocol` — `GenRequest`/`GenResponse` (the real
  `SprotoTypeDecoder` path) and the full per-tag MetaInfo table (406 tags)
- All `SprotoType.*` request/response/overview classes used by the scenario

Substituted only because there is no Android/Unity runtime here:

- `UnityEngine.dll` — minimal shim (`src/UnityShim.cs` + auto-generated
  `UnityGen.cs` type skeletons from the real UnityEngine typedef table).
  Only `Debug.Log*` and `Time.deltaTime` are actually invoked by the
  networking path; the rest resolve so class-load succeeds.
- `System.dll` — functional `System.Net.Sockets` facade (`AtgSystemFacade.cs`)
  wrapping libc `socket/connect/send/recv/poll(BLOCKING peek)/shutdown/close`
  + `IPAddress/IPEndPoint/EndPoint/Dns/IPHostEntry`. It masquerades as
  the Unity `System, Version=2.0.5.0` assembly (identity patched into the
  metadata) so the original `SocketAPI` can dial out. This is pure I/O
  plumbing — the game protocol logic above it stays original.

The harness's own `SimClient.exe` references only mscorlib + Assembly-CSharp,
so the facade never shadows the modern BCL for the driver.

## Build & run

The build needs the ORIGINAL Managed assemblies, which live in the ATG-PS
checkout (not in this repo). Point `MAN` at them once to build, then run:

    MAN=/path/to/ATG-PS/research/extracted/assets/bin/Data/Managed \
        bash tools/sim_client/build.sh      # requires mono + mcs (mono-complete)
    python3 tools/sim_client/run_sim_client.py --scenario play

`run_sim_client.py` reuses the built `bin/SimClient.exe` when present; if it is
missing it tries to rebuild and fails with explicit `MAN=…` instructions when
the assemblies are not available (it never destroys a working build).

`run_sim_client.py` starts a fresh server (`ATG_FRESH_DB=1`) on an ephemeral
port, runs the Mono client, and asserts the summary line; nonzero exit on any
`[FAIL]` or decoder crash. The harness pins `ATG_START_LEVEL=80` (the world the
scenario files were authored against) and switches off the gate→game handoff;
a scenario file may override any server variable with a top-level
`{"env": {"ATG_*": "…"}}` block. Server startup is verified with a
bind-race retry before the client is launched.

Scenarios (`mono SimClient.exe <host> <port> [timeout] [scenario]`):

- `login` — visitor → verfiy → login → character_list → request_random_name →
  character_create (no pick)
- `spawn` (default) — requires a login first; adds character_pick and drains the
  world-entry push burst (540/550/503/504/510/614/592/604/616/611), asserting
  the critical spawn pushes (`enter_map 503`, `main_player_create 504`,
  `sync_skill_info 540`, `aoi_update_attribute 510`) decode cleanly
- `play` — spawn + fire-and-forget gameplay requests through the ORIGINAL
  request classes: `unlock_function_complete`(268), `move`(101), `chat`(120),
  `download_finish`(270, claims the one-shot reward) — then a
  `character_list` probe proving the session survived server-side decoding
- `capture` — after spawn, dumps the raw TX frames the ORIGINAL client emits
  (`[TX] <hex>` lines) so the exact client wire bytes can be pinned as golden
  regression fixtures and cross-checked against the server decoder

## Generic scenario runner — test ANY server feature

`ScenarioRunner.cs` executes a **data-driven scenario file** through the
original client code, so testing a feature the agent implements on the server
requires only a small JSON file — no C#. Steps are run with the client's own
`SprotoType.*` request classes, `NetSender`, `Protocol GenResponse/GenRequest`
decoders and the `NetLogic` pump. Step types:

| step | meaning |
|------|---------|
| `{"rpc": <name>, "request": {…}, "expect": {…}, "save": [{…}]}` | send an RPC; optionally assert/`save` fields of the decoded response |
| `{"rpc": <name>, "mode": "fb", "request": {…}}` | fire-and-forget (server never replies); **no** `expect`/`save` allowed (a FAIL is emitted instead of silently skipping, because the client has no response class to decode) |
| `{"rpc": <name>, "mode": "sync"/"req"/…, "request": {…}}` | accepted as legacy "await a reply" spellings (same as `"wait"` when the protocol declares a response class) |
| `{"pump": <sec>}` | let `NetLogic` process for a while |
| `{"drain": true}` | drop every buffered push without asserting (reset before a burst) |
`wait_pushes` matches consume-on-match: every `see` entry claims exactly one
buffered push (removed afterwards), so the same push never satisfies a repeated
tag listed twice, nor a later step. Pushes a step did not claim stay buffered,
which is how a burst emitted for one command (e.g. the `update_item` frames of
an equip) is consumed one-per-step across consecutive `wait_pushes` steps; use
a `{"drain":true}` step to discard a burst you don't want (e.g. the world-entry
burst pumped while waiting on `character_pick`).

`"request"`/`"expect"` values support nested objects (`character`/`pos`), lists,
`$var` substitution, `$var+<int>` / `$var-<int>` numeric offsets, and `$now`
timestamps. `"save"` paths walk object properties and dictionary keys
(`"character.id"`). Every decoded response and matched push is dumped so the
actual server payload sits right next to the assertion.

Failures are never silently swallowed:

- a push claimed by a `wait_pushes` step is removed, so the same push can't
  satisfy two `see` entries or a later step; `{"drain":true}` discards an
  unwanted burst (e.g. world-entry) instead of leaving it to satisfy a later
  step. List a repeated tag once per occurrence — each matches its own push.
- "field not found", "field is null", "wrong value", and "push not seen" are
  reported distinctly; a frame that decodes to null and a push that never
  arrived are different messages
- a decode exception inside an RPC wait or a `wait_pushes` loop counts as a
  FAIL and dumps the exception, instead of silently timing out
- numeric equality works across numeric types and numeric-looking strings (the
  client decodes `mapInfoId` as a string); when the types differ a `[note]`
  line is emitted. Non-numeric strings never match numbers.
- `find type` scans are resilient to assemblies whose types can't all load
  under the patched `System` facade, so reflection never crashes a step.

Examples: `scenarios/login_and_spawn.json` (full login + create + pick +
world-entry burst, asserts enter_map/mapInfoId==11 and line_index==0) and
`scenarios/play.json` (adds fire-and-forget unlock_function_complete/move/
chat/download_finish). After the last step the runner prints a full transcript
of every push the server made, decoded by the real client. Run:
`run_sim_client.py --scenario-file <file.json>`. The embedded JSON parser is
dependency-free so the SAME file also runs inside Unity batchmode.

## Tests

    python3 -m pytest tests/test_sim_client.py -v

Five tests wrap the scenarios, the golden-wire capture and the generic runner
(skipped if mono is absent). The broader suite: `python3 -m pytest tests/ -q`.

## Extending protocol coverage

Every push tag with a client Request type is auto-logged through the ORIGINAL
decoder (no per-tag work needed). For request-side coverage of a new feature,
prefer writing a scenario JSON (`scenarios/…`) — it runs through the original
client's request/response classes without rebuilding the harness. If a new
requirement needs bespoke logic, add branches to `PlayRequests()` constructing
the real `SprotoType.<name>.request` and calling `SendFB<Protocol.<name>>(...)`;
the liveness probe + `[FAIL]` lines surface any server decode error.

## Unity Editor batchmode (extension path)

The SAME `ScenarioRunner` is the body of the Unity `-batchmode` entry point
(`unity/AtgUnityDriver.cs`, Editor menu item + `-executeMethod
Atg.UnityDriver.RunScenario`). When a Unity Editor is available it lifts the
WHOLE game — GameManager/ObjManager/scene loading/data tables — onto the same
scenario driver, so anything the server implements can be exercised from the
real client runtime, not just the protocol layer. No editor is installed in
this environment, so the Mono path is the working vehicle today; see
`unity/README.md` for the project layout + invocation.
