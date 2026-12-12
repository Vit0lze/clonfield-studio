import { api, store, isFinal, events } from "../api.js";
import { anchorPopover } from "../popover.js";
import { lightEditor } from "../lights.js";
import { matteEditor } from "../matte-editor.js?v=1";
import { boxEditor } from "../boxes.js?v=4";
import { openSearch } from "../search.js";
import { favFirst, starButton, isFav } from "../favs.js";
import { hideAdult } from "../adult.js";
import { h, icon, clear, seg, dropdown, actionMenu, appGlyph, reconcile, bareUrl, slider, switchRow, field, toast, illustration, posterEl, artFor, fmtClock, fmtBytes } from "../ui.js";

export const SEND_TO = { image: ["upscale", "look", "frame", "animate", "edit", "relight", "compare", "chroma", "openjutsu", "vace"], video: ["sam2", "vace", "recolor", "clip", "still", "board", "seedvr2", "chroma", "openjutsu"] };
const NAME_LIMITS = { image: "imagem", video: "vídeo" };

// «Usar em»: the apps that take this kind of media (shared with the Ativos screen).
export const sendTargets = (kind, except = null) => (SEND_TO[kind] || []).filter(t => t !== except).map(t => store.apps.find(a => a.id === t)).filter(t => t && !t.blocked);
// An asset version is passed BY REFERENCE ({ id: version_id, name, kind, url }): no copy into uploads/.
export function prefillAsset(target, ref) {
  const slot = target.fields.find(f => f.type === "files" && (f.accept || "").includes(ref.kind));
  store.prefill({ app: target.id, values: slot ? { [slot.id]: [ref] } : {} });
}
export const assetRef = (made, kind) => ({ id: made.version.version_id, name: made.asset.title, kind, url: made.url });

// Seek a single paused decoder on demand. Never start playback to inspect a suspect take.
function takeStrip(result, actual, jumps) {
  if (!result || !(actual.fps > 0 && actual.frames > 1)) return null;
  const last = actual.frames - 1;
  const indices = new Set(Array.from({ length: 6 }, (_, i) => Math.round(i * last / 5)));
  for (const frame of (jumps || []).slice(0, 6)) {
    indices.add(frame - 1);
    indices.add(frame);
  }
  const samples = [...indices].sort((a, b) => a - b);
  const strip = h("div", { class: "take-strip" });
  const info = h("p", { class: "muted", role: "status" });
  const panel = h("details", null, h("summary", null, "Inspecionar quadros sem reproduzir"), info, strip);
  let complete = false, cancel = null;
  panel.ontoggle = () => {
    if (!panel.open) { cancel?.(); return; }
    if (complete || cancel) return;
    clear(strip);
    const video = document.createElement("video");
    let timer, index = 0;
    const stop = () => {
      clearTimeout(timer);
      video.onloadedmetadata = video.onseeked = video.onerror = null;
      video.removeAttribute("src");
      video.load();
      cancel = null;
    };
    cancel = stop;
    const fail = () => {
      info.textContent = "Não consegui ler todos os quadros. Feche e abra para tentar novamente.";
      stop();
    };
    const seek = () => {
      if (!panel.isConnected || !panel.open) return stop();
      if (index === samples.length) {
        complete = true;
        info.textContent = "Amostras por tempo aproximado. Os números usam a taxa média de quadros.";
        return stop();
      }
      clearTimeout(timer);
      timer = setTimeout(fail, 15000);
      video.currentTime = (samples[index] + 0.5) / actual.fps;
    };
    video.onloadedmetadata = seek;
    video.onerror = fail;
    video.onseeked = () => {
      const number = samples[index++];
      const scale = Math.min(1, 384 / Math.max(video.videoWidth, video.videoHeight));
      const canvas = h("canvas", { width: Math.round(video.videoWidth * scale), height: Math.round(video.videoHeight * scale) });
      try { canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height); }
      catch { return fail(); }
      strip.append(h("figure", null, canvas, h("figcaption", null,
        `Quadro ${number + 1}${jumps?.includes(number) ? " · salto de brilho" : ""}`)));
      seek();
    };
    info.textContent = "Lendo quadros…";
    timer = setTimeout(fail, 15000);
    video.preload = "auto";
    video.src = api.url(result.url);
  };
  return panel;
}

export async function appView(id, navigate, chromaJobId = null, chromaVersionId = null, takeOrdinal = null) {
  const [apps, models] = await Promise.all([store.loadApps(), store.loadModels()]);
  const app = apps.find(a => a.id === id);
  const root = h("div", { class: "view" });
  if (!app) { root.append(h("div", { class: "empty" }, illustration("error"), h("h3", null, "App não encontrado"), h("a", { class: "btn", href: "#/apps" }, "Ver todos os apps"))); return { el: root }; }

  const settingsName = ["vace", "recolor"].includes(app.id) ? "object-settings" : app.id === "matte-edit" ? "matte-settings" : app.id === "openjutsu" ? "openjutsu-settings" : "chroma-settings";
  const takeSettings = app.id === "create" ? "image-settings" : "wan-settings";
  const reopenPath = chromaJobId && Number.isInteger(takeOrdinal) && takeOrdinal > 0
    ? `/jobs/${encodeURIComponent(chromaJobId)}/${takeSettings}/${takeOrdinal}`
    : chromaJobId ? `/jobs/${encodeURIComponent(chromaJobId)}/${settingsName}`
    : chromaVersionId ? `/assets/versions/${encodeURIComponent(chromaVersionId)}/${settingsName}` : null;
  const reopened = reopenPath ? await api.get(reopenPath) : null;
  if (reopened?.job?.app && reopened.job.app !== app.id) throw new Error("Abra a edição no aplicativo de origem.");
  if (reopened?.job?.object_review?.names?.length) toast("Ao gerar, as menções usam o Elenco atual. Confira as fotos e descrições.");
  const prefill = reopened?.values || store.takePrefill(app.id);
  const values = {};
  for (const f of app.fields) values[f.id] = structuredClone(prefill[f.id] ?? f.default ?? (f.type === "files" || f.type === "loras" || f.type === "lights" || f.type === "boxes" ? [] : ""));
  const cleanups = [];
  // Capabilities this app uses or lets you insert around its result (shared with other apps and with the agent).
  const usesBar = h("div", { class: "uses-bar", hidden: true });
  api.get(`/capabilities?app=${encodeURIComponent(app.id)}`).then(list => {
    if (!list.length) return;
    usesBar.hidden = false;
    usesBar.append(h("span", { class: "dim" }, "Capacidades:"), ...list.map(c => h("a", { class: "chip-link", href: `#/capabilities/${c.id}`,
      title: `${c.tagline} · ${c.consumers.length} app(s) usam` }, c.title)));
  }).catch(() => {});
  const binders = {};                         // field id -> programmatic update, used when a Conjunto is applied
  const TUNING = new Set(["steps", "cfg"]);   // touching these by hand means the user left the chosen Conjunto
  let setPick = null, setNote = null;
  let markManualHook = () => {};
  const markManual = () => { if (values.set && values.set !== "Manual") { values.set = "Manual"; setPick?.set("Manual"); markManualHook(); } };
  let follower = null, tick = null, current = null, stopVideoReview = null;
  // Reframes live per job: kept in memory while the page is open and in localStorage so they survive a reload.
  const reframes = new Map(), hydrated = new Set(), coverSaved = new Set();
  let lightboxRequest = 0, closeLightbox = null;
  cleanups.push(() => { lightboxRequest++; closeLightbox?.(); });
  const resultKey = (job, result) => `${job.id}:${result?.path || "source"}`;
  const REFRAME_KEY = (job, result) => store.storageKey(`reframe-${job.id}-${encodeURIComponent(result.path)}`);
  const stateFor = (job, result, source = null) => {
    const key = resultKey(job, result);
    let s = reframes.get(key);
    if (!s) { s = { source, reframed: null, resultJobId: null, ratio: null, fit: "Preencher", focus: { x: 0.5, y: 0.5 }, revision: 0 }; reframes.set(key, s); }
    if (source && !s.source) s.source = source;
    return s;
  };
  const persist = (job, result, s) => {
    const key = REFRAME_KEY(job, result);
    if (!key) return;
    try {
      if ((job.results || []).filter(r => r.kind === "image" || r.kind === "video").length === 1) localStorage.removeItem(store.storageKey(`reframe-${job.id}`));
      if (!s.reframed) localStorage.removeItem(key);
      else localStorage.setItem(key, JSON.stringify({ resultJobId: s.resultJobId, sourceId: s.source?.id || null, ratio: s.ratio, fit: s.fit, focus: s.focus }));
    } catch { /* storage unavailable: the reframe still works for this visit */ }
  };
  async function hydrate(job, result) {
    const key = REFRAME_KEY(job, result), identity = resultKey(job, result);
    if (!key || hydrated.has(identity)) return;
    hydrated.add(identity);
    let record = null;
    try {
      record = JSON.parse(localStorage.getItem(key) || "null");
      // Old records did not identify an output, so only single-output jobs can be restored safely.
      if (!record && (job.results || []).filter(r => r.kind === "image" || r.kind === "video").length === 1)
        record = JSON.parse(localStorage.getItem(store.storageKey(`reframe-${job.id}`)) || "null");
    } catch { /* ignore */ }
    if (!record?.resultJobId) return;
    const state = stateFor(job, result), revision = state.revision;
    try {
      const [done, source] = await Promise.all([api.get(`/jobs/${record.resultJobId}`), record.sourceId ? api.get(`/uploads/${record.sourceId}`).catch(error => {
        if (error.status === 404) return null;
        throw error;
      }) : null]);
      const out = (done.results || []).find(r => r.kind === "image");
      if (!out || state.revision !== revision) return;
      Object.assign(stateFor(job, result, source), { reframed: out, resultJobId: record.resultJobId, ratio: record.ratio, fit: record.fit || "Preencher", focus: record.focus || { x: 0.5, y: 0.5 } });
      if (current?.id === job.id) finished(job);
    } catch (error) { if (error.status !== 404) hydrated.delete(identity); }
  }

  const stage = h("section", { class: "stage", "aria-live": "polite" });
  const advice = h("div", { class: "advice", hidden: true });
  const missingLine = h("div", { class: "hint" });
  const runButton = h("button", { class: "btn primary lg block", type: "button", onclick: () => run() }, icon("bolt", "sm"), "Gerar");
  const refresh = [];
  const rerun = () => refresh.forEach(fn => fn());
  const retouch = app.id === "matte-edit" ? matteEditor(values, rerun, prefill._frame ?? values.strokes?.at(-1)?.start) : null;
  if (retouch) {
    refresh.push(retouch.sync);
    cleanups.push(retouch.destroy);
  }

  // ---------- controls ----------
  function control(f) {
    if (f.type === "hidden") return null;
    if (app.id === "chroma" && f.id === "key_color") {
      const color = h("input", { type: "color", value: values[f.id], "aria-label": f.label,
        oninput: event => { values[f.id] = event.currentTarget.value; } });
      const preview = h("video", { class: "chroma-sample-frame", muted: true, playsinline: true,
        preload: "auto", crossorigin: "anonymous", "aria-label": "Primeiro quadro para amostrar a cor do fundo" });
      const status = h("p", { class: "hint", role: "status" });
      const supported = h("details", { class: "chroma-sampler" }, h("summary", null, "Amostrar cor da tomada"), preview, status);
      let shown;
      function syncSample() {
        const url = supported.open && values.video?.[0]?.url ? api.url(values.video[0].url) : null;
        if (shown === url) return;
        shown = url;
        preview.hidden = !url;
        status.textContent = url ? "Clique no fundo do quadro para selecionar sua cor." : "Adicione uma tomada para amostrar a cor.";
        if (url) preview.src = url;
        else { preview.removeAttribute("src"); preview.load(); }
      }
      supported.addEventListener("toggle", syncSample);
      preview.addEventListener("error", () => {
        if (shown) status.textContent = "Não consegui exibir esse vídeo. Escolha a cor pelo seletor.";
      });
      preview.addEventListener("click", event => {
        if (preview.readyState < 2) return;
        const rect = preview.getBoundingClientRect();
        const x = Math.min(preview.videoWidth - 1, Math.max(0, Math.floor((event.clientX - rect.left) * preview.videoWidth / rect.width)));
        const y = Math.min(preview.videoHeight - 1, Math.max(0, Math.floor((event.clientY - rect.top) * preview.videoHeight / rect.height)));
        const ctx = h("canvas", { width: 1, height: 1 }).getContext("2d");
        try {
          ctx.drawImage(preview, x, y, 1, 1, 0, 0, 1, 1);
          const rgb = ctx.getImageData(0, 0, 1, 1).data;
          const sampled = "#" + [...rgb.slice(0, 3)].map(c => c.toString(16).padStart(2, "0")).join("");
          color.value = values[f.id] = sampled;
          status.textContent = `Cor amostrada ${sampled}.`;
        } catch {
          status.textContent = "Não consegui ler a cor deste vídeo. Use o seletor de cor.";
        }
      });
      refresh.push(syncSample);
      cleanups.push(() => { preview.removeAttribute("src"); preview.load(); });
      return field(f.label, h("div", null, color, supported), f.help);
    }
    if (f.type === "textarea" || f.type === "text") {
      const input = h(f.type === "textarea" ? "textarea" : "input", { class: "input", rows: f.rows, value: values[f.id], placeholder: f.placeholder || "",
        oninput: () => { values[f.id] = input.value; rerun(); },
        onkeydown: e => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") run(); } });
      if (f.type === "textarea" && f.id === "prompt") {  // cast chips: click inserts @name at the cursor
        const chips = h("div", { class: "cast-chips", "aria-label": "Elenco" });
        api.get("/cast").then(list => {
          if (!list.length) return;
          chips.append(h("span", { class: "dim" }, "Elenco:"));
          for (const c of list) chips.append(h("button", { class: "btn sm", type: "button", title: c.description || `@${c.name}`, onclick: () => {
            const at = input.selectionStart ?? input.value.length, pad = at > 0 && !/\s$/.test(input.value.slice(0, at)) ? " " : "";
            input.setRangeText(`${pad}@${c.name} `, at, input.selectionEnd ?? at, "end");
            values[f.id] = input.value; input.focus(); rerun();
          } }, app.id === "vace" && c.image
            ? h("img", { src: api.url(c.image), alt: "", width: 26, height: 26, loading: "lazy" }) : null, `@${c.name}`));
        }).catch(() => {});
        return field(f.label, h("div", null, input, chips), f.help);
      }
      const row = field(f.label, input, f.help);
      if (app.id === "animate" && f.id === "negative") {
        const note = h("span", { class: "hint" }, "Com CFG 1, o Wan ignora este texto. Descreva a ação e a câmera no prompt principal.");
        row.append(note);
        refresh.push(() => {
          const fast = values.model?.startsWith("a14b-") && values.fast;
          input.disabled = Boolean(fast || (values.model !== "ltxv-2b" && Number(values.cfg) === 1));
          note.hidden = !input.disabled;
        });
      }
      return row;
    }
    if (f.type === "number") {
      const input = h("input", { class: "input mono", type: "number", value: values[f.id], oninput: () => { values[f.id] = Number(input.value); if (app.id === "animate" && ["width", "height", "cfg"].includes(f.id)) rerun(); } });
      binders[f.id] = v => { values[f.id] = v; input.value = v; };
      return field(f.label, input, f.help);
    }
    if (f.type === "chips" || f.type === "select") {
      const options = favFirst(f.options, "upscaler", o => `embutido:${o.value}`).map(o => o.fav_kind ? { ...o, fav: () => starButton(o.fav_kind, `embutido:${o.value}`, { title: o.label }) } : o);
      const pick = dropdown(options, values[f.id], v => { values[f.id] = v; if (TUNING.has(f.id)) markManual(); rerun(); }, { label: f.label });
      binders[f.id] = v => { values[f.id] = v; pick.set(v); };
      const row = field(f.label, pick, f.help);
      if (app.id === "animate" && f.id === "size") {
        const notice = h("span", { class: "hint", role: "status" });
        const hd = h("div", { class: "row", style: { flexWrap: "wrap" } });
        const profiles = [[832, 480, 5, "5 s"], [1280, 720, 2, "16:9"], [1248, 720, 2, "26:15"]];
        for (const [width, height, seconds, label] of profiles) {
          hd.append(h("button", { type: "button", class: "btn sm", onclick: () => {
            for (const [key, value] of Object.entries({ size: "Personalizado", width, height, seconds, fps: 16, fast: true })) {
              binders[key](value);
            }
            rerun();
          } }, `${label} · ${width} × ${height}`));
        }
        row.append(hd, notice);
        refresh.push(() => {
          const custom = values.size === "Personalizado";
          hd.hidden = values.model !== "a14b-q4";
          notice.hidden = hd.hidden && !custom;
          const dimensions = custom ? `${values.width} × ${values.height} px. ` : "";
          const incompatible = custom && !values.model?.startsWith("a14b-") && (values.width % 32 || values.height % 32);
          notice.textContent = dimensions + (incompatible
            ? "Este modelo exige múltiplos de 32. Escolha outra proporção."
            : hd.hidden ? "" : "Os atalhos usam 16 fps e LightX2V. Em 720p, aplicam 2 s. Em 480p, 5 s. Use a proporção da foto para evitar cortes.");
        });
      }
      return row;
    }
    if (f.type === "slider") {
      const out = h("span", { class: "mono dim" });
      const range = slider({ ...f, zero_label: f.min === 0 && f.default === 0 ? "auto" : null }, values[f.id], v => { values[f.id] = v; if (TUNING.has(f.id)) markManual(); });
      binders[f.id] = v => { values[f.id] = v; range.set(v); };
      const sliderField = field(f.label, range, f.help);
      if (f.models && !f.manual) refresh.push(() => { sliderField.hidden = !f.models.includes(values.model); });
      return sliderField;
    }
    if (f.type === "switch") {
      const toggle = switchRow(f.label, values[f.id], v => { values[f.id] = v; rerun(); });
      if (app.id === "animate" && f.id === "fast") {
        const input = toggle.querySelector("input");
        binders.fast = v => { values.fast = input.checked = v; };
        refresh.push(() => {
          toggle.hidden = !values.model?.startsWith("a14b-");
          if (toggle.hidden) binders.fast(false);
        });
        const note = h("div", { class: "hint" }, "LightX2V fixa 4 passos e CFG 1. O texto de Evitar não tem efeito.");
        refresh.push(() => { note.hidden = !values.fast || !values.model?.startsWith("a14b-"); });
        return h("div", null, toggle, note);
      }
      return toggle;
    }
    if (f.type === "set") return setControl(f);
    if (f.type === "model") return modelControl(f);
    if (f.type === "seg") {
      const box = seg(f.options, values[f.id], v => { values[f.id] = v; rerun(); });
      box.classList.add("seg-grid");
      binders[f.id] = v => { values[f.id] = v; [...box.children].forEach((b, i) => b.setAttribute("aria-pressed", String(f.options[i].value === v))); };
      return field(f.label, box, f.help);
    }
    if (f.type === "loras") return loraPanel(f);
    if (f.type === "files") return dropzone(f);
    if (f.type === "lights") {
      const first = () => { const u = (values.refs || [])[0]; return u && !u.pending && u.kind === "image" ? api.url(u.url) : ""; };
      const editor = lightEditor({ lights: values[f.id], max: f.max, getImage: first, onChange: () => rerun() });
      refresh.push(editor.sync);
      return field(f.label, editor.el);
    }
    if (f.type === "boxes") {
      const chromaBoxes = app.id === "chroma" && f.id === "exclusion_boxes";
      const fromVideo = chromaBoxes || app.id === "sam2";
      const first = () => {
        const item = (fromVideo ? values.video : values.source || values.image || values.refs)?.[0];
        return item && !item.pending && item.kind === (fromVideo ? "video" : "image") ? api.url(item.url) : "";
      };
      let tracking = null, detached = false;
      const trackBox = chromaBoxes ? async (box, start, maxKeyframes) => {
        const file = values.video?.[0];
        if (!file?.id || file.pending) throw new Error("Aguarde o envio da tomada.");
        const job = await api.post("/chroma/track", { video: file.id, box, start, max_keyframes: maxKeyframes });
        tracking = job.id;
        try {
          let state = job;
          while (!isFinal(state.status) && !detached) {
            await new Promise(resolve => setTimeout(resolve, 600));
            if (!detached) state = await api.get(`/jobs/${job.id}`);
          }
          if (detached) throw new Error("A revisão da caixa foi fechada.");
          if (state.status !== "concluído" || !state.tracking) throw new Error(state.message || "Não consegui acompanhar esta caixa.");
          return state.tracking;
        } finally {
          if (detached) api.post(`/jobs/${job.id}/cancel`).catch(() => {});
          tracking = null;
        }
      } : undefined;
      if (trackBox) cleanups.push(() => {
        detached = true;
        if (tracking) api.post(`/jobs/${tracking}/cancel`).catch(() => {});
      });
      const editor = boxEditor({ boxes: values[f.id], max: f.max, getImage: first, video: fromVideo,
        keyframes: chromaBoxes, trackBox, detail: Boolean(f.detail), onChange: () => rerun() });
      let prior = first();
      refresh.push(() => {
        const next = first();
        if (fromVideo && prior && next !== prior) editor.reset();
        prior = next;
        editor.sync();
      });
      return field(f.label, editor.el, f.help);
    }
    return null;
  }

  function currentModel() { return models.find(m => m.key === values.model); }

  // ---- Conjunto: a whole pipeline (model + encoder + VAE + steps + size). Manual opens every component slot.
  let setField = null, setBox = null, summary = null;
  const slotBox = h("div", { class: "slot-grid" });
  const manualParams = h("div", { class: "manual-params" });
  const manualWrap = h("div", { class: "manual-wrap", hidden: true },
    h("h5", { class: "manual-h" }, "Componentes"), slotBox,
    h("h5", { class: "manual-h" }, "Parâmetros"), manualParams,
    h("p", { class: "manual-note" }, "ControlNet, detectores e VAD ainda não têm workflow conectado neste app, por isso não aparecem."));
  const recipeOf = name => {
    const o = setField?.options.find(x => x.value === name);
    return ((values.refs?.length && o?.recipe_refs) || o?.recipe) || null;  // with reference images the set picks a model that takes them
  };
  const modelTitle = key => models.find(m => m.key === key)?.title || key;

  function paintSummary() {
    if (!summary) return;
    clear(summary);
    const manual = values.set === "Manual";
    manualWrap.hidden = !manual;
    if (manual) {
      summary.append(h("p", { class: "sum-line" }, `${modelTitle(values.model)} · escolha cada componente abaixo`));
      return;
    }
    const r = recipeOf(values.set);
    if (!r) return;
    const bigger = r.gen_factor < 1 ? "gera menor e amplia" : "gera no tamanho do perfil";
    summary.append(...[h("p", { class: "sum-line" }, h("b", null, r.title), ` · ${r.steps} passos · ${bigger}`),
      null,
      h("details", { class: "sum-more" }, h("summary", null, "O que este conjunto usa"),
        h("ul", null, h("li", null, h("span", null, "Por quê"), r.why),
          ...Object.entries(r.components).map(([role, name]) => h("li", null, h("span", null, role), h("code", null, name))),
          h("li", null, h("span", null, "Aviso"), r.note)))].filter(Boolean));
  }
  function applySet() {
    const r = recipeOf(values.set);
    if (!r) { paintSummary(); onModelChange(); loadSlots(); return; }  // Manual: nothing is applied, but model-bound panels (LoRAs, advice) still follow the model
    values.model = r.model;
    binders.model?.(r.model);
    for (const key of ["steps", "cfg", "gen_factor", "sampler", "scheduler"]) {
      values[key] = r[key];
      binders[key]?.(r[key]);
    }
    values.slots = {};
    afterModel();
  }
  function setControl(f) {
    setField = f;
    setBox = seg(f.options, values[f.id], v => { values[f.id] = v; applySet(); rerun(); });
    setBox.classList.add("seg-grid");
    setPick = { set: v => { values.set = v; [...setBox.children].forEach((b, i) => b.setAttribute("aria-pressed", String(f.options[i].value === v))); } };
    summary = h("div", { class: "summary" });
    refresh.push(() => { if (values.set !== "Manual") { const r = recipeOf(values.set); if (r && r.model !== values.model) applySet(); } });
    return field(f.label, h("div", { class: "stack" }, setBox, summary), f.help);
  }
  markManualHook = () => paintSummary();

  let slotSerial = 0;
  async function loadSlots() {
    if (!app.fields.some(f => f.id === "slots")) return;
    const mine = ++slotSerial;
    let slots = [];
    try { slots = await api.get(`/slots?model=${encodeURIComponent(values.model)}`); } catch { /* the panel stays empty */ }
    if (mine !== slotSerial) return;
    clear(slotBox);
    const m = currentModel();
    for (const slot of slots) {
      const isAlgo = slot.kind === "algorithm";
      const current = isAlgo ? (values[slot.id] || "") : (values.slots?.[slot.id] || "");
      const options = slot.options.map(o => ({ value: o.value, label: o.label, star: o.star, installed: o.installed, hint: o.hint,
        badge: o.source === "worker" || o.source === "padrão" ? null : (o.installed ? "instalado" : "baixa ao usar") }));
      if (!options.length) options.push({ value: "", label: "Nenhum", hint: "Escolha no catálogo", installed: false });
      const pick = dropdown(options, current, v => { if (isAlgo) values[slot.id] = v; else (values.slots ||= {})[slot.id] = v; rerun(); },
        { label: slot.label, footer: slot.search ? { label: "Pesquisar…", hint: "No worker, CivitAI e Hugging Face", onclick: () => openSearch({
          role: slot.search.role, label: slot.label, family: slot.search.family, familyTitle: m?.title || slot.search.family,
          onUse: item => { (values.slots ||= {})[slot.id] = item.value; loadSlots(); rerun(); } }) } : null });
      slotBox.append(h("div", { class: "slot" }, h("span", { class: "slot-label" }, slot.label), pick));
    }
    paintSummary();
  }

  function modelControl(f) {
    const options = favFirst(models.filter(m => !f.options || f.options.some(o => o.value === m.key)), "model", m => `receita:${m.key}`).map(m => ({
      value: m.key, label: m.title, hint: m.tagline, installed: m.installed, badge: m.installed ? "instalado" : m.download_bytes ? `baixar ${(m.download_bytes / 1e9).toFixed(1).replace(".", ",")} GB` : "baixa ao usar",
      thumb: () => artFor("model", m.key), fav: () => starButton("model", `receita:${m.key}`, { title: m.title }) }));
    const pick = dropdown(options, values.model, v => { values.model = v; markManual(); afterModel(); rerun(); }, { label: f.label });
    binders[f.id] = v => { values[f.id] = v; pick.set(v); };
    return field(f.label, pick, null, h("a", { href: "#/models", class: "tiny-link" }, "Biblioteca"));
  }

  const modelListeners = [];
  const onModelChange = () => {
    const m = currentModel();
    advice.hidden = !(m && m.advice);
    clear(advice);
    if (m && m.advice) advice.append(icon("alert", "sm"), m.advice);
    modelListeners.forEach(fn => fn());
  };
  const afterModel = () => { onModelChange(); loadSlots(); paintSummary(); };

  function loraPanel(f) {
    const box = h("div", { class: "stack" });
    let dragFrom = null;
    let library = [], counts = {}, familyLabel = "", loaded = false;
    const ui = { query: "", filter: "compat" };  // filter: compat | installed | fav | all
    const paint = () => {
      clear(box);
      values.loras.forEach((item, index) => {
        const entry = library.find(l => l.name === item.name);
        const card = h("div", { class: `lora${item.on === false ? " off" : ""}`, "data-index": String(index) },
          h("div", { class: "head" },
            h("button", { type: "button", class: "grip", draggable: "true", "aria-label": `Mover LoRA ${index + 1}. Arraste ou use Alt e setas.`,
              ondragstart: e => { dragFrom = index; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(index)); card.classList.add("lifting"); },
              ondragend: () => { dragFrom = null; box.querySelectorAll(".lora").forEach(el => el.classList.remove("lifting", "over")); },
              onkeydown: e => {
                if (!e.altKey || !["ArrowUp", "ArrowDown"].includes(e.key)) return;
                e.preventDefault();
                const to = index + (e.key === "ArrowUp" ? -1 : 1);
                if (to < 0 || to >= values.loras.length) return;
                values.loras.splice(to, 0, values.loras.splice(index, 1)[0]); paint();
                box.querySelectorAll(".grip")[to]?.focus();
              } }, icon("grip", "sm")),
            h("div", { class: "po" }, entry?.cover ? h("img", { src: api.url(entry.cover), alt: "", loading: "lazy" }) : posterEl(item.name)),
            h("div", { class: "name", title: item.name }, entry?.label || item.name, entry && !entry.installed ? h("span", { class: "dim" }, " · baixa ao gerar") : null,
              entry && entry.compat === "incompatível" ? h("span", { class: "lora-warn", title: entry.compat_reason }, " · incompatível com o modelo atual") : null,
              entry && entry.compat === "desconhecida" ? h("span", { class: "dim", title: entry.compat_reason }, " · compatibilidade desconhecida") : null),
            h("div", { class: "row" },
              h("label", { class: "switch lora-switch", title: item.on === false ? "Desativada: não entra na geração" : "Ativa: entra na geração" },
                h("input", { type: "checkbox", role: "switch", "aria-label": `Ativar LoRA ${entry?.label || item.name}`, checked: item.on !== false,
                  onchange: e => { item.on = e.target.checked; card.classList.toggle("off", !item.on); refresh.forEach(fn => fn()); } })),
              h("button", { class: "btn ghost sm icon-only", type: "button", "aria-label": "Remover LoRA", onclick: () => { values.loras.splice(index, 1); paint(); } }, icon("x", "sm")))),
          h("div", { class: "field" }, h("label", null, h("span", null, "Força"), h("span", { class: "dim" }, "duplo clique zera")),
            slider({ min: -2, max: 2, step: 0.05, default: 1 }, item.strength ?? 1, v => { item.strength = v; if (item.clipLinked !== false) item.clip = v; })),
          h("details", { class: "more" }, h("summary", null, "Encoder", icon("chevron-down", "sm")),
            h("div", { class: "body" }, slider({ min: -2, max: 2, step: 0.05, default: 1 }, item.clip ?? item.strength ?? 1, v => { item.clip = v; item.clipLinked = false; }))));
        card.addEventListener("dragover", e => { if (dragFrom === null) return; e.preventDefault(); e.dataTransfer.dropEffect = "move"; card.classList.add("over"); });
        card.addEventListener("dragleave", () => card.classList.remove("over"));
        card.addEventListener("drop", e => {
          e.preventDefault();
          if (dragFrom === null || dragFrom === index) return;
          values.loras.splice(index, 0, values.loras.splice(dragFrom, 1)[0]);
          dragFrom = null; paint();
        });
        box.append(card);
      });
      box.append(pickerPanel());
    };
    const COMPAT_TAG = { confirmada: ["ok", "compatível"], provável: ["warn", "provável"], desconhecida: ["dim", "sem informação"], "incompatível": ["bad", "incompatível"] };
    const pickerPanel = () => {
      const chosen = new Set(values.loras.map(v => v.name));
      const hiddenAdult = library.filter(l => l.adult && hideAdult());
      const hiddenMine = hiddenAdult.filter(l => l.installed && (l.compat === "confirmada" || l.compat === "provável")).length;
      const mine = (counts.installed_for_family || 0) - hiddenMine;
      const summary = !loaded ? "Carregando a biblioteca…"
        : `${mine} instalada${mine === 1 ? "" : "s"} para ${familyLabel} · ${counts.installed_other || 0} para outros modelos · ${counts.unknown || 0} sem informação`
          + (hiddenAdult.length ? ` · ${hiddenAdult.length} adulta${hiddenAdult.length > 1 ? "s" : ""} oculta${hiddenAdult.length > 1 ? "s" : ""} (Biblioteca › Ocultar adulto)` : "");
      const match = l => !(l.adult && hideAdult()) && (ui.filter === "all" || (ui.filter === "installed" ? l.installed : ui.filter === "fav" ? isFav("lora", l.fav_id)
        : l.installed && l.compat !== "incompatível") ) && (!ui.query || `${l.label} ${l.name} ${l.creator || ""}`.toLowerCase().includes(ui.query.toLowerCase()));
      const rows = library.filter(l => !chosen.has(l.name) && match(l));
      const search = h("input", { class: "input", type: "search", placeholder: "Buscar LoRA…", "aria-label": "Buscar LoRA", value: ui.query,
        oninput: e => { ui.query = e.target.value; repaintList(); } });
      const chips = h("div", { class: "lora-chips", role: "group", "aria-label": "Filtro" }, [["compat", "Compatíveis"], ["installed", "Instaladas"], ["fav", "Favoritas"], ["all", "Todas"]].map(([key, text]) =>
        h("button", { type: "button", class: `chip${ui.filter === key ? " on" : ""}`, "aria-pressed": String(ui.filter === key), "data-filter": key,
          onclick: () => { ui.filter = key; paint(); } }, text)));
      const list = h("div", { class: "lora-pick", role: "list" });
      const repaintList = () => {
        const shown = library.filter(l => !chosen.has(l.name) && match(l));
        clear(list);
        if (!shown.length) {
          const hidden = library.filter(l => l.installed && l.compat === "incompatível" && !chosen.has(l.name)).length;
          list.append(h("div", { class: "lora-empty", role: "status" },
            ui.filter === "compat" && hidden ? `Nenhuma LoRA instalada serve para ${familyLabel}, mas há ${hidden} instalada${hidden === 1 ? "" : "s"} para outros modelos.`
              : ui.filter === "fav" ? "Nenhuma LoRA favoritada ainda. Use a estrela em qualquer lista." : "Nenhuma LoRA encontrada com este filtro.",
            ui.filter === "compat" && hidden ? h("button", { type: "button", class: "btn sm", onclick: () => { ui.filter = "installed"; paint(); } }, "Ver todas as instaladas") : null,
            h("a", { href: "#/loras", class: "tiny-link" }, "Procurar LoRAs para este modelo")));
          return;
        }
        shown.forEach(l => {
          const [tone, text] = COMPAT_TAG[l.compat] || COMPAT_TAG.desconhecida;
          const blocked = l.compat === "incompatível";
          list.append(h("div", { class: `lora-row${blocked ? " blocked" : ""}`, role: "listitem", "data-name": l.name, "data-compat": l.compat },
            h("div", { class: "po" }, l.cover ? h("img", { src: api.url(l.cover), alt: "", loading: "lazy" }) : posterEl(l.name)),
            h("div", { class: "lr-main" }, h("div", { class: "lr-title", title: l.name }, l.label),
              h("div", { class: "lr-meta" }, h("span", { class: `ltag ${tone}`, title: l.compat_reason }, text), h("span", { class: "dim" }, l.installed ? "instalada" : "baixa ao gerar"),
                blocked ? h("span", { class: "dim" }, l.compat_reason) : null)),
            starButton("lora", l.fav_id, { title: l.label, name: l.name }),
            h("button", { type: "button", class: "btn sm", disabled: blocked, "aria-label": `Adicionar ${l.label}`, title: blocked ? l.compat_reason : "Adicionar ao pedido",
              onclick: () => {
                if (values.loras.length >= (f.max || 4)) return toast(`Use até ${f.max || 4} LoRAs.`, "err");
                values.loras.push({ name: l.name, strength: 1, clip: 1, on: true });  // never auto-activated by the Conjunto or by installing
                paint(); refresh.forEach(fn => fn());
              } }, icon("plus", "sm"), "Adicionar")));
        });
      };
      repaintList();
      return h("div", { class: "addlora lora-browser" }, h("div", { class: "lora-summary", "aria-live": "polite" }, summary), search, chips, list);
    };
    // One source of truth: GET /loras returns every file the worker can see, classified for the model in use.
    let loadSeq = 0;
    const load = () => {
      const mine = ++loadSeq;
      return api.get(`/loras?family=${encodeURIComponent(values.model || "")}`).then(data => {
        if (mine !== loadSeq) return;  // a newer request (model changed) supersedes this one
        library = data.items; counts = data.counts; familyLabel = data.family_label; loaded = true;
        // A LoRA already in the request that does not fit the new model is switched off and flagged, never silently sent.
        values.loras.forEach(item => { const entry = library.find(l => l.name === item.name); if (entry?.compat === "incompatível" && item.on !== false) { item.on = false; item.autoOff = true; } });
        paint(); refresh.forEach(fn => fn());
      }).catch(() => { loaded = true; paint(); });
    };
    modelListeners.push(load);
    // Something finished installing (Library, search, model page): the list updates without reloading the page.
    const onInventory = e => { if (/^install/.test(e.detail?.app || "")) load(); };
    window.addEventListener("cf-job-final", onInventory);
    cleanups.push(() => window.removeEventListener("cf-job-final", onInventory));
    return field(f.label, box, f.help, h("a", { href: "#/loras" }, "Biblioteca"));
  }

  function dropzone(f) {
    const list = values[f.id];
    const temporary = new Set();
    const release = item => {
      if (item && temporary.delete(item.url)) URL.revokeObjectURL(item.url);
    };
    const removeAt = index => { if (index >= 0) { const [removed] = list.splice(index, 1); release(removed); } };
    cleanups.push(() => { for (const url of temporary) URL.revokeObjectURL(url); temporary.clear(); });
    const thumbs = h("div", { class: "thumbs" });
    const accept = f.accept.split(",").map(type => /^(image|video|audio)$/.test(type) ? `${type}/*` : type).join(",");
    const input = h("input", { type: "file", class: "sr", "data-upload-field": f.id, multiple: f.max > 1, accept,
      onchange: () => add([...input.files]) });
    const setDrives = () => f.id === "refs" && setField && values.set !== "Manual";  // the Conjunto will switch to a model that takes references
    const max = () => f.id === "refs" ? (setDrives() && currentModel()?.refs === 0 ? f.max : Math.min(f.max, currentModel()?.refs ?? f.max)) : f.max;
    const zone = h("div", { class: "drop", tabindex: "0", role: "button", onclick: () => input.click(),
      onkeydown: e => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), input.click()),
      ondragover: e => { e.preventDefault(); zone.classList.add("over"); }, ondragleave: () => zone.classList.remove("over"),
      ondrop: e => { e.preventDefault(); zone.classList.remove("over"); add([...e.dataTransfer.files]); } });
    const label = () => {
      clear(zone);
      const limit = max();
      zone.append(icon("upload"), h("div", null, h("strong", null, limit > 1 ? "Solte os arquivos aqui" : "Solte o arquivo aqui"), " ou clique para escolher"),
        h("span", { class: "hint mono" }, setDrives() && currentModel()?.refs === 0 ? "O conjunto troca para um modelo que aceita referências"
          : limit > 1 ? `${list.length}/${limit} · a ordem importa` : (f.accept || "").replace("image", "imagem").replace("video", "vídeo")));
      zone.hidden = limit === 0;
    };
    const paint = () => {
      clear(thumbs);
      list.forEach((u, i) => thumbs.append(h("div", { class: `thumb${u.kind === "image" || u.kind === "video" ? "" : " file"}` },
        u.kind === "image" ? h("img", { src: api.url(u.url), alt: u.name }) : u.kind === "video" ? h("video", { src: api.url(u.url), muted: true, preload: "metadata" }) : u.name,
        f.max > 1 ? h("span", { class: "tag" }, i + 1) : null,
        u.pending ? h("i", { class: "bar", style: { transform: `scaleX(${u.progress || 0.05})` } }) : null,
        h("button", { type: "button", "aria-label": `Remover ${u.name}`, onclick: () => { removeAt(i); paint(); rerun(); } }, icon("x", "sm")))));
      label();
    };
    async function add(files) {
      const limit = max();
      for (const file of files) {
        if (list.length >= limit && limit > 1) { toast(`Máximo de ${limit} arquivo(s) neste modelo.`, "err"); break; }
        if (limit === 1 && list.length) while (list.length) removeAt(0);
        const placeholder = { name: file.name, kind: file.type.startsWith("image") ? "image" : file.type.startsWith("video") ? "video" : "file", url: URL.createObjectURL(file), pending: true, progress: 0 };
        temporary.add(placeholder.url);
        list.push(placeholder);
        paint(); rerun();
        try {
          const done = await api.upload(file, p => { placeholder.progress = p; paint(); });
          const index = list.indexOf(placeholder);
          if (index >= 0) list[index] = done;
          release(placeholder);
        } catch (error) {
          removeAt(list.indexOf(placeholder));
          release(placeholder);
          toast(error.message, "err");
        }
        paint(); rerun();
      }
      input.value = "";
    }
    modelListeners.push(() => { while (f.id === "refs" && list.length > max() && max() > 0) removeAt(list.length - 1); paint(); });
    paint();
    return field(f.label, h("div", null, input, zone, thumbs), f.help);
  }

  // ---------- stage ----------
  // Plain-language errors; the raw message stays one click away under «Detalhe técnico».
  function friendly(message, status) {
    if (status === "travado") return ["Job interrompido", "O worker parou de responder. Reinicie a célula do Colab e tente de novo."];
    if (/cuda|gpu/i.test(message) && /not compiled|no gpu|not available|cuda is not/i.test(message)) return ["Este ambiente não tem GPU para esse método", "Escolha outro método (o Lanczos roda em qualquer lugar) ou rode no Colab com GPU."];
    if (/out of memory|oom/i.test(message)) return ["A placa ficou sem memória", "Tente um conjunto Rápido, uma resolução menor ou menos variações."];
    if (/worker|comfyui|connection|conex|refused|não responde/i.test(message)) return ["O ComfyUI não está respondendo", "Confira a célula do Colab (ela precisa continuar rodando) e tente de novo."];
    if (/sha-?256|não confere/i.test(message)) return ["O arquivo baixado não confere", "O download foi recusado por segurança. Tente de novo; se repetir, a fonte mudou o arquivo."];
    return ["Não foi dessa vez", message || "Sem detalhes."];
  }
  function idle() {
    stopVideoReview?.();
    stage.hidden = Boolean(retouch);
    clear(stage).append(h("div", { class: "idle" }, illustration("idle"), h("h3", null, app.title),
      h("p", { class: "muted" }, app.note || (setField ? "Descreva abaixo e toque em Gerar. O resultado aparece aqui, e você pode enviá-lo para outro app." : "Ajuste à esquerda e gere. O resultado aparece aqui, e você pode enviá-lo para outro app.")),
      app.blocked ? h("p", { class: "advice" }, icon("alert", "sm"), app.blocked_reason) : null,
      app.slow ? h("p", { class: "advice" }, icon("alert", "sm"), app.slow_reason) : null));
  }
  function running(job) {
    stopVideoReview?.();
    const started = Date.now() - Math.max(0, (job.started ? Date.now() / 1000 - job.started : 0)) * 1000;
    const clock = h("div", { class: "timecode" }, "00:00");
    const line = h("p", { class: "stage-line" }, job.desc);
    const light = h("div", { class: "light" }, h("i"));
    const queued = job.status === "fila";
    clear(stage).append(h("div", { class: "run" },
      h("div", { class: "reel" }, illustration("idle")),
      clock, light, line,
      h("div", { class: "row" }, h("button", { class: "btn danger", type: "button", onclick: () => cancel(job.id) }, icon("stop", "sm"), "Cancelar"))));
    stage._update = j => {
      line.textContent = j.status === "fila" ? `Na fila${j.position ? ` · posição ${j.position}` : ""}` : j.desc;
      const indeterminate = j.status === "fila" || j.fraction <= 0.011;
      light.classList.toggle("indeterminate", indeterminate);
      light.style.setProperty("--p", String(j.fraction || 0));
    };
    stage._update(job);
    clearInterval(tick);
    tick = setInterval(() => { clock.textContent = fmtClock((Date.now() - started) / 1000); }, 500);
  }
  function finished(job) {
    stopVideoReview?.();
    clearInterval(tick);
    stage._update = null;
    if (job.status !== "concluído") {
      const calm = job.status === "cancelado";
      const [title, body] = calm ? ["Cancelado", "Você cancelou este job."] : friendly(job.message || "", job.status);
      clear(stage).append(h("div", { class: `fail${calm ? " soft" : ""}` }, illustration(calm ? "empty" : "error"), h("h3", null, title), h("p", null, body),
        job.message && body !== job.message ? h("details", { class: "tech" }, h("summary", null, "Detalhe técnico"), h("pre", null, job.message)) : null,
        h("div", { class: "row center" }, calm ? null : h("button", { class: "btn primary", type: "button", onclick: () => run() }, icon("bolt", "sm"), "Tentar de novo"),
          h("button", { class: "btn", type: "button", onclick: idle }, "Voltar"))));
      return;
    }
    const results = job.results || [];
    const media = results.filter(r => r.kind === "image" || r.kind === "video").map(r => {
      const state = stateFor(job, r);
      if (!state.reframed) hydrate(job, r);
      return state.reframed ? { ...state.reframed, original: r } : r;
    });
    const matteVideo = app.id === "chroma" ? media.find(r => r.kind === "video" && r.name.startsWith("chroma-mascara-video-")) : null;
    const visibleMedia = app.id === "chroma" ? media.filter(r => r !== matteVideo) : media;
    const first = app.id === "chroma" ? visibleMedia.find(r => r.kind === "video") : media[0];
    const openjutsu = app.id === "openjutsu";
    const review = first?.kind === "video" && ((app.id === "chroma" && job.source_video_id) || (openjutsu && job.openjutsu_review))
      ? videoReview(job, first, matteVideo, openjutsu) : null;
    const matte = review && app.id === "chroma" ? media.find(r => r.kind === "image") : null;
    const grid = h("div", { class: `grid${media.length === 1 ? " one" : ""}` });
    const abrupt = new Set((job.video_takes || []).filter(t => t.motion_review?.brightness_jumps?.length).map(t => t.path));
    if (!review) visibleMedia.forEach((r, i) => grid.append(h("button", { class: "shot", type: "button", style: { "--i": i }, "aria-label": `Abrir ${r.name}`, onclick: () => lightbox(r.original || r, job) },
      r.kind === "image" ? h("img", { src: api.url(r.url), alt: job.title }) : h("video", { src: api.url(r.url), muted: true, loop: true, autoplay: !abrupt.has((r.original || r).path), playsinline: true }))));
    const takeDetails = (job.video_takes || []).flatMap((take, index) => {
      const source = results.find(result => result.kind === "video" && result.path === take.path);
      if (!source) return [];
      const planned = take.planned || {}, actual = take.actual || {};
      const sec = value => `${value.toLocaleString("pt-BR", { maximumFractionDigits: 3 })} s`;
      const expected = Number.isFinite(planned.seconds) ? `Previsto ${sec(planned.seconds)} · ${planned.frames} quadros a ${planned.fps} fps` : "";
      const measured = Number.isFinite(actual.seconds) ? `Medido ${sec(actual.seconds)} · ${actual.frames} quadros a ${actual.fps} fps` : "";
      const warning = take.status === "mismatch" ? "O arquivo entregue tem medidas diferentes do grafo." :
        take.status === "unverified" ? (take.detail || "Não foi possível conferir as medidas do arquivo.") : "";
      const review = take.anchor_review;
      const loop = take.loop_review;
      const motion = take.motion_review;
      const jumps = motion?.brightness_jumps;
      const quiet = Number.isInteger(motion?.quiet_start) && actual.fps && motion.longest_quiet >= actual.fps / 4
        ? ` Maior pausa aparente entre ${sec(motion.quiet_start / actual.fps)} e ${sec((motion.quiet_start + motion.longest_quiet) / actual.fps)}.` : "";
      const anchorLabel = frame => frame.role === "end" ? "Final" : "Início";
      const anchorRows = (review?.frames || []).map(frame => {
        if (frame.detail) return h("li", null, `${anchorLabel(frame)} · ${frame.detail}`);
        const error = frame.rgb_error.toLocaleString("pt-BR", { style: "percent", maximumFractionDigits: 2 });
        return h("li", null, `${anchorLabel(frame)} · quadro ${frame.frame} · diferença RGB média de ${error}`);
      });
      return [h("div", { class: "flow-result", "data-video-take": index + 1 },
        h("b", null, `Tomada ${index + 1}`),
        h("p", { class: "muted" }, [`Seed ${take.seed ?? "indisponível"}`, expected, measured].filter(Boolean).join(" · ")),
        warning ? h("p", { class: "hint" }, warning) : null,
        jumps?.length ? h("p", { class: "hint" },
          `Mudanças bruscas de brilho em ${jumps.length} de ${motion.pairs} pares. Primeiro salto no quadro ${jumps[0] + 1}. Reprodução automática pausada nesta grade.`) : null,
        motion ? h("p", { class: motion.low || motion.detail ? "hint" : "muted" },
          motion.detail || `${motion.low ? "Pouco movimento aparente. " : ""}Variação visual em ${motion.active} de ${motion.pairs} pares consecutivos.${quiet} Câmera e cortes também contam.`) : null,
        takeStrip(source, actual, jumps),
        loop ? h("p", { class: "hint" }, `Emenda do loop · ${loop.verdict} · ${loop.label}`) : null,
        review ? h("details", { class: "wan-anchor-review" }, h("summary", null, "Comparar com os quadros de referência"),
          review.detail ? h("p", { class: "hint" }, review.detail) : null,
          review.preview_url ? h("figure", null, h("img", { src: api.url(review.preview_url), loading: "lazy",
            alt: `Referência à esquerda e quadro entregue à direita. De cima para baixo: ${review.frames.filter(frame => !frame.detail).map(anchorLabel).join(", ")}.` }),
            h("figcaption", null, "Referência enquadrada à esquerda · vídeo entregue à direita")) : null,
          anchorRows.length ? h("ul", null, anchorRows) : null,
          review.preview_url ? h("p", { class: "hint" }, "Quanto menor a diferença RGB, mais próximos estão os pixels. Use a prévia para avaliar composição, identidade e cor.") : null) : null,
        h("a", { class: "btn sm", href: `#/apps/${app.id}/edit/${encodeURIComponent(job.id)}/${index + 1}` }, "Reabrir esta tomada"))];
    });
    const imageTakeDetails = (job.image_takes || []).flatMap((take, index) => {
      if (!results.some(result => result.kind === "image" && result.path === take.path)) return [];
      const retry = take.refinement?.seed;
      const seeds = Number.isFinite(retry) && retry !== take.seed
        ? `Seed inicial ${take.seed} · seed selecionada pelo refino ${retry}` : `Seed ${take.seed}`;
      return [h("div", { class: "flow-result", "data-image-take": index + 1 },
        h("b", null, `Imagem ${index + 1}`),
        h("p", { class: "muted" }, seeds),
        h("a", { class: "btn sm", href: `#/apps/create/edit/${encodeURIComponent(job.id)}/${index + 1}` }, "Reabrir esta variação"))];
    });
    const sounds = results.filter(r => r.kind === "audio");
    const files = results.filter(r => r.kind === "file" && !/\.(json|txt)$/i.test(r.name));
    const downloadable = first || sounds[0] || files[0];
    const takeActions = h("div", { class: "actions" });
    const takeFeedback = h("p", { class: "hint", role: "status" }, "O resultado contém apenas o trecho selecionado e começa em 0; o Cinema não desloca a montagem automaticamente.");
    if (openjutsu && first?.kind === "video") {
      const saveTake = h("button", { class: "btn sm", type: "button", onclick: async () => {
        saveTake.disabled = true;
        try {
          const made = await api.post(`/jobs/${encodeURIComponent(job.id)}/publish-openjutsu`);
          takeFeedback.textContent = `Tomada v${made.version.number} salva em «${made.asset.title}». O trecho começa em 0 no arquivo.`;
          clear(takeActions).append(h("a", { class: "btn sm", href: `#/assets/${made.asset.asset_id}` }, "Ver tomadas"),
            h("a", { class: "btn sm", href: "#/cinema" }, "Abrir Cinema"));
        } catch (error) { takeFeedback.textContent = error.message || "Não consegui salvar a tomada."; saveTake.disabled = false; }
      } }, "Salvar como nova tomada");
      takeActions.append(saveTake);
    }
    clear(stage).append(h("div", { class: "results" }, review || (media.length ? grid : null),
      takeDetails,
      imageTakeDetails,
      openjutsu && first?.kind === "video" ? h("section", null, takeFeedback, takeActions) : null,
      matte ? h("details", { open: true }, h("summary", null, "Máscara do primeiro quadro"),
        h("figure", { class: "chroma-matte" }, h("img", { src: api.url(matte.url), alt: "Branco indica a área retida. Preto indica o cenário substituído." }),
          h("figcaption", null, h("a", { href: api.url(matte.url), download: matte.name }, "Baixar máscara")))) : null,
      sounds.length ? h("div", { class: "audio-list" }, sounds.map(r => h("figure", { class: "audio-card" }, h("audio", { controls: true, preload: "metadata", src: api.url(r.url) }),
        h("figcaption", null, r.name, " · ", h("a", { href: api.url(r.url), download: r.name }, "Baixar"))))) : null,
      files.length ? h("div", { class: "audio-list" }, files.map(r => h("figure", { class: "audio-card" }, h("figcaption", null, icon("cube", "sm"), " ", r.name, " · ", fmtBytes(r.size), " · ",
        h("a", { href: api.url(r.url), download: r.name }, "Baixar"))))) : null,
      job.message ? h("p", { class: "hint" }, job.message) : null,
      objectActions(job, first?.original || first),
      h("div", { class: "actions" }, first && !["sam2", "matte-edit"].includes(app.id) && (!review || openjutsu) ? sendMenu(first, first.original ? stateFor(job, first.original).resultJobId : job.id) : null,
        app.id === "storyboard" ? shotsMenu(results, job.id) : null,
        downloadable ? h("a", { class: "btn sm", href: api.url(downloadable.url), download: downloadable.name }, icon("download", "sm"), "Baixar") : null,
        ["chroma", "openjutsu", "vace", "recolor"].includes(app.id) && job.id !== chromaJobId
          ? h("a", { class: "btn sm primary", href: `#/apps/${app.id}/edit/${job.id}` }, app.id === "chroma" ? "Editar ajustes desta composição" : app.id === "openjutsu" ? "Reabrir ajustes desta troca" : "Reabrir edição")
          : h("button", { class: "btn sm primary", type: "button", onclick: () => run() }, icon("refresh", "sm"), "Gerar de novo"))));
  }
  function videoReview(job, result, matteResult, openjutsu) {
    const title = openjutsu ? "Troca de personagem" : "Composição";
    let offset = job.source_video_offset || 0, requested = null, sourceAudio = true, disposed = false;
    let frameCallback = null, peerFailure = false, peerWaiting = false, sourceReady = false;
    const original = h("video", { muted: true, playsinline: true, preload: "metadata", hidden: true, "aria-label": "Tomada original" });
    const composite = h("video", { src: api.url(result.url), controls: true, playsinline: true, preload: "metadata", "aria-label": title });
    const matte = matteResult ? h("video", { src: api.url(matteResult.url), muted: true, playsinline: true, preload: "metadata", "aria-label": "Máscara animada" }) : null;
    const matteFigure = matte ? h("figure", { class: "chroma-animated-matte", hidden: true }, h("figcaption", null, "Máscara animada · branco preservado, preto substituído"), matte) : null;
    const matteToggle = matte ? h("input", { type: "checkbox", onchange: e => {
      matteFigure.hidden = !e.currentTarget.checked;
      if (e.currentTarget.checked) { sync(true); if (!composite.paused) playPeer(matte); }
      else matte.pause();
    } }) : null;
    const feedback = h("p", { class: "hint", role: "status" });
    const transportStatus = h("p", { class: "hint", role: "status" });
    const context = h("p", { class: "hint" }, openjutsu ? "Localizando o trecho da atuação original…" : "");
    const seek = h("input", { type: "range", min: 0, max: 0, step: 0.01, value: 0, disabled: true, "aria-label": "Posição nas duas tomadas" });
    const time = h("output", null, "0,00 s");
    const listen = h("select", { "aria-label": "Faixa ouvida na comparação", onchange: () => {
      original.muted = listen.value !== "original";
      composite.muted = listen.value !== "composite";
      sync(true);
    } }, h("option", { value: "composite" }, openjutsu ? "Ouvir resultado" : "Ouvir composição"), h("option", { value: "original" }, "Ouvir original"),
    h("option", { value: "mute" }, "Mudo"));
    const originalOption = listen.querySelector('option[value="original"]');
    originalOption.disabled = true;
    const pair = h("div", { class: "chroma-pair" }, h("figure", { class: "chroma-original" }, h("figcaption", null, "Original"), original),
      h("figure", { class: "chroma-composite" }, h("figcaption", null, title), composite));
    const divider = h("input", { type: "range", min: 0, max: 100, value: 50, "aria-label": "Divisor: original à esquerda, resultado à direita", hidden: true,
      oninput: () => pair.style.setProperty("--divider", `${divider.value}%`) });
    const mode = h("select", { "aria-label": "Modo de comparação", onchange: () => {
      const curtain = mode.value === "curtain";
      pair.classList.toggle("curtain", curtain);
      divider.hidden = !curtain;
      sync(true);
    } }, h("option", { value: "side" }, "Lado a lado"), h("option", { value: "curtain", disabled: true }, "Cortina"));
    const curtainOption = mode.querySelector('option[value="curtain"]');
    const commonEnd = () => Math.max(0, Math.min(composite.duration || 0, sourceReady ? requested ?? Infinity : Infinity,
      sourceReady && Number.isFinite(original.duration) ? original.duration - offset : Infinity));
    const setSide = () => { mode.value = "side"; pair.classList.remove("curtain"); divider.hidden = true; };
    const useResultAudio = () => { listen.value = "composite"; original.muted = true; composite.muted = false; };
    const matchingGeometry = () => {
      if (!original.videoWidth || !original.videoHeight || !composite.videoWidth || !composite.videoHeight) return false;
      return Math.abs((original.videoWidth / original.videoHeight) / (composite.videoWidth / composite.videoHeight) - 1) < .025;
    };
    function playPeer(media) {
      if (media === original && (!sourceReady || original.hidden)) return;
      media.play().catch(() => {
        if (disposed || composite.paused) return;
        peerFailure = true;
        sync();
      });
    }
    const sync = (force = false) => {
      if (disposed) return;
      const limit = commonEnd();
      const position = composite.currentTime;
      seek.max = limit;
      seek.disabled = !Number.isFinite(limit) || limit <= 0;
      seek.value = Math.min(limit, position);
      time.textContent = `${composite.currentTime.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} s`;
      const within = sourceReady && limit > 0 && position <= limit + .001;
      const returning = original.hidden && within;
      original.hidden = !within;
      originalOption.disabled = !within || !sourceAudio;
      curtainOption.disabled = !within || !matchingGeometry();
      if (curtainOption.disabled && mode.value === "curtain") setSide();
      if (!within) {
        if (!original.paused) original.pause();
        if (listen.value === "original") useResultAudio();
      } else {
        const desired = Math.min(limit, position) + offset;
        const lastInstant = Number.isFinite(original.duration) ? Math.max(0, original.duration - .001) : desired;
        if (original.readyState && (force || !original.seeking) && Math.abs(original.currentTime - desired) > (force ? .001 : .045)) {
          original.currentTime = Math.min(desired, lastInstant);
        }
        if (returning && !composite.paused) playPeer(original);
      }
      const status = sourceReady && !within ? "O resultado está fora do trecho comparável." :
        peerFailure ? "Uma prévia não conseguiu reproduzir junto. Pause e tente novamente." :
        peerWaiting && !composite.paused ? "Aguardando o carregamento da tomada original." : "";
      if (transportStatus.textContent !== status) transportStatus.textContent = status;
      if (matte && !matteFigure.hidden && matte.readyState && (force || !matte.seeking) && Math.abs(matte.currentTime - position) > (force ? .001 : .045)) {
        matte.currentTime = Number.isFinite(matte.duration) ? Math.min(composite.currentTime, matte.duration) : composite.currentTime;
      }
    };
    seek.addEventListener("input", () => { composite.currentTime = Number(seek.value); sync(true); });
    composite.addEventListener("loadedmetadata", () => sync(true));
    composite.addEventListener("timeupdate", () => sync());
    composite.addEventListener("seeking", () => sync(true));
    const stopFrames = () => { if (frameCallback !== null) composite.cancelVideoFrameCallback?.(frameCallback); frameCallback = null; };
    const followFrames = () => {
      frameCallback = null;
      if (disposed || composite.paused || composite.ended) return;
      sync();
      frameCallback = composite.requestVideoFrameCallback?.(followFrames) ?? null;
    };
    const pausePeers = () => { stopFrames(); original.pause(); matte?.pause(); sync(true); };
    composite.addEventListener("playing", () => {
      peerFailure = false; sync(true); playPeer(original);
      if (matte && !matteFigure.hidden) playPeer(matte);
      stopFrames(); followFrames();
    });
    for (const event of ["pause", "ended", "waiting"]) composite.addEventListener(event, pausePeers);
    composite.addEventListener("ratechange", () => { original.playbackRate = composite.playbackRate; if (matte) matte.playbackRate = composite.playbackRate; });
    matte?.addEventListener("loadedmetadata", () => { sync(true); if (!composite.paused && !matteFigure.hidden) playPeer(matte); });
    matte?.addEventListener("error", () => { matteFigure.hidden = true; matteToggle.checked = false; matteToggle.disabled = true; feedback.textContent = "Não consegui abrir a máscara animada; a composição continua disponível."; });
    original.addEventListener("loadedmetadata", () => { sourceReady = true; sync(true); if (!composite.paused) playPeer(original); });
    original.addEventListener("waiting", () => { peerWaiting = true; sync(); });
    original.addEventListener("playing", () => { peerWaiting = false; sync(); });
    const originalUnavailable = () => {
      if (disposed) return;
      sourceReady = false; sync();
      context.textContent = "A tomada original não está disponível para comparação. Você ainda pode assistir ao resultado.";
    };
    original.addEventListener("error", originalUnavailable);
    const endpoint = openjutsu ? `/jobs/${encodeURIComponent(job.id)}/openjutsu-review` : `/uploads/${encodeURIComponent(job.source_video_id)}`;
    api.get(endpoint).then(data => {
      if (disposed) return;
      if (openjutsu) {
        offset = data.offset; requested = data.duration; sourceAudio = data.has_audio;
        context.textContent = `Trecho pedido na origem: de ${data.start.toLocaleString("pt-BR")} a ${(data.start + data.requested_duration).toLocaleString("pt-BR")} s. A geração pode mudar a cadência dos quadros.`;
      }
      original.src = api.url(openjutsu ? data.source.url : data.url);
    }).catch(originalUnavailable);
    stopVideoReview = () => {
      disposed = true; stopFrames();
      composite.pause(); original.pause(); matte?.pause();
      stopVideoReview = null;
    };

    const actions = h("div", { class: "actions" });
    const save = h("button", { class: "btn primary", type: "button", onclick: async () => {
      save.disabled = true;
      try {
        const made = await api.post(`/jobs/${job.id}/publish-chroma`);
        feedback.textContent = `Tomada v${made.version.number} salva em «${made.asset.title}».`;
        clear(actions).append(h("a", { class: "btn", href: `#/assets/${made.asset.asset_id}` }, "Ver tomadas"),
          h("a", { class: "btn primary", href: "#/cinema" }, "Abrir Cinema"));
      } catch (error) { feedback.textContent = error.message; save.disabled = false; }
    } }, icon("check", "sm"), "Aprovar e salvar tomada");
    if (!openjutsu) actions.append(save);
    return h("section", { class: "chroma-review", "aria-label": openjutsu ? "Comparar troca de personagem" : "Comparar composição" },
      h("div", { class: "row" }, mode), pair, divider,
      h("div", { class: "chroma-transport" }, seek, time), h("div", { class: "row" }, listen),
      context, transportStatus, matte ? h("label", { class: "chroma-matte-toggle" }, matteToggle, "Mostrar máscara animada") : null,
      matteFigure, openjutsu ? null : actions, feedback);
  }
  const GROUP_ICON = { Imagem: "image", Vídeo: "video", Identidade: "user", Melhorar: "sparkle", Avançado: "sliders" };
  function objectActions(job, result) {
    if (!result || !["sam2", "matte-edit", "vace", "recolor"].includes(app.id)) return null;
    const actions = h("div", { class: "actions" });
    let saved;
    const button = (label, target) => h("button", { class: "btn sm", type: "button", onclick: async () => {
      const buttons = actions.querySelectorAll("button");
      buttons.forEach(b => { b.disabled = true; });
      try {
        const video = target === "cinema" ? null : await api.get(`/uploads/${job.source_video_id}`);
        saved ||= await api.post("/assets", { from: { result: result.path }, job_id: job.id });
        if (target === "cinema") {
          toast("Tomada salva nos Ativos. Escolha o vídeo no Cinema.");
          navigate("#/cinema");
        } else {
          const mask = assetRef(saved, "video");
          store.prefill({ app: target, values: { video: [video], [target === "chroma" ? "external_matte" : "mask"]: [mask],
            _frame: job.matte_review?.issues?.[0]?.frame ?? 0 } });
          navigate(target === "matte-edit" ? `#/apps/matte-edit/from/${job.id}` : `#/apps/${target}`);
        }
      } catch (error) { toast(error.message, "err"); }
      finally { buttons.forEach(b => { b.disabled = false; }); }
    } }, label);
    if (["sam2", "matte-edit"].includes(app.id) && job.source_video_id) {
      const report = job.matte_review;
      if (report) actions.append(h("p", {class:"matte-summary hint"}, report.issues.length
        ? `Confira ${report.issues.length} de ${report.frames} quadros. Primeiro aviso no quadro ${report.issues[0].frame + 1} · ${report.issues[0].reason}.`
        : `${report.frames} quadros sem falhas de cobertura ou saltos detectados. Confira as bordas da seleção.`));
      const motion = report?.movement;
      if (motion) {
        const pair = key => [motion[key + "_dx"], motion[key + "_dy"]].map(n => Math.round(n)).join(", ");
        actions.append(h("p", {class:"movement-summary hint"}, motion.detail ||
          `Do primeiro ao último quadro · fundo (${pair("background")}) px · seleção (${pair("subject")}) px · seleção em relação ao fundo (${pair("relative")}) px. Valores positivos indicam direita e baixo, nessa ordem.`));
      }
      if (app.id === "matte-edit" && job.id !== chromaJobId) {
        actions.append(h("a", { class: "btn sm", href: `#/apps/matte-edit/edit/${job.id}` }, "Reabrir traços"));
      }
      actions.append(button(app.id === "sam2" ? "Retocar máscara" : "Usar como nova máscara", "matte-edit"));
      actions.append(button("Editar objeto com VACE", "vace"), button("Ajustar cor em CPU", "recolor"), button("Trocar fundo com esta máscara", "chroma"));
    } else if (["vace", "recolor"].includes(app.id)) {
      const review = job.object_review;
      if (review) {
        const origin = {cast:"Foto do Elenco", upload:"Imagem enviada", text:"Somente texto", color:"Ajuste de cor"};
        const value = n => n == null ? "sem área" : n.toFixed(2);
        actions.append(h("details", {class:"wan-anchor-review object-review"},
          h("summary", null, "Comparar antes e depois"),
          h("p", {class:"hint"}, [origin[review.origin], ...(review.names || []).map(name => "@" + name),
            review.seed != null ? `Seed ${review.seed}` : null].filter(Boolean).join(" · ")),
          review.detail ? h("p", {class:"hint"}, review.detail) : null,
          review.preview_url ? h("figure", null, h("img", {src:api.url(review.preview_url), loading:"lazy",
            alt:"Quadros em ordem temporal, com original à esquerda e edição à direita"}),
            h("figcaption", null, "Original à esquerda · edição à direita")) : null,
          h("ul", null, (review.rows || []).map(row => h("li", null,
            `Quadro ${row.frame} · dentro da máscara ${value(row.inside)} · fora ${value(row.outside)}`))),
          review.rows ? h("p", {class:"hint"}, "Diferença média RGB de 0 a 255 nos quadros acima. Zero indica pixels iguais. A compressão também altera os valores.") : null));
      }
      actions.append(button("Salvar nos Ativos e abrir Cinema", "cinema"));
    }
    return actions;
  }

  function sendMenu(result, jobId) {
    const targets = sendTargets(result.kind, app.id);
    if (!targets.length) return null;
    return actionMenu({ label: "Usar em", iconName: "external",
      items: targets.map(t => ({ label: t.title, hint: t.tagline, app: t.id, onclick: () => sendTo(t, result, jobId) })) });
  }
  // The shots of a storyboard (every image except the numbered sheet) become the "Planos, na ordem" field of a recipe.
  function shotsMenu(results, jobId) {
    const shots = results.filter(r => r.kind === "image" && !/^storyboard-/.test(r.name));
    if (shots.length < 2) return null;
    const holder = h("span", { class: "shots-menu" });
    api.get("/recipes").then(recipes => {
      const targets = recipes.filter(r => r.inputs.some(i => i.kind === "images" && (i.min || 1) <= shots.length && shots.length <= (i.max || 16)));
      if (!targets.length) return;
      holder.append(actionMenu({ label: "Planos em receita", iconName: "layers",
        items: targets.map(t => ({ label: t.title, hint: t.tagline, app: t.id, onclick: () => sendShots(t, shots, jobId) })) }));
    }).catch(() => {});
    return holder;
  }
  async function sendShots(recipe, shots, jobId) {
    try {
      const refs = [];
      for (const shot of shots) refs.push(assetRef(await api.post("/assets", { from: { result: shot.path }, job_id: jobId }), "image"));
      const slot = recipe.inputs.find(i => i.kind === "images");
      store.prefill({ app: `flow:${recipe.id}`, values: { [slot.id]: refs.map(u => ({ id: u.id, name: u.name })) } });
      navigate(`#/flows/${recipe.id}`);
    } catch (error) { toast(error.message, "err"); }
  }
  async function sendTo(target, result, jobId) {
    try {
      prefillAsset(target, assetRef(await api.post("/assets", { from: { result: result.path }, job_id: jobId }), result.kind));
      navigate(`#/apps/${target.id}`);
    } catch (error) { toast(error.message, "err"); }
  }
  async function lightbox(result, job) {
    // With a known uploaded source (Enquadrar imagem) we reframe that file; otherwise the result itself is the base.
    // Reframing always starts from that original, never from a previous reframe.
    const mine = ++lightboxRequest;
    const state = stateFor(job, result);
    let sourceError = "";
    if (job.app === "frame") {
      try {
        const { source, settings } = await api.get(`/jobs/${encodeURIComponent(job.id)}/frame-source`);
        if (mine !== lightboxRequest) return;
        state.source = source;
        if (!state.ratio && settings) {
          state.ratio = settings.ratio || null;
          state.fit = settings.fit || "Preencher";
          if (settings.focus?.length === 2) state.focus = { x: settings.focus[0], y: settings.focus[1] };
        }
      } catch (error) {
        state.source = null;
        sourceError = error.message || "Não consegui recuperar a imagem original.";
      }
      if (!state.source && !sourceError) sourceError = "A imagem original não está disponível.";
    }
    if (mine !== lightboxRequest) return;
    closeLightbox?.();
    const source = state.source;
    const original = source ? { ...source, kind: "image", path: null } : result;
    let view = "original", busy = false, follower = null;
    const { focus } = state;
    let ratio, fit = state.fit;
    const reframedNow = () => state.reframed || (source ? result : null);
    let free = { x: 0, y: 0 };
    const frameApp = store.apps.find(a => a.id === "frame");
    const ratioField = frameApp?.fields.find(f => f.id === "ratio"), fitField = frameApp?.fields.find(f => f.id === "fit");
    ratio = state.ratio || ratioField?.default;
    const shown = () => (view === "result" && reframedNow()) || original;
    const deliver = () => reframedNow() || original;
    const close = () => {
      follower?.stop(); window.removeEventListener("resize", paintGuide);
      scrim.remove(); document.removeEventListener("keydown", onKey);
      if (closeLightbox === close) closeLightbox = null;
    };
    const onKey = e => e.key === "Escape" && !document.querySelector(".dd-pop:not(.out)") && close();
    document.addEventListener("keydown", onKey);

    const media = h("div", { class: "media" });
    const side = h("div", { class: "side" });
    const guide = h("div", { class: "guide", hidden: true, tabindex: "0", role: "slider", "aria-label": "Posição do enquadramento. Arraste ou use as setas." });
    let img = null;

    // Crop guide over the original: shows what "Preencher" keeps (or the padded frame for "Inteira").
    function paintGuide() {
      const option = ratioField?.options.find(o => o.value === ratio);
      if (!img || view !== "original" || !option?.ratio || original.kind !== "image" || !img.naturalWidth) { guide.hidden = true; return; }
      const box = media.getBoundingClientRect(), scale = Math.min(box.width / img.naturalWidth, box.height / img.naturalHeight);
      const w = img.naturalWidth * scale, hh = img.naturalHeight * scale, target = option.ratio[0] / option.ratio[1];
      const fill = fit === "Preencher";
      const gw = (fill ? w / hh <= target : w / hh > target) ? w : hh * target, gh = gw / target;
      guide.hidden = false;
      guide.classList.toggle("pad", !fill);
      // "free" is how far the window can travel on each axis; focus 0..1 is where it sits inside that range.
      free = { x: Math.abs(w - gw), y: Math.abs(hh - gh) };
      const sign = fill ? 1 : -1, left0 = (box.width - w) / 2, top0 = (box.height - hh) / 2;
      guide.style.width = `${gw}px`; guide.style.height = `${gh}px`;
      guide.style.left = `${left0 + sign * free.x * focus.x}px`;
      guide.style.top = `${top0 + sign * free.y * focus.y}px`;
      guide.classList.toggle("movable", free.x > 1 || free.y > 1);
    }
    let drag = null;
    const nudge = (dx, dy) => {
      const sign = fit === "Preencher" ? 1 : -1;
      if (free.x > 1) focus.x = Math.min(1, Math.max(0, focus.x + sign * dx / free.x));
      if (free.y > 1) focus.y = Math.min(1, Math.max(0, focus.y + sign * dy / free.y));
      paintGuide();
    };
    guide.addEventListener("pointerdown", e => { e.preventDefault(); guide.setPointerCapture(e.pointerId); drag = { x: e.clientX, y: e.clientY }; guide.classList.add("drag"); });
    guide.addEventListener("pointermove", e => { if (!drag) return; nudge(e.clientX - drag.x, e.clientY - drag.y); drag = { x: e.clientX, y: e.clientY }; });
    const endDrag = () => { drag = null; guide.classList.remove("drag"); };
    guide.addEventListener("pointerup", endDrag); guide.addEventListener("pointercancel", endDrag);
    guide.addEventListener("dblclick", () => { focus.x = focus.y = 0.5; paintGuide(); });
    guide.addEventListener("keydown", e => {
      const step = e.shiftKey ? 24 : 6, move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
      if (move) { e.preventDefault(); nudge(...move); }
    });
    function paintMedia() {
      clear(media);
      img = null;
      const item = shown();
      if (item.kind === "video") { media.append(h("video", { src: api.url(item.url), controls: true, autoplay: true, loop: true })); return; }
      img = h("img", { src: api.url(item.url), alt: job.title, onload: paintGuide });
      media.append(img, guide);
      paintGuide();
    }
    function setView(next) { view = next; paintMedia(); paintSide(); }
    async function apply() {
      if (busy) return;
      state.revision++;
      const requested = { ratio, fit, focus: [focus.x, focus.y], format: "PNG" };
      busy = true; paintSide();
      try {
        const upload = source ? source : await api.post("/import", { path: original.path, job_id: job.id });
        const started = await api.post("/jobs", { app: "frame", params: { image: [upload.id], ...requested } });
        const out = await new Promise((resolve, reject) => {
          follower = api.follow(started.id, snap => {
            if (!isFinal(snap.status)) return;
            follower?.stop();
            const first = (snap.results || []).find(r => r.kind === "image");
            if (snap.status === "concluído" && first) resolve(first);
            else reject(new Error(snap.message || "Não foi possível reenquadrar."));
          });
        });
        state.reframed = out; state.resultJobId = started.id;
        state.ratio = ratio = requested.ratio;
        state.fit = fit = requested.fit;
        [focus.x, focus.y] = requested.focus;
        view = "result";
        persist(job, result, state);
        if (current?.id === job.id) finished(job);
        store.refreshJobs().catch(() => {});
      } catch (error) { toast(error.message, "err"); }
      busy = false; paintMedia(); paintSide();
    }
    const picked = () => { view = "original"; paintMedia(); paintSide(); };
    function paintSide() {
      clear(side);
      const item = deliver();
      const canReframe = !sourceError && original.kind === "image" && frameApp && !frameApp.blocked;
      side.append(h("h3", null, job.title), h("p", { class: "mono dim" }, `${item.name} · ${fmtBytes(item.size || 0)}`),
        h("a", { class: "btn primary", href: api.url(item.url), download: item.name }, icon("download", "sm"), reframedNow() ? "Baixar reenquadrada" : "Baixar original"));
      if (sourceError) side.append(h("p", { class: "hint", role: "status" }, sourceError));
      if (canReframe) {
        side.append(h("div", { class: "reframe" },
          h("div", { class: "label" }, h("span", null, "Reenquadrar")),
          dropdown(ratioField.options, ratio, v => { ratio = state.ratio = v; focus.x = focus.y = 0.5; if (view !== "original") picked(); else paintGuide(); }, { label: "Proporção" }),
          dropdown(fitField.options, fit, v => { fit = state.fit = v; if (view !== "original") picked(); else paintGuide(); }, { label: "Encaixe" }),
          h("p", { class: "hint" }, fit === "Preencher" ? "Arraste o contorno sobre a imagem original para escolher o que fica; o resto é cortado. Duplo clique centraliza." : "A imagem original entra inteira. Arraste o contorno para escolher onde ela fica no quadro."),
          h("button", { class: "btn", type: "button", disabled: busy, onclick: apply }, icon(busy ? "refresh" : "crop", "sm"), busy ? "Reenquadrando…" : "Aplicar enquadramento"),
          reframedNow() ? h("div", { class: "seg" }, [["original", "Ver original"], ["result", "Ver reenquadrada"]].map(([v, text]) =>
            h("button", { type: "button", "aria-pressed": String(view === v), onclick: () => setView(v) }, text))) : null,
          state.reframed ? h("button", { class: "btn ghost sm", type: "button", disabled: busy, onclick: () => {
            state.revision++;
            state.reframed = null; state.resultJobId = null;
            persist(job, result, state);
            if (current?.id === job.id) finished(job);
            setView("original");
          } }, icon("x", "sm"), "Descartar reenquadramento") : null));
      }
      side.append(sendMenu(item, item === state.reframed ? state.resultJobId : job.id), h("button", { class: "btn ghost", type: "button", onclick: close }, "Fechar"));
    }
    const scrim = h("div", { class: "scrim", onclick: e => e.target === scrim && close() },
      h("div", { class: "lightbox", role: "dialog", "aria-label": job.title }, media, side));
    paintMedia(); paintSide();
    window.addEventListener("resize", paintGuide);
    document.body.append(scrim);
    closeLightbox = close;
  }

  // ---------- run ----------
  function missing() {
    const list = [];
    for (const f of app.fields) {
      if (app.id === "storyboard" && f.id === "story") continue;
      if (f.required && f.type === "switch" ? !values[f.id] : f.required && !String(values[f.id] ?? "").trim()) list.push(f.label);
      if (f.type === "lights" && values[f.id].length < (f.min || 0)) list.push("uma luz");
      if (f.type === "boxes" && !f.optional && values.mode !== "edit_instruction") {
        const maskAllowed = app.fields.some(x => x.id === "mask") && values.engine !== "moss";  // a drawn-over mask can replace the boxes, except for MOSS
        if (!values[f.id].length && !(maskAllowed && (values.mask || []).some(u => !u.pending))) list.push(maskAllowed ? "uma caixa ou uma máscara" : "pelo menos uma caixa");
      }
      if (f.type === "files") {
        const need = f.id === "refs" ? Math.min(f.min || 0, currentModel()?.refs ?? 9) : f.min || 0;
        const ready = values[f.id].filter(u => !u.pending).length;
        if (ready < need) list.push(`${f.label} (${ready}/${need})`);
        if (values[f.id].some(u => u.pending)) list.push("aguardando envio");
      }
    }
    if (retouch && !values.strokes.length) list.push("pelo menos um traço na máscara");
    if (app.id === "storyboard" && (!Array.isArray(values.shot_plan?.shots) || values.shot_plan.shots.length < 2 || values.shot_plan.shots.length > 6 || values.shot_plan.shots.some(s => !s.title.trim() || s.title.trim().length > 40 || !s.prompt.trim() || s.prompt.trim().length > 600))) list.push("2 a 6 planos com título (até 40 caracteres) e descrição (até 600)");
    return list;
  }
  refresh.push(() => {
    const need = missing();
    runButton.disabled = app.blocked || need.length > 0;
    missingLine.textContent = app.blocked ? app.blocked_reason : need.length ? `Falta: ${need.join(", ")}` : "";
  });

  async function run() {
    if (runButton.disabled) return;
    runButton.disabled = true;
    const params = {};
    for (const f of app.fields) {
      if (f.type === "files") params[f.id] = values[f.id].map(u => u.id);
      else params[f.id] = values[f.id];
    }
    try {
      const job = await api.post("/jobs", { app: app.id, params });
      store.lastJob(app.id, job.id);
      watch(job);
      if (retouch) stage.scrollIntoView({ block: "nearest" });
      store.refreshJobs().catch(() => {});
    } catch (error) { toast(error.message, "err"); }
    rerun();
  }
  function watch(job) {
    stage.hidden = false;
    follower?.stop();
    current = job;
    isFinal(job.status) ? finished(job) : running(job);
    if (isFinal(job.status)) return;
    follower = api.follow(job.id, snapshot => {
      current = snapshot;
      if (isFinal(snapshot.status)) { finished(snapshot); store.refreshJobs().catch(() => {}); }
      else if (stage._update) stage._update(snapshot);
      else running(snapshot);
    });
  }
  async function cancel(jobId) {
    try {
      const result = await api.post(`/jobs/${jobId}/cancel`);
      if (!result.cancelled) toast("Este job já está finalizando ou terminou.");
    } catch (error) { toast(error.message, "err"); }
  }

  // ---------- assemble ----------
  const main = app.fields.filter(f => !f.advanced && !f.manual), extra = app.fields.filter(f => f.advanced), manualFields = app.fields.filter(f => f.manual);
  // Parameters that belong to Manual live inside the Manual panel; those tied to specific models hide when the model has no use for them.
  for (const f of manualFields) {
    const node = control(f);
    if (!node) continue;
    const wrap = h("div", { class: "param" }, node);
    if (f.models) modelListeners.push(() => { wrap.hidden = !f.models.includes(values.model); });
    manualParams.append(wrap);
  }
  // Visible fields are grouped by `section` so the panel reads as a few labelled blocks instead of one long list.
  const sections = [];
  for (const f of main) {
    const name = f.section || "";
    if (!sections.length || sections.at(-1).name !== name) sections.push({ name, fields: [] });
    sections.at(-1).fields.push(f);
  }
  const hasSlots = app.fields.some(f => f.id === "slots");
  const sectionNodes = {};
  function modeAwareControl(f) {
    if (app.id === "chroma" && (f.id === "background_in" || f.id === "background_loop")) {
      const isLoop = f.id === "background_loop";
      const input = h("input", isLoop
        ? { type: "checkbox", checked: !!values[f.id], onchange: () => { values[f.id] = input.checked; rerun(); } }
        : { class: "input", type: "number", min: 0, step: 0.01, value: values[f.id] || 0, oninput: () => {
          values[f.id] = input.value === "" ? 0 : Number(input.value);
          if (values[f.id] !== 0) values.background_loop = false;
          rerun();
        } });
      const wrap = h("div", null, isLoop ? h("label", { class: "switch" }, h("span", null, f.label), input)
        : field(f.label, input, f.help));
      refresh.push(() => {
        const video = values.background?.[0]?.kind === "video";
        wrap.hidden = !video;
        if (!video) { values.background_in = 0; values.background_loop = false; }
        if (isLoop) { input.checked = !!values.background_loop; input.disabled = Number(values.background_in) !== 0; }
        else if (!video) input.value = "0";
      });
      return wrap;
    }
    const node = control(f);
    if (!node || app.id !== "chroma") return node;
    if (["key_color", "similarity", "blend", "despill"].includes(f.id)) {
      const wrap = h("div", null, node);
      refresh.push(() => { wrap.hidden = (values.external_matte || []).length > 0; });
      return wrap;
    }
    if (f.id === "external_matte") {
      const status = h("p", { class: "hint", role: "status" });
      refresh.push(() => { status.textContent = (values.external_matte || []).length
        ? "A máscara externa define o recorte. Os ajustes de cor ficam ocultos enquanto ela estiver selecionada."
        : "Sem máscara externa, o recorte usa a cor do fundo."; });
      return h("div", { class: "stack" }, node, status);
    }
    return node;
  }
  function storyboardEditor() {
    const frames = [["", "Automático"], ["wide", "Geral"], ["medium", "Plano médio"], ["close", "Close-up"], ["ecu", "Detalhe"], ["ots", "Sobre o ombro"], ["low", "Contra-plongée"], ["high", "Plongée"], ["top", "Zenital"]];
    const blank = () => ({ title: "", prompt: "", framing: null });
    if (!Array.isArray(values.shot_plan?.shots)) values.shot_plan = { shots: [blank(), blank()] };
    const list = h("div", { class: "storyboard-list" });
    const status = h("p", { class: "hint", role: "status" });
    let revision = 0, pending = false;
    const changed = () => { revision++; rerun(); };
    const paint = () => {
      clear(list);
      const shots = values.shot_plan.shots;
      shots.forEach((shot, i) => {
        const title = h("input", { class: "input", maxlength: 40, value: shot.title, placeholder: "Título do plano", "aria-label": `Título do plano ${i + 1}`, oninput: e => { shot.title = e.currentTarget.value; changed(); } });
        const prompt = h("textarea", { class: "input", maxlength: 600, rows: 3, value: shot.prompt, placeholder: "Quem, ação, cenário e luz", "aria-label": `Descrição do plano ${i + 1}`, oninput: e => { shot.prompt = e.currentTarget.value; changed(); } });
        const framing = h("select", { "aria-label": `Enquadramento do plano ${i + 1}`, onchange: e => { shot.framing = e.currentTarget.value || null; changed(); } }, ...frames.map(([value, label]) => h("option", { value }, label)));
        framing.value = shot.framing || "";
        const move = delta => { const other = i + delta; [shots[i], shots[other]] = [shots[other], shots[i]]; changed(); paint(); };
        list.append(h("div", { class: "storyboard-shot" }, h("div", { class: "row" }, h("strong", null, `Plano ${i + 1}`),
          h("button", { type: "button", class: "btn sm", disabled: i === 0, "aria-label": `Subir plano ${i + 1}`, onclick: () => move(-1) }, "↑"),
          h("button", { type: "button", class: "btn sm", disabled: i === shots.length - 1, "aria-label": `Descer plano ${i + 1}`, onclick: () => move(1) }, "↓"),
          h("button", { type: "button", class: "btn sm", disabled: shots.length <= 2, onclick: () => { shots.splice(i, 1); changed(); paint(); } }, "Remover")), title, prompt, framing));
      });
      add.disabled = shots.length >= 6;
    };
    const add = h("button", { type: "button", class: "btn sm", onclick: () => { values.shot_plan.shots.push(blank()); changed(); paint(); } }, "Adicionar plano");
    const propose = h("button", { type: "button", class: "btn sm", onclick: async () => {
      if (pending) return;
      if (!String(values.story || "").trim()) { status.textContent = "Escreva a história para pedir uma proposta."; return; }
      pending = true; propose.disabled = true; status.textContent = "Preparando proposta de planos…";
      const before = revision;
      try {
        const result = await api.post("/storyboard/plan", { story: values.story, shots: Number(values.shots) });
        if (revision !== before) { status.textContent = "A proposta chegou, mas suas edições foram mantidas. Peça outra proposta se quiser substituí-las."; return; }
        if (!Array.isArray(result.shots) || result.shots.length < 2 || result.shots.length > 6 || result.shots.some(s => typeof s.title !== "string" || typeof s.prompt !== "string" || !frames.some(([value]) => value === (s.framing || "")))) throw new Error("A proposta recebida é inválida.");
        values.shot_plan = { shots: result.shots.map(s => ({ title: s.title, prompt: s.prompt, framing: s.framing || null })) };
        changed(); paint(); status.textContent = "Proposta pronta. Revise os planos antes de gerar imagens.";
      } catch (error) { status.textContent = `Não foi possível propor planos: ${error.message}`; }
      finally { pending = false; propose.disabled = false; }
    } }, "Propor planos com IA");
    paint();
    return h("section", { class: "storyboard-editor", "aria-label": "Editor de planos" }, h("h4", null, "Planos"),
      h("p", { class: "hint" }, "Crie os planos ou peça uma proposta. A geração de imagens acontece depois."), propose, status, list, add);
  }
  const blocks = sections.map(sec => {
    const nodes = [];
    for (const f of sec.fields) {
      const node = modeAwareControl(f);
      if (node) nodes.push(node);
      if (app.id === "storyboard" && f.id === "shots") nodes.push(storyboardEditor());
      if (f.id === "model" && hasSlots) nodes.push(manualWrap);
    }
    sectionNodes[sec.name] = nodes;
    return h("section", { class: "fsec" }, sec.name ? h("h4", { class: "fsec-title" }, sec.name) : null, ...nodes);
  });
  function backgroundKeyframeEditor() {
    const list = h("div", { class: "stack" });
    const status = h("p", { class: "hint", role: "status" });
    if (!Array.isArray(values.background_keyframes)) values.background_keyframes = [];
    const paint = () => {
      clear(list);
      const keys = values.background_keyframes;
      keys.forEach((key, index) => {
        const controls = [["time", "Tempo (s)", 0, null, .01], ["x", "Posição horizontal", 0, 1, .01],
          ["y", "Posição vertical", 0, 1, .01], ["zoom", "Zoom", 1, 2, .01]].map(([name, label, min, max, step]) => {
          const input = h("input", { class: "input", type: "number", min, ...(max === null ? {} : { max }), step,
            value: key[name], "aria-label": `${label} da chave ${index + 1}`, onchange: event => {
              const raw = event.currentTarget.value;
              const value = name === "time" ? Math.round(Number(raw) * 1e6) / 1e6 : Number(raw);
              if (!raw || !Number.isFinite(value) || value < min || (max !== null && value > max) ||
                  (name === "time" && (value <= 0 || keys.some((item, i) => i !== index && item.time === value)))) {
                status.textContent = name === "time" ? "Use um tempo positivo diferente das outras chaves." : `Use ${label.toLowerCase()} entre ${min} e ${max}.`;
                event.currentTarget.value = key[name]; return;
              }
              key[name] = value;
              keys.sort((a, b) => a.time - b.time);
              status.textContent = ""; paint(); rerun();
            } });
          return field(label, input);
        });
        list.append(h("div", { class: "storyboard-shot" }, h("div", { class: "row" }, h("strong", null, `Chave ${index + 1}`),
          h("button", { type: "button", class: "btn sm", onclick: () => { keys.splice(index, 1); status.textContent = ""; paint(); rerun(); } }, "Remover")),
          h("div", { class: "row" }, ...controls)));
      });
      add.disabled = keys.length >= 12;
    };
    const add = h("button", { type: "button", class: "btn sm", onclick: () => {
      const keys = values.background_keyframes;
      if (keys.length >= 12) return;
      const last = keys.at(-1);
      keys.push({ time: last ? Math.round((last.time + .5) * 1e6) / 1e6 : .5,
        x: last?.x ?? .5, y: last?.y ?? .5, zoom: last?.zoom ?? 1 });
      status.textContent = "Confirme que o tempo está dentro da tomada."; paint(); rerun();
    } }, "Adicionar chave intermediária");
    binders.background_keyframes = value => { values.background_keyframes = Array.isArray(value) ? structuredClone(value) : []; paint(); };
    paint();
    return h("div", { class: "stack" }, h("p", { class: "hint" }, "As chaves intermediárias usam segundos da tomada e ficam entre o primeiro e o último quadro."), list, add, status);
  }
  const motionFields = app.id === "chroma" ? extra.filter(f => /^background_(start|end)_/.test(f.id)) : [];
  const extraNodes = extra.filter(f => !motionFields.includes(f)).map(modeAwareControl).filter(Boolean);
  if (motionFields.length) {
    extraNodes.unshift(h("section", { class: "fsec", "aria-label": "Movimento do cenário" },
      h("h4", { class: "fsec-title" }, "Movimento do cenário"),
      h("p", { class: "hint" }, "A posição usa a área disponível acima de 1×. Zero escolhe a esquerda ou o topo e 1 escolhe a direita ou a base."),
      motionFields.map(modeAwareControl),
      app.fields.some(f => f.id === "background_keyframes") ? backgroundKeyframeEditor() : null));
  }

  if (setField) {
    // ---- Dock layout (image apps): one prompt bar at the bottom, settings behind chips, results above.
    // The same controls as the classic panel, moved into popovers, so nothing about the form logic changes.
    const open = { current: null };
    const closeAll = () => { open.current?.close(); };
    const chipDefs = [];
    const pop = (name, glyph, nodes, summary, wide = false) => {
      const panel = h("div", { class: `dock-pop${wide ? " wide" : ""}`, role: "dialog", "aria-label": name, hidden: true }, ...nodes);
      const label = h("span", { class: "chip-sum" });
      const button = h("button", { class: "dock-chip", type: "button", "aria-haspopup": "dialog", "aria-expanded": "false", onclick: () => toggle() }, icon(glyph, "sm"), h("span", { class: "chip-name" }, name), label);
      const wrap = h("div", { class: "dock-chip-wrap" }, button, panel);
      let anchor = null;
      const api2 = { close() { anchor?.destroy(); anchor = null; panel.hidden = true; button.setAttribute("aria-expanded", "false"); if (open.current === api2) open.current = null; } };
      function toggle() {
        if (!panel.hidden) { api2.close(); return button.focus(); }
        closeAll();
        panel.hidden = false; button.setAttribute("aria-expanded", "true"); open.current = api2;
        anchor = anchorPopover(button, panel);
        panel.querySelector("input, select, textarea, button")?.focus({ preventScroll: true });
      }
      cleanups.push(() => api2.close());
      chipDefs.push(() => { label.textContent = summary(); });
      return wrap;
    };
    const optLabel = (id, value) => app.fields.find(f => f.id === id)?.options?.find(o => o.value === value)?.label || value;
    const chips = [
      pop("Modelo", "cube", [...(sectionNodes["Modelo"] || [])], () => `${values.set === "Manual" ? "Manual" : values.set} · ${modelTitle(values.model)}`, true),
      pop("Formato", "frame", [...(sectionNodes["Formato"] || [])], () => `${optLabel("aspect", values.aspect).replace(/ ·.*$/, "")} · ${optLabel("quality", values.quality)} · ${values.variations}×`),
      sectionNodes["Estilo"] ? pop("Estilo", "sparkle", [...sectionNodes["Estilo"]], () => { const on = (values.loras || []).filter(l => l.on !== false).length; return on ? `${on} LoRA${on > 1 ? "s" : ""} ativa${on > 1 ? "s" : ""}` : "nenhuma ativa"; }) : null,
      extraNodes.length ? pop("Mais", "sliders", extraNodes, () => "") : null,
    ].filter(Boolean);
    refresh.push(() => chipDefs.forEach(fn => fn()));
    const outside = e => { if (open.current && !e.target.closest(".dock-chip-wrap, .dock-pop, .dd-pop, .sr-overlay")) closeAll(); };
    document.addEventListener("pointerdown", outside, true);
    cleanups.push(() => document.removeEventListener("pointerdown", outside, true));
    const onEsc = e => { if (e.key === "Escape" && open.current) { closeAll(); e.stopPropagation(); } };
    document.addEventListener("keydown", onEsc);
    cleanups.push(() => document.removeEventListener("keydown", onEsc));

    const pedido = sectionNodes["Pedido"] || [];
    const promptField = pedido[0], refsField = pedido[1];
    const promptArea = promptField?.querySelector("textarea");
    if (promptArea) { promptArea.placeholder = `${app.fields.find(f => f.id === "prompt")?.label || "Descreva a imagem"}…`; promptArea.rows = 1; }
    const fileInput = refsField?.querySelector("input[type=file]");
    const attach = h("button", { class: "dock-attach", type: "button", "aria-label": "Anexar imagens de referência", title: "Anexar referências", onclick: () => fileInput?.click() }, icon("plus"));
    const dock = h("div", { class: "dock" },
      refsField ? h("div", { class: "dock-refs" }, refsField) : null,
      h("div", { class: "dock-bar" }, attach, promptField, runButton),
      h("div", { class: "dock-meta" }, h("div", { class: "dock-chips" }, chips), h("div", { class: "dock-notes" }, advice, missingLine)));
    dock.addEventListener("dragover", e => { e.preventDefault(); dock.classList.add("over"); });
    dock.addEventListener("dragleave", () => dock.classList.remove("over"));
    dock.addEventListener("drop", e => {
      e.preventDefault(); dock.classList.remove("over");
      if (!fileInput || !e.dataTransfer.files.length) return;
      const transfer = new DataTransfer();
      [...e.dataTransfer.files].forEach(f => transfer.items.add(f));
      fileInput.files = transfer.files; fileInput.dispatchEvent(new Event("change", { bubbles: true }));
    });

    // Earlier results of this app, newest first: click to bring one back to the stage.
    const recents = h("div", { class: "recents", "aria-label": "Resultados anteriores" });
    // Keyed by job + file: a poll that changes nothing touches nothing, so thumbnails never remount or flicker.
    const paintRecents = () => {
      const done = (store.jobs || []).filter(j => j.app === app.id && j.status === "concluído").flatMap(j => j.results.filter(r => r.kind === "image").slice(0, 1).map(r => ({ r, j }))).slice(0, 14);
      recents.hidden = !done.length;
      reconcile(recents, done, {
        key: ({ r, j }) => `${j.id}|${bareUrl(r.url)}`,
        sig: ({ r, j }) => `${j.title}|${bareUrl(r.url)}`,
        create: ({ r, j }) => h("button", { class: "recent", type: "button", title: j.title, onclick: () => { api.get(`/jobs/${j.id}`).then(watch); } },
          h("img", { src: api.url(r.url), alt: j.title, loading: "lazy" })),
        update: (node, { j }) => node.classList.toggle("on", current?.id === j.id)
      });
    };
    const onJobs = () => paintRecents();
    events.addEventListener("jobs", onJobs);
    cleanups.push(() => events.removeEventListener("jobs", onJobs));
    (store.jobs?.length ? Promise.resolve() : store.refreshJobs()).then(paintRecents).catch(() => {});

    root.append(h("div", { class: "appview dock-layout" },
      h("div", { class: "dock-top" }, h("a", { class: "crumb", href: "#/apps" }, icon("chevron-left", "sm"), "Apps"),
        h("div", { class: "dock-title" }, appGlyph(app.id, "sm"), h("h2", null, app.title), starButton("app", app.id, { title: app.title })), usesBar),
      stage, recents, dock));
    root.classList.add("dock-view");
  } else {
    root.append(
      h("a", { class: "crumb", href: "#/apps" }, icon("chevron-left", "sm"), "Apps"),
      h("div", { class: "appview" },
        h("section", { class: "panel controls" },
          h("div", { class: "head" }, h("div", { class: "title" }, appGlyph(app.id), h("h2", null, app.title), starButton("app", app.id, { title: app.title })), h("p", { class: "muted" }, app.tagline), usesBar),
          h("div", { class: "scroll" }, blocks, extra.length ? h("details", { class: "more", open: !!reopened },
            h("summary", null, h("span", null, "Ajustes avançados"), icon("chevron-down", "sm")), h("div", { class: "body" }, extraNodes)) : null),
          h("div", { class: "foot" }, advice, missingLine, runButton)),
        retouch ? h("div", {class: "matte-workspace"}, retouch.el, stage) : stage));
  }
  // A model carried in from another app wins over the default Conjunto, so nothing is switched behind the user's back.
  if (setField) {
    const r = recipeOf(values.set);
    if (prefill.model && r && prefill.model !== r.model) { values.set = "Manual"; setPick.set("Manual"); paintSummary(); onModelChange(); loadSlots(); }
    else applySet();
  } else onModelChange();
  rerun();
  idle();
  const last = store.lastJob(app.id);
  if (reopened?.job) watch(reopened.job);
  else if (!reopened && last && !prefill.video?.length) api.get(`/jobs/${last}`).then(job => { if (!current) watch(job); }).catch(error => {
    if (error.status === 404 && store.lastJob(app.id) === last) store.lastJob(app.id, null);
  });
  return { el: root, destroy() { follower?.stop(); clearInterval(tick); stopVideoReview?.(); cleanups.forEach(fn => fn()); } };
}
