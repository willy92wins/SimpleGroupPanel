// El inventario leído de players.db: I1 de CONTRATOS.md.
"use strict";
const { bench, ANA } = require("./banco.cjs");
bench("INVENTARIO", async ({ open, part }) => {
  await part("I1", async (check) => {
    const p = await open({ clock: true });
    // La vista se monta sola, sin la ficha alrededor: la primera lectura falla y las demás contestan.
    await p.page.evaluate((steam) => {
      window.reads = 0;
      const node = document.createElement("div");
      node.id = "inventario";
      document.body.append(node);
      window.SGInventoryDb.mount(node, steam, async () => {
        if (++window.reads === 1) throw new Error("Sin red");
        return { steam64: steam, photo: { steam64: steam, schema: 2, status: "no_row", detail: "", roots: [], nodes: [], saved: {},
          catalog: { state: "ready", mods_source: "config", unreadable: [], unknown_classes: [] } } };
      });
    }, ANA);
    const box = p.page.locator("#inventario"), reads = () => p.page.evaluate(() => window.reads);
    check(await p.until(async () => (await box.textContent()).includes("No se pudo consultar el inventario.")), "no dice que ha fallado");
    await p.advance(31000);
    check(await p.until(async () => (await box.textContent()).includes("Sin inventario guardado")), "medio minuto después no lo ha vuelto a pedir");
    await p.advance(170000);
    check(await reads() === 2, "tras una lectura buena vuelve a leer antes de los tres minutos: " + await reads());
    await p.close();
  });
});
