// El logo de escritorio es un enlace al inicio: no parece un enlace, se llega con el teclado, al pulsarlo abre el inicio y en el móvil no sale.
"use strict";
const { bench } = require("./banco.cjs");
bench("LOGO", async ({ open, check, part }) => {
  await part("L1", async () => {
    for (const [width, height, touch, size] of [[1440, 900, false, [230, 56]], [1000, 900, false, [212, 56]], [932, 430, true, [212, 50]]]) {
      const p = await open({ width, height, touch });
      await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
      for (const colorScheme of ["dark", "light"]) {
        await p.page.emulateMedia({ colorScheme });
        const look = await p.page.evaluate(() => {
          const logo = document.querySelector(".brand"), css = (n) => getComputedStyle(n), box = logo.getBoundingClientRect();
          return { lines: [logo, ...logo.querySelectorAll("strong, small")].map((n) => css(n).textDecorationLine).join(), color: [css(logo).color, css(logo.querySelector("strong")).color, css(document.querySelector(".rail")).color],
            size: [box.width, box.height], inside: [...logo.children].every((n) => { const r = n.getBoundingClientRect(); return r.width > 0 && r.left >= box.left && r.right <= box.right && r.top >= box.top && r.bottom <= box.bottom; }) };
        });
        const where = `a ${width} px, tema ${colorScheme}: `;
        check(look.lines === "none,none,none", where + "el logo sale subrayado (" + look.lines + ")");
        check(new Set(look.color).size === 1, where + "el logo no lleva el color de la barra lateral: " + look.color.join(" / "));
        check(look.inside && look.size.every((v, i) => Math.abs(v - size[i]) <= 1), where + `el logo mide ${look.size.join(" × ")} px y tenía que medir ${size.join(" × ")}, con todo dentro`);
      }
      await p.close();
    }
  });
  await part("L2", async () => {
    const p = await open({ width: 1440, height: 900 });
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    const logo = p.page.getByRole("link", { name: "NEXO · Inicio" });
    check(await logo.count() === 1 && await logo.isVisible(), "el enlace del logo no se encuentra por su nombre");
    // Con el teclado: justo después de «Saltar al contenido», y con el recuadro a la vista.
    await p.page.keyboard.press("Tab"); await p.page.keyboard.press("Tab");
    const ring = await p.page.evaluate(() => { const n = document.activeElement, s = getComputedStyle(n); return { logo: n.matches(".brand"), ring: s.outlineStyle + " " + s.outlineWidth + " " + s.outlineColor + " " + s.outlineOffset, inside: parseFloat(s.outlineOffset) <= -parseFloat(s.outlineWidth) }; });
    check(ring.logo, "el segundo tabulador no llega al logo");
    check(!/^none|^\S+ 0px/.test(ring.ring), "el logo no enseña el recuadro del teclado: " + ring.ring);
    check(ring.inside, "el recuadro del logo se sale de la pantalla: toca tres bordes y tiene que ir por dentro (" + ring.ring + ")");
    await p.shot("logo-teclado");
    await p.tab("groups");
    const loads = p.count("GET /api/servers/nexo-1/state");
    await Promise.all([p.page.waitForEvent("load"), logo.click()]);
    await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
    check(await p.page.evaluate(() => location.pathname) === "/" && p.count("GET /api/servers/nexo-1/state") > loads, "el logo no vuelve a abrir el panel");
    await p.close();
  });
  await part("L3", async () => {
    // Las reglas de tamaño de los enlaces lo destaparon una vez, debajo del selector de servidor.
    for (const [width, height] of [[360, 740], [390, 844], [844, 390], [768, 1024]]) {
      const p = await open({ width, height, touch: true });
      await p.page.waitForSelector("#players-body .row-link", { state: "attached" });
      check(!await p.page.locator(".brand").isVisible(), `a ${width} px el logo tiene que estar oculto`);
      await p.close();
    }
  });
});
