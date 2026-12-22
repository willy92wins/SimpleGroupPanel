# Compara las dos pasadas de toques.cjs, la normal y la de --viejo, y sale con 1 si hay algo distinto. Lo distinto queda en distintos.json.
import difflib, json, os, pathlib, sys, tempfile
sys.stdout.reconfigure(encoding="utf-8")
S = pathlib.Path(os.environ.get("SALIDA") or pathlib.Path(tempfile.gettempdir(), "sgpanel-toques")); out = []
total = cov = 0
limpio = lambda v: v.split(" (antes")[0] if isinstance(v, str) else v  # Lo tocado antes en la misma página es una pista, no un resultado.
a, b = (json.loads((S / name).read_text(encoding="utf-8")) for name in ("hoy.json", "viejo.json"))
for k in sorted(set(a) | set(b)):
    total += 1
    if k not in a or k not in b: print("SOLO EN", "normal" if k in a else "iPhone", "·", k[:200]); out.append(k); continue
    x, y = limpio(a[k]), limpio(b[k])
    if isinstance(x, str) and x == y: cov += 1
    if x == y: continue
    if isinstance(x, str) or isinstance(y, str): print("DISTINTO", k[:200], "·", str(x)[:40], "/", str(y)[:40]); out.append(k); continue
    diff = [f for f in x if x[f] != y[f]]
    print("DISTINTO", k[:230], "·", ", ".join(diff))
    for f in diff:
        if f == "texto":
            s = difflib.SequenceMatcher(None, x[f], y[f], autojunk=False)
            for op, i1, i2, j1, j2 in [o for o in s.get_opcodes() if o[0] != "equal"][:3]: print("      texto normal «" + x[f][i1:i2][:90] + "» / iPhone «" + y[f][j1:j2][:90] + "»")
        else: print(f"      {f}: normal «{x[f][:140]}» / iPhone «{y[f][:140]}»")
    out.append(k)
print(total, "toques comparados;", len(out), "distintos;", cov, "no se pueden tocar en ninguna de las dos")
json.dump(out, open(S / "distintos.json", "w", encoding="utf-8"), ensure_ascii=False)
sys.exit(bool(out))
