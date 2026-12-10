#!/usr/bin/env bash
# Build the ATG simulated client: ORIGINAL Assembly-CSharp.dll re-run under
# Mono x86_64, plus:
#   * a UnityEngine shim (UnityShim.cs + auto-generated UnityGen.cs stubs)
#   * a functional System.Net.Sockets facade masquerading as `System, 2.0.5.0`
#     so the original SocketAPI/SocketInstance can dial out through libc.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MAN="${MAN:-$HERE/../../research/extracted/assets/bin/Data/Managed}"
BIN="$HERE/bin"
SRC="$HERE/src"
GEN="$HERE/gen_unity_shim.py"
TMP="$HERE/.build"; rm -rf "$BIN" "$TMP"; mkdir -p "$BIN" "$TMP"

echo "[1/4] generating UnityEngine stub shim"
python3 "$GEN" "$MAN/UnityEngine.dll" > "$TMP/UnityGen.cs"

echo "[2/4] compiling UnityEngine shim"
mcs -target:library -out:"$BIN/UnityEngine.dll" \
    "$SRC/UnityShim.cs" "$TMP/UnityGen.cs"

echo "[3/4] compiling+patched System facade (identity System,2.0.5.0)"
mcs -target:library -out:"$TMP/facade.dll" "$SRC/AtgSystemFacade.cs" 2>/dev/null
python3 - "$TMP/facade.dll" "$BIN/System.dll" <<'PY2'
import sys
data = open(sys.argv[1], "rb").read()
assert data.count(b"facade\x00") == 1, "unexpected identity string count"
open(sys.argv[2], "wb").write(data.replace(b"facade\x00", b"System\x00", 1))
print("  -> System.dll identity patched")
PY2

echo "[4/4] compiling SimClient against ORIGINAL assemblies + copying them"
mcs \
    -r:"$MAN/Assembly-CSharp.dll" \
    -r:"$MAN/Assembly-CSharp-firstpass.dll" \
    -r:"$MAN/UnityEngine.dll" \
    -r:"$MAN/DOTween.dll" \
    -out:"$BIN/SimClient.exe" \
    "$SRC/SimClient.cs" "$SRC/ScenarioRunner.cs"
cp "$MAN/Assembly-CSharp.dll" "$BIN/"
cp "$MAN/Assembly-CSharp-firstpass.dll" "$BIN/"
cp "$MAN/DOTween.dll" "$BIN/" || true

echo "built: $BIN"
