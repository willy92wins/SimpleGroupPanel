"use strict";
const { bench } = require("./banco.cjs");

const player = "#markers .player";
const flag = "#markers .flag";
const plus = ([x, y], dx, dy) => [x + dx, y + dy];
const error = ([x, y], [a, b]) => Math.hypot(x - a, y - b);
const center = async (p, selector) => {
  const box = await p.page.locator(selector).first().boundingBox();
  if (!box) throw new Error("No se ve " + selector);
  return [box.x + box.width / 2, box.y + box.height / 2];
};
const frame = (p) => p.page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
const zoom = (p) => p.page.locator("#zoom-level").evaluate((node) => parseInt(node.value, 10));
const fit = async (p) => {
  await p.page.locator("#fit-map").evaluate((node) => node.click());
  await frame(p);
};
const dialog = (p) => p.page.locator("#detail[open]").count();
async function panel(open, width = 390, height = 844) {
  const p = await open({ width, height, touch: width <= 850 });
  await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
  await p.tab("map");
  await p.page.waitForSelector("#markers button");
  await p.page.locator("#map-stage").evaluate((node) => node.scrollIntoView({ block: "center" }));
  await frame(p);
  return p;
}

bench("MAPA", async ({ open, part }) => {
  await part("M5 · dedo", async (check) => {
    const p = await panel(open);
    const mid = await center(p, "#map-stage");
    const pan = async (from, dx, dy, label) => {
      const before = await center(p, player);
      await p.drag(from, plus(from, dx, dy));
      await frame(p);
      const after = await center(p, player);
      check(error(plus(before, dx, dy), after) <= 3, "desplazamiento incorrecto desde " + label);
      check(!await dialog(p), "se abrió una ficha al arrastrar desde " + label);
    };
    await pan(mid, 44, -30, "el terreno");
    await pan(await center(p, player), 51, 35, "un jugador");
    await fit(p);
    await pan(await center(p, flag), -42, 24, "una bandera");
    await fit(p);
    for (const [selector, kind] of [[player, "jugador"], [flag, "grupo"]]) {
      const a = await center(p, selector), name = (await p.page.locator(selector).first().getAttribute("aria-label")).split(" · ")[0];
      await p.drag(a, plus(a, 8, 0), 2);
      check(await p.until(() => dialog(p)), "no se abrió la ficha de " + kind);
      if (await dialog(p)) {
        const title = selector === player ? "Jugador en el mapa" : "Ficha de grupo";
        check(await p.page.locator("#detail-kind").innerText() === title && await p.page.locator("#player-menu").isVisible() === (selector === player), "se abrió el diálogo equivocado");
        check(await p.until(async () => (await p.page.locator("#detail").innerText()).includes(name)), "lo que se abre no es de " + name);
        await p.page.keyboard.press("Escape");
        await p.page.waitForSelector("#detail", { state: "hidden" });
      }
      check(error(a, await center(p, selector)) < 1, "un toque ha movido el mapa");
    }
    const withoutCard = "#markers .player:last-child";
    await p.page.touchscreen.tap(...await center(p, withoutCard));
    await frame(p);
    check(await p.page.locator("#map-tip").isVisible() && !await dialog(p), "el jugador sin ficha no muestra la etiqueta");
    for (const [what, start, end] of [["un dedo", [mid], [plus(mid, 30, -10)]], ["dos dedos", [plus(mid, -30, 0), plus(mid, 30, 0)], [plus(mid, -50, 0), plus(mid, 50, 0)]]]) {
      await p.fingers("touchStart", start);
      await p.fingers("touchMove", end);
      await p.fingers("touchCancel", []);
      await frame(p);
      check(await p.page.locator("#map-stage").evaluate((node) => getComputedStyle(node).cursor === "grab"), `cancelar un gesto de ${what} dejó un arrastre activo`);
      await pan(mid, 43, 36, `el terreno, tras cancelarse un gesto de ${what}`);
      await fit(p);
    }
    await p.close();
  });

  await part("M5 · pellizco", async (check) => {
    const p = await panel(open);
    const [x, y] = (await center(p, player)).map(Math.round);
    const a = [x - 44, y], b = [x + 44, y];
    const start = plus(a, -26, 19);
    const first = await center(p, player);
    // El banco renumera desde cero. Para levantar el primero y conservar el id del segundo usamos la misma sesión CDP.
    const cdp = await p.context.newCDPSession(p.page);
    const touch = (type, points) => cdp.send("Input.dispatchTouchEvent", {
      type, touchPoints: points.flatMap((pt, id) => pt ? [{ id, x: pt[0], y: pt[1] }] : []),
    });
    await touch("touchStart", [start]);
    await touch("touchMove", [a]);
    await frame(p);
    const anchor = await center(p, player);
    check(error(anchor, plus(first, 26, -19)) <= 3, "no llegó el arrastre inicial");
    await touch("touchStart", [a, b]);
    await frame(p);
    check(error(anchor, await center(p, player)) <= 1, "salto al apoyar el segundo dedo");
    // El desplazamiento inicial deja el jugador a una distancia conocida del punto medio.
    let max = 0;
    for (const [dx, dy, scale] of [[0, 0, 1.5], [12, -6, 2], [22, -21, 2], [32, -24, 1.25]]) {
      const pivot = [x + dx, y + dy];
      await touch("touchMove", [plus(pivot, -44 * scale, 0), plus(pivot, 44 * scale, 0)]);
      await frame(p);
      const expected = plus(pivot, (anchor[0] - x) * scale, (anchor[1] - y) * scale);
      max = Math.max(max, error(expected, await center(p, player)));
      check(Math.abs(await zoom(p) - scale * 100) <= 1, "escala incorrecta al pellizcar");
    }
    console.log("Error máximo del pellizco: " + max.toFixed(2) + " px");
    check(max <= 3, "el terreno se separó más de 3 px del punto medio");
    const last = await center(p, player);
    // Chromium levanta el identificador que recibe en touchEnd. El segundo conserva id 1.
    await touch("touchEnd", [[x - 23, y - 24]]);
    await frame(p);
    check(error(last, await center(p, player)) <= 1, "salto al retirar un dedo");
    await touch("touchMove", [null, [x + 120, y - 4]]);
    await touch("touchEnd", []);
    await frame(p);
    check(error(plus(last, 33, 20), await center(p, player)) <= 3 && await zoom(p) === 125, "el dedo restante no sigue el arrastre");
    check(!await dialog(p), "se abrió una ficha tras el pellizco");
    await p.close();
  });

  await part("M5 · ratón, teclado y capas", async (check) => {
    const p = await panel(open, 1440, 1000), { page } = p;
    const mouse = page.mouse, keys = page.keyboard;
    const stage = page.locator("#map-stage");
    const a = await center(p, player);
    await mouse.move(...a);
    await mouse.down();
    await mouse.move(...plus(a, 9, 0));
    await mouse.up();
    await frame(p);
    check(error(await center(p, player), plus(a, 9, 0)) <= 1 && !await dialog(p), "9 px desde un jugador deben arrastrar sin abrirlo");
    await fit(p);
    await mouse.move(...a);
    await mouse.down();
    await mouse.move(...plus(a, 8, 0));
    await mouse.up();
    check(await p.until(() => dialog(p)), "8 px deben conservar el clic");
    await keys.press("Escape");
    await mouse.move(0, 0);
    await stage.focus();
    for (const selector of [flag, player, "#markers .player:last-child"]) {
      await keys.press("Tab");
      check(await page.locator(selector).first().evaluate((node) => document.activeElement === node), "falta foco en " + selector);
      check(await page.locator("#map-tip").isVisible(), "sin etiqueta con el foco");
    }
    await keys.press("Escape");
    check(await page.locator("#map-tip").isHidden(), "Escape no cerró la etiqueta");
    await stage.focus();
    await keys.press("+");
    await frame(p);
    check(await zoom(p) === 150, "tecla +");
    const before = await center(p, player);
    for (const [key, dx, dy] of [["ArrowRight", -60, 0], ["ArrowUp", -60, 60], ["ArrowDown", -60, 0], ["ArrowLeft", 0, 0]]) {
      await keys.press(key);
      await frame(p);
      check(error(plus(before, dx, dy), await center(p, player)) < 1, "flecha " + key);
    }
    await keys.press("-");
    await frame(p);
    check(await zoom(p) === 100, "tecla −");
    await mouse.move(...a);
    await mouse.wheel(0, -100);
    check(await p.until(async () => await zoom(p) === 120) && error(await center(p, player), a) <= 1, "la rueda perdió el punto bajo el cursor");
    await mouse.wheel(0, 100);
    check(await p.until(async () => await zoom(p) === 100), "rueda hacia atrás");
    await stage.focus();
    for (let i = 0; i < 10; i++) await keys.press("+");
    await frame(p);
    check(await zoom(p) === 3200 && await page.locator("#zoom-in").isDisabled(), "límite superior");
    await keys.press("Home");
    await keys.press("-");
    await frame(p);
    check(await zoom(p) === 100 && await page.locator("#zoom-out").isDisabled() && error(a, await center(p, player)) < 1, "Inicio o límite inferior");
    for (const selector of ["[data-tier]", '[data-layer="flags"]']) {
      const input = page.locator("#map-layers " + selector).first();
      await input.uncheck();
      await frame(p);
      check(await page.locator(flag).isHidden() && await page.locator(player).first().isVisible(), "se ocultó la capa incorrecta");
      await input.check();
      await frame(p);
      check(await page.locator(flag).isVisible(), "no se recuperó la bandera");
    }
    await p.close();
  });

  await part("M5 · etiquetas y evento", async (check) => {
    const p = await panel(open, 1440, 1000), { page } = p;
    await page.locator("#event-list .event-locate").first().click();
    await page.waitForSelector("#event-pin .pin-dot");
    const mid = await center(p, "#map-stage");
    const verify = async (target) => {
      await frame(p);
      const pin = await center(p, ".pin-dot");
      const at = await center(p, player);
      check(error(pin, target) < 2 && error(at, pin) < 1, "el evento y su jugador se separaron de la posición esperada");
      const label = await page.locator(".pin-label").boundingBox();
      check(Math.min(Math.abs(label.x - pin[0] - 18), Math.abs(label.x + label.width - pin[0] + 18)) < 1 &&
        Math.abs(label.y - pin[1] + 34) < 1, "la etiqueta del evento se despegó del alfiler");
      await page.mouse.move(...at);
      await page.waitForSelector("#map-tip");
      const tip = await page.locator("#map-tip").boundingBox();
      check(Math.abs(tip.x - at[0] - 14) < 1 && Math.abs(tip.y + tip.height - at[1] + 8) < 1, "la etiqueta del jugador se despegó del marcador");
    };
    await verify(mid);
    await page.mouse.move(...plus(mid, -80, 80));
    await page.mouse.down();
    await page.mouse.move(...plus(mid, -140, 113), { steps: 6 });
    await page.mouse.up();
    await verify(plus(mid, -60, 33));
    await page.locator("#zoom-in").click();
    await verify(plus(mid, -90, 49.5));
    await page.locator("#fit-map").click();
    await frame(p);
    check(await zoom(p) === 100 && error(await center(p, ".pin-dot"), await center(p, player)) < 1, "Encuadrar todo desalineó el evento");
    await p.close();
  });

  await part("M5 · evento móvil", async (check) => {
    const p = await panel(open);
    await p.page.locator("#event-list .event-locate").first().tap();
    await p.page.waitForSelector("#event-pin .pin-dot");
    const box = await p.page.locator("#map-stage").boundingBox();
    const mid = await center(p, "#map-stage");
    await p.drag(plus(mid, 0, 60), plus(mid, 28, 77));
    // Chromium pierde un toque que llega a menos de 80 ms de levantar el dedo; una persona tarda más.
    await p.page.waitForTimeout(200);
    await p.page.locator("#zoom-in").tap();
    await frame(p);
    const pin = await center(p, ".pin-dot");
    const label = await p.page.locator(".pin-label").boundingBox();
    check(error(pin, plus(mid, 42, 25.5)) < 2 && error(pin, await center(p, player)) < 1, "el evento no siguió al gesto táctil");
    check(label.x >= box.x && label.x + label.width <= box.x + box.width && Math.abs(label.x + label.width - pin[0] + 18) < 1,
      "etiqueta de evento recortada o fuera de sitio");
    await p.shot("evento-390-oscuro");
    await p.close();
  });

  for (const [width, height] of [[360, 800], [390, 844], [430, 932], [844, 390], [1440, 1000]]) {
    await part("M6 · " + width, async (check) => {
      const p = await panel(open, width, height), { page } = p;
      await p.shot(`mapa-${width}x${height}-oscuro`);
      if (width === 390) {
        await page.locator('.theme-switch input[value="light"]').evaluate((node) => node.click());
        await frame(p);
        await p.shot("mapa-390x844-claro");
      }
      const box = await page.locator("#map-stage").boundingBox();
      if (width <= 850) {
        console.log(`${width}x${height} · mapa ${box.width}x${box.height.toFixed(1)} px (${(100 * box.height / height).toFixed(1)} %)`);
        check(box.height >= height * .60 && box.y >= 64 && box.y + box.height <= height - 60, "altura o espacio para las barras fijas");
        const compass = await page.locator(".compass").boundingBox();
        await page.locator("#map-layers [data-layer=flags]").evaluate((node) => node.click());
        await page.locator("#map-layers [data-layer=unknown]").evaluate((node) => node.click());
        await page.waitForSelector("#map-status");
        const status = await page.locator("#map-status").boundingBox();
        for (const id of ["#zoom-in", "#zoom-out"]) {
          const btn = await page.locator(id).boundingBox();
          check(btn.width >= 44 && btn.height >= 44 && btn.x >= box.x && btn.x + btn.width <= box.x + box.width &&
            btn.y > compass.y + compass.height && btn.y + btn.height <= box.y + box.height && btn.y > status.y + status.height, "posición o tamaño de " + id);
        }
        await page.locator("#zoom-in").tap();
        await frame(p);
        check(await zoom(p) === 150, "Acercar al tocar");
        await page.locator("#zoom-out").tap();
        await frame(p);
        check(await zoom(p) === 100, "Alejar al tocar");
        const before = await page.evaluate(() => window.scrollY);
        await p.drag([box.x / 2, height * .70], [box.x / 2, height * .32]);
        check(await p.until(async () => await page.evaluate(() => window.scrollY) > before + 50), "no se puede desplazar la página por el margen");
      } else {
        const btn = await page.locator("#zoom-in").boundingBox();
        check(btn.width === 32 && btn.y > box.y + box.height, "cambió la barra en escritorio");
      }
      await p.close();
    });
  }
});
