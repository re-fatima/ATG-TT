# Unity batchmode test vehicle (extension path)

The generic scenario runner (`ScenarioRunner.cs`) is the SAME engine for both
test vehicles:

1. **Mono harness** (works today): `run_sim_client.py --scenario-file foo.json`
   boots the server, runs the original client under Mono, executes the
   scenario through the client's own code, and exits with PASSED/FAILURES.
2. **Unity CLI** (needs a Unity Editor): the runner compiles into a Unity
   project unchanged; `AtgUnityDriver.cs` (this folder) adds the
   `-batchmode -nographics -executeMethod` entry point + an Editor menu item,
   so the same scenario can be exercised inside a real Unity runtime where
   GameManager/scene-loading/data-tables/platform I/O actually execute.

## Why the Unity path matters

Under Mono the harness can execute every networking/serialization layer and
all SprotoType classes, but Unity-only code (`ObjManager`, scene loading,
`GameManager.IsSceneReady`, Data.bundle parsing, player visual composition)
cannot run. When a Unity 4.7/5.x/2018+ Editor is available, the Unity path
lifts the whole game (not just the protocol layer) onto the simulator.

## Layout when building for Unity

- `src/SimClient.cs`     — connection bootstrap + built-in scenarios. Contains
  no UnityEngine references; uses only the original client assemblies.
  Unity-safe: the only "desktop" APIs used are `AppDomain.AssemblyResolve`
  (harmless) and `System.Net.Sockets.AtSim` hookup via `Type.GetType` (no-op
  when the facade is absent → raw TX capture simply stays off).
- `src/ScenarioRunner.cs` — the generic driver; embeds its own tiny JSON
  parser (no System.Json dependency) so it compiles on Mono 2.0 too.
- `unity/AtgUnityDriver.cs` — entry points only (uses UnityEngine+UnityEditor).

Suggested project layout:

    ATGReconstructed/
      Assets/
        Plugins/                <- ORIGINAL assemblies from the APK Managed dir
          Assembly-CSharp.dll, Assembly-CSharp-firstpass.dll, DOTween.dll,
          (UnityEngine/System stay the Editor's own)
        Scenarios/              <- *.json scenario files
        Editor/
          AtgUnityDriver.cs     <- this folder's file
        Runtime/
          SimClient.cs, ScenarioRunner.cs
          AtgSystemFacade.cs    <- optional; only if you need raw TX capture

Unity compiles each folder into an assembly; make sure Runtime+Editor compile
against Assets/Plugins/*.dll. If the Editor's BCL lacks `System.Json`, that's
fine — the runner is self-contained.

## Invocation

    Unity -batchmode -nographics -quit \
          -projectPath /path/to/ATGReconstructed \
          -executeMethod Atg.UnityDriver.RunScenario \
          -logFile - \
          -logram "scenario=/path/to/play.json host=127.0.0.1 port=13103 timeout=8"

Unity CLI arranges `-logram` then `-logarg` values as extra command-line
tokens ("key=value"), so `Environment.GetCommandLineArgs()` yields them.

Exit code is 0 iff the scenario had FAILURES=0. In the Editor GUI the same
run is available via the menu item "ATG/Tests/Run Scenario (batch)".

## Notes

- `AtgUnityDriver.cs` is NOT built by the Mono `build.sh`; it is only for the
  Unity Editor's compiler (it references UnityEngine/UnityEditor).
- The scenario JSON format is shared with the Mono harness — one format,
  either engine. See the schema comment atop `ScenarioRunner.cs` and the
  examples in `../scenarios/`.