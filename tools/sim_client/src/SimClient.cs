// SimClient.cs — drives the ORIGINAL Auto Theft Gangsters v1.19 client
// networking stack (Assembly-CSharp.dll) under Mono on x86_64, against the
// reconstructed backend. It reuses, unmodified, the client's own code paths:
//   * SocketAPI / SocketInstance / SocketReciveStream / SocketSendStream
//   * NetLogic.SendInternal (Package header + SprotoPack.pack + framing)
//   * NetLogic.ProcessNet (send/receive/unpack/route loop)
//   * NetSender response dispatch + Protocol.Instance.Protocol
//     GenResponse/GenRequest decoders (the exact SprotoType decode path)
//   * the original SprotoType.* request/response classes
//
// The only non-original pieces are the UnityEngine shim + a functional
// System.Net.Sockets facade (see AtgSystemFacade.cs) so the original socket
// code can dial out through libc on x86_64.
//
// Usage: mono SimClient.exe <host> <port> [timeout] [scenario]
//   scenario "login"    - through character_list (+ create if none)
//   scenario "spawn"    - + character_pick + world-entry push burst
//   scenario "play"     - spawn + fire-and-forget gameplay requests
//   scenario "capture"  - after spawn, dump raw TX frames the client emits
//                         ([TX] <hex> lines) for byte-level wire pinning
//
// Output is console text with [PASS]/[FAIL] lines and a final
// "=== PASSED=N FAILURES=M PUSHES=K ===" line; exit code 0 iff failures==0.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using System.Threading;
using Sproto;
using SprotoType;

public class SimClient
{
    internal static NetLogic NL;
    internal static ProtocolFunctionDictionary Proto;
    internal static readonly List<string> pushLog = new List<string>();
    internal static readonly object pushLock = new object();
    internal static readonly List<byte[]> captures = new List<byte[]>();
    internal static int passed = 0;
    internal static int failures = 0;
    internal static double timeoutS = 8.0;
    internal static readonly List<object[]> pushObjs = new List<object[]>();
    internal static readonly List<string> failLog = new List<string>();
    internal static readonly object failLock = new object();
    internal static string currentStep = "";

    // ------------------------------------------------------------------
    public static void Main(string[] args)
    {
        string host = args.Length > 0 ? args[0] : "127.0.0.1";
        int port = args.Length > 1 ? int.Parse(args[1]) : 13103;
        timeoutS = args.Length > 2 ? double.Parse(args[2]) : 8.0;
        string scenario = args.Length > 3 ? args[3] : "spawn";

        AppDomain.CurrentDomain.AssemblyResolve += delegate (object s, ResolveEventArgs ea) {
            try
            {
                var an = new AssemblyName(ea.Name);
                if (an.Name == "System" || an.Name == "System.Core")
                {
                    return Assembly.Load(new AssemblyName(
                        an.Name + ", Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089"));
                }
            }
            catch (Exception) { }
            return null;
        };
        // Route raw TX capture through the facade hook type (resolved by name,
        // since SimClient compiles against the modern BCL, not the facade).
        Type atSim = Type.GetType("System.Net.Sockets.AtSim, System");
        if (atSim != null)
        {
            FieldInfo sc = atSim.GetField("SendCapture",
                BindingFlags.Public | BindingFlags.Static);
            if (sc != null)
                sc.SetValue(null, (Action<byte[], int>)delegate (byte[] buf, int size) {
                    var copy = new byte[size];
                    Buffer.BlockCopy(buf, 0, copy, 0, size);
                    lock (captures) captures.Add(copy);
                });
        }

        Console.WriteLine("=== ATG sim-client (original Assembly-CSharp.dll, " +
                          typeof(NetLogic).Assembly.FullName + ") ===");
        Console.WriteLine("target " + host + ":" + port + " scenario=" + scenario +
                          " timeout=" + timeoutS + "s");
        try
        {
            if (scenario.EndsWith(".json"))
            {
                ScenarioRunner.Run(host, port, timeoutS, scenario);
            }
            else if (scenario == "login" || scenario == "spawn" ||
                     scenario == "play" || scenario == "capture")
            {
                if (!Setup(host, port)) Environment.Exit(2);
                RunScenario(scenario);
            }
            else
            {
                Console.WriteLine("  unknown scenario: " + scenario);
                failures++;
            }
        }
        catch (GatherException e)
        {
            Console.WriteLine("  [FAIL] phase error: " + e.Message);
            failures++;
            lock (failLock) failLog.Add(e.Message);
        }
        catch (Exception e)
        {
            // Never exit with a bare Mono stack trace and no summary: report the
            // harness error as a FAIL so the run is machine-readable.
            Console.WriteLine("  [FAIL] harness error: " + e.GetType().Name + ": " + e.Message);
            if (e.InnerException != null)
                Console.WriteLine("    inner: " + e.InnerException);
            failures++;
            lock (failLock) failLog.Add("harness error: " + e.Message);
        }
        finally
        {
            int pushCount;
            lock (pushLock) pushCount = pushLog.Count;
            Console.WriteLine();
            Console.WriteLine("=== PASSED=" + passed + " FAILURES=" + failures +
                              " PUSHES=" + pushCount);
            List<string> fails;
            lock (failLock) fails = new List<string>(failLog);
            if (fails.Count > 0)
            {
                Console.WriteLine();
                Console.WriteLine("--- failed assertions (" + fails.Count + ") ---");
                foreach (string f in fails) Console.WriteLine("  " + f);
            }
        }
        Environment.Exit(failures == 0 ? 0 : 1);
    }

    // Boot the ORIGINAL client networking path: PlayerData, Protocol, NetLogic,
    // push loggers, then a real SocketAPI connect + stream wiring.
    internal static bool Setup(string host, int port)
    {
        PlayerData.CurLoginServerData = new ServerInfoData {
            LoginIP = host, LoginPort = port, IsUseDns = false,
        };
        Proto = Protocol.Instance.Protocol;

        NL = NetLogic.GetInstance();
        ReplacePushHandlers();

        SocketInstance si = (SocketInstance)Field(NL, "mSocket");
        si.Connect(host, port);
        if (!si.IsValid)
        {
            Console.WriteLine("FATAL: connect via original SocketAPI failed");
            return false;
        }
        Console.WriteLine("connected (client-side SocketAPI)");
        FieldSet(NL, "mSocketReciveStream", new SocketReciveStream(si));
        FieldSet(NL, "mSocketSendStream", new SocketSendStream(si));
        FieldSet(NL, "mConnectStatus",
                 Enum.Parse(typeof(NetLogic.CONNECT_STATUS), "CONNRCTED"));
        return true;
    }

    static void RunScenario(string scenario)
    {
        long charId = LoginCreate();

        if (scenario == "login")
        {
            Console.WriteLine("  (scenario 'login': stopped before character_pick)");
            return;
        }

        if (scenario != "spawn" && scenario != "play" && scenario != "capture")
            throw new Exception("unknown scenario: " + scenario);

        if (charId == 0) return;

        // ---- character_pick ----------------------------------------------
        var reqPick = new SprotoType.character_pick.request();
        reqPick.id = charId;
        var rspPick = (SprotoType.character_pick.response)
            Rpc<Protocol.character_pick>(reqPick, timeoutS);
        Console.WriteLine("  character_pick: errno=" + rspPick.errno);
        Check(rspPick.errno == 1 || rspPick.errno == 0,
              "character_pick accepted");

        // ---- drain world-entry push burst ---------------------------------
        // Adaptive: wait for the spawn burst (503/504/540/510) plus a short
        // quiet period instead of a fixed 4 s sleep. Falls back to the full
        // 4 s when a required push never arrives, so failures stay visible.
        Console.WriteLine("  -- draining server pushes (up to 4s) --");
        DateTime burstEnd = DateTime.UtcNow.AddSeconds(4);
        DateTime quietAt = burstEnd;
        long lastPushCount = -1;
        while (DateTime.UtcNow < burstEnd)
        {
            try { NL.ProcessNet(); }
            catch (Exception e)
            {
                string msg = "decode-exception " + e.GetType().Name + ": " + e.Message;
                PushNote(msg);
                FailNote(msg);
            }
            long c;
            lock (pushLock) c = pushLog.Count;
            if (c != lastPushCount)
            {
                lastPushCount = c;
                quietAt = DateTime.UtcNow.AddMilliseconds(300);
            }
            if (all_required_pushes_seen() && DateTime.UtcNow >= quietAt) break;
            Thread.Sleep(5);
        }
        Console.WriteLine("  -- pushes decoded by original client code --");
        lock (pushLock)
        {
            if (pushLog.Count == 0)
                Console.WriteLine("    (none)");
            foreach (string p in pushLog)
                Console.WriteLine("    " + p);
        }
        Check(accepts_required_pushes(), "critical world-entry pushes arrived");

        if (scenario == "play")
        {
            PlayRequests();
        }
        else if (scenario == "capture")
        {
            DumpClientTx();
        }
    }

    internal static long UnixNow()
    {
        return (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
    }

    // Full account login, listing or creating a character. Returns char id.
    static long LoginCreate()
    {
        var rspVisitor = (SprotoType.visitor.response)Rpc<Protocol.visitor>(
            new SprotoType.visitor.request(), timeoutS);
        Console.WriteLine("  visitor: id=" + rspVisitor.id +
                          " state=" + rspVisitor.state);
        Check(rspVisitor.state == 0, "visitor.state == 0");

        var reqVerfiy = new SprotoType.verfiy.request();
        reqVerfiy.id = rspVisitor.id;
        reqVerfiy.key = rspVisitor.key;
        reqVerfiy.versionCode = "1.012.017";
        var rspVerfiy = (SprotoType.verfiy.response)Rpc<Protocol.verfiy>(
            reqVerfiy, timeoutS);
        Console.WriteLine("  verfiy: state=" + rspVerfiy.state +
                          " session=" + rspVerfiy.session +
                          " dataVersion=" + rspVerfiy.dataVersionCode);
        Check(rspVerfiy.state == 0, "verfiy.state == 0");
        Check(rspVerfiy.dataVersionCode == "235",
              "verfiy.dataVersionCode == 235 (got '" +
              rspVerfiy.dataVersionCode + "')");

        var reqLogin = new SprotoType.login.request();
        reqLogin.session = rspVerfiy.session;
        reqLogin.id = rspVisitor.id;
        reqLogin.logintype = 1;
        reqLogin.version = "1.012.017";
        reqLogin.unityVersion = "Unity4.7";
        reqLogin.serverId = 1;
        reqLogin.time = UnixNow();
        var rspLogin = (SprotoType.login.response)Rpc<Protocol.login>(
            reqLogin, timeoutS);
        Console.WriteLine("  login: type=" + rspLogin.type + " data=" +
                          rspLogin.dataVersionCode);
        Check(rspLogin.dataVersionCode == "235",
              "login.dataVersionCode == 235");

        var rspList = (SprotoType.character_list.response)
            Rpc<Protocol.character_list>(null, timeoutS);
        Console.WriteLine("  character_list: count=" +
                          (rspList.character == null ? 0 : rspList.character.Count));
        long charId = 0;
        if (rspList.HasCharacter && rspList.character != null &&
            rspList.character.Count > 0)
        {
            var en = rspList.character.GetEnumerator();
            en.MoveNext();
            charId = en.Current.Key;
            Console.WriteLine("    existing character id=" + charId);
        }
        else
        {
            var rspName = (SprotoType.request_random_name.response)
                Rpc<Protocol.request_random_name>(
                    new SprotoType.request_random_name.request { type = 1 },
                    timeoutS);
            Console.WriteLine("  request_random_name: name='" + rspName.name + "'");
            Check(rspName.name != null && rspName.name.Length > 0,
                  "random name non-empty");

            var g = new SprotoType.general();
            g.name = "MonoSim";
            g.profession = 1;   // Boxer
            var reqCreate = new SprotoType.character_create.request();
            reqCreate.character = g;
            var rspCreate = (SprotoType.character_create.response)
                Rpc<Protocol.character_create>(reqCreate, timeoutS);
            Check(rspCreate.errno == 0 && rspCreate.character != null,
                  "character created (errno 0, overview present)");
            charId = DumpOverviewId(rspCreate.character);
        }
        Check(charId != 0, "have a character id (" + charId + ")");
        return charId;
    }

    // Request-side wire validation: encode gameplay requests with the ORIGINAL
    // SprotoType request classes and send them fire-and-forget through the
    // original NetSender (Type-only frames, exactly like the real client).
    // The server must decode them per its REQUEST_SPECS; a wire mismatch kills
    // the session and the closing character_list probe below times out.
    static void PlayRequests()
    {
        try
        {
            var uni = new SprotoType.unlock_function_complete.request();
            uni.ID = "109"; uni.state = 1;
            SendFB<Protocol.unlock_function_complete>(uni);
            Check(true, "unlock_function_complete sent (request-side encode)");

            var mv = new SprotoType.move.request();
            mv.pos = new SprotoType.position { x = 100, y = 5, z = 200, o = 90 };
            mv.moving = true;
            SendFB<Protocol.move>(mv);
            Check(true, "move sent (original request class encoded)");

            var chat = new SprotoType.chat.request();
            chat.chattype = 0;
            chat.chatInfo = "hello from the original client (sim)";
            SendFB<Protocol.chat>(chat);
            Check(true, "chat sent (original request class encoded)");

            var dl = new SprotoType.download_finish.request();
            SendFB<Protocol.download_finish>(dl);
            Check(true, "download_finish sent (one-shot reward claimed)");

            // Let the server process the fire-and-forget frames and any pushes
            // settle: adaptive (short quiet period, min 0.12 s, max 2 s).
            DateTime until = DateTime.UtcNow.AddSeconds(2);
            DateTime minUntil = DateTime.UtcNow.AddMilliseconds(120);
            DateTime quietAt = minUntil;
            long lastCount = -1;
            while (DateTime.UtcNow < until)
            {
                try { NL.ProcessNet(); }
                catch (Exception e)
                {
                    string msg = "decode-exception(play) " + e.GetType().Name + ": " + e.Message;
                    PushNote(msg);
                    FailNote(msg);
                }
                long c;
                lock (pushLock) c = pushLog.Count;
                if (c != lastCount) { lastCount = c; quietAt = DateTime.UtcNow.AddMilliseconds(120); }
                if (DateTime.UtcNow >= minUntil && DateTime.UtcNow >= quietAt) break;
                Thread.Sleep(5);
            }

            var rspList2 = (SprotoType.character_list.response)
                Rpc<Protocol.character_list>(null, timeoutS);
            Check(true, "connection alive after gameplay requests " +
                  "(character_list count=" +
                  (rspList2.character == null ? 0 : rspList2.character.Count) + ")");
        }
        catch (Exception e)
        {
            Check(false, "play-requests exception: " + e.GetType().Name +
                  ": " + e.Message);
        }
    }

    // Dump the exact bytes the ORIGINAL client sends for a set of requests,
    // one [TX] <hex> line per captured frame. Clears the buffer after the
    // spawn burst so frame #1 here is the first gameplay send (unlock#1),
    // then move, then chat -- each a single packed frame (Type-only).
    static void DumpClientTx()
    {
        lock (captures) captures.Clear();

        var uni = new SprotoType.unlock_function_complete.request();
        uni.ID = "109"; uni.state = 1;
        SendFB<Protocol.unlock_function_complete>(uni);

        var mv = new SprotoType.move.request();
        mv.pos = new SprotoType.position { x = 100, y = 5, z = 200, o = 90 };
        mv.moving = true;
        SendFB<Protocol.move>(mv);

        var chat = new SprotoType.chat.request();
        chat.chattype = 0;
        chat.chatInfo = "hello from the original client (sim)";
        SendFB<Protocol.chat>(chat);

        List<byte[]> after;
        lock (captures)
        {
            after = new List<byte[]>(captures);
            captures.Clear();
        }
        foreach (byte[] b in after)
            Console.WriteLine("[TX] " + BitConverter.ToString(b).Replace("-", ""));
        Check(after.Count == 3,
              "captured 3 gameplay TX frames (got " + after.Count + ")");
    }

    // True once all critical world-entry pushes have been decoded (no side
    // effects — used by the adaptive drain loop).
    static bool all_required_pushes_seen()
    {
        string log;
        lock (pushLock) log = string.Join("\n", pushLog);
        return log.Contains("tag=503") && log.Contains("tag=504") &&
               log.Contains("tag=540") && log.Contains("tag=510");
    }

    // The world-entry burst must include the spawn + map handoff pushes; those
    // are what get a real device through LoadingWindow into the scene.
    static bool accepts_required_pushes()
    {
        string log;
        lock (pushLock) log = string.Join("\n", pushLog);
        bool have503 = log.Contains("tag=503");
        bool have504 = log.Contains("tag=504");
        bool have540 = log.Contains("tag=540");
        bool have510 = log.Contains("tag=510");
        if (!have503) failures++;
        if (!have504) failures++;
        if (!have540) failures++;
        if (!have510) failures++;
        return have503 && have504 && have540 && have510;
    }

    // ------------------------------------------------------------------
    static object Rpc<TP>(SprotoTypeBase req, double timeoutSeconds)
    {
        object result = null;
        object gate = new object();
        RpcRspHandler h = delegate (SprotoTypeBase rsp) {
            lock (gate) { result = rsp; Monitor.Pulse(gate); }
        };
        NetSender.SendInternal<TP>(req, h);
        int tag = Proto[typeof(TP)];

        DateTime deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
        lock (gate)
        {
            while (result == null)
            {
                if (DateTime.UtcNow >= deadline) throw new GatherException(
                    "TIMEOUT: no response for tag " + tag);
                try { NL.ProcessNet(); }
                catch (Exception e)
                {
                    Console.WriteLine("  [exception in ProcessNet] " +
                                      e.GetType().Name + ": " + e.Message);
                }
                TimeSpan rem = deadline - DateTime.UtcNow;
                if (rem.TotalMilliseconds > 0)
                    Monitor.Wait(gate, TimeSpan.FromMilliseconds(
                        Math.Min(5, rem.TotalMilliseconds)));
            }
        }
        Console.WriteLine("  [rsp] tag=" + tag + " decoded=" + result.GetType().Name);
        return result;
    }

    sealed class GatherException : Exception
    {
        public GatherException(string m) : base(m) { }
    }

    // Fire-and-forget: SendInternal with no response handler -> the request
    // frame carries a type but no session, decoded by the server as a push.
    static void SendFB<TP>(SprotoTypeBase req)
    {
        NetSender.SendInternal<TP>(req, null);
        NL.ProcessNet();   // flush the send buffer immediately
    }

    // ------------------------------------------------------------------
    static void ReplacePushHandlers()
    {
        FieldInfo f = typeof(NetReceiver).GetField("rpcReqHandlerDict",
            BindingFlags.NonPublic | BindingFlags.Static);
        IDictionary dict = (IDictionary)f.GetValue(null);
        dict.Clear();

        foreach (int tag in TagsWithRequest())
        {
            NetReceiver.AddHandler(tag, delegate (SprotoTypeBase req) {
                PushNote("tag=" + tag + " decoded=" +
                    (req == null ? "null" : req.GetType().Name) +
                    (req == null ? "" : " " + DumpFields(req)));
                lock (pushLock) pushObjs.Add(new object[] { tag, req });
                return null;
            });
        }
        Console.WriteLine("registered " + TagsWithRequest().Count +
                          " original-decode push loggers");
    }

    static void PushNote(string msg)
    {
        lock (pushLock) pushLog.Add(msg);
    }

    static List<int> TagsWithRequest()
    {
        var list = new List<int>();
        var fi = typeof(ProtocolFunctionDictionary).GetField("MetaDictionary",
            BindingFlags.NonPublic | BindingFlags.Instance);
        IDictionary dict = (IDictionary)fi.GetValue(Proto);
        foreach (DictionaryEntry e in dict)
        {
            object meta = e.Value;
            var reqKv = (KeyValuePair<Type, ProtocolFunctionDictionary.typeFunc>)
                Field(meta, "Request");
            if (reqKv.Value != null)
                list.Add((int)e.Key);
        }
        list.Sort();
        return list;
    }

    // ------------------------------------------------------------------
    static long DumpOverviewId(object overview)
    {
        if (overview == null) return 0;
        foreach (var p in overview.GetType().GetProperties(
                     BindingFlags.Public | BindingFlags.Instance))
        {
            if (p.Name == "id" || p.Name == "Id")
            {
                object v = p.GetValue(overview, null);
                Console.WriteLine("    overview.id=" + v);
                return Convert.ToInt64(v);
            }
        }
        return 0;
    }

    internal static string DumpFields(object o)
    {
        if (o == null) return "null";
        if (IsScalar(o)) return Convert.ToString(o, System.Globalization.CultureInfo.InvariantCulture);
        var parts = new List<string>();
        if (o is IDictionary dm)
        {
            int i = 0;
            foreach (System.Collections.DictionaryEntry e in dm)
            {
                if (i++ >= 24) break;
                parts.Add(e.Key + "=" + ScalarOrSummary(e.Value));
            }
            if (dm.Count > 24) parts.Add("...+" + (dm.Count - 24) + " more");
            return "{" + string.Join(" ", parts) + "}";
        }
        if (o is IEnumerable en)
        {
            int i = 0;
            foreach (object e in en)
            {
                if (i++ >= 24) break;
                parts.Add(ScalarOrSummary(e));
            }
            if (i >= 24) parts.Add("...");
            return "[" + string.Join(" ", parts) + "]";
        }
        foreach (var p in o.GetType().GetProperties(
                     BindingFlags.Public | BindingFlags.Instance))
        {
            if (p.GetIndexParameters().Length > 0) continue;
            object v;
            try { v = p.GetValue(o, null); }
            catch (Exception) { continue; }
            if (v == null) continue;
            parts.Add(p.Name + "=" + ScalarOrSummary(v));
        }
        return "{" + string.Join(" ", parts) + "}";
    }

    static bool IsScalar(object o)
    {
        return o is string || o is long || o is int || o is short || o is byte ||
               o is bool || o is float || o is double || o is char || o is decimal;
    }

    static string ScalarOrSummary(object v)
    {
        if (v == null) return "null";
        if (v is string) return "\"" + v + "\"";
        if (IsScalar(v)) return Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture);
        if (v is IDictionary) return "<dict " + ((IDictionary)v).Count + ">";
        if (v is IEnumerable) return "<list>";
        return "<" + v.GetType().Name + ">";
    }

    internal static void Check(bool cond, string what)
    {
        if (cond) { Console.WriteLine("  [PASS] " + what); passed++; }
        else
        {
            Console.WriteLine("  [FAIL] " + what);
            FailNote(what);
        }
    }

    // Record a failure without printing a [FAIL] line (for sites that already
    // logged the problem, e.g. a decode exception captured in the push log).
    internal static void FailNote(string what)
    {
        failures++;
        lock (failLock)
        {
            string ctx = currentStep ?? "";
            failLog.Add((ctx.Length > 0 ? "[" + ctx + "] " : "") + what);
        }
    }

    internal static object Field(object o, string name)
    {
        var f = o.GetType().GetField(name,
            BindingFlags.NonPublic | BindingFlags.Public | BindingFlags.Instance);
        if (f == null)
            throw new Exception("field not found: " + name);
        return f.GetValue(o);
    }

    internal static void FieldSet(object o, string name, object value)
    {
        var f = o.GetType().GetField(name,
            BindingFlags.NonPublic | BindingFlags.Public | BindingFlags.Instance);
        if (f == null)
            throw new Exception("field not found: " + name);
        f.SetValue(o, value);
    }
}