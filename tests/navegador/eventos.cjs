// Prueba de navegador de la parte 19 de CONTRATOS.md: buscar en Eventos, también por zona (E1 a E6).
"use strict";
const { bench, ANA, HANG } = require("./banco.cjs");
const EVENTS = "GET /api/servers/nexo-1/server-events", XSS = '<img src=x onerror="window.__xss=1">';

// Un central de mentira con `total` eventos, uno cada 10 m hacia el este desde 1234, 5678. Uno de cada cinco, sin posición. Filtra la zona como el de verdad.
function central(total) {
  const list = Array.from({ length: total }, (_, i) => ({ t: 1797930000 - i * 60, kind: "hit", category: i % 2 ? "item" : "hit", steam64: ANA, uid: "", name: "Ana",
    pos: i % 5 === 4 ? null : [1234 + i * 10, 5678], text: "evento " + i, raw: "r" + i, cursor: "1:" + i }));
  return ({ url }) => {
    const get = (name) => url.searchParams.get(name), limit = Number(get("limit")), from = Number(get("before") || 0);
    const found = list.filter(({ t, pos }) => (!get("since") || t >= Number(get("since"))) && (!get("until") || t <= Number(get("until"))) &&
      (get("x") === null || pos && Math.hypot(pos[0] - get("x"), pos[1] - get("z")) <= Number(get("radius"))));
    const more = limit > 0 && from + limit < found.length;
    return { events: found.slice(from, from + limit), categories: { hit: total }, matched: more && get("count") === "0" ? null : found.length,
      next_before: more ? String(from + limit) : null };
  };
}
// Lo que ha pedido la sección; la lista del mapa pide 5.000 a la misma ruta.
const asked = (p) => p.calls.filter((c) => c.path.endsWith("/server-events")).map((c) => new URLSearchParams(c.search)).filter((q) => q.get("limit") !== "5000");
const zone = (q) => ["x", "z", "radius"].map((name) => q?.get(name) ?? "—").join(" ");
const last = (p) => zone(asked(p).at(-1));
const total = async (p) => (await p.page.locator("#events-total").innerText()).trim();
const rows = (p) => p.page.locator("#events-body tr:not(.event-day)").count();
async function put(p, id, value, key = "Enter") { await p.page.fill(id, value); await p.page.press(id, key); }

bench("EVENTOS (E1 a E6)", async ({ open, part }) => {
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
    ["CONECTÓ", "Berto", "se conectó", [], ["conectó"]],
    ["zoe", "Zoe\u0308_92", "se conectó y habló con Zoé", ["Zoë"], ["Zoé"]],
  ]));

  await part("E2. Los signos se buscan tal cual y los textos ajenos salen como texto", (check) => look(check, [
    ["(2)", "Survivor (2)", "golpeado por Survivor (2)", ["(2)"], ["(2)"]],
    [".*", "a.*b", "colocó Fence Kit", [".*"], []],
    ["[\\", "[\\o/]", "se conectó", ["[\\"], []],
    ["<img", XSS, "se conectó", ["<img"], []],
    ["src", "Berto", XSS, [], ["src"]],
  ]));

  await part("E3. Coordenadas y radio, escritos como en el mapa", async (check) => {
    const p = await open({ clock: true, now: "2026-12-22T10:00:00Z", answers: { [EVENTS]: central(400) } }), { page } = p;
    await p.tab("events");
    check(await p.until(async () => await rows(p) === 100), `al entrar hay ${await rows(p)} eventos y deberían ser 100`);
    check(last(p) === "— — —", `sin zona se ha pedido «${last(p)}»`);
    check(await page.inputValue("#events-radius") === "200", `el radio de entrada es «${await page.inputValue("#events-radius")}» y debería ser 200`);
    const enter = async (...field) => { await put(p, ...field); await p.advance(400, 100); };
    for (const [typed, want] of [["1234, 5678", "1234 5678 200"], ["X 1300 · Z 5678", "1300 5678 200"], ["1290 / 5678", "1290 5678 200"], ["<1234.5, 5678.1, 300.2>", "1234.5 5678.1 200"]]) {
      await enter("#events-near", typed);
      check(await p.until(() => last(p) === want, 4000), `con «${typed}» se pide «${last(p)}» y debería ser «${want}» (x, z y radio)`);
    }
    await enter("#events-near", "1234, 5678"); await enter("#events-radius", "50", "Tab");
    check(await p.until(async () => await total(p) === "5 eventos a menos de 50 m de 1234, 5678", 4000), `dice «${await total(p)}» y debería decir «5 eventos a menos de 50 m de 1234, 5678»`);
    check(await rows(p) === 5, `en la lista hay ${await rows(p)} eventos y deberían ser 5`);
    await enter("#events-radius", "5");
    check(await p.until(async () => await total(p) === "1 evento a menos de 5 m de 1234, 5678", 4000), `dice «${await total(p)}» y debería decir «1 evento a menos de 5 m de 1234, 5678»`);
    // Al escribir, sin confirmar. A medias, la lista sigue como estaba; al borrarlo, vuelve entera.
    const typing = async (id, value, ms = 700) => { await page.fill(id, value); await p.advance(ms, 100); };
    await typing("#events-near", "1300, 5678"); await typing("#events-radius", "30.5");
    check(last(p) === "1300 5678 30.5" && await total(p) === "4 eventos a menos de 30,5 m de 1300, 5678", `al escribir, sin confirmar, se pide «${last(p)}» y dice «${await total(p)}»`);
    const before = asked(p).length;
    await typing("#events-near", "1300,"); await typing("#events-near", "cerca");
    check(asked(p).length === before && await rows(p) === 4 && /^4 eventos/.test(await total(p)), `a medio escribir, la lista debería seguir igual; dice «${await total(p)}»`);
    await typing("#events-near", "");
    check(await p.until(async () => await rows(p) === 100, 4000) && last(p) === "— — —", `al borrar las coordenadas debería salir todo otra vez; dice «${await total(p)}»`);
    check(await page.locator("#events-clear").isDisabled(), "al borrar las coordenadas, «Limpiar filtros» debería quedar desactivado");
    await typing("#events-near", "90000, 90000");
    const nothing = await page.locator("#events-body").innerText();
    check(/posición/.test(nothing), `sin nada en la zona, la tabla dice «${nothing}» y debería recordar que los que no llevan posición no salen`);
    // Con lo demás, al contar, al cargar más y en el sondeo.
    await enter("#events-near", "1234, 5678"); await enter("#events-radius", "3000"); await page.fill("#events-search", "evento"); await p.advance(400, 100);
    check(await p.until(async () => /^241 eventos a menos de 3\.?000 m de 1234, 5678$/.test(await total(p)), 4000), `con 241 en la zona dice «${await total(p)}»`);
    await page.click("#events-more"); await p.until(async () => await rows(p) === 200, 4000); await p.advance(17000);
    const wide = asked(p).filter((q) => q.get("q") === "evento"), kinds = { página: (q) => q.get("count") === "0" && !q.has("before"),
      total: (q) => q.get("limit") === "0", "cargar más": (q) => q.has("before"), sondeo: (q) => q.get("limit") === "500" };
    for (const [kind, is] of Object.entries(kinds)) {
      const found = wide.filter(is).map(zone);
      check(found.length && found.every((z) => z === "1234 5678 3000"), `${kind}: con zona y texto se ha pedido «${found.join(" | ") || "nada"}»`);
    }
    await p.close();
  });

  await part("E3 · mientras cuenta", async (check) => {
    const all = central(400), p = await open({ answers: { [EVENTS]: (call) => call.url.searchParams.get("limit") === "0" ? HANG : all(call) } });
    await p.tab("events");
    await put(p, "#events-near", "1234, 5678"); await put(p, "#events-radius", "2000");
    const want = /^Contando eventos a menos de 2\.?000 m de 1234, 5678…$/;
    check(await p.until(async () => want.test(await total(p)), 4000), `mientras cuenta dice «${await total(p)}»`);
    await p.close();
  });

  await part("E4. «Solo cerca de aquí» en cada fila con posición", async (check) => {
    const p = await open({ answers: { [EVENTS]: central(20) } }), { page } = p;
    const near = (text) => page.locator("#events-body tr", { has: page.getByText(text, { exact: true }) }).locator(".event-near");
    await p.tab("events");
    await p.until(async () => await rows(p) === 20);
    const buttons = await page.locator("#events-body .event-near").count();
    check(buttons === 16, `hay ${buttons} botones y deberían ser 16: uno por evento con posición`);
    const name = await near("evento 3").evaluate((b) => b.getAttribute("aria-label") || b.title || b.textContent);
    check(name.startsWith("Solo cerca de aquí"), `el botón se llama «${name}»`);
    await put(p, "#events-radius", "25");
    check(await p.until(async () => await rows(p) === 20, 4000) && last(p) === "— — —", "el radio solo, sin coordenadas, no debería filtrar");
    const steps = await page.evaluate(() => history.length);
    await near("evento 3").click();
    const four = "4 eventos a menos de 25 m de 1264, 5678";
    check(await p.until(async () => await total(p) === four, 4000), `desde la fila de 1264, 5678 y con 25 m dice «${await total(p)}» y debería decir «${four}»`);
    check(await page.inputValue("#events-near") === "1264, 5678", `en el campo queda «${await page.inputValue("#events-near")}» y debería quedar «1264, 5678»`);
    check(await page.evaluate(() => document.activeElement?.matches("#tab-events .table-wrap")), "el foco debería quedar en la lista");
    await near("evento 1").click();
    check(await p.until(() => last(p) === "1244 5678 25", 4000), `con una zona puesta, el botón de otra fila pide «${last(p)}» y debería pedir «1244 5678 25»`);
    check(await page.evaluate(() => history.length) === steps, "filtrar por zona no es un paso de «Volver»");
    // Con el cursor todavía en el radio: recién escrito, vacío y negativo. El clic no se pierde, y el que no vale vuelve a 200.
    for (const [radius, row, want] of [["15", 2, "1254 5678 15"], ["", 3, "1264 5678 200"], ["-3", 1, "1244 5678 200"]]) {
      await page.fill("#events-radius", radius);
      if (radius === "15") await p.until(() => last(p) === "1244 5678 15", 4000);
      await p.until(async () => /^\d/.test(await total(p)));
      await near("evento " + row).click();
      check(await p.until(() => last(p) === want, 4000), `con «${radius}» en el radio, el botón de otra fila pide «${last(p)}» y debería pedir «${want}»`);
      await p.until(async () => /^\d/.test(await total(p)));
    }
    await p.close();
  });

  await part("E5. Lo que no vale no se pide", async (check) => {
    const p = await open({ answers: { [EVENTS]: central(20) } }), { page } = p;
    await p.tab("events");
    await p.until(async () => await rows(p) === 20);
    const bad = async (id, value, tell) => {
      const before = asked(p).length;
      await put(p, id, value);
      check(await p.until(async () => await total(p) === "Revisa los filtros", 3000), `con «${value}» en ${id} dice «${await total(p)}» y debería decir «Revisa los filtros»`);
      const body = await page.locator("#events-body").innerText();
      check(tell.test(body), `con «${value}» en ${id} la tabla dice «${body.trim()}»: no explica qué escribir`);
      check(asked(p).length === before, `con «${value}» en ${id} se ha pedido «${last(p)}»`);
    };
    for (const value of ["cerca", "1234", "1, 2, 3, 4", "12a, 5678"]) await bad("#events-near", value, /1234, 5678/);
    await put(p, "#events-near", "1234, 5678");
    check(await p.until(async () => await rows(p) === 16, 4000), `al corregirlo hay ${await rows(p)} eventos y deberían ser 16`);
    for (const value of ["0", "-5", ""]) await bad("#events-radius", value, /radio/i);
    await put(p, "#events-near", "");
    check(await p.until(async () => await rows(p) === 20, 4000) && last(p) === "— — —", `sin coordenadas, un radio vacío no debería filtrar ni dar error: dice «${await total(p)}»`);
    // Con una fecha a medio poner, el buscador no se queda callado.
    await page.focus("#events-since"); await page.keyboard.type("12");
    await page.fill("#events-search", "evento 1");
    check(await p.until(async () => await total(p) === "Revisa los filtros", 3000), `al buscar con una fecha a medias dice «${await total(p)}» y debería decir «Revisa los filtros»`);
    await p.close();
  });

  await part("E6. Cuenta como un filtro, se limpia y va en el enlace", async (check) => {
    const p = await open({ answers: { [EVENTS]: central(20) } }), { page } = p;
    const summary = async () => (await page.locator("#events-filters summary").innerText()).trim();
    const fields = async ({ page }) => [await page.inputValue("#events-near"), await page.inputValue("#events-radius")].join(" | ");
    await p.tab("events");
    await p.until(async () => await rows(p) === 20);
    check(await page.locator("#events-clear").isDisabled(), "sin nada puesto, «Limpiar filtros» debería estar desactivado");
    check(await summary() === "Filtros", `sin nada puesto, el rótulo dice «${await summary()}» y debería decir «Filtros»`);
    await put(p, "#events-near", "1234, 5678"); await put(p, "#events-radius", "40.5");
    await p.until(() => last(p) === "1234 5678 40.5", 4000);
    check(await summary() === "Filtros · 1 activo", `con la zona puesta el rótulo dice «${await summary()}» y debería decir «Filtros · 1 activo»`);
    const link = await page.evaluate(() => location.hash);
    await page.click("#events-clear");
    check(await p.until(async () => await rows(p) === 20, 4000) && last(p) === "— — —", "«Limpiar filtros» no quita la zona");
    check(await fields(p) === " | 200", `al limpiar, los campos quedan en «${await fields(p)}» y deberían quedar vacío y 200`);
    check(await page.locator("#events-clear").isDisabled(), "después de limpiar, «Limpiar filtros» debería quedar desactivado");
    await p.close();
    // El enlace tal cual, con decimales y con un dato que no vale o que falta.
    const good = [[link, "1234, 5678 | 40.5", "1234 5678 40.5"], [link.replace("x=1234", "x=1234.5"), "1234.5, 5678 | 40.5", "1234.5 5678 40.5"]];
    const bad = [["x=1234", "x=abc"], ["x=1234", "x=1234,5678"], ["radius=40.5", "radius=-1"], ["&radius=40.5", ""]].map(([part, other]) => [link.replace(part, other) + "&q=evento", " | 200", "— — —"]);
    // Con tres decimales, el campo lo volvería a leer como doce mil: se redondea.
    good.push([link.replace("x=1234", "x=12.345"), "12.3, 5678 | 40.5", "12.3 5678 40.5", link.replace("x=1234", "x=12.3")]);
    for (const [hash, text, want, stays = hash] of [...good, ...bad]) {
      const other = await open({ hash, answers: { [EVENTS]: central(20) } });
      await other.until(async () => /^\d/.test(await total(other)));
      const now = await other.page.evaluate(() => location.hash), kept = want === "— — —" ? hash.replace(/&(x|z|radius)=[^&]*/g, "") : stays;
      check(await fields(other) === text, `el enlace «${hash}» deja los campos en «${await fields(other)}» y debería dejarlos en «${text}»`);
      check(last(other) === want, `el enlace «${hash}» pide «${last(other)}» y debería pedir «${want}»`);
      if (hash.includes("q=evento")) check(asked(other).at(-1).get("q") === "evento", "un dato malo de la zona no debería quitar los demás filtros del enlace");
      check(now === kept, `al abrir «${hash}» la dirección queda en «${now}» y debería quedar en «${kept}»`);
      await other.close();
    }
  });

  for (const width of [360, 390, 430]) await part(`E4 · móvil a ${width} px`, async (check) => {
    const p = await open({ width, height: 800, touch: true, answers: { [EVENTS]: central(20) } }), { page } = p;
    await p.tab("events");
    await p.until(async () => await rows(p) === 20);
    const button = page.locator("#events-body .event-near").nth(2);
    await button.scrollIntoViewIfNeeded();
    // Cabe si no trae barra horizontal, no se sale por los lados y no recorta su texto.
    const fits = (locator) => locator.evaluate((n) => {
      const box = n.getBoundingClientRect(), cut = n.clientWidth && n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).overflow !== "visible";
      const bars = [document.documentElement, document.querySelector("#tab-events .table-wrap")].some((m) => m.scrollWidth > m.clientWidth);
      return !cut && !bars && box.left >= 0 && box.right <= innerWidth;
    });
    const spot = button.locator("xpath=ancestor::tr").locator(".event-point"), size = await button.boundingBox();
    check(await fits(button), "el botón no cabe en la pantalla");
    check(size.width >= 40 && size.height >= 40, `el botón mide ${size.width} × ${size.height} px y debería ser de 40 × 40 o más`);
    check(await fits(spot) && (await spot.innerText()).trim() === "1254, 5678", `la posición no cabe: «${await spot.innerText()}»`);
    await button.tap();
    check(await p.until(async () => (await total(p)).endsWith("eventos a menos de 200 m de 1254, 5678"), 4000), `dice «${await total(p)}»`);
    check(await fits(page.locator("#events-total")), "el rótulo de la lista no cabe en la pantalla");
    check(!await page.evaluate(() => document.activeElement?.matches("input")), "al pulsar el botón no debería abrirse el teclado");
    await page.locator("#events-filters summary").tap();
    const lefts = await page.locator("#events-query .field input").evaluateAll((all) => all.map((n) => Math.round(n.getBoundingClientRect().left)));
    check(lefts.length === 4 && new Set(lefts).size === 1, `los campos empiezan a ${lefts.join(", ")} px y deberían quedar alineados`);
    await p.close();
  });
});
