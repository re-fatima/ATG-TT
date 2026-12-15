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
// A nested {"…":…}/[… ] expect is compared field-by-field (dictionaries
// matched by key, lists by index) — an object expectation really asserts its
// members instead of stringifying the literal and failing.
//
// Assertion semantics (these deliberately FAIL instead of silently passing):
//   * "wait_pushes" uses consume-on-match: each "see" entry claims exactly one
//     buffered push, which is then removed, so the same push can never
//     satisfy two entries (list a repeated tag once per occurrence) nor a
//     later step. Pushes a step did NOT claim stay buffered for later steps —
//     that is how a burst emitted for one command (e.g. the update_item frames
//     of an equip) is consumed one-per-step across consecutive wait_pushes
//     steps. A ({drain:true} step discards a burst you don't want, e.g. the
//     world-entry burst pumped while waiting on character_pick).
//   * "mode":"fb" (fire-and-forget) does not accept "expect"/"save" — there is
//     no response to assert against; remove them or use "wait".
//   * "field not found" (path missing) is reported distinctly from a field
//     that exists but is null, and from a wrong value. Every decoded
//     response/push is dumped to console so the actual server payload is
//     visible next to the expectation.
//   * numeric equality works across numeric types (long/int/float) and with
//     numeric-looking strings (the client decodes some fields — e.g.
//     mapInfoId — as strings); a non-numeric string never matches a number.
//     When the types differ a "[note]" line is printed so the mismatch is
//     visible instead of silently swallowed.
//   * a "see" entry that receives a frame which decodes to null is reported
//     distinctly from a push that never arrived; a decode exception during the
//     wait is counted as a FAIL, not masked.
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
            try
            {
                if (step.Has("rpc")) DoRpc(step);
                else if (step.Has("pump")) DoPump(step.Double("pump"));
                else if (step.Has("drain")) DoDrain();
                else if (step.Has("wait_pushes") || step.Has("see")) DoWaitPushes(step);
                else SimClient.Check(false, "unknown step type: " + step.Serialize());
            }
            catch (Exception e)
            {
                // A malformed step must surface as a FAIL, not kill the whole
                // run with an unhandled exception (which Mono prints as exactly
                // zero diagnostics about which scenario step broke).
                SimClient.Check(false, "step threw " + e.GetType().Name + ": " + e.Message +
                                      " (step " + step.Serialize() + ")");
                if (e.InnerException != null)
                    Console.WriteLine("    inner: " + e.InnerException);
            }
        }

        // Full transcript of every push the server made, decoded by the real
        // client code — so a scenario author can see what actually arrived.
        Console.WriteLine("  -- all decoded pushes (transcript) --");
        lock (SimClient.pushLock)
        {
            if (SimClient.pushLog.Count == 0)
                Console.WriteLine("    (none)");
            foreach (string p in SimClient.pushLog)
                Console.WriteLine("    " + p);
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
            if (protoType == null)
            {
                SimClient.Check(false, "rpc " + rpcName + ": no Protocol type found");
                return;
            }
            Type reqType = (outer != null) ? outer.GetNestedType("request") : null;
            int tag = SimClient.Proto[protoType];
            bool hasResponse = SimClient.Proto[tag].Response.Value != null;
            string mode = step.Has("mode") ? step.Str("mode") : null;
            // "fb" = fire-and-forget, "wait" = always await a reply, anything
            // else (null, "sync", "req", …) = await a reply IF the protocol
            // declares a response class. Kept lenient so legacy scenario mode
            // spellings keep working.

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
                if (step.Has("expect") || step.Has("save"))
                {
                    SimClient.Check(false,
                        "rpc " + rpcName + " [" + tag + "]: 'expect'/'save' given but the client has no " +
                        "response class for this protocol (SprotoType." + rpcName + "/response missing)" +
                        (mode == "fb" ? " — mode 'fb' means fire-and-forget so the server's reply, if " +
                                      "any, is never decoded by the real client" : " — the harness cannot " +
                                      "decode a reply for this tag") +
                        "; assert on the follow-up push instead, or drop the expect/save");
                    return;
                }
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
                    catch (Exception e)
                    {
                        Console.WriteLine("  [rsp decode exception] " + e.GetType().Name + ": " + e.Message);
                        if (e.InnerException != null)
                            Console.WriteLine("        inner: " + e.InnerException.Message);
                        SimClient.failures++;
                    }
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
            Type rspType = (outer != null) ? outer.GetNestedType("response") : null;
            bool rspOk = rspType == null || result.GetType() == rspType;
            SimClient.Check(rspOk, "rpc " + rpcName + " [" + tag + "] decoded=" + result.GetType().Name +
                (rspOk ? "" : " (expected " + rspType.FullName + ")"));
            Console.WriteLine("    [rsp] " + SimClient.DumpFields(result));
            ApplyExpectSave(step, result);
        }
        catch (Exception e)
        {
            SimClient.Check(false, "rpc " + rpcName + " threw " + e.GetType().Name + ": " + e.Message);
            if (e.InnerException != null) Console.WriteLine("    inner: " + e.InnerException);
            Console.WriteLine(e.ToString());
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
        else if (see is JObj)
            wants.Add((JObj)see);
        else
            SimClient.Check(false, "wait_pushes step has no 'see' list of push tags");

        // Resolve every want entry's tag up front (a list entry, not a tag, is
        // the unit of matching: two "see" entries with the SAME tag each need
        // their own push, e.g. a second show_reward_items_tips). A typo'd name
        // becomes a clear FAIL instead of a confusing "not seen".
        var tags = new int[wants.Count];
        var tagByName = new Dictionary<string, int>();
        for (int i = 0; i < wants.Count; i++)
        {
            string tagName = wants[i].Str("tag");
            int tag;
            if (TryTagForName(tagName, out tag))
            {
                tags[i] = tag;
                tagByName[tagName] = tag;
            }
            else
            {
                tags[i] = -1;
                SimClient.Check(false, "push " + tagName + ": no Protocol type found");
            }
        }

        Console.WriteLine("    waiting up to " + dur + "s for " + wants.Count + " push" +
            (wants.Count == 1 ? "" : "es") + ": " +
            string.Join(", ", wants.ConvertAll(w => w.Str("tag") +
                (tagByName.ContainsKey(w.Str("tag")) ? " [" + tagByName[w.Str("tag")] + "]" : "")).ToArray()));

        // Consume-on-match model: each want entry claims one push from the
        // buffered queue and the claim is REMOVED at the end of the step, so a
        // push can never satisfy two "see" entries (repeat tags need their own
        // push) and a push that DID satisfy a step can't satisfy a later one.
        // Pushes the step did NOT claim stay buffered for later steps — that is
        // what lets a burst of pushes (e.g. every frame the server emits for an
        // equip command) be consumed one-per-step across consecutive
        // wait_pushes steps. Discard a burst you don't want with {"drain":true}.
        var matched = new object[wants.Count];   // decoded request obj per want entry
        // HashSet<T>/ISet<T> does not exist in the patched 2.0.5.0 System
        // facade, so use a plain list for claimed indices.
        var claimed = new List<int>();           // pushObjs indices consumed here
        DateTime deadline = DateTime.UtcNow.AddSeconds(dur);
        Pump(0.2);
        while (DateTime.UtcNow < deadline)
        {
            lock (SimClient.pushLock)
            {
                for (int i = 0; i < wants.Count; i++)
                {
                    if (matched[i] != null || tags[i] < 0) continue;
                    for (int j = 0; j < SimClient.pushObjs.Count; j++)
                    {
                        if (claimed.Contains(j)) continue;
                        object[] o = SimClient.pushObjs[j];
                        if (o[1] == null) continue;
                        if ((int)o[0] == tags[i])
                        {
                            matched[i] = o[1];
                            claimed.Add(j);
                            Console.WriteLine("    push " + wants[i].Str("tag") + " [" + tags[i] +
                                "] matched decoded=" + o[1].GetType().Name + " (push #" + j + ")");
                            break;
                        }
                    }
                }
            }
            if (AllMatched(matched, tags)) break;
            try { SimClient.NL.ProcessNet(); }
            catch (Exception e)
            {
                Console.WriteLine("    [FAIL wait_pushes decode exception] " +
                                  e.GetType().Name + ": " + e.Message);
                if (e.InnerException != null)
                    Console.WriteLine("        inner: " + e.InnerException.Message);
                SimClient.failures++;
            }
            Thread.Sleep(20);
        }

        // Remove the claimed pushes (in reverse so indices stay valid).
        lock (SimClient.pushLock)
        {
            claimed.Sort();
            for (int k = claimed.Count - 1; k >= 0; k--)
                SimClient.pushObjs.RemoveAt(claimed[k]);
        }
        string observed = Observed();
        var arrivedNames = new List<int>();   // unmatched want entries that saw a (null-decoded) frame
        lock (SimClient.pushLock)
        {
            for (int i = 0; i < wants.Count; i++)
            {
                if (matched[i] != null || tags[i] < 0) continue;
                if (HasFrame(tags[i])) arrivedNames.Add(i);
            }
        }
        if (arrivedNames.Count > 0)
        {
            var names = new List<string>();
            foreach (int i in arrivedNames) names.Add(wants[i].Str("tag"));
            Console.WriteLine("    note: frame arrived but decoded to null for: " +
                              string.Join(", ", names.ToArray()));
        }

        for (int i = 0; i < wants.Count; i++)
        {
            JObj w = wants[i];
            int tag = tags[i];
            if (tag < 0) continue;   // already failed above
            object obj = matched[i];
            if (obj == null)
            {
                string detail = arrivedNames.Contains(i)
                    ? " (a frame arrived but could not be decoded into an object)"
                    : "";
                if (observed.Length > 0)
                    detail += " — buffered pushes (not yet claimed): " + observed;
                SimClient.Check(false, "push " + w.Str("tag") + " [" + tag + "] not seen in " + dur + "s" + detail);
                continue;
            }
            SimClient.Check(true, "push " + w.Str("tag") + " [" + tag + "] decoded=" + obj.GetType().Name);
            Console.WriteLine("    [push] " + SimClient.DumpFields(obj));
            ApplyExpectSave(w, obj);
        }
    }

    static bool AllMatched(object[] matched, int[] tags)
    {
        for (int i = 0; i < tags.Length; i++)
            if (tags[i] >= 0 && matched[i] == null) return false;
        return true;
    }

    static bool HasFrame(int tag)
    {
        lock (SimClient.pushLock)
        {
            for (int j = 0; j < SimClient.pushObjs.Count; j++)
                if ((int)SimClient.pushObjs[j][0] == tag) return true;
        }
        return false;
    }

    static string Observed()
    {
        lock (SimClient.pushLock)
        {
            var names = new List<string>();
            for (int j = 0; j < SimClient.pushObjs.Count; j++)
            {
                object[] o = SimClient.pushObjs[j];
                if (o[1] == null) continue;
                Type t = o[1].GetType();
                names.Add("#" + j + " tag=" + o[0] + " decoded=" + t.Name);
            }
            return string.Join(", ", names.ToArray());
        }
    }

    static void DoDrain()
    {
        // Drop every push buffered so far without asserting on it. Scenarios
        // that need per-push assertions on a tag the world-entry burst also
        // emits (update_item 525, aoi_update_attribute 510, mission sync 519,
        // backpack refreshes 592/604/616/611 ...) place {"drain":true} after
        // the burst so stale pushes can't satisfy a later "see".
        int n;
        lock (SimClient.pushLock)
        {
            n = SimClient.pushObjs.Count;
            SimClient.pushObjs.Clear();
        }
        SimClient.Check(true, "drained " + n + " buffered pushes");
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
                string path = s.Str("path");
                string key = s.Str("var");
                PathResult pr = ResolvePath(target, path);
                if (!pr.Found)
                {
                    SimClient.Check(false, "save " + key + ": field '" + path +
                        "' not found on " + TypeLabel(target));
                    continue;
                }
                if (pr.Value == null)
                {
                    SimClient.Check(false, "save " + key + ": field '" + path + "' is null");
                    continue;
                }
                lock (vars)
                {
                    vars[key] = pr.Value is bool
                        ? ((bool)pr.Value ? "true" : "false")
                        : Convert.ToString(pr.Value, CultureInfo.InvariantCulture);
                    Console.WriteLine("    saved " + key + " = " + vars[key]);
                }
            }
        }
        if (spec.Has("expect"))
        {
            JObj exp = (JObj)spec.Get("expect");
            foreach (KeyValuePair<string, JNode> kv in exp.Items)
                CheckExpect(target, kv.Key, kv.Value);
        }
    }

    // Assert a single expect path against a decoded object. Distinguishes
    // "no such field" from "field is null" from "wrong value" so a broken
    // server response is obvious in the output instead of a bare "(got null)".
    static void CheckExpect(object target, string path, JNode want)
    {
        PathResult pr = ResolvePath(target, path);
        if (!pr.Found)
        {
            SimClient.Check(false, "  expect " + path + " == " + WantLabel(want) +
                " : no such field on " + TypeLabel(target));
            return;
        }
        object actual = pr.Value;
        if (want is JObj || want is JArr)
        {
            CheckNested(actual, want, path);
            return;
        }
        AssertLeaf(actual, want, path);
    }

    static void AssertLeaf(object actual, JNode want, string path)
    {
        if (want is JNull)
        {
            bool ok = actual == null;
            SimClient.Check(ok, "  expect " + path + " == null" +
                (ok ? "" : " (got " + ValueLabel(actual) + ")"));
            return;
        }
        object wantVal;
        try { wantVal = Literal(want, path); }
        catch (Exception e)
        {
            SimClient.Check(false, "  expect " + path + ": " + e.Message);
            return;
        }
        bool coerced;
        bool ok2 = ValuesMatch(actual, wantVal, out coerced);
        SimClient.Check(ok2, "  expect " + path + " == " + WantLabel(wantVal, want) +
            (ok2 ? "" : " (got " + ValueLabel(actual) + ")"));
        if (ok2 && coerced)
            Console.WriteLine("    note: " + path + " matched numerically but the decoded field is " +
                              TypeLabel(actual) + " (expect wrote " + TypeLabel(wantVal) + ")");
    }

    // Compare a nested object/array expectation ({...}/[...]) field-by-field
    // against the decoded value, instead of stringifying the literal (which
    // could never match). Applies to sproto plain objects and dictionaries.
    static void CheckNested(object actual, JNode want, string path)
    {
        if (want is JObj o)
        {
            if (actual == null)
            {
                SimClient.Check(false, "  expect " + path + " == {object} (got null)");
                return;
            }
            if (actual is IDictionary dm)
            {
                foreach (KeyValuePair<string, JNode> kv in o.Items)
                {
                    object item;
                    if (dm.Contains(kv.Key)) item = dm[kv.Key];
                    else
                    {
                        long k;
                        if (long.TryParse(kv.Key, out k) && dm.Contains(k)) item = dm[k];
                        else
                        {
                            SimClient.Check(false, "  expect " + path + "." + kv.Key +
                                " : key not present in " + TypeLabel(actual));
                            continue;
                        }
                    }
                    CheckNested(item, kv.Value, path + "." + kv.Key);
                }
                return;
            }
            foreach (KeyValuePair<string, JNode> kv in o.Items)
            {
                PathResult pr = ResolvePath(actual, kv.Key);
                if (!pr.Found)
                {
                    SimClient.Check(false, "  expect " + path + "." + kv.Key +
                        " : no such field on " + TypeLabel(actual));
                    continue;
                }
                CheckNested(pr.Value, kv.Value, path + "." + kv.Key);
            }
            return;
        }
        if (want is JArr a)
        {
            if (actual == null)
            {
                SimClient.Check(false, "  expect " + path + " == [array] (got null)");
                return;
            }
            if (!(actual is IEnumerable))
            {
                SimClient.Check(false, "  expect " + path + " == [array] (got " + TypeLabel(actual) + ")");
                return;
            }
            if (actual is string)
            {
                SimClient.Check(false, "  expect " + path + " == [array] (got string)");
                return;
            }
            var items = new List<object>();
            foreach (object e in (IEnumerable)actual) items.Add(e);
            if (items.Count != a.Items.Count)
                SimClient.Check(false, "  expect " + path + ".length == " + a.Items.Count +
                    " (got " + items.Count + ")");
            int n = Math.Min(items.Count, a.Items.Count);
            for (int i = 0; i < n; i++)
                CheckNested(items[i], a.Items[i], path + "[" + i + "]");
            return;
        }
        AssertLeaf(actual, want, path);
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
                if (s.StartsWith("$"))
                    s = ExpandVar(s);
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
    struct PathResult
    {
        public bool Found;
        public object Value;
    }

    // Walk a dotted path ("character.id", "items.0.name") through dictionaries
    // and object properties/fields. Found=false means the path does not exist on
    // the decoded value (never confused with "field is legitimately null").
    static PathResult ResolvePath(object o, string path)
    {
        if (o == null || path.Length == 0)
            return new PathResult { Found = false, Value = null };
        foreach (string part in path.Split('.'))
        {
            if (o == null) return new PathResult { Found = false, Value = null };
            if (o is IDictionary d)
            {
                if (d.Contains(part)) { o = d[part]; continue; }
                long k;
                if (long.TryParse(part, out k) && d.Contains(k)) { o = d[k]; continue; }
                return new PathResult { Found = false, Value = null };
            }
            Type ot = o.GetType();
            PropertyInfo pi = ot.GetProperty(part);
            if (pi != null) { o = pi.GetValue(o, null); continue; }
            FieldInfo fi = ot.GetField(part, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (fi != null) { o = fi.GetValue(o); continue; }
            return new PathResult { Found = false, Value = null };
        }
        return new PathResult { Found = true, Value = o };
    }

    static Type FindType(string fullName)
    {
        foreach (Assembly a in AppDomain.CurrentDomain.GetAssemblies())
        {
            Type[] types;
            try { types = a.GetTypes(); }
            catch (ReflectionTypeLoadException ex)
            {
                // Some assemblies (e.g. the original client's) contain types
                // that reference newer BCL members (HashSet/ISet, ...) which
                // the patched 2.0.5.0 System facade cannot resolve. GetTypes()
                // then throws, but the successfully-loaded types are still in
                // ex.Types — scan those instead of aborting the whole lookup.
                types = ex.Types;
            }
            foreach (Type t in types)
                if (t != null && t.FullName == fullName) return t;
        }
        return null;
    }

    static bool TryTagForName(string name, out int tag)
    {
        tag = 0;
        Type t = FindType("Protocol+" + name);
        if (t == null) return false;
        tag = SimClient.Proto[t];
        return true;
    }

    static object Literal(JNode v, string context)
    {
        if (v is JNull) return null;
        if (v is JVal)
        {
            object raw = ((JVal)v).Raw;
            string s = raw as string;
            if (s != null && s.StartsWith("$"))
            {
                try
                {
                    return ExpandVar(s);
                }
                catch (Exception e)
                {
                    throw new Exception((context == null ? "literal" : "expect " + context) +
                        ": " + e.Message);
                }
            }
            return raw;
        }
        return null;   // JObj/JArr literals are compared by CheckNested()
    }

    // Expand a variable reference into the string the caller coerces to the
    // target type: "$name" substitutes a saved value, "$name+<int>" and
    // "$name-<int>" apply a numeric offset (scenarios use these to derive ids,
    // e.g. an npc's character entity = npc id + 1). "$now" is the Unix time.
    // An unknown variable or a non-numeric base for an offset fails loudly.
    static string ExpandVar(string s)
    {
        if (s == "$now")
            return Convert.ToString(SimClient.UnixNow(), CultureInfo.InvariantCulture);
        if (!s.StartsWith("$")) return s;
        int i = 1;
        while (i < s.Length && (char.IsLetterOrDigit(s[i]) || s[i] == '_')) i++;
        string name = s.Substring(1, i - 1);
        string rest = s.Substring(i);
        lock (vars)
        {
            if (!vars.ContainsKey(name))
                throw new Exception("unknown variable $" + name +
                    (rest.Length > 0 ? " (in '" + s + "')" : ""));
            string v = vars[name];
            if (rest.Length == 0) return v;
            char op = rest[0];
            if ((op == '+' || op == '-') && rest.Length > 1)
            {
                long d = long.Parse(rest.Substring(1), CultureInfo.InvariantCulture);
                long baseVal;
                if (long.TryParse(v, NumberStyles.Integer, CultureInfo.InvariantCulture, out baseVal))
                    return Convert.ToString(baseVal + (op == '+' ? d : -d),
                                            CultureInfo.InvariantCulture);
            }
            throw new Exception("cannot apply '" + rest + "' to $" + name + " ('" + v + "')");
        }
    }

    static bool ValuesMatch(object actual, object wantVal, out bool coerced)
    {
        coerced = false;
        if (actual == null || wantVal == null) return actual == null && wantVal == null;
        if (actual.Equals(wantVal)) return true;
        // Numeric comparison across REAL numeric types (int response vs long
        // literal, float vs double) AND against numeric-looking strings (the
        // client decodes several explicitly-string fields such as mapInfoId).
        // It never matches a non-numeric string; value equality is only ever
        // numeric when BOTH sides parse as numbers.
        decimal a, w;
        bool aN = TryNumber(actual, out a), wN = TryNumber(wantVal, out w);
        if (aN && wN)
        {
            if (a == w)
                coerced = IsNumeric(actual) != IsNumeric(wantVal);   // note type mismatch, still pass
            return a == w;
        }
        return false;
    }

    static bool TryNumber(object o, out decimal d)
    {
        d = 0;
        if (IsNumeric(o))
            return decimal.TryParse(Convert.ToString(o, CultureInfo.InvariantCulture),
                                    NumberStyles.Float, CultureInfo.InvariantCulture, out d);
        string s = o as string;
        return s != null &&
               decimal.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out d);
    }

    static bool IsNumeric(object o)
    {
        return o is long || o is int || o is short || o is byte || o is sbyte ||
               o is uint || o is ulong || o is ushort ||
               o is float || o is double || o is decimal;
    }

    static string WantLabel(JNode want)
    {
        if (want is JNull) return "null";
        object w;
        try { w = Literal(want, null); }
        catch (Exception) { return want.Serialize(); }
        return Convert.ToString(w, CultureInfo.InvariantCulture);
    }

    static string WantLabel(object wantVal, JNode want)
    {
        if (want is JNull) return "null";
        if (wantVal == null) return "null";
        return Convert.ToString(wantVal, CultureInfo.InvariantCulture);
    }

    static string ValueLabel(object v)
    {
        if (v == null) return "<null>";
        if (v is string) return "\"" + v + "\"";
        return Convert.ToString(v, CultureInfo.InvariantCulture) + " (" + v.GetType().Name + ")";
    }

    static string TypeLabel(object o)
    {
        return o == null ? "<null>" : o.GetType().Name;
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