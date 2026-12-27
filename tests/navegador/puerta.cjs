// La puerta: pasa las pruebas de navegador, las de los ficheros de la interfaz y las de rendimiento, y sale con 1 si falla alguna.
//   node tests/navegador/puerta.cjs              con un navegador de hoy
//   node tests/navegador/puerta.cjs --viejo      imitando a Safari 16.4 (lo mismo que VIEJO=1)
//   node tests/navegador/puerta.cjs ronda mapa   solo esas pruebas
// A_LA_VEZ=4 cambia cuántas van a la vez. PYTHON=<ejecutable> elige el Python de pytest. SALIDA=<carpeta> guarda lo que escribe cada una.
"use strict";
const { spawn } = require("node:child_process");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const ROOT = path.join(__dirname, "../.."), STATIC = path.join(ROOT, "sgpanel/static");
const args = process.argv.slice(2), old = args.includes("--viejo") || Boolean(process.env.VIEJO), only = args.filter((a) => a !== "--viejo");

// En cuántos trozos se parte cada prueba, con las más largas primero para que no quede una sola al final.
const TESTS = { atras: 4, vista: 4, comparar: 4, calor: 3, "calor-mas": 3, historia: 3, ronda: 3, refresco: 4, rapido: 3, "mapa-eventos": 2, movil: 4, grupos: 3, "grupos-detalles": 3, filtros: 4, autor: 2, zonas: 2, "ronda-historia": 2, buscar: 4, nombres: 3, viejos: 1, mapa: 1, humo: 1, hora: 1, logo: 1, nexo: 1, chatty: 1, inventario: 1, eventos: 1 };
// Miden tiempo de procesador: van al final y de una en una, y enseñan siempre lo que han medido.
const ALONE = ["mapa_peso", "historia_peso", "calor_peso"];

const venv = ["Scripts/python.exe", "bin/python"].map((file) => path.join(ROOT, ".venv", file)).find((file) => fs.existsSync(file));
const python = process.env.PYTHON || venv || "python";
const node = (name, env = {}) => ({ command: process.execPath, args: [path.join(__dirname, name + ".cjs")], env });
const statics = fs.readdirSync(path.join(ROOT, "tests")).filter((file) => /^test_.*static.*\.py$/.test(file)).map((file) => "tests/" + file);
const together = [
  { name: "ficheros de la interfaz", command: python, args: ["-m", "pytest", "-q", "-o", "addopts=", "-p", "no:cacheprovider", ...statics] },
  ...Object.entries(TESTS).flatMap(([name, pieces]) => Array.from({ length: pieces }, (_, i) => ({ name: pieces > 1 ? `${name} ${i + 1}/${pieces}` : name, ...node(name, pieces > 1 ? { TROZO: `${i + 1}/${pieces}` } : {}) }))),
  ...fs.readdirSync(STATIC).filter((file) => file.endsWith(".js")).map((file) => ({ name: "sintaxis de " + file, command: process.execPath, args: ["--check", path.join(STATIC, file)] })),
];
const chosen = (list) => only.length ? list.filter((task) => only.some((name) => task.name.split(" ")[0] === name)) : list;

const run = (task) => new Promise((done) => {
  const start = Date.now(), child = spawn(task.command, task.args, { cwd: ROOT, env: { ...process.env, TROZO: "", PYTHONDONTWRITEBYTECODE: "1", PYTHONIOENCODING: "utf-8", ...(old && { VIEJO: "1" }), ...task.env }, windowsHide: true });
  let out = "";
  child.stdout.on("data", (data) => { out += data; });
  child.stderr.on("data", (data) => { out += data; });
  const end = (ok) => {
    console.log(`${ok ? "bien" : "MAL "}  ${task.name} · ${((Date.now() - start) / 1000).toFixed(1)} s`);
    if (!ok || ALONE.includes(task.name)) console.log(out.trimEnd().replace(/^/gm, "      "));
    // En GitHub, cada fallo sale también en la página de la PR.
    if (!ok && process.env.GITHUB_ACTIONS) for (const line of out.match(/^(?:FALLO|FAILED) .*$/gm) || ["No ha terminado bien."]) console.log(`::error title=${task.name}${old ? " (Safari 16.4)" : ""}::${line.replace(/^\w+ /, "").replace(/%/g, "%25")}`);
    if (process.env.SALIDA) { fs.mkdirSync(process.env.SALIDA, { recursive: true }); fs.writeFileSync(path.join(process.env.SALIDA, task.name.replace(/[^\w-]+/g, "_") + ".txt"), out); }
    done(ok);
  };
  child.on("error", (error) => { out += error.message; end(false); });
  child.on("close", (code, signal) => { if (code !== 0 && !out.trim()) out = `Ha acabado sin escribir nada (${signal || "código " + code}).`; end(code === 0); });
});

(async () => {
  try { require.resolve("playwright-core"); } catch { console.log("Falta Playwright: «npm ci» en tests/navegador, o NODE_PATH con la carpeta que lo tenga."); process.exit(1); }
  const start = Date.now(), bad = [], hands = Number(process.env.A_LA_VEZ) || Math.max(2, Math.floor(os.availableParallelism() / 2) + 1), queue = chosen(together), last = chosen(ALONE.map((name) => ({ name, ...node(name) }))), total = queue.length + last.length;
  if (!total) { console.log("No hay ninguna prueba que se llame así: " + only.join(", ")); process.exit(1); }
  console.log(`${total} comprobaciones, ${hands} a la vez, ${old ? "como Safari 16.4" : "con un navegador de hoy"}`);
  const work = async (list) => { for (let task; (task = list.shift());) if (!await run(task)) bad.push(task.name); };
  await Promise.all(Array.from({ length: hands }, () => work(queue)));
  await work(last);
  const time = `${Math.floor((Date.now() - start) / 60000)} min ${Math.round((Date.now() - start) / 1000) % 60} s`;
  console.log(bad.length ? `PUERTA EN ROJO en ${time}: ${bad.join(", ")}` : `PUERTA EN VERDE en ${time}: ${total} comprobaciones`);
  process.exit(bad.length ? 1 : 0);
})();
