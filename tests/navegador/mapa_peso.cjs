// M8: el mapa va suave en un móvil corriente. Dedos de verdad, y tiempo de procesador del hilo principal (medida.cjs).
//   node tests/navegador/mapa_peso.cjs             arrastre y refresco
//   node tests/navegador/mapa_peso.cjs arrastre    solo el arrastre
// Con PANEL_STATIC=<otra copia> mide esa, para comparar.
"use strict";
const { bench } = require("./banco.cjs");
const { medidor, suma, mejorDe } = require("./medida.cjs");
const steam = (n) => "7656119" + String(n).padStart(10, "0");
let tareas;

// `known` jugadores conocidos (`online` dentro) y `groups` grupos con bandera. `n` cambia en cada refresco lo que cambia de verdad.
const estado = (known, online, groups) => ({ recorded, n }) => ({ ...recorded,
  players: Array.from({ length: known }, (_, i) => ({ ...recorded.players[0], uid: "u" + i, steam64: steam(i), name: "Jugador " + i, dayz_name: "Jugador " + i, steam_name: "Steam " + i,
    online: i < online, dead: false, group_id: i % 3 ? "g" + i % groups : null, group_name: i % 3 ? "Grupo " + i % groups : "", live_position: i < online ? [(i * 137 + n * 3) % 15000, (i * 911) % 15000, 100] : null })),
  groups: Array.from({ length: groups }, (_, i) => ({ ...recorded.groups[0], id: "g" + i, name: "Grupo " + i,
    members: Array.from({ length: 5 }, (_, k) => ({ steam64: steam(i + k * groups), name: "Jugador " + (i + k * groups), join_uptime_ms: 1, online: false })) })) });
const mapa = (known, online, groups) => ({ recorded, n }) => ({ ...recorded,
  players: Array.from({ length: known }, (_, i) => ({ uid: "u" + i, steam64: steam(i), name: "Jugador " + i, x: (i * 137 + (i < online ? n * 3 : 0)) % 15000, z: (i * 911) % 15000,
    event: "connected", age_seconds: 30 + (i < online ? 0 : n * 15), online: i < online, live: i < online, group_id: null })),
  flags: Array.from({ length: groups }, (_, i) => ({ group_id: "g" + i, name: "Grupo " + i, tier: 2, x: (i * 733) % 15000, z: (i * 379) % 15000, members: 5, online_members: 1 })) });

async function abrir(open, known, online, groups) {
  const p = await open({ width: 390, height: 844, touch: true, answers: { "GET /api/servers/nexo-1/state": estado(known, online, groups), "GET /api/servers/nexo-1/map": mapa(known, online, groups) } });
  await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
  await p.tab("map");
  await p.page.waitForSelector("#markers button", { state: "attached" });
  await p.page.evaluate(() => { document.querySelector("#map-stage").scrollIntoView({ block: "center" }); for (let i = 0; i < 2; i++) document.querySelector("#zoom-in").click(); });
  await p.page.waitForTimeout(400);
  tareas ??= await medidor(p.context);
  return p;
}

bench("PESO DEL MAPA", async ({ open, part }) => {
  // Fotogramas mientras un dedo arrastra desde el terreno, y cuánto se ha movido el mapa de verdad.
  await part("arrastre", async (check) => {
    const [ms] = await mejorDe([35], async () => {
      const p = await abrir(open, 220, 60, 80);
      const start = await p.page.evaluate(() => {
        // Chrome lleva el dedo al botón que tenga a unos 10 px: el hueco tiene que ser mayor.
        const box = document.querySelector("#map-stage").getBoundingClientRect(), around = [-16, -8, 0, 8, 16];
        for (let y = box.top + box.height * .75; y > box.top + box.height * .35; y -= 5) for (let x = box.right - 30; x > box.left + box.width * .45; x -= 5)
          if (around.every((dx) => around.every((dy) => { const node = document.elementFromPoint(x + dx, y + dy); return node?.closest("#map-stage") && !node.closest("button"); }))) return [x, y];
        return null;
      });
      if (!start) throw new Error("no hay un hueco sin marcadores donde apoyar el dedo");
      const spot = () => p.page.evaluate(() => { const list = [...document.querySelectorAll("#markers button")].filter((b) => b.checkVisibility()); return Object.fromEntries(list.map((b) => { const r = b.getBoundingClientRect(); return [b.dataset.marker, r.left]; })); });
      const before = await spot();
      await p.fingers("touchStart", [start]);
      const MOVES = 36, frame = () => p.page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
      const list = await tareas(p.page, async () => { for (let i = 1; i <= MOVES; i++) { await p.fingers("touchMove", [[start[0] - i * 4, start[1] - i * 2]]); await frame(); } });
      await p.fingers("touchEnd", []);
      await p.page.waitForTimeout(300);
      const after = await spot(), moved = Object.keys(before).filter((k) => k in after).map((k) => before[k] - after[k]).sort((a, b) => a - b), movido = Math.round(moved[Math.floor(moved.length / 2)] ?? 0);
      const ms = Math.round(suma(list) / MOVES);
      console.log(`arrastrar: ${ms} ms por imagen (máximo 35), ${movido} px`);
      check(movido > 100, `el dedo tenía que mover el mapa unos 144 px y lo ha movido ${movido}`);
      await p.close();
      return [ms];
    });
    check(ms < 35, `al arrastrar, cada imagen cuesta ${ms} ms de procesador en un móvil; máximo 35`);
  });

  // La tarea más larga que provoca un refresco con el mapa abierto.
  await part("refresco", async (check) => {
    const [ms] = await mejorDe([100], async () => {
      const p = await abrir(open, 600, 60, 80);
      const list = await tareas(p.page, async () => {
        for (let i = 0; i < 3; i++) {
          const n = p.count("GET /api/servers/nexo-1/map");
          await p.page.evaluate(() => document.querySelector("#refresh").click());
          await p.until(() => p.count("GET /api/servers/nexo-1/map") > n);
          await p.page.waitForTimeout(700);
        }
      });
      const ms = Math.round(Math.max(...list));
      console.log(`refrescar: ${ms} ms seguidos (máximo 100), ${Math.round(suma(list) / 3)} en total`);
      await p.close();
      return [ms];
    });
    check(ms < 100, `un refresco bloquea la página ${ms} ms seguidos en un móvil; máximo 100`);
  });
});
