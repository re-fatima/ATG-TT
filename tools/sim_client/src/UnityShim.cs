// UnityEngine shim for the ATG sim client. `UnityGen.cs` provides every
// OTHER UnityEngine type as an empty stub so the ORIGINAL Assembly-CSharp.dll
// can resolve them at class-load; this file implements the few members the
// networking/sproto paths actually invoke (Log.* -> Debug, Time.deltaTime).
using System;

namespace UnityEngine
{
    public struct Vector2 { public float x; public float y; }
    public struct Vector3 { public float x; public float y; public float z; }
    public struct Vector4 { public float x; public float y; public float z; public float w; }
    public struct Quaternion { public float x; public float y; public float z; public float w; }

    public static class Debug
    {
        public static void Log(object message) => Console.WriteLine("[client:log] " + message);
        public static void LogWarning(object message) => Console.WriteLine("[client:warn] " + message);
        public static void LogError(object message) => Console.WriteLine("[client:err] " + message);
    }

    public static class Time
    {
        public static float deltaTime => 0.033f;
    }
}
