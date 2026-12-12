import { api, store } from "../api.js";
import { h, icon, clear, seg, illustration, fmtBytes, ago, toast } from "../ui.js";

const expired = url => { try { const e = Number(new URL(api.url(url)).searchParams.get("e")); return e > 0 && e <= Date.now() / 1000 + 5; } catch { return false; } };
function destination(j, apps) {
  if (j.app === "cinema") return [`#/cinema${j.params?.project ? `/${encodeURIComponent(j.params.project)}` : ""}`, false];
  if (j.app === "dag") return ["#/flows", false];
  if (j.app?.startsWith("install-")) return ["#/library", false];
  if (j.app === "chroma-track") return ["#/apps/chroma", false];
  return apps.some(a => a.id === j.app) ? [`#/apps/${encodeURIComponent(j.app)}`, true] : null;
}

export async function historyView(navigate) {
  const root = h("div", { class: "view" });
  const [jobs, apps] = await Promise.all([api.get("/jobs?limit=200"), store.loadApps()]);
  let disposed = false, closeActive = null;
  async function fresh(r, j, force = false) {
    if (!force && !expired(r.url)) return r;
    const job = await api.get(`/jobs/${encodeURIComponent(j.id)}`);
    const found = job.results.find(item => item.path === r.path);
    if (!found) throw new Error("Resultado não está mais disponível.");
    Object.assign(r, found);
    return r;
  }
  let kind = "all";
  const gallery = h("div", { class: "gallery" });
  const entries = jobs.filter(j => j.status === "concluído" && j.app !== "benchmark").flatMap(j => j.results.map(r => ({ r, j }))).filter(x => x.r.kind === "image" || x.r.kind === "video");
  const paint = () => {
    clear(gallery);
    const shown = entries.filter(x => kind === "all" || x.r.kind === kind);
    shown.forEach(({ r, j }, i) => {
      const media = r.kind === "image" ? h("img", { src: api.url(r.url), alt: j.title, loading: "lazy" }) : h("video", { src: api.url(r.url), muted: true, preload: "metadata" });
      media.addEventListener("error", async () => { try { const old = r.url; await fresh(r, j, true); if (r.url !== old) media.src = api.url(r.url); } catch { /* opening reports the error */ } }, { once: true });
      gallery.append(h("button", { class: "shot", type: "button", style: { "--i": Math.min(i, 20) }, "aria-label": j.title, onclick: () => open(r, j) }, media,
        r.kind === "video" ? h("span", { class: "kind" }, icon("play", "sm"), "vídeo") : null));
    });
    if (!shown.length) gallery.replaceChildren(h("div", { class: "empty" }, illustration("empty"), h("h3", null, "Ainda não há resultados"), h("a", { class: "btn primary", href: "#/apps" }, "Criar algo agora")));
  };
  async function open(r, j) {
    try { await fresh(r, j); } catch (error) { toast(error.message, "err"); return; }
    if (disposed) return;
    closeActive?.();
    const close = () => { scrim.remove(); document.removeEventListener("keydown", onKey); closeActive = null; };
    const onKey = e => e.key === "Escape" && close();
    document.addEventListener("keydown", onKey);
    const media = r.kind === "video" ? h("video", { src: api.url(r.url), controls: true, autoplay: true, loop: true }) : h("img", { src: api.url(r.url), alt: j.title });
    let retried = false;
    media.addEventListener("error", async () => {
      if (retried) return;
      retried = true;
      const position = media.currentTime || 0, playing = r.kind === "video" && !media.paused;
      const previous = media.src;
      try {
        await fresh(r, j, true);
        const url = api.url(r.url);
        if (!media.isConnected || previous === url) return;
        if (r.kind === "video") media.addEventListener("loadedmetadata", () => {
          media.currentTime = Math.min(position, media.duration || position);
          if (playing) media.play().catch(() => {});
          else media.pause();
        }, { once: true });
        media.src = url;
      }
      catch (error) { toast(error.message, "err"); }
    });
    const dest = destination(j, apps);
    const scrim = h("div", { class: "scrim", onclick: e => e.target === scrim && close() },
      h("div", { class: "lightbox", role: "dialog", "aria-label": j.title },
        h("div", { class: "media" }, media),
        h("div", { class: "side" }, h("h3", null, j.title), h("p", { class: "mono dim" }, `${r.name} · ${fmtBytes(r.size)} · há ${ago(j.created)}`),
          h("a", { class: "btn primary", href: api.url(r.url), download: r.name, onclick: async e => {
            const link = e.currentTarget;
            if (!expired(link.href)) return;
            e.preventDefault();
            try { await fresh(r, j); const a = document.createElement("a"); a.href = api.url(r.url); a.download = r.name; a.click(); link.href = a.href; } catch (error) { toast(error.message, "err"); }
          } }, icon("download", "sm"), "Baixar"),
          dest ? h("button", { class: "btn", type: "button", onclick: () => { close(); if (dest[1]) store.lastJob(j.app, j.id); navigate(dest[0]); } }, dest[1] ? "Abrir no app" : "Abrir origem") : null,
          h("button", { class: "btn ghost", type: "button", onclick: close }, "Fechar"))));
    closeActive = close;
    document.body.append(scrim);
  }
  root.append(h("div", { class: "section-head" }, h("div", null, h("h2", null, "Histórico"), h("p", null, `${entries.length} resultados guardados nesta sessão do Studio.`))),
    h("div", { class: "libhead" }, seg([{ value: "all", label: "Tudo" }, { value: "image", label: "Imagens" }, { value: "video", label: "Vídeos" }], kind, v => { kind = v; paint(); })), gallery);
  paint();
  return { el: root, destroy() { disposed = true; closeActive?.(); } };
}
