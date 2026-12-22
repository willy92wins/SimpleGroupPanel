// El banco funciona: el panel abre, cada sección se ve y no hay errores de JavaScript. Con reloj congelado y sin él, en escritorio y en móvil.
"use strict";
const { bench, HANG } = require("./banco.cjs");
bench("HUMO", async ({ open, check }) => {
  for (const options of [{}, { clock: true }, { width: 390, height: 844, touch: true }]) {
    const p = await open(options);
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    for (const name of ["groups", "map", "events", "incidents", "bans", "audit", "players"]) await p.tab(name);
    check(p.count("GET /api/servers/nexo-1/state") >= 1, "no se pidió la foto del servidor");
    await p.close();
  }
  // La barra del móvil avisa de las incidencias abiertas; un cero no es un aviso.
  for (const open_critical of [0, 1]) {
    const p = await open({ width: 390, height: 844, touch: true, answers: { "GET /api/servers/nexo-1/state": ({ recorded: r }) => ({ ...r, incidents: { ...r.incidents, open_critical, open_warning: 0 } }) } });
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    await p.page.waitForTimeout(150);
    const seen = await p.page.locator('#mobile-nav [data-view="incidents"] .count').isVisible();
    check(seen === !!open_critical, `móvil con ${open_critical} incidencias: el aviso de la barra ${seen ? "se ve" : "no se ve"}`);
    await p.close();
  }
  const slow = await open({ clock: true, answers: { "GET /api/servers/nexo-1/state": ({ n }) => n === 2 ? HANG : undefined } });
  await slow.page.waitForSelector("#players-body .row-link", { state: "attached" });
  const before = slow.count("GET /api/servers/nexo-1/state");
  await slow.page.clock.runFor(16000);
  await slow.until(() => slow.count("GET /api/servers/nexo-1/state") > before);
  check(slow.count("GET /api/servers/nexo-1/state") === before + 1, "el reloj congelado no adelanta el sondeo");
});
