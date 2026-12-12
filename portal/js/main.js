import { api, session, store, events, isFinal } from "./api.js";
import { h, icon, clear, toast, purgeLegacyCovers } from "./ui.js";
purgeLegacyCovers();
import { connectView } from "./views/connect.js";
import { homeView } from "./views/home.js?v=1";
import { appsView } from "./views/apps.js";
import { appView } from "./views/app.js?v=110";
import { modelDetail } from "./views/models.js";
import { libraryView } from "./views/library.js";
import { historyView } from "./views/history.js?v=1";
import { jobsView } from "./views/jobs.js?v=1";
import { systemView } from "./views/system.js";
import { chatView } from "./views/chat.js";
import { capabilitiesView } from "./views/capabilities.js";
import { castView } from "./views/cast.js";
import { assetsView } from "./views/assets.js?v=113";
import { cinemaView } from "./views/cinema.js?v=111";
import { flowsView } from "./views/flows.js?v=100";
import { loadFavs } from "./favs.js";
import { installPalette } from "./palette.js";

const root = document.getElementById("root");
const NAV = [["", "Início", "home"], ["chat", "Chat", "comment"], ["apps", "Apps", "apps"], ["library", "Biblioteca", "cube"], ["assets", "Ativos", "layers"], ["cinema", "Cinema", "film"], ["history", "Histórico", "clock"], ["system", "Sistema", "cpu"]];
const TITLES = { "": "Início", chat: "Chat", capabilities: "Capacidades", cast: "Elenco", assets: "Ativos", cinema: "Cinema", flows: "Fluxos", apps: "Apps", library: "Biblioteca", models: "Modelos", history: "Histórico", jobs: "Fila", system: "Sistema" };
let page = null, shell = null, token = 0, poll = null, offline = null;

const navigate = hash => { location.hash = hash.replace(/^#/, ""); };

function mountShell() {
  const tray = h("a", { class: "pill", href: "#/jobs", "aria-label": "Fila de jobs" }, h("i", { class: "dot" }), h("span", null, "Fila vazia"));
  const tier = h("span", { class: "pill", title: "Perfil detectado" }, icon("cpu", "sm"), h("span", null, "…"));
  const outlet = h("main");
  const title = h("div", { class: "title" });
  const rail = h("nav", { class: "rail", "aria-label": "Principal" }, h("a", { class: "brand", href: "#/", "aria-label": "ClonField Studio" }, icon("logo", "")),
    NAV.map(([path, label, ic]) => h("a", { class: "nav", href: `#/${path}`, "data-path": path }, icon(ic), label)), h("div", { class: "grow" }));
  const banner = h("div", { class: "banner", role: "alert", hidden: true }, icon("alert", "sm"), h("span", null, "Sem conexão com o Studio. Se o Colab continuar rodando, seus jobs seguem lá; confira a célula e tente de novo."),
    h("button", { class: "btn sm", type: "button", onclick: () => { banner.hidden = true; route(); } }, "Tentar de novo"));
  const column = h("div", { style: { minWidth: 0 } }, banner, h("header", { class: "top" }, title, tray, tier), outlet);
  clear(root).append(h("div", { class: "shell" }, rail, column));
  shell = { outlet, tray, tier, rail, banner, title };
  api.get("/system").then(info => { store.system = info; tier.lastChild.textContent = info.tier.vram_gb ? `${info.tier.label} · ${info.tier.vram_gb.toFixed(0)} GB` : "Sem GPU"; }).catch(() => {});
}

function paintTray() {
  if (!shell) return;
  const active = store.jobs.filter(j => !isFinal(j.status));
  const dot = shell.tray.querySelector(".dot"), text = shell.tray.lastChild;
  dot.className = "dot" + (active.length ? " live" : " ok");
  text.textContent = active.length ? `${active.length} em andamento` : "Fila vazia";
}
events.addEventListener("jobs", paintTray);
events.addEventListener("offline", () => { if (shell) shell.banner.hidden = false; });
events.addEventListener("online", () => { if (shell) shell.banner.hidden = true; });
events.addEventListener("unauthorized", () => start());

function startPolling() {
  clearInterval(poll);
  const tick = () => { if (!document.hidden && session.ready) store.refreshJobs().catch(() => {}); };
  tick();
  poll = setInterval(tick, 4000);
}

async function route() {
  if (!session.ready || !shell) return;
  const mine = ++token;
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  const [head = "", arg] = parts;
  shell.rail.querySelectorAll("a.nav").forEach(a => a.removeAttribute("aria-current"));
  const section = head === "loras" || head === "models" ? "library" : head === "jobs" ? "" : head === "capabilities" || head === "cast" || head === "flows" ? "apps" : head;
  shell.rail.querySelector(`a.nav[data-path="${section}"]`)?.setAttribute("aria-current", "page");
  shell.title.textContent = TITLES[head] || (head === "apps" && arg ? "App" : "");
  page?.destroy?.();
  page = null;
  clear(shell.outlet).append(h("div", { class: "view" }, h("div", { class: "skeleton", style: { height: "300px", marginTop: "24px" } })));
  try {
    let next;
    if (head === "") next = await homeView(navigate);
    else if (head === "apps") {
      const [, , action, ident, ordinal] = parts;
      const canReopen = ["chroma", "openjutsu"].includes(arg);
      const take = ["create", "text2video", "animate", "flf2v"].includes(arg) && /^\d+$/.test(ordinal || "") ? Number(ordinal) : null;
      const job = (canReopen || ["matte-edit", "vace", "recolor"].includes(arg) || (Number.isSafeInteger(take) && take > 0)) && action === "edit" ? ident : null;
      const version = canReopen && action === "version" ? ident : null;
      next = arg ? await appView(arg, navigate, job, version, take) : await appsView();
    }
    else if (head === "models" && arg) next = await modelDetail(arg, navigate);
    else if (head === "library" || head === "models") next = await libraryView(navigate, arg);
    else if (head === "loras") next = await libraryView(navigate, "lora");
    else if (head === "history") next = await historyView(navigate);
    else if (head === "jobs") next = await jobsView(navigate);
    else if (head === "system") next = await systemView();
    else if (head === "chat") next = await chatView(navigate, arg);
    else if (head === "capabilities") next = await capabilitiesView(arg);
    else if (head === "cast") next = await castView();
    else if (head === "assets") next = await assetsView(arg, navigate);
    else if (head === "cinema") next = await cinemaView(arg, navigate);
    else if (head === "flows") next = await flowsView(arg, navigate);
    else next = await homeView(navigate);
    if (mine !== token) return next.destroy?.();
    page = next;
    clear(shell.outlet).append(next.el);
    window.scrollTo({ top: 0 });
  } catch (error) {
    if (mine !== token) return;
    clear(shell.outlet).append(h("div", { class: "view" }, h("div", { class: "empty" }, icon("alert"), h("h3", null, "Não consegui abrir esta página"), h("p", null, error.message),
      h("button", { class: "btn", type: "button", onclick: route }, "Tentar de novo"))));
  }
}

installPalette(navigate);
function start() {
  clearInterval(poll);
  token++;
  page?.destroy?.();
  page = null;
  if (!session.ready) {
    shell = null;
    clear(root).append(connectView(() => start()));
    return;
  }
  mountShell();
  startPolling();
  loadFavs().finally(route);
}
window.addEventListener("hashchange", route);
document.addEventListener("visibilitychange", () => !document.hidden && session.ready && store.refreshJobs().catch(() => {}));
start();
