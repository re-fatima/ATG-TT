// ScenarioRunner.cs — generic, data-driven driver that tests ANY server
// feature through the ORIGINAL client code. A scenario is a JSON file of
// steps; each step is executed by the client's own SprotoType request
// classes, NetSender, Protocol GenResponse/GenRequest decoders and the
// NetLogic pump (see SimClient.cs). No per-feature C# is needed: to test a
// new server feature the agent only writes a small scenario file.
//
// Self-contained on purpose: it embeds a tiny JSON parser so the SAME file
// compiles/runs under the Mono harness AND inside a real Unity Editor
// (`-batchmode -nographics -executeMethod Atg.UnityDriver.RunScenario`).
//
// Scenario schema:
//   {
//     "name": "…", "timeout": 8.0,
//     "steps": [
//       { "rpc": "visitor", "request": {},
//         "save":  [{"path": "id", "var": "accountId"}],        // from response
//         "expect": {"state": 0} },
//       { "rpc": "verfiy", "request": {"id": "$accountId", "key": "$accountKey",
//                          "versionCode": "1.012.017"},
//         "save":  [{"path": "session", "var": "sessionId"}],
//         "expect": {"state": 0, "dataVersionCode": "235"} },
//       { "rpc": "login", "mode": "wait",
//         "request": {"session": "$sessionId", "id": "$accountId", "logintype": 1,
//                     "version": "1.012.017", "unityVersion": "Unity4.7",
//                     "serverId": 1, "time": "$now"} },
//       { "rpc": "move", "mode": "fb",                          // no server reply
//         "request": {"pos": {"x":100,"y":5,"z":200,"o":90}, "moving": true} },
//       { "wait_pushes": 4.0,
//         "see": [ {"tag": "enter_map", "expect": {"mapInfoId": 11}},
//                  {"tag": "main_player_create"},
//                  {"tag": "sync_skill_info",
//                   "save":  [{"path": "skill_dict", "var": "skills"}]} ] }
//     ]
//   }
// "request"/"expect" values: "$var" substitutes a saved variable, "$now" is
// the Unix timestamp, {"…":…} is a nested SprotoType object, [ … ] a list.
// Paths walk object properties and dictionary keys, e.g. "character.id".
//
// Exit surface: the runner feeds SimClient.Check() (the shared PASS/FAIL
// counters) and ends by returning; SimClient.Main prints the final
// "=== PASSED=n FAILURES=m PUSHES=k ===" line.

using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Threading;
using Sproto;
using SprotoType;

public class ScenarioRunner
{
    static readonly Dictionary<string, string> vars = new Dictionary<string, string>();
    static double stepTimeout = 8.0;

    public static int FailCount() { return SimClient.failures; }

    public static void Run(string host, int port, double timeout, string jsonPath)
    {
        stepTimeout = timeout;
        vars.Clear();
        JObj root;
        try
        {
            root = JObj.ParseFile(jsonPath);
        }
        catch (Exception e)
        {
            Console.WriteLine("  [FAIL] cannot parse scenario " + jsonPath + ": " + e.Message);
            SimClient.failures++;
            return;
        }

        string name = root.Has("name") ? root.Str("name") : jsonPath;
        Console.WriteLine("  scenario '" + name + "' from " + jsonPath);
        if (root.Has("timeout")) stepTimeout = root.Long("timeout");

        if (!SimClient.Setup(host, port))
        {
            SimClient.Check(false, "connect (scenario " + name + ")");
            return;
        }

        JArr steps = (JArr)root.Get("steps");
        foreach (JNode stepJv in steps.Items)
        {
            var step = (JObj)stepJv;
            if (step.Has("rpc")) DoRpc(step);
            else if (step.Has("pump")) DoPump(step.Double("pump"));
            else if (step.Has("wait_pushes") || step.Has("see")) DoWaitPushes(step);
            else SimClient.Check(false, "unknown step type: " + step.Serialize());
        }
    }

    // ------------------------------------------------------------------
    static void DoRpc(JObj step)
    {
        string rpcName = step.Str("rpc");
        try
        {
            // Protocol is a CLASS with nested protocol types (Protocol+move);
            // SprotoType is a NAMESPACE holding top-level classes. Resolutions
            // scan the loaded assemblies (Type.GetType by assembly name is
            // unreliable across BCL/profile differences).
            Type protoType = FindType("Protocol+" + rpcName);
            Type outer = FindType("SprotoType." + rpcName);
            if (protoType == null || outer == null)
            {
                SimClient.Check(false, "rpc " + rpcName + ": no Protocol/SprotoType type found");
                return;
            }
            Type reqType = outer.GetNestedType("request");
            int tag = SimClient.Proto[protoType];
            bool hasResponse = SimClient.Proto[tag].Response.Value != null;
            string mode = step.Has("mode") ? step.Str("mode") : null;

            // Some protocols (character_list) have no request class; the
            // original client sends a plain type frame with a null request.
            SprotoTypeBase req = null;
            if (reqType != null)
            {
                req = (SprotoTypeBase)Activator.CreateInstance(reqType);
                if (step.Has("request"))
                    Populate(reqType, req, step.Get("request"));
            }

            bool wait = !(mode == "fb") && (mode == "wait" || hasResponse);
            if (!wait)
            {
                SendNet(protoType, req, null);
                Pump(0.2);
                SimClient.Check(true, "rpc " + rpcName + " [" + tag + "] sent (fire-and-forget)");
                return;
            }

            object gate = new object();
            object result = null;
            RpcRspHandler h = delegate (SprotoTypeBase rsp) {
                lock (gate) { result = rsp; Monitor.Pulse(gate); }
            };
            SendNet(protoType, req, h);

            DateTime deadline = DateTime.UtcNow.AddSeconds(stepTimeout);
            lock (gate)
            {
                while (result == null)
                {
                    if (DateTime.UtcNow >= deadline) break;
                    try { SimClient.NL.ProcessNet(); }
                    catch (Exception e) { Console.WriteLine("  [exception in ProcessNet] " + e.Message); }
                    TimeSpan rem = deadline - DateTime.UtcNow;
                    if (rem.TotalMilliseconds > 0)
                        Monitor.Wait(gate, TimeSpan.FromMilliseconds(Math.Min(25, rem.TotalMilliseconds)));
                }
            }
            if (result == null)
            {
                SimClient.Check(false, "rpc " + rpcName + " [" + tag + "]: no response within " + stepTimeout + "s");
                return;
            }
            SimClient.Check(true, "rpc " + rpcName + " [" + tag + "] decoded=" + result.GetType().Name);
            ApplyExpectSave(step, result);
        }
        catch (Exception e)
        {
            SimClient.Check(false, "rpc " + rpcName + " threw " + e.GetType().Name + ": " + e.Message);
            if (e.InnerException != null) Console.WriteLine("    inner: " + e.InnerException);
        }
    }

    static void SendNet(Type protoType, SprotoTypeBase req, RpcRspHandler handler)
    {
        MethodInfo send = typeof(NetSender).GetMethod("SendInternal",
            new Type[] { typeof(SprotoTypeBase), typeof(RpcRspHandler) });
        send.MakeGenericMethod(protoType).Invoke(null, new object[] { req, handler });
    }

    // ------------------------------------------------------------------
    static void DoPump(double seconds)
    {
        DateTime until = DateTime.UtcNow.AddSeconds(seconds);
        while (DateTime.UtcNow < until)
        {
            try { SimClient.NL.ProcessNet(); }
            catch (Exception e)
            {
                SimClient.Check(false, "pump threw " + e.GetType().Name + ": " + e.Message);
                return;
            }
            Thread.Sleep(20);
        }
        SimClient.Check(true, "pumped " + seconds + "s");
    }

    static void DoWaitPushes(JObj step)
    {
        double dur = step.Has("wait_pushes") ? step.Double("wait_pushes")
                    : step.Has("duration") ? step.Double("duration") : 4.0;
        var wants = new List<JObj>();
        JNode see = step.Get("see");
        if (see is JArr)
            foreach (JNode v in ((JArr)see).Items) wants.Add((JObj)v);
        else
            wants.Add((JObj)see);

        DateTime deadline = DateTime.UtcNow.AddSeconds(dur);
        var seen = new Dictionary<int, object>();
        Pump(0.2);
        while (DateTime.UtcNow < deadline && seen.Count < wants.Count)
        {
            List<object[]> snapshot;
            lock (SimClient.pushLock) snapshot = new List<object[]>(SimClient.pushObjs);
            foreach (JObj w in wants)
            {
                int tag;
                try { tag = TagForName(w.Str("tag")); }
                catch (Exception) { continue; }
                int pos = snapshot.FindIndex(o => (int)o[0] == tag && o[1] != null);
                if (pos >= 0 && !seen.ContainsKey(tag))
                    seen[tag] = snapshot[pos][1];
            }
            if (seen.Count < wants.Count)
            {
                try { SimClient.NL.ProcessNet(); }
                catch (Exception) { }
                Thread.Sleep(20);
            }
        }

        foreach (JObj w in wants)
        {
            string tagName = w.Str("tag");
            int tag = TagForName(tagName);
            object obj;
            if (!seen.TryGetValue(tag, out obj))
            {
                SimClient.Check(false, "push " + tagName + " [" + tag + "] not seen in " + dur + "s");
                continue;
            }
            SimClient.Check(true, "push " + tagName + " [" + tag + "] decoded=" + obj.GetType().Name);
            ApplyExpectSave(w, obj);
        }
    }

    // ------------------------------------------------------------------
    static void ApplyExpectSave(JObj spec, object target)
    {
        if (spec.Has("save"))
        {
            JNode svn = spec.Get("save");
            var saves = svn is JArr ? ((JArr)svn).Items : new List<JNode> { svn };
            foreach (JNode sj in saves)
            {
                var s = (JObj)sj;
                object val = Resolve(target, s.Str("path"));
                string key = s.Str("var");
                if (val == null)
                {
                    SimClient.Check(false, "save missing " + s.Str("path"));
                    continue;
                }
                lock (vars)
                {
                    vars[key] = val is bool
                        ? ((bool)val ? "true" : "false")
                        : Convert.ToString(val, CultureInfo.InvariantCulture);
                    Console.WriteLine("    saved " + key + " = " + vars[key]);
                }
            }
        }
        if (spec.Has("expect"))
        {
            JObj exp = (JObj)spec.Get("expect");
            foreach (KeyValuePair<string, JNode> kv in exp.Items)
            {
                object actual = Resolve(target, kv.Key);
                object want = Literal(kv.Value);
                bool ok = Equals(actual, want);
                if (!ok && actual != null && want != null)
                {
                    long av, wv;
                    if (long.TryParse(actual.ToString(), out av) &&
                        long.TryParse(want.ToString(), out wv)) ok = av == wv;
                }
                SimClient.Check(ok,
                    "  expect " + kv.Key + " == " + Literal(kv.Value) + (ok ? "" : " (got " + actual + ")"));
            }
        }
    }

    // ------------------------------------------------------------------
    static void Populate(Type t, object obj, JNode jv)
    {
        foreach (KeyValuePair<string, JNode> kv in ((JObj)jv).Items)
        {
            PropertyInfo p = t.GetProperty(kv.Key);
            if (p == null)
            {
                SimClient.Check(false, "no field '" + kv.Key + "' on " + t.Name);
                continue;
            }
            try
            {
                object value = ToValue(p.PropertyType, kv.Value);
                p.SetValue(obj, value, null);
            }
            catch (Exception e)
            {
                SimClient.Check(false, "set " + t.Name + "." + kv.Key + " threw " + e.Message);
            }
        }
    }

    static object ToValue(Type t, JNode v)
    {
        if (v is JObj) return PopulateNew(t, (JObj)v);
        if (v is JVal)
        {
            JVal p = (JVal)v;
            if (p.Raw is string)
            {
                string s = (string)p.Raw;
                if (s == "$now")
                    return SimClient.UnixNow();
                if (s.StartsWith("$"))
                {
                    lock (vars)
                    {
                        if (!vars.ContainsKey(s.Substring(1)))
                            throw new Exception("unknown variable $" + s.Substring(1));
                        s = vars[s.Substring(1)];
                    }
                }
                return CoerceStr(t, s);
            }
            return CoerceSlave(t, p);
        }
        if (v is JArr)
        {
            Type elem = t.GetGenericArguments()[0];
            var list = (IList)Activator.CreateInstance(typeof(List<>).MakeGenericType(elem));
            foreach (JNode e in ((JArr)v).Items)
                list.Add(ToValue(elem, e));
            return list;
        }
        if (v is JNull) return null;
        throw new Exception("unsupported JSON node");
    }

    static object PopulateNew(Type t, JObj o)
    {
        object sub = Activator.CreateInstance(t);
        Populate(t, sub, o);
        return sub;
    }

    static object CoerceStr(Type t, string s)
    {
        if (t == typeof(string)) return s;
        if (t == typeof(bool)) return s == "true" || s == "1" || s == "True";
        if (t == typeof(long)) return long.Parse(s, CultureInfo.InvariantCulture);
        if (t == typeof(int)) return int.Parse(s, CultureInfo.InvariantCulture);
        if (t == typeof(short)) return short.Parse(s, CultureInfo.InvariantCulture);
        if (t == typeof(float)) return float.Parse(s, CultureInfo.InvariantCulture);
        if (t == typeof(double)) return double.Parse(s, CultureInfo.InvariantCulture);
        return s;
    }

    static object CoerceSlave(Type t, JVal p)
    {
        object raw = p.Raw;
        if (t == typeof(string)) return raw == null ? "" : raw.ToString();
        if (t == typeof(long) || t == typeof(int) || t == typeof(short) || t == typeof(byte))
            return Convert.ChangeType(raw, t == typeof(long) ? typeof(long) :
                        t == typeof(int) ? typeof(int) : t == typeof(short) ? typeof(short) : typeof(byte),
                        CultureInfo.InvariantCulture);
        if (t == typeof(bool)) return Convert.ToBoolean(raw);
        if (t == typeof(float)) return Convert.ToSingle(raw, CultureInfo.InvariantCulture);
        if (t == typeof(double)) return Convert.ToDouble(raw, CultureInfo.InvariantCulture);
        return raw;
    }

    // ------------------------------------------------------------------
    static object Resolve(object o, string path)
    {
        foreach (string part in path.Split('.'))
        {
            if (o == null) return null;
            if (o is IDictionary d)
            {
                if (d.Contains(part)) { o = d[part]; continue; }
                long k;
                if (long.TryParse(part, out k) && d.Contains(k)) { o = d[k]; continue; }
                return null;
            }
            Type ot = o.GetType();
            PropertyInfo pi = ot.GetProperty(part);
            if (pi != null) { o = pi.GetValue(o, null); continue; }
            FieldInfo fi = ot.GetField(part, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (fi != null) { o = fi.GetValue(o); continue; }
            return null;
        }
        return o;
    }

    static Type FindType(string fullName)
    {
        foreach (Assembly a in AppDomain.CurrentDomain.GetAssemblies())
            foreach (Type t in a.GetTypes())
                if (t.FullName == fullName) return t;
        return null;
    }

    static int TagForName(string name)
    {
        Type t = FindType("Protocol+" + name);
        if (t == null) throw new Exception("no Protocol type " + name);
        return SimClient.Proto[t];
    }

    static object Literal(JNode v)
    {
        if (v is JVal)
        {
            object raw = ((JVal)v).Raw;
            string s = raw as string;
            if (s != null && s.StartsWith("$"))
            {
                lock (vars)
                    if (vars.ContainsKey(s.Substring(1)))
                        return vars[s.Substring(1)];
            }
            return raw;
        }
        return v.Serialize();
    }

    static void Pump(double seconds)
    {
        DateTime until = DateTime.UtcNow.AddSeconds(seconds);
        while (DateTime.UtcNow < until)
        {
            try { SimClient.NL.ProcessNet(); }
            catch (Exception) { }
            Thread.Sleep(20);
        }
    }

    // ------------------------------------------------------------------
    // Minimal, dependency-free JSON model (objects/arrays/values/null).
    // ------------------------------------------------------------------
    public abstract class JNode
    {
        public virtual string Serialize() { return ToString(); }
    }

    public sealed class JNull : JNode
    {
        public override string Serialize() { return "null"; }
    }

    public sealed class JVal : JNode
    {
        public object Raw;   // string | long | double | bool
        public JVal(object o) { Raw = o; }
        public override string Serialize()
        {
            if (Raw is string) return "\"" + (string)Raw + "\"";
            return Convert.ToString(Raw, CultureInfo.InvariantCulture);
        }
    }

    public sealed class JArr : JNode
    {
        public List<JNode> Items = new List<JNode>();
        public override string Serialize()
        {
            var parts = new List<string>();
            foreach (JNode n in Items) parts.Add(n.Serialize());
            return "[" + string.Join(",", parts.ToArray()) + "]";
        }
    }

    public sealed class JObj : JNode
    {
        public Dictionary<string, JNode> Items = new Dictionary<string, JNode>();
        public bool Has(string k) { return Items.ContainsKey(k); }
        public JNode Get(string k) { return Has(k) ? Items[k] : new JNull(); }
        public string Str(string k)
        {
            JNode v = Get(k);
            if (v is JVal) { object o = ((JVal)v).Raw; return o == null ? "" : Convert.ToString(o, CultureInfo.InvariantCulture); }
            return v.Serialize();
        }
        public long Long(string k) { return (long)ToDouble(Get(k)); }
        public double Double(string k) { return ToDouble(Get(k)); }

        static double ToDouble(JNode v)
        {
            if (v is JVal)
            {
                object o = ((JVal)v).Raw;
                if (o is long) return (long)o;
                if (o is double) return (double)o;
                return double.Parse(Convert.ToString(o, CultureInfo.InvariantCulture), CultureInfo.InvariantCulture);
            }
            return 0;
        }

        public override string Serialize()
        {
            var parts = new List<string>();
            foreach (KeyValuePair<string, JNode> kv in Items)
                parts.Add("\"" + kv.Key + "\":" + kv.Value.Serialize());
            return "{" + string.Join(",", parts.ToArray()) + "}";
        }

        public static JObj ParseFile(string path)
        {
            string text = System.IO.File.ReadAllText(path);
            var p = new JParser(text);
            JNode n = p.Parse();
            if (n is JNull || !(n is JObj))
                throw new Exception("scenario root must be an object");
            return (JObj)n;
        }
    }

    sealed class JParser
    {
        readonly string s;
        int i;
        public JParser(string text) { s = text; i = 0; }

        public JNode Parse()
        {
            SkipWs();
            char c = Peek();
            if (c == '{') return ParseObj();
            if (c == '[') return ParseArr();
            if (c == '"') return new JVal(ParseString());
            if (c == 't' || c == 'f') return new JVal(ParseBool());
            if (c == 'n') { Expect("null"); return new JNull(); }
            return new JVal(ParseNumber());
        }

        JObj ParseObj()
        {
            Expect("{");
            var o = new JObj();
            SkipWs();
            if (Peek() == '}') { i++; return o; }
            while (true)
            {
                SkipWs();
                string key = ParseString();
                SkipWs();
                Expect(":");
                JNode val = Parse();
                o.Items[key] = val;
                SkipWs();
                char c = Next();
                if (c == '}') break;
                if (c != ',') throw new Exception("expected ',' or '}' at " + i);
            }
            return o;
        }

        JArr ParseArr()
        {
            Expect("[");
            var a = new JArr();
            SkipWs();
            if (Peek() == ']') { i++; return a; }
            while (true)
            {
                a.Items.Add(Parse());
                SkipWs();
                char c = Next();
                if (c == ']') break;
                if (c != ',') throw new Exception("expected ',' or ']' at " + i);
            }
            return a;
        }

        string ParseString()
        {
            Expect("\"");
            var sb = new System.Text.StringBuilder();
            while (i < s.Length)
            {
                char c = Next();
                if (c == '"') return sb.ToString();
                if (c == '\\')
                {
                    char e = Next();
                    switch (e)
                    {
                        case '"': sb.Append('"'); break;
                        case '\\': sb.Append('\\'); break;
                        case '/': sb.Append('/'); break;
                        case 'n': sb.Append('\n'); break;
                        case 't': sb.Append('\t'); break;
                        case 'r': sb.Append('\r'); break;
                        case 'b': sb.Append('\b'); break;
                        case 'f': sb.Append('\f'); break;
                        case 'u':
                            sb.Append((char)int.Parse(s.Substring(i, 4), NumberStyles.HexNumber));
                            i += 4;
                            break;
                        default: sb.Append(e); break;
                    }
                }
                else sb.Append(c);
            }
            throw new Exception("unterminated string");
        }

        double ParseNumber()
        {
            int start = i;
            while (i < s.Length && (char.IsDigit(s[i]) || s[i] == '-' || s[i] == '+' ||
                   s[i] == '.' || s[i] == 'e' || s[i] == 'E')) i++;
            string tok = s.Substring(start, i - start);
            long l;
            if (long.TryParse(tok, NumberStyles.Integer, CultureInfo.InvariantCulture, out l))
                return l;
            return double.Parse(tok, NumberStyles.Float, CultureInfo.InvariantCulture);
        }

        bool ParseBool()
        {
            if (Peek() == 't') { Expect("true"); return true; }
            Expect("false"); return false;
        }

        void Expect(string token)
        {
            if (!s.Substring(i).StartsWith(token))
                throw new Exception("expected '" + token + "' at " + i);
            i += token.Length;
        }

        char Peek() { return i < s.Length ? s[i] : '\0'; }
        char Next() { return s[i++]; }
        void SkipWs()
        {
            while (i < s.Length && char.IsWhiteSpace(s[i])) i++;
        }
    }
}