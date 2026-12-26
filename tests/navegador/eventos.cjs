// Prueba de navegador de la parte 19 de CONTRATOS.md: la búsqueda de Eventos (E1 y E2).
"use strict";
const { bench, ANA } = require("./banco.cjs");
const EVENTS = "GET /api/servers/nexo-1/server-events", XSS = '<img src=x onerror="window.__xss=1">';

bench("EVENTOS (E1 y E2)", async ({ open, part }) => {
  // Cada caso: lo que se escribe, el jugador y la descripción que devuelve el central, y lo que debería ir marcado en cada uno.
  async function look(check, cases) {
    const answer = ({ url }) => {
      const found = cases.find(([typed]) => typed === url.searchParams.get("q"));
      const events = found ? [{ t: 1797930000, kind: "killed", category: "death", steam64: ANA, uid: "", name: found[1], pos: null, text: found[2], raw: "x", cursor: "1:1" }] : [];
      return { events, categories: {}, matched: events.length, next_before: null };
    };
    const p = await open({ answers: { [EVENTS]: answer } }), { page } = p;
    await p.tab("events");
    for (const [typed, name, text, inName, inText] of cases) {
      const row = () => page.evaluate(() => [".event-actor", '[data-label="Descripción"]'].map((selector) => {
        const cell = document.querySelector("#events-body " + selector), plain = (node) => node.textContent.normalize("NFC").trim();
        return cell && { text: plain(cell), marks: [...cell.querySelectorAll("mark")].map(plain) };
      }));
      await page.fill("#events-search", typed);
      if (!check(await p.until(async () => (await row())[0]?.text === name.normalize("NFC")), `buscando «${typed}» no sale «${name}» tal cual; sale «${(await row())[0]?.text}»`)) continue;
      const [who, what] = await row();
      check(what.text === text, `buscando «${typed}», la descripción dice «${what.text}» y debería decir «${text}»`);
      check(who.marks.join("|") === inName.join("|"), `buscando «${typed}» en «${name}» debería marcar «${inName}» y marca «${who.marks}»`);
      check(what.marks.join("|") === inText.join("|"), `buscando «${typed}» en «${text}» debería marcar «${inText}» y marca «${what.marks}»`);
    }
    check(await page.locator("#events-body img").count() === 0 && !await page.evaluate(() => window.__xss), "un nombre con HTML no debería salir como HTML");
    await p.close();
  }

  await part("E1. Marca lo encontrado aunque lleve otras mayúsculas o tildes", (check) => look(check, [
    ["capitan", "CAPITÁN Trueno", "murió a manos de Capitán Ajax", ["CAPITÁN"], ["Capitán"]],
    ["ÑETE", "ñete 2", "se conectó", ["ñete"], []],
    ["иван", "ИВАН", "colocó Fence Kit", ["ИВАН"], []],
    ["conecto", "Berto", "se conectó", [], ["conectó"]],
    ["zoe", "Zoe\u0308_92", "se conectó y habló con Zoé", ["Zoë"], ["Zoé"]],
  ]));

  await part("E2. Los signos se buscan tal cual y los textos ajenos salen como texto", (check) => look(check, [
    ["(2)", "Survivor (2)", "golpeado por Survivor (2)", ["(2)"], ["(2)"]],
    [".*", "a.*b", "colocó Fence Kit", [".*"], []],
    ["[\\", "[\\o/]", "se conectó", ["[\\"], []],
    ["<img", XSS, "se conectó", ["<img"], []],
    ["src", "Berto", XSS, [], ["src"]],
  ]));
});
