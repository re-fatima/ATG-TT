#!/usr/bin/env python3
"""Emit a UnityEngine type-skeleton shim from the REAL UnityEngine.dll typedef
table (Unity 4.7). Types already hand-implemented in UnityShim.cs are skipped.
"""
import re, subprocess, sys, os

def shape(ext):
    if ext == int("b9", 16):  return "enum"
    if ext == int("1b5", 16): return "struct"
    return "class"

out = subprocess.run(["monodis", "--typedef", sys.argv[1]],
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout
implemented = {'Debug','Time','Vector2','Vector3','Vector4','Quaternion'}
entries = []
for line in out.splitlines():
    m = re.match(r'^\s*\d+:\s+UnityEngine\.(\S+)\s+\(.*flags=0x([0-9a-f]+), extends=0x([0-9a-f]+)\)', line)
    if not m:
        continue
    full, ext = m.group(1), int(m.group(3), 16)
    if '/' in full or '`' in full or full.startswith('Events.'):
        continue
    parts = full.split('.')
    entries.append(('.'.join(parts[:-1]), parts[-1], shape(ext)))

lines = ["// AUTO-GENERATED; do not hand-edit (edit {})".format(os.path.basename(sys.argv[0])),
         "namespace UnityEngine {"]
root, subns = [], {}
for ns, tname, shp in entries:
    if tname in implemented:
        continue
    if ns:
        subns.setdefault(ns, []).append((tname, shp))
    else:
        subns.setdefault("", []).append((tname, shp))
for tname, shp in sorted(subns.get("", [])):
    lines.append(f"    public {shp} {tname} {{ }}")
for ns in sorted(k for k in subns if k):
    lines.append(f"    namespace {ns} {{")
    for tname, shp in sorted(subns[ns]):
        lines.append(f"        public {shp} {tname} {{ }}")
    lines.append("    }")
lines.append("}")
print("\n".join(lines))
