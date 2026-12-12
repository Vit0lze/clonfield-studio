import { api, store, isFinal, events } from "../api.js";
import { h, icon, clear, illustration, ago, toast, reconcile, bareUrl } from "../ui.js";

const STATE = { fila: ["Na fila", ""], executando: ["Executando", "red"], concluído: ["Concluído", "ok"], falhou: ["Falhou", "warn"], cancelado: ["Cancelado", ""], travado: ["Interrompido", "warn"] };

export async function jobsView(navigate) {
  const root = h("div", { class: "view" });
  const list = h("div", { class: "joblist" });
  const apps = await store.loadApps();
  const buildJob = j => {
      const [label, tone] = STATE[j.status] || [j.status, ""];
      const first = j.results.find(r => r.kind === "image" || r.kind === "video");
      const active = !isFinal(j.status);
      const tracker = j.app === "chroma-track";
      const app = apps.some(a => a.id === j.app);
      const href = tracker ? "#/apps/chroma" : j.app === "cinema" ? `#/cinema${j.params?.project ? `/${encodeURIComponent(j.params.project)}` : ""}` : j.app === "dag" ? "#/flows" : j.app?.startsWith("install-") ? "#/library" : app ? `#/apps/${encodeURIComponent(j.app)}` : null;
      const thumb = first ? (first.kind === "image" ? h("img", { src: api.url(first.url), alt: "", loading: "lazy" }) : h("video", { src: api.url(first.url), muted: true, preload: "metadata" })) : icon(active ? "bolt" : "alert");
      if (first) thumb.addEventListener("error", async () => {
        try { const fresh = await api.get(`/jobs/${encodeURIComponent(j.id)}`); const result = fresh.results.find(r => r.path === first.path); if (result && result.url !== first.url) { first.url = result.url; thumb.src = api.url(result.url); } } catch { /* keep placeholder */ }
      }, { once: true });
      return (h(href ? "a" : "div", { class: "job", ...(href ? { href } : {}), onclick: () => {
        if (app && !tracker) store.lastJob(j.app, j.id);
      } },
        h("div", { class: "thumbj" }, thumb),
        h("div", { style: { minWidth: 0 } }, h("h3", null, j.title), h("div", { class: "meta" }, h("span", { class: `badge ${tone}` }, label), active ? j.desc : (j.message || `há ${ago(j.created)}`)),
          j.persistence_warning ? h("p", { class: "hint" }, "O histórico deste job ainda não foi salvo no disco.") : null,
          active ? h("div", { class: "light" + (j.fraction ? "" : " indeterminate"), style: { "--p": j.fraction } }, h("i")) : null),
        active ? h("button", { class: "btn sm danger", type: "button", onclick: async e => {
          e.preventDefault();
          try {
            const result = await api.post(`/jobs/${j.id}/cancel`);
            if (!result.cancelled) toast("Este job já está finalizando ou terminou.");
            await store.refreshJobs();
          } catch (error) { toast(error.message, "err"); }
        } }, icon("stop", "sm"), "Cancelar") : href ? h("span", { class: "dim mono" }, icon("chevron-right", "sm")) : null));
  };
  const paint = () => {
    list.querySelector(".empty")?.remove();
    // Keyed by job id; a card is rebuilt only when something it shows changed (state, progress, message, result files).
    reconcile(list, store.jobs, {
      key: j => j.id,
      sig: j => JSON.stringify([j.status, j.desc, j.fraction, j.message, j.persistence_warning, j.title, j.results.map(r => bareUrl(r.url))]),
      create: buildJob
    });
    if (!store.jobs.length) list.append(h("div", { class: "empty" }, illustration("idle"), h("h3", null, "Fila vazia"), h("p", null, "Quando você gerar algo, o andamento aparece aqui.")));
  };
  const clearAll = h("button", { class: "btn", type: "button", onclick: async () => {
    const { cancelled } = await api.post("/queue/clear").catch(e => (toast(e.message, "err"), { cancelled: 0 }));
    toast(cancelled ? `${cancelled} job(s) cancelado(s).` : "Nada para cancelar.");
    store.refreshJobs();
  } }, icon("stop", "sm"), "Limpar fila");
  root.append(h("div", { class: "section-head" }, h("div", null, h("h2", null, "Fila e jobs"), h("p", null, "Tudo que está rodando ou já rodou. Um job continua no Colab mesmo se você fechar esta aba.")), clearAll), list);
  await store.refreshJobs().catch(() => {});
  paint();
  const onJobs = () => paint();
  events.addEventListener("jobs", onJobs);
  return { el: root, destroy() { events.removeEventListener("jobs", onJobs); } };
}
