// Cuánto trabaja la página, en milisegundos de un móvil corriente. Es tiempo de procesador del hilo principal, sacado de la traza de Chrome: no cuenta
// lo que el equipo dedica a otras cosas. Lo comparten mapa_peso.cjs e historia_peso.cjs.
"use strict";
// Un móvil corriente tarda cinco veces más que el equipo donde se fijaron los límites, y ese equipo hacía la faena de abajo en REFERENCIA ms.
// De una máquina a otra, la faena cambia más que el panel: donde tarda la mitad, el panel tarda 0,64 veces lo que tardaba. Es la mediana de las once medidas en
// 18 máquinas del CI (faenas de 120 a 284 ms). En proporción, la más rápida se pasaba del límite con el panel bien.
const MOVIL = 5, REFERENCIA = 170, PENDIENTE = .64;

// Tareas del hilo principal mientras corre `run`, en ms de este equipo.
async function crudas(page, run) {
  const browser = page.context().browser();
  await browser.startTracing(page, { categories: ["toplevel", "disabled-by-default-devtools.timeline", "__metadata"] });
  await run();
  const { traceEvents } = JSON.parse((await browser.stopTracing()).toString("utf8"));
  const main = new Set(traceEvents.filter((e) => e.name === "thread_name" && e.args.name === "CrRendererMain").map((e) => e.pid + ":" + e.tid));
  const list = traceEvents.filter((e) => e.name === "RunTask" && e.ph === "X" && main.has(e.pid + ":" + e.tid));
  // Unas pocas tareas mínimas vienen sin tiempo de procesador: para esas vale el de reloj.
  const wall = (tasks) => tasks.reduce((total, e) => total + e.dur, 0);
  if (!list.length || wall(list.filter((e) => e.tdur === undefined)) > .05 * wall(list)) throw new Error("la traza no trae el tiempo de procesador");
  return list.map((e) => (e.tdur ?? e.dur) / 1000);
}
const suma = (list) => list.reduce((total, ms) => total + ms, 0);

// Una faena fija que se parece a la del mapa: cuentas y textos, colocar y medir botones, y dibujar líneas. Dice cómo de rápido va este equipo.
const faena = async (vueltas) => {
  const box = document.createElement("div"), canvas = document.createElement("canvas"), ctx = canvas.getContext("2d");
  box.style.cssText = "position:relative;width:390px;height:600px;overflow:hidden";
  canvas.width = 780; canvas.height = 1200;
  const list = Array.from({ length: 300 }, (_, i) => { const b = document.createElement("button"); b.textContent = "Jugador " + i; b.style.cssText = "position:absolute;left:0;top:0"; return b; });
  box.append(canvas, ...list); document.body.append(box);
  let total = 0;
  for (let n = 0; n < vueltas; n++) {
    const people = new Map(list.map((_, i) => [(i * 7919 + n) % 300, { name: `Jugador ${(i * 7919 + n) % 300}`, x: (i * 137 + n * 3) % 390, y: (i * 911) % 600 }]));
    total += JSON.parse(JSON.stringify([...people.values()].sort((a, b) => a.x - b.x || a.y - b.y))).length;
    list.forEach((b, i) => { const at = people.get(i); b.style.transform = `translate(${at.x}px, ${at.y}px)`; b.setAttribute("aria-label", at.name + " · " + n); });
    for (const b of list) total += b.getBoundingClientRect().left;
    ctx.clearRect(0, 0, canvas.width, canvas.height); ctx.beginPath();
    for (let i = 0; i < 2000; i++) ctx.lineTo((i * 37 + n) % canvas.width, (i * 53) % canvas.height);
    ctx.stroke();
    await new Promise((done) => requestAnimationFrame(done));
  }
  box.remove();
  return total;
};
async function medidor(context) {
  const page = await context.newPage(), times = [];
  await page.evaluate(faena, 30); // La primera vez el navegador todavía está compilando.
  for (let i = 0; i < 7; i++) times.push(suma(await crudas(page, () => page.evaluate(faena, 30))));
  await page.close();
  const factor = MOVIL * (REFERENCIA / Math.min(...times)) ** PENDIENTE;
  console.log(`la faena tarda ${Math.min(...times).toFixed(0)} ms en este equipo (${REFERENCIA} en el de referencia): cada ms cuenta como ${factor.toFixed(2)} de un móvil`);
  return async (page, run) => (await crudas(page, run)).map((ms) => ms * factor);
}
// Lo que estorba el equipo solo puede sumar: si algo se pasa de su límite se mide otra vez, cinco como mucho, y de cada cosa vale la mejor. En el CI, con el
// panel bien, elegir «Todas» comparando se pasa una de cada siete veces. Cada intento empieza con la página recién abierta: la segunda vez en la misma, el
// navegador ya tiene el código compilado y tarda menos que en el móvil de quien acaba de entrar.
// A cambio, lo que se pase del límite por menos de un 20 % puede colarse alguna vez.
async function mejorDe(limites, medida) {
  const veces = [], mejor = () => limites.map((_, k) => Math.min(...veces.map((ms) => ms[k])));
  do veces.push(await medida(veces.length)); while (veces.length < 5 && mejor().some((ms, k) => ms >= limites[k]));
  return mejor();
}
module.exports = { medidor, suma, mejorDe };
