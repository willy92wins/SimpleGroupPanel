// Chatty, la sección de Twitch: T1 a T4 de CONTRATOS.md.
"use strict";
const { bench, DOWN, ANA } = require("./banco.cjs");
const api = (name) => "GET /api/chatty/" + name, device = "POST /api/chatty/accounts/device";
const account = { id: 7, login: "nexo_bot", display_name: "Nexo Bot", status: "ok", scopes: [], channel_ids: [1], validated_at: 1797890200 };
const answers = {
  [api("channels")]: { enabled: true, capabilities: { accounts: true }, channels: [{ id: 1, login: "nexo", display_name: "Nexo", status: {
    mode: "helix", live: true, present: 2, viewer_count: 7, last_event_at: 1797890200,
  } }] },
  [api("accounts")]: { accounts: [account], capabilities: { accounts: true } },
  [api("present")]: { total: 1, viewers: [{ login: "ana", channel_id: 1, since: 1797890100, last_seen: 1797890200 }] },
  [api("matches")]: { matches: [{ id: 1, incident_id: 11, server_id: "nexo-1", player_name: "Dev", steam64: ANA, viewer_login: "ana", channel: "nexo",
    name_source: "dayz", last_at: 1797890200 }] },
  [api("events")]: { events: [{ at: 1797890200, kind: "message", channel: { login: "nexo" }, user: { login: "ana" }, text: "Hola a todos" }], matched: 1 },
};
const text = (p, selector) => p.page.locator(selector).textContent();
const shows = (p, selector, words) => p.until(async () => (await text(p, selector)).includes(words));

bench("CHATTY", async ({ open, part }) => {
  async function panel(more = {}) {
    const p = await open({ clock: true, answers: { ...answers, ...more } });
    await p.tab("chatty");
    return p;
  }

  await part("T1 · con la lista ya leída", async (check) => {
    let down = false;
    const p = await panel({ [api("accounts")]: () => down ? DOWN : answers[api("accounts")] });
    check(await shows(p, "#chatty-accounts-body", "Nexo Bot"), "no enseña la cuenta");
    down = true;
    await p.advance(16000);
    check(await shows(p, "#chatty-status", "No se pudieron leer las cuentas de Twitch."), "no avisa de que no ha podido leer las cuentas");
    check((await text(p, "#chatty-accounts-body")).includes("Nexo Bot"), "un fallo quita de la vista las cuentas que ya había leído");
    down = false;
    await p.advance(16000);
    check(await p.until(() => p.page.locator("#chatty-status").isHidden()), "el aviso se queda cuando ya las lee");
    await p.close();
  });

  await part("T1 · sin haberla leído nunca", async (check) => {
    const p = await panel({ [api("accounts")]: () => DOWN });
    check(await shows(p, "#chatty-accounts-body", "No se pudieron leer las cuentas."), "no dice que no ha podido leerlas");
    check(!(await text(p, "#chatty-accounts-body")).includes("Ninguna cuenta conectada"), "dice que no hay ninguna cuenta sin saberlo");
    await p.close();
  });

  await part("T2", async (check) => {
    const p = await panel();
    check(await shows(p, "#chatty-present-body", "ana"), "no enseña quién está en el chat");
    const names = ["channels", "accounts", "present", "matches"].map(api), before = names.map((name) => p.count(name));
    await p.advance(60000);
    names.forEach((name, i) => {
      const asked = p.count(name) - before[i];
      check(asked >= 3 && asked <= 5, `en un minuto pide ${asked} veces ${name}`);
    });
    await p.close();
  });

  for (const [where, leave] of [
    ["en otra sección", (p) => p.tab("players")],
    ["con el panel escondido", (p) => p.page.evaluate(() => {
      Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
      document.dispatchEvent(new Event("visibilitychange"));
    })],
  ]) await part("T3 · " + where, async (check) => {
    let authorised = false;
    const p = await panel({
      [device]: { flow_id: "abc", user_code: "WXYZ", verification_uri: "https://www.twitch.tv/activate", expires_in: 600, interval: 5 },
      [device + "/abc"]: () => ({ status: authorised ? "ok" : "pending" }),
    });
    check(await shows(p, "#chatty-accounts-body", "Nexo Bot"), "no enseña las cuentas");
    await p.page.click("#chatty-connect");
    check(await shows(p, "#chatty-device-code", "WXYZ"), "no enseña el código de Twitch");
    await leave(p);
    authorised = true;
    await p.advance(12000);
    check(p.count(device + "/abc") > 0 && await shows(p, "#chatty-device-status", "Cuenta conectada."), "no sigue comprobando la autorización");
    const reads = () => p.calls.filter((c) => c.method === "GET" && c.path.startsWith("/api/chatty/")).length, before = reads();
    await p.advance(60000);
    check(reads() === before, `acabada la autorización sigue pidiendo lo de Chatty: ${reads() - before} veces en un minuto`);
    await p.close();
  });

  await part("T4", async (check) => {
    const p = await panel({ [api("events")]: ({ n }) => n === 1 ? DOWN : answers[api("events")] });
    check(await p.until(() => p.page.locator("#chatty-feed-error").isVisible()), "no dice que ha fallado");
    await p.advance(16000);
    check(await shows(p, "#chatty-feed-body", "Hola a todos"), "no lo vuelve a pedir sin tocar nada");
    check(await p.page.locator("#chatty-feed-error").isHidden(), "el error se queda");
    await p.advance(30000);
    check(p.count(api("events")) === 2, "con la página ya leída la vuelve a pedir");
    await p.close();
  });
});
