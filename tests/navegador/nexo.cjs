// La red social: N1 de CONTRATOS.md.
"use strict";
const { bench, ANA } = require("./banco.cjs");
bench("NEXO", async ({ open, check, part, recorded }) => {
  const me = (more) => ({ ...recorded["GET /api/social/me"].body, steam64: ANA, handle: "ana", display_name: "Ana", can_act_as_official: false, ...more });
  const post = { id: 1, created_at: 1797890200, author: { display_name: "Ana", handle: "ana", steam64: ANA }, body: "¿Alguien cerca de la costa?", like_count: 0, media: [], can_moderate: false, can_delete: true };
  const reason = "Tu cuenta está silenciada hasta 2026-12-26T10:00:00Z";
  for (const [who, account] of [["una cuenta silenciada", { can_participate: false, participate_reason: reason }], ["una cuenta que puede publicar", { can_participate: true, participate_reason: "" }]]) {
    await part("N1 · " + who, async (check) => {
      const p = await open({ answers: { "GET /api/social/me": me(account), "GET /api/social/feed": { posts: [post], next_cursor: null } } });
      await p.tab("social");
      await p.page.locator(".social-post .social-menu summary").click();
      const edit = p.page.locator(".social-post [data-action=edit]"), can = account.can_participate;
      await edit.waitFor();
      check(await edit.isEnabled() === can, can ? "no puede editar lo suyo" : "puede editar lo que ya había publicado");
      check((await edit.getAttribute("title") || "").startsWith("Tu cuenta está silenciada hasta") === !can, "el botón no dice por qué está apagado");
      check(await p.page.locator(".social-post [data-action=delete]").isEnabled(), "no puede borrar lo suyo");
      await p.close();
    });
  }
});
