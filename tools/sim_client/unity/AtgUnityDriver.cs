// Unity Driver Mode
//
// This file is NOT compiled into the Mono harness. It is the generic
// `-batchmode -nographics -executeMethod` entry point that lets the SAME
// ScenarioRunner drive the ORIGINAL client inside a real Unity Editor when one
// is available (no physical device needed). Unity compiles it as an Editor
// script (Assets/Editor/AtgUnityDriver.cs) with the original assemblies from
// Assets/Plugins/; the runner reuses all ORIGINAL SocketAPI/NetLogic/SprotoType
// code so Unity executes everything else the Mono sim cannot (GameManager,
// scene loading, data tables, platform I/O).
//
// Invocation from a shell with a Unity 4.7/5.x/2018+ Linux/Windows/macOS editor:
//   Unity -batchmode -nographics -quit -projectPath <ReconstructedProject> \
//         -executeMethod Atg.UnityDriver.RunScenario \
//         -logram "scenario=<path-to-scenario.json>,host=127.0.0.1,port=13103,timeout=8"
//
// Unity CLI parses -logarg/-logram values into Application.arguments-like text,
// so read them from Environment.GetCommandLineArgs() (each "key=value" token).

using System;
using System.IO;
using UnityEngine;
using UnityEditor;

namespace Atg
{
    public static class UnityDriver
    {
        // Unity batchmode entry point; safe to also call from an Editor menu.
        [MenuItem("ATG/Tests/Run Scenario (batch)")]
        public static void RunScenario()
        {
            string scenario = null, host = "127.0.0.1", port = "13103", timeout = "8";
            foreach (string a in Environment.GetCommandLineArgs())
            {
                if (a.StartsWith("scenario=")) scenario = a.Substring("scenario=".Length);
                else if (a.StartsWith("host=")) host = a.Substring("host=".Length);
                else if (a.StartsWith("port=")) port = a.Substring("port=".Length);
                else if (a.StartsWith("timeout=")) timeout = a.Substring("timeout=".Length);
            }
            if (scenario == null)
            {
                Debug.LogError("ATG: no scenario=… arg. Usage: -executeMethod " +
                               "Atg.UnityDriver.RunScenario scenario=<file.json> " +
                               "host=127.0.0.1 port=13103 timeout=8");
                EditorApplication.Exit(1);
                return;
            }
            try
            {
                ScenarioRunner.Run(host, int.Parse(port), double.Parse(timeout), scenario);
            }
            catch (Exception e)
            {
                Debug.LogError("ATG: scenario run failed: " + e);
            }
            // batchmode: fold the runner's PASSED/FAILURES into the exit code
            EditorApplication.Exit(ScenarioRunner.FailCount() == 0 ? 0 : 1);
        }
    }
}
