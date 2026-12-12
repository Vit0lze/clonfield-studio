// Cinema: open or start a short, put Library assets on it in order, set durations, swap takes, switch cuts, export and see what
// was re-rendered and what came from the cache. Every edit is saved at once and gets a revision number; every export records the
// revision it rendered, so the screen can always say which version is being edited and which one is being watched.
// Gestures borrowed from the studied projects (docs/V9_CINEMA_TELA.md): cuts as saved variants of one project (ComfyArt),
// takes compared side by side on the shot (Creativefield), the spoken line attached to its shot (Imagination Studio),
// audio as lanes under one time ruler (Panorama Stickers), and after export only what changed is lit (Paint a Plate).
import { api, store } from "../api.js";
import { h, icon, clear, toast, seg } from "../ui.js";

const LANES = [["voice", "Voz"], ["music", "Música"], ["sfx", "Efeitos"]];
const FINAL = ["concluído", "falhou", "cancelado", "travado"];
const VISUAL = new Set(["video", "image", "character"]);
const TRACKS = { voice: ["Voz", "igual em todos os cortes"], music: ["Música", "só neste corte"], sfx: ["Efeitos", "só neste corte"] };
// Element.append writes null as the text "null": optional pieces are dropped here instead.
const fill = (el, ...kids) => { clear(el).append(...kids.flat().filter(k => k != null && k !== false)); return el; };
const secs = s => `${Number(s).toLocaleString("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} s`;
const exact = s => `${Number(s).toLocaleString("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 2 })} s`;  // entry times: 9,25 s, not 9,3 s
const clock = t => new Date(t * 1000).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
const stepLabel = step => {
  if (step.startsWith("video:")) return step.slice(6);
  if (step.startsWith("source:")) return `tomada de ${step.slice(7)}`;
  return { picture: "junção da imagem", mix: "mix", "stem:voice": "trilha voz", "stem:music": "trilha música", "stem:sfx": "trilha efeitos" }[step] || step;
};

function soundMeasure(value, targetPeak = -1.5) {
  if (!value) return null;
  const localized = number => number.toLocaleString("pt-BR", { maximumFractionDigits: 2 });
  const unavailable = { silent: "Sem sinal audível", too_short: "Trecho curto para medir loudness integrado",
    below_gate: "Sinal abaixo do limiar de loudness integrado", unavailable: "Loudness integrado indisponível" };
  const status = value.status || (value.I <= -70 ? (value.true_peak == null ? "silent" : "unavailable") : "measured");
  const peak = Number.isFinite(value.true_peak) ? `Pico ${localized(value.true_peak)} dBTP` : null;
  const level = status === "measured" && Number.isFinite(value.I) ? `${localized(value.I)} LUFS` : unavailable[status];
  const exceeds = (value.peak_over_target ?? (Number.isFinite(value.true_peak) && value.true_peak > targetPeak));
  return h("p", { class: exceeds ? "cine-stale" : "muted" }, [level, peak,
    exceeds ? `Acima do alvo de ${localized(targetPeak)} dBTP` : null].filter(Boolean).join(" · "));
}

// Apply the source crop, then center-cover it to the project's frame.
function framingPreview(version, crop, cls, frameSize = [16, 9], start = 0) {
  let rectangle = crop;
  const isImage = (version.mime || "").startsWith("image/");
  const duration = Number(version.media?.duration_s);
  const when = duration > 0 ? Math.min(start, Math.max(0, duration - 0.02)) : start;
  const media = isImage ? h("img", { src: api.url(version.url), alt: "", loading: "lazy" }) : h("video", {
    src: `${api.url(version.url)}#t=${Math.max(0, when)}`, muted: true, preload: "metadata",
  });
  const frame = h("div", { class: `cine-frame ${cls}` }, media);
  frame.style.aspectRatio = `${frameSize[0]} / ${frameSize[1]}`;
  const place = () => {
    const [x, y, w, hgt] = rectangle || [0, 0, 1, 1];
    const sw = (isImage ? media.naturalWidth : media.videoWidth) || version.media?.display_width || version.media?.width;
    const sh = (isImage ? media.naturalHeight : media.videoHeight) || version.media?.display_height || version.media?.height;
    if (!sw || !sh) return;
    const [fw, fh] = frameSize, scale = Math.max(fw / (sw * w), fh / (sh * hgt));
    Object.assign(media.style, { position: "absolute", width: `${100 * sw * scale / fw}%`, height: `${100 * sh * scale / fh}%`,
      left: `${-100 * (x * sw * scale + (sw * w * scale - fw) / 2) / fw}%`,
      top: `${-100 * (y * sh * scale + (sh * hgt * scale - fh) / 2) / fh}%`, objectFit: "fill" });
  };
  media.addEventListener(isImage ? "load" : "loadedmetadata", place);
  place();
  return { frame, show: next => { rectangle = next; place(); } };
}

const framed = (...args) => framingPreview(...args).frame;
const aspectOf = version => {
  const m = version?.media;
  const width = m?.display_width || m?.width, height = m?.display_height || m?.height;
  return width > 0 && height > 0 ? width / height : null;
};

// Clips that overlap go to separate rows; opacity follows the clip gain, so a sound that comes forward reads brighter.
function rows(clips) {
  const ends = [];
  return clips.map(c => {
    let row = ends.findIndex(end => end <= c.at + 0.01);
    if (row < 0) { row = ends.length; ends.push(0); }
    ends[row] = c.at + c.dur;
    return { ...c, row };
  });
}

export async function cinemaView(projectId, navigate) {
  const root = h("div", { class: "view cinema" });
  const destroy = projectId ? await editor(root, projectId, navigate) : (await list(root, navigate), null);
  return { el: root, destroy };
}

async function list(root, navigate) {
  const items = await api.get("/cinema/projects");
  const title = h("input", { type: "text", placeholder: "Nome do novo filme", maxlength: 80, "aria-label": "Nome do novo filme", "data-new-title": "" });
  const create = h("button", { class: "btn primary", type: "submit", "data-act": "create" }, icon("plus", "sm"), "Novo projeto");
  const form = h("form", { class: "cine-new", onsubmit: async event => {
    event.preventDefault();
    create.disabled = true;
    try {
      const made = await api.post("/cinema/projects", { title: title.value });
      if (made.detail) throw new Error(made.detail);
      navigate(`#/cinema/${made.id}`);
    } catch (error) { toast(error.message, "err"); create.disabled = false; }
  } }, title, create);
  root.append(h("div", { class: "section-head" }, h("div", null, h("h2", null, "Cinema"),
    h("p", null, "Monte curtas com versões fixadas. Ao trocar uma tomada, o Cinema reaproveita os planos que ficaram iguais."))), form,
    items.length ? h("div", { class: "cine-list" }, items.map(p => h("a", { class: "cine-project", href: `#/cinema/${p.id}`, "data-project": p.id },
      icon("film"), h("div", null, h("h3", null, p.title),
        h("p", { class: "muted" }, p.shots ? `${p.shots} planos · ${secs(p.duration_s)} · ${p.cuts.length} ${p.cuts.length === 1 ? "corte" : "cortes"} · revisão ${p.revision}` : "vazio · comece adicionando planos")))))
      : h("div", { class: "empty" }, icon("film"), h("h3", null, "Nenhum projeto de cinema"), h("p", null, "Dê um nome e crie o primeiro.")));
}

async function editor(root, projectId, navigate) {
  let project;
  try { project = await api.get(`/cinema/projects/${projectId}`); } catch (error) {
    root.append(h("div", { class: "empty" }, icon("alert"), h("h3", null, "Projeto não encontrado"), h("p", null, error.message), h("a", { class: "btn", href: "#/cinema" }, "Voltar")));
    return;
  }
  let follow = null, running = null, exporting = false, destroyed = false, pickerRevision = 0;
  let edits = Promise.resolve(), editRevision = 0, pendingEdits = 0;
  const failedEdits = new Set();
  let watching = null;                   // the last FINISHED export: { entry, films, ab, active }
  let picking = false, video = null;
  let editorial = false;
  let captionTrackUrl = null, captionTrackKey = null, captionRequest = null, captionsVisible = false, captionSelection = null;
  const exportFiles = new Map();
  const progress = h("progress", { max: 1, value: 0 }), progressLine = h("p", { class: "muted" }, "Na fila de CPU…");

  const head = h("div", { class: "section-head" });
  const bar = h("div", { class: "cine-bar" });
  const ruler = h("div", { class: "cine-ruler", "aria-label": "Linha do tempo" });
  const picker = h("section", { class: "cine-picker" });
  const sound = h("section", { class: "cine-sound", "aria-label": "Som" });
  const captions = h("section", { class: "cine-sound", "aria-label": "Legendas" });
  let captionDraft = null, captionBase = null, captionSaving = false, captionDirty = false;
  let soundPicking = false, newCut = false;
  const shots = h("ol", { class: "cine-shots", "aria-label": "Planos na ordem" });
  const exportBox = h("section", { class: "cine-export", "aria-live": "polite" });
  const ab = h("section", { class: "cine-ab" });

  const cut = () => project.cuts_view[project.cut];
  const total = () => Math.max(project.duration_exact_s ?? project.duration_s, 0.001);
  const pct = t => `${(100 * t / total()).toFixed(3)}%`;
  const goodEntry = () => project.exports.find(e => e.job_id === project.last_good) || null;
  const versionNumber = id => { for (const s of project.shots) { const v = (s.versions || []).find(x => x.version_id === id); if (v) return v.number; } return "?"; };

  async function edit(path, body, okMessage) {
    editRevision++;
    pendingEdits++;
    if (!destroyed) paintBar();
    edits = edits.then(async () => {
      try {
        const fields = typeof body === "function" ? body() : body;
        const next = await api.post(`/cinema/projects/${projectId}${path}`, { expected_revision: project.revision, ...fields });
        if (next.detail) throw new Error(next.detail);
        if (next.revision >= project.revision) project = next;
        failedEdits.delete(path);
        if (!destroyed && okMessage) toast(okMessage);
      } catch (error) {
        if (path !== "/history") failedEdits.add(path);
        if (!destroyed && error.status === 409) {
          const fresh = await api.get(`/cinema/projects/${projectId}`).catch(() => null);
          if (fresh && fresh.revision >= project.revision) project = fresh;
        }
        if (!destroyed) toast(error.message, "err");
      }
      pendingEdits--;
      if (!destroyed) paintAll();
    });
    return edits;
  }

  function paintHead() {
    const last = project.history?.[project.history.length - 1];
    fill(head, h("div", null, h("a", { class: "muted", href: "#/cinema" }, "← Cinema"), h("h2", null, project.title),
      h("p", null, project.shots.length ? `${project.shots.length} planos · ${secs(project.duration_s)}` : "Sem planos ainda"),
      h("p", { class: "cine-rev", "data-revision": project.revision }, h("b", null, `Editando revisão ${project.revision}`),
        ` · salvo às ${clock(project.updated)}`, last ? ` · ${last.what}` : "")));
  }

  function paintBar() {
    const cuts = Object.entries(project.cuts_view);
    const choose = cuts.length > 1 ? seg(cuts.map(([id, c]) => ({ value: id, label: c.label })), project.cut, value => edit("/cut", { cut: value })) : h("b", null, cut().label);
    if (cuts.length > 1) choose.setAttribute("aria-label", "Corte");
    const blocked = !project.shots.length || !!running || exporting || pendingEdits > 0 || captionDirty;
    const historyBlocked = pendingEdits > 0 || captionDirty || captionSaving;
    const historyButton = (action, label) => h("button", { class: "btn", type: "button", "data-act": action,
      disabled: historyBlocked || !project.history_actions?.[action],
      onclick: () => edit("/history", { action, expected_revision: project.revision },
        action === "undo" ? "Edição desfeita." : "Edição refeita.") }, label);
    const add = h("button", { class: "btn", type: "button", "data-act": "add", "aria-expanded": String(picking), onclick: () => { picking = !picking; paintPicker(); paintBar(); } }, icon("plus", "sm"), "Adicionar planos");
    const one = h("button", { class: "btn primary", type: "button", "data-act": "export-one", disabled: blocked, onclick: () => exportCuts([project.cut]) }, icon("download", "sm"), cuts.length > 1 ? "Exportar este corte" : "Exportar");
    const both = cuts.length > 1 ? h("button", { class: "btn", type: "button", "data-act": "export-ab", disabled: blocked, onclick: () => exportCuts(cuts.map(([id]) => id)) }, icon("layers", "sm"), cuts.length > 2 ? `Exportar os ${cuts.length} cortes` : "Exportar A e B") : null;
    // More than two cuts: an A/B session is this cut (A) against one other (B), chosen here.
    let pair = null;
    if (cuts.length > 2) {
      pair = h("select", { class: "cine-anchor", "data-act": "export-pair", disabled: blocked, "aria-label": "Exportar A/B: este corte e outro" },
        h("option", { value: "" }, "Exportar A/B com…"), cuts.filter(([id]) => id !== project.cut).map(([id, c]) => h("option", { value: id }, `${cut().label} × ${c.label}`)));
      pair.addEventListener("change", () => pair.value && exportCuts([project.cut, pair.value]));
    }
    const packageOption = h("label", { class: "cine-editorial-option" }, h("input", { type: "checkbox", checked: editorial, disabled: blocked, onchange: e => { editorial = e.currentTarget.checked; } }), "Incluir pacote de timeline e mídias");
    const affectedCaptions = (project.caption_coverage || []).filter(state => state !== "full").length;
    const audioOutside = cuts.filter(([, c]) => Object.values(c.lanes).flat().some(clip => clip.coverage === "outside")).map(([, c]) => c.label);
    fill(bar, h("div", { class: "cine-cut" }, choose, h("p", { class: "muted" }, cut().note || "")), h("div", { class: "row" },
      historyButton("undo", "Desfazer"), historyButton("redo", "Refazer"), add, one, pair, both, packageOption),
    affectedCaptions || audioOutside.length ? h("p", { class: "hint", role: "status" },
      affectedCaptions ? `${affectedCaptions} ${affectedCaptions === 1 ? "legenda será cortada no fim do filme ou ficará fora da exportação." : "legendas serão cortadas no fim do filme ou ficarão fora da exportação."} ` : "",
      audioOutside.length ? `Há clipes que começam após o fim do filme em ${audioOutside.join(", ")}. Eles ficam guardados no projeto.` : "") : null);
  }

  async function paintPicker() {
    const revision = ++pickerRevision;
    clear(picker);
    if (!picking) return;
    let assets = [];
    try { assets = (await api.get("/assets")).filter(a => VISUAL.has(a.kind)); } catch (error) { toast(error.message, "err"); }
    if (destroyed || !picking || revision !== pickerRevision) return;
    fill(picker, h("div", { class: "cine-picker-head" }, h("div", null, h("h3", null, "Ativos"), h("p", { class: "muted" }, "Clique para pôr no fim do filme. Entra a versão atual, fixada no plano.")),
      h("button", { class: "btn sm", type: "button", onclick: () => { picking = false; paintPicker(); paintBar(); } }, "Fechar")),
      assets.length ? h("div", { class: "cine-picker-grid" }, assets.map(a => h("button", { type: "button", class: "cine-pick", "data-asset": a.asset_id,
        onclick: () => edit("/shots", { asset: a.asset_id }, `«${a.title}» entrou no fim do filme.`) },
        framed(a.current_version, null, "cine-pick-frame"), h("b", null, a.title),
        h("small", { class: "muted" }, `${a.kind === "video" ? "vídeo" : "imagem"} · v${a.current_version.number}${a.current_version.media?.duration_s ? ` · ${secs(a.current_version.media.duration_s)}` : ""}`))))
        : h("p", { class: "muted" }, "Nenhuma imagem ou vídeo publicado. Use «Usar em» em um resultado para publicar."));
  }

  // How one shot relates to the export in the player: changed since (other take or new), re-rendered by it, or reused from the cache.
  function shotState(id) {
    const entry = watching?.entry;
    if (!entry) return "";
    const shot = project.shots.find(s => s.id === id);
    const before = entry.shots ? entry.shots[id] : entry.versions?.[id];   // exports since CINEMA-003 keep each shot's render spec
    if (before === undefined || before !== (entry.shots ? shot?.spec : shot?.src)) return "is-edited";
    const done = entry.summary?.[project.cut];
    if (!done) return "";
    return done.rendered.includes(`video:${id}`) ? "is-rendered" : done.reused.includes(`video:${id}`) ? "is-reused" : "";
  }

  function paintRuler() {
    clear(ruler);
    ruler.hidden = !project.shots.length;
    if (ruler.hidden) return;
    const shotRow = h("div", { class: "cine-lane cine-lane-video" }, h("span", { class: "cine-lane-name" }, "Imagem"),
      h("div", { class: "cine-track" }, project.shots.map((s, i) => h("button", {
        type: "button", class: `cine-block ${s.src?.color ? "is-black" : ""} ${shotState(s.id)}`, style: `left:${pct(s.start)};width:${pct(s.end - s.start)}`,
        title: `${s.id} · ${secs(s.start)}–${secs(s.end)}${s.dissolve_frames ? ` · dissolvência de ${s.dissolve_frames} quadros com o plano anterior` : ""}`, onclick: () => document.getElementById(`shot-${s.id}`)?.scrollIntoView({ behavior: "smooth", block: "center" })
      }, i && s.dissolve_frames ? h("span", { class: "cine-overlap", "aria-hidden": "true", style: `width:${Math.min(100, 100 * Math.max(0, project.shots[i - 1].end - s.start) / (s.end - s.start))}%` }) : null, s.id))));
    const lanes = LANES.flatMap(([key, name]) => {
      const placed = rows((cut().lanes[key] || []).filter(clip => clip.dur > 0));
      if (!placed.length) return [];
      const count = Math.max(1, ...placed.map(c => c.row + 1));
      return h("div", { class: "cine-lane" }, h("span", { class: "cine-lane-name" }, name),
        h("div", { class: "cine-track", style: `height:${count * 18 + 2}px` }, placed.map(c => h("span", {
          class: `cine-clip cine-${key}`, "data-gain": c.gain_db,
          style: `left:${pct(c.at)};width:${pct(c.dur)};top:${2 + c.row * 18}px;opacity:${Math.max(0.35, Math.min(1, 1 + (c.gain_db || 0) / 16)).toFixed(2)}`,
          title: `${c.title || ""}${c.note ? " · " + c.note : ""} · ${secs(c.at)} · ${c.gain_db || 0} dB`
        }, key === "voice" ? "" : `${(c.title || "").split(" (")[0]}${c.gain_db ? ` ${c.gain_db > 0 ? "+" : ""}${c.gain_db} dB` : ""}`))));
    });
    const step = total() > 30 ? 10 : total() > 10 ? 5 : 1;
    const ticks = h("div", { class: "cine-ticks", "aria-hidden": "true" }, Array.from({ length: Math.floor(total() / step) + 1 }, (_, i) => h("span", { style: `left:${pct(i * step)}` }, `${i * step}`)));
    ruler.append(ticks, shotRow, ...lanes);
    if (project.shots.some(shot => shot.dissolve_frames)) {
      ruler.append(h("p", { class: "hint" }, "A dissolvência encurta o filme. Legendas e clipes de áudio nas pistas mantêm seus tempos."));
    }
  }

  function lineFor(s) {
    return (cut().lanes.voice || []).filter(c => c.dur > 0 && c.at < s.end && c.at + c.dur > s.start).map(c => c.note).filter(Boolean);
  }

  function paintShots() {
    clear(shots);
    if (!project.shots.length) {
      shots.append(h("li", { class: "empty cine-empty" }, icon("film"), h("h3", null, "Filme vazio"),
        h("p", null, "Adicione imagens ou vídeos dos Ativos. A ordem e a duração de cada plano se ajustam aqui."),
        h("button", { class: "btn primary", type: "button", "data-act": "add-empty", onclick: () => { picking = true; paintPicker(); paintBar(); } }, icon("plus", "sm"), "Adicionar planos")));
      return;
    }
    const [min, max] = project.shot_limits || [0.5, 60];
    project.shots.forEach((s, index) => {
      const takes = s.versions?.length > 1 ? (() => {
        const hasAlignment = Object.keys(s.take_alignment || {}).length > 0;
        const reset = s.in && !hasAlignment ? h("input", { type: "checkbox" }) : null;
        const mute = s.source_audio ? h("input", { type: "checkbox" }) : null;
        const entryMode = hasAlignment ? h("select", { class: "cine-anchor", "aria-label": "Início ao trocar a tomada" },
          h("option", { value: "reference" }, "Usar o tempo de referência"),
          h("option", { value: "local" }, "Manter o início local"),
          h("option", { value: "zero" }, "Começar a nova tomada em 0 s")) : null;
        const revision = project.revision;
        const currentAspect = aspectOf(s.version);
        const previews = h("div", { class: "cine-takes", role: "group", "aria-label": `Tomadas do plano ${s.id}` });
        function paintTakes() {
          fill(previews, s.versions.map(v => {
            const selected = v.version_id === s.src;
            const aspect = aspectOf(v), source = v.metadata?.source_window;
            const different = currentAspect && aspect && Math.abs(aspect / currentAspect - 1) > 0.01;
            const reference = s.take_alignment?.[v.version_id];
            const align = entryMode?.value === "reference" && Boolean(reference);
            const zero = entryMode?.value === "zero" || Boolean(reset?.checked);
            const start = selected ? Number(s.source_in_s ?? s.in ?? 0) : zero ? 0 : align && reference.fits ? reference.entry : Number(s.in || 0);
            return h("button", {
              type: "button", class: "cine-take", "aria-pressed": String(selected), "data-version": v.version_id,
              disabled: align && !reference.fits,
              onclick: () => {
                if (selected) return;
                edit(`/shots/${s.id}`, { version: v.version_id, reset_entry: zero, align_entry: align,
                  mute_original: Boolean(mute?.checked), expected_revision: revision },
                `${s.id}: tomada v${v.number}.${different ? " Confira o enquadramento na nova proporção." : ""}`);
              }
            }, framed(v, s.crop, "cine-take-frame", project.frame_size, start), h("b", null, `v${v.number}`),
            different ? h("small", null, "Proporção diferente") : null,
            source ? h("small", null, `Trecho de ${exact(source.start)} a ${exact(source.start + source.duration)} da tomada de origem`) : null,
            align ? h("small", null, reference.fits ? `Início local ao alinhar: ${exact(reference.entry)}` : "O plano não cabe no tempo de referência") : null,
            entryMode?.value === "reference" && !selected && !reference ? h("small", null, "Mantém o início local nesta versão") : null,
            h("small", null, (v.metadata?.note || v.producer?.note || "").replace(/^segunda tomada: /, "").slice(0, 46)));
          }));
        }
        reset?.addEventListener("change", paintTakes);
        entryMode?.addEventListener("change", paintTakes);
        paintTakes();
        return h("div", null, entryMode ? h("label", { class: "row" }, "Início ao trocar", entryMode) : null,
          entryMode?.value === "reference" && hasAlignment ? h("p", { class: "hint" }, "O tempo de referência usa o recorte pedido na origem. Confira a correspondência dos movimentos na prévia.") : null,
          previews, reset || mute ? h("details", null, h("summary", null, "Opções para a próxima troca"),
          reset ? h("label", { class: "row" }, reset, "Começar a nova tomada em 0 s") : null,
          mute ? h("label", { class: "row" }, mute, "Silenciar o áudio original da nova tomada") : null) : null);
      })() : null;
      const mark = shotState(s.id);
      const audioSpan = s.source_audio_span;
      const audioCoverage = audioSpan?.length === 0 ? "O trecho usado não tem áudio original."
        : audioSpan?.length && (audioSpan[0] > .001 || audioSpan[1] + .001 < s.end - s.start)
          ? `Áudio original de ${exact(audioSpan[0])} a ${exact(audioSpan[1])} dentro deste plano.` : "";
      const dur = h("input", { type: "number", min, max, step: 0.5, value: s.dur, class: "cine-dur", "aria-label": `Duração do plano ${s.id} em segundos`, "data-dur": s.id });
      dur.addEventListener("change", () => edit(`/shots/${s.id}`, { dur: Number(dur.value) }));
      const sourceIn = s.kind === "video" ? (() => {
        const revision = project.revision;
        const input = h("input", { type: "number", min: 0, step: 0.001, value: Number(s.in || 0), class: "cine-num",
          "aria-label": `Início na tomada do plano ${index + 1} em segundos` });
        const status = h("span", { class: "hint", role: "status" });
        input.addEventListener("change", () => {
          const value = input.value === "" ? NaN : Math.round(Number(input.value) * 1000) / 1000;
          if (!Number.isFinite(value) || value < 0 || (s.natural_s && value >= s.natural_s)) {
            status.textContent = "Escolha um início dentro da tomada."; return;
          }
          status.textContent = "";
          edit(`/shots/${s.id}`, { in: value, expected_revision: revision });
        });
        return h("div", { class: "cine-source-in" }, h("label", null, "Início na tomada", input, "s"),
          s.natural_s ? h("span", { class: "muted" }, `fonte: 0–${exact(s.natural_s)}`) : null,
          s.source_in_s != null && Math.abs(s.source_in_s - Number(s.in || 0)) >= 0.001
            ? h("span", { class: "muted" }, `Quadro usado em ${s.source_in_s.toLocaleString("pt-BR", { maximumFractionDigits: 3 })} s`) : null,
          s.freeze_s ? h("span", { class: "hint" }, `Último quadro mantido por cerca de ${exact(s.freeze_s)}.`) : null, status);
      })() : null;
      const cropEditor = !s.src?.color ? (() => {
        const values = s.crop || [0, 0, 1, 1];
        const revision = project.revision;
        const preview = framingPreview(s.version, values, "cine-crop-preview", project.frame_size, Number(s.source_in_s ?? s.in ?? 0));
        const error = h("p", { class: "hint", role: "status" });
        const labels = ["Esquerda", "Topo", "Largura", "Altura"];
        const inputs = labels.map((label, i) => h("input", { type: "number", class: "cine-num", min: i < 2 ? 0 : 0.01, max: 100, step: 0.1,
          value: Math.round(values[i] * 10000) / 100, "aria-label": `${label} do recorte do plano ${index + 1} (%)` }));
        const read = () => {
          const rect = inputs.map(input => input.value === "" ? NaN : Number(input.value) / 100);
          const valid = rect.every(Number.isFinite) && rect[0] >= 0 && rect[1] >= 0 && rect[2] > 0 && rect[3] > 0
            && rect[0] + rect[2] <= 1 + 1e-9 && rect[1] + rect[3] <= 1 + 1e-9;
          error.textContent = valid ? "" : "Use valores dentro da imagem, com largura e altura maiores que zero.";
          if (valid) preview.show(rect);
          return valid ? rect : null;
        };
        inputs.forEach(input => input.addEventListener("input", read));
        return h("details", { class: "cine-crop" }, h("summary", null, "Enquadrar plano"),
          h("p", { class: "hint" }, "Use porcentagens da imagem original. A prévia já usa o formato do projeto."), preview.frame,
          h("div", { class: "cine-crop-fields" }, inputs.map((input, i) => h("label", null, labels[i], input, "%"))),
          h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", onclick: () => {
            const crop = read();
            if (crop) edit(`/shots/${s.id}`, { crop, expected_revision: revision });
          } }, "Aplicar recorte"), h("button", { type: "button", class: "btn sm", disabled: !s.crop,
            onclick: () => edit(`/shots/${s.id}`, { crop: null, expected_revision: revision }) }, "Restaurar enquadramento")), error);
      })() : null;
      const directionEditor = (() => {
        const revision = project.revision;
        const number = (label, value, min, max, step) => h("input", { class: "cine-num", type: "number", min, max, step, value,
          "aria-label": `${label} do plano ${index + 1}` });
        const speed = s.kind === "video" ? number("Velocidade", s.speed ?? 1, 0.1, 4, 0.05) : null;
        const push = !s.src?.color ? number("Aproximação (%)", (s.push ?? 0) * 100, 0, 50, 1) : null;
        const fadeIn = number("Fade visual de entrada (s)", s.fade_in ?? 0, 0, s.dur, 0.01);
        const fadeOut = number("Fade visual de saída (s)", s.fade_out ?? 0, 0, s.dur, 0.01);
        const look = h("select", { class: "cine-anchor", "aria-label": `Tratamento do plano ${index + 1}` },
          ...[["none", "Original"], ["memory", "Memória"], ["dusk", "Crepúsculo"]].map(([value, label]) => h("option", { value }, label)));
        look.value = s.look || "none";
        const mode = s.kind === "video" ? h("select", { class: "cine-anchor", disabled: !!s.source_audio },
          [["hold", "Manter último quadro"], ["loop", "Repetir tomada"], ["pingpong", "Vai e volta"]]
            .map(([value, text]) => h("option", { value }, text))) : null;
        if (mode) mode.value = s.pingpong ? "pingpong" : s.loop ? "loop" : "hold";
        const error = h("p", { class: "hint", role: "status" });
        const labeled = (label, input, suffix = "") => h("label", null, label, input, suffix);
        return h("details", { class: "cine-direction" }, h("summary", null, "Direção do plano"),
          h("div", { class: "cine-direction-fields" }, speed ? labeled("Velocidade", speed, "×") : null,
            push ? labeled("Aproximação", push, "%") : null, labeled("Tratamento", look),
            labeled("Fade de entrada", fadeIn, "s"), labeled("Fade de saída", fadeOut, "s"),
            mode ? labeled("Movimento", mode) : null),
          h("p", { class: "hint" }, "A exportação aplica a velocidade, a aproximação, a cor e os fades."),
          mode && s.source_audio ? h("p", { class: "hint" }, "Para repetir ou inverter, desative o som da tomada.") : null,
          h("button", { type: "button", class: "btn sm", onclick: () => {
            const parse = input => input.value.trim() === "" ? NaN : Number(input.value);
            const a = parse(fadeIn), b = parse(fadeOut), v = speed ? parse(speed) : 1, p = push ? parse(push) : 0;
            if (![a, b, v, p].every(Number.isFinite) || a < 0 || b < 0 || a > s.dur || b > s.dur || v < 0.1 || v > 4 || p < 0 || p > 50) {
              error.textContent = "Confira os limites de velocidade, aproximação e fades."; return;
            }
            const direction = { look: look.value, fade_in: a, fade_out: b };
            if (speed) direction.speed = v;
            if (push) direction.push = p / 100;
            if (mode && !s.source_audio) {
              direction.loop = mode.value === "loop";
              direction.pingpong = mode.value === "pingpong";
            }
            error.textContent = "";
            edit(`/shots/${s.id}`, { direction, expected_revision: revision });
          } }, "Salvar direção"), error);
      })();
      const dissolveEditor = index ? (() => {
        const revision = project.revision;
        const maximum = s.dissolve_max_frames ?? 0;
        const input = h("input", { class: "cine-num", type: "number", min: 0, max: maximum, step: 1,
          value: s.dissolve_frames ?? 0, "aria-label": `Dissolvência antes do plano ${index + 1} em quadros` });
        const error = h("span", { class: "hint", role: "status" });
        return h("div", { class: "cine-dissolve" }, h("label", null, "Dissolvência com plano anterior", input, "quadros"),
          h("button", { type: "button", class: "btn sm", onclick: () => {
            const value = input.value.trim() === "" ? NaN : Number(input.value);
            if (!Number.isInteger(value) || value < 0 || value > maximum) {
              error.textContent = `Escolha um número inteiro entre 0 e ${maximum}.`; return;
            }
            error.textContent = "";
            edit(`/shots/${s.id}`, { dissolve_frames: value, expected_revision: revision });
          } }, "Aplicar"), h("span", { class: "muted" }, `Até ${maximum} quadros`), error);
      })() : null;
      const move = delta => {
        edit("/order", () => {
          const order = project.shots.map(x => x.id);
          const at = order.indexOf(s.id);
          if (at < 0 || at + delta < 0 || at + delta >= order.length) return { order };
          const [moved] = order.splice(at, 1);
          order.splice(at + delta, 0, moved);
          return { order };
        });
      };
      const tools = h("div", { class: "cine-tools" },
        h("label", { class: "cine-dur-label" }, dur, "s"),
        s.kind === "video" && s.natural_s ? h("span", { class: "muted" }, s.loop ? `tomada de ${secs(s.natural_s)}, repete` : `tomada de ${secs(s.natural_s)}`) : null,
        s.kind === "video" ? h("label", { class: "cine-source-audio", title: "Inclui o som da tomada na trilha de efeitos" },
          h("input", { type: "checkbox", checked: s.source_audio === true, onchange: event => {
            const toggle = event.currentTarget;
            toggle.disabled = true;
            edit(`/shots/${s.id}`, { source_audio: toggle.checked });
          } }), "Som da tomada") : null,
        h("span", { class: "grow" }),
        h("button", { class: "btn sm", type: "button", title: "Subir", "aria-label": `Subir ${s.id}`, "data-move": `${s.id}:up`, disabled: index === 0, onclick: () => move(-1) }, "↑"),
        h("button", { class: "btn sm", type: "button", title: "Descer", "aria-label": `Descer ${s.id}`, "data-move": `${s.id}:down`, disabled: index === project.shots.length - 1, onclick: () => move(1) }, "↓"),
        h("button", { class: "btn sm", type: "button", title: "Tirar do filme", "aria-label": `Tirar ${s.id}`, "data-remove": s.id, onclick: () => edit(`/shots/${s.id}`, { remove: true }, `${s.id} saiu do filme.`) }, icon("x", "sm")));
      shots.append(h("li", { class: `cine-shot ${mark}`, id: `shot-${s.id}`, "data-shot": s.id },
        s.src?.color ? h("div", { class: "cine-thumb is-black", style: { aspectRatio: `${(project.frame_size || [16, 9]).join(" / ")}` } }, "preto") : framed(s.version, s.crop, "cine-thumb", project.frame_size, Number(s.source_in_s ?? s.in ?? 0)),
        h("div", { class: "cine-shot-body" },
          h("div", { class: "cine-shot-head" }, h("b", null, `Plano ${index + 1}`), h("span", { class: "muted" }, `${s.id} · ${secs(s.start)}–${secs(s.end)}`),
            s.version ? h("span", { class: "badge" }, `v${s.version.number}`) : null,
            mark === "is-edited" ? h("span", { class: "badge warn" }, "mudou depois da exportação") : mark === "is-rendered" ? h("span", { class: "badge warn" }, "refeito") : mark === "is-reused" ? h("span", { class: "badge ok" }, "do cache") : null),
          h("p", null, s.asset_title || s.note || ""),
          s.note && s.asset_title && s.note !== s.asset_title ? h("p", { class: "muted" }, s.note) : null,
          lineFor(s).map(text => h("p", { class: "cine-line" }, `«${text}»`)),
          tools, audioCoverage ? h("p", { class: "hint" }, audioCoverage) : null,
          dissolveEditor, sourceIn, cropEditor, directionEditor, takes)));
    });
  }

  function watch(jobId) {
    running = jobId;
    follow?.stop();
    follow = api.follow(jobId, async snapshot => {
      if (destroyed) return;
      progress.value = snapshot.fraction || 0;
      progressLine.textContent = snapshot.desc || snapshot.status;
      if (!FINAL.includes(snapshot.status)) return;
      running = null;
      await edits;
      const before = editRevision;
      const fresh = await api.get(`/cinema/projects/${projectId}`).catch(() => null);
      if (destroyed) return;
      if (fresh && before === editRevision && fresh.revision >= project.revision) project = fresh;
      if (snapshot.status === "concluído" && fresh) await loadWatching();
      else if (!fresh) toast("Não consegui atualizar o histórico da exportação.", "err");
      else toast(`A exportação ${snapshot.status}. O último par concluído continua no player.`, "err", 8000);
      paintAll();
    }, undefined, async error => {
      if (destroyed || running !== jobId || error.status !== 404) return;
      running = null;
      progressLine.textContent = "Não encontrei o job desta exportação.";
      await edits;
      const before = editRevision;
      const fresh = await api.get(`/cinema/projects/${projectId}`).catch(() => null);
      if (destroyed) return;
      if (fresh && before === editRevision && fresh.revision >= project.revision) project = fresh;
      paintAll();
      toast("Não encontrei o job desta exportação. Você pode exportar novamente.", "err");
    });
  }

  async function exportCuts(cuts) {
    if (exporting || running || pendingEdits) return;
    exporting = true;
    paintBar();
    try {
      await edits;
      if (destroyed) return;
      if (failedEdits.size) { toast("Uma edição falhou. Tente salvá-la novamente ou recarregue o projeto para revisar o estado salvo antes de exportar.", "err"); return; }
      const job = await api.post(`/cinema/projects/${projectId}/export`, { cuts, editorial });
      if (destroyed) return;
      if (job.detail) throw new Error(job.detail);
      progress.value = 0;
      progressLine.textContent = "Na fila de CPU…";
      watch(job.id);
    } catch (error) { if (!destroyed) toast(error.message, "err"); }
    finally {
      exporting = false;
      if (!destroyed) paintAll();
    }
  }

  async function exportAssetUrl(jobId, name) {
    const job = await api.get(`/jobs/${jobId}`);
    const result = (job.results || []).find(item => item.name === name);
    if (!result?.url) throw new Error("O arquivo da exportação não está disponível.");
    return api.url(result.url);
  }

  async function downloadExport(jobId, name, button) {
    button.disabled = true;
    try {
      const url = await exportAssetUrl(jobId, name);
      if (!destroyed) h("a", { href: url, download: name }).click();
    } catch (error) {
      if (!destroyed) toast(error.message, "err");
    } finally { button.disabled = false; }
  }

  function paintExports() {
    clear(exportBox);
    if (running) exportBox.append(h("div", { class: "cine-live" }, h("h3", null, "Exportando…"), progress, progressLine));
    if (!project.exports.length) return;
    const labelOf = id => project.cuts_view[id]?.label || id;
    exportBox.append(h("h3", null, "Exportações"), h("ol", { class: "cine-history" }, [...project.exports].reverse().slice(0, 6).map(e => {
      const good = e.job_id === project.last_good;
      const packages = h("div", { class: "cine-editorial-downloads" });
      if (e.editorial && e.status === "concluído") {
        if (!exportFiles.has(e.job_id)) exportFiles.set(e.job_id, api.get(`/jobs/${e.job_id}`).then(job =>
          (job.results || []).map(item => item.name)).catch(() => { exportFiles.delete(e.job_id); return null; }));
        exportFiles.get(e.job_id).then(names => {
          if (!names || destroyed || !packages.isConnected) return;
          for (const cid of e.cuts || []) {
            const name = names.find(file => file?.endsWith(`-${cid}-editorial.zip`));
            if (name) packages.append(h("p", null, h("button", { class: "btn sm", type: "button",
              onclick: event => downloadExport(e.job_id, name, event.currentTarget) }, `Baixar timeline e mídias · ${labelOf(cid)}`)));
          }
          if (packages.childElementCount) packages.prepend(h("p", { class: "hint" }, "Extraia a pasta inteira e abra a timeline no editor para manter os vínculos com as mídias."));
        });
      }
      return h("li", { class: `cine-hist ${good ? "is-good" : ""}`, "data-export": e.job_id, "data-status": e.status },
        h("div", { class: "cine-hist-head" }, h("b", null, `${clock(e.at)} · revisão ${e.revision}`),
          h("span", { class: `badge ${e.status === "concluído" ? "ok" : e.status === "falhou" ? "red" : ""}` }, e.status),
          good ? h("span", { class: "badge" }, "no player") : null),
        e.message && e.status !== "concluído" ? h("p", { class: "muted cine-err" }, e.message.split("\n")[0].slice(0, 160)) : null,
        ...Object.entries(e.summary || {}).map(([cid, r]) => h("div", { class: "cine-steps", "data-cut": cid },
          h("span", { class: "muted" }, `${labelOf(cid)} · ${secs(r.seconds)}:`),
          r.rendered.length ? r.rendered.map(s => h("span", { class: "badge warn", "data-step": s }, `refez ${stepLabel(s)}`)) : h("span", { class: "badge" }, "nada refeito"),
          h("span", { class: "badge ok", title: r.reused.map(stepLabel).join(", ") }, `${r.reused.length} do cache`))), packages);
    })));
  }

  async function loadWatching() {
    const entry = goodEntry();
    if (!entry) { watching = null; return; }
    if (watching?.entry.job_id === entry.job_id) { watching.entry = entry; return; }
    try {
      const job = await api.get(`/jobs/${entry.job_id}`);
      const results = job.results || [];
      const films = entry.cuts.map(cid => ({ cutId: cid, result: results.find(r => r.path.endsWith(`-${cid}.mp4`)) })).filter(f => f.result);
      const abResult = results.find(r => r.path.endsWith(".ab.json"));
      const abRecord = abResult ? await (await fetch(api.url(abResult.url), { cache: "no-store" })).json() : null;
      watching = { entry, films, results, ab: abRecord, active: Math.max(0, films.findIndex(f => f.cutId === project.cut)) };
    } catch { watching = null; }
  }

  function clearCaptionTrack() {
    captionRequest?.abort();
    captionRequest = null;
    if (video) video.querySelectorAll("track[data-cinema-captions]").forEach(track => {
      if (captionSelection === track.track) captionSelection = null;
      track.remove();
    });
    if (captionTrackUrl) URL.revokeObjectURL(captionTrackUrl);
    captionTrackUrl = null;
    captionTrackKey = null;
  }

  async function attachCaptionTrack(jobId, result) {
    const key = result ? `${jobId}:${result.name}` : null;
    if (key === captionTrackKey) return;
    clearCaptionTrack();
    if (!key || !video) return;
    captionTrackKey = key;
    const request = new AbortController();
    captionRequest = request;
    const options = { cache: "no-store", signal: request.signal };
    try {
      let response = await fetch(api.url(result.url), options);
      if (response.status === 403 && !request.signal.aborted) {
        const freshUrl = await exportAssetUrl(jobId, result.name);
        if (request.signal.aborted) return;
        response = await fetch(freshUrl, options);
      }
      if (!response.ok) throw new Error("Não consegui carregar as legendas exportadas.");
      const blob = await response.blob();
      if (request.signal.aborted || !video) return;
      captionTrackUrl = URL.createObjectURL(new Blob([blob], { type: "text/vtt" }));
      const track = h("track", { kind: "subtitles", label: "Legendas", srclang: "und", src: captionTrackUrl,
        "data-cinema-captions": "" });
      video.append(track);
      captionSelection = track.track;
      track.track.mode = captionsVisible ? "showing" : "disabled";
    } catch (error) {
      if (!request.signal.aborted) { clearCaptionTrack(); toast(error.message, "err"); }
    } finally {
      if (captionRequest === request) captionRequest = null;
    }
  }

  function syncCaptionTrack() {
    if (destroyed || !watching || !video || video.readyState < 1) return;
    const film = watching.films[watching.active];
    const captions = (watching.results || []).find(r => r.name?.endsWith(`-${film.cutId}.vtt`));
    const external = video.querySelector("track[data-cinema-captions]")?.track;
    const native = captions && Array.from(video.textTracks).find(track =>
      track !== external && ["subtitles", "captions"].includes(track.kind));
    if (native) {
      clearCaptionTrack();
      captionSelection = native;
      native.mode = captionsVisible ? "showing" : "disabled";
    } else {
      attachCaptionTrack(watching.entry.job_id, captions);
    }
  }

  function paintAB() {
    if (!watching || !watching.films.length) { clearCaptionTrack(); captionSelection = null; clear(ab); video = null; return; }
    const { entry, films } = watching;
    const film = films[watching.active];
    if (!video) {
      video = h("video", { class: "cine-player", controls: true, preload: "auto" });
      video.textTracks.addEventListener("change", () => {
        if (captionSelection) captionsVisible = captionSelection.mode === "showing";
      });
      video.textTracks.addEventListener("addtrack", syncCaptionTrack);
      video.addEventListener("loadedmetadata", syncCaptionTrack);
    }
    if (video.dataset.src !== film.result.url) {  // switching A/B keeps the instant (and keeps playing)
      const at = video.currentTime || 0, playing = !!video.dataset.src && !video.paused;
      clearCaptionTrack();
      captionSelection = null;
      const player = video;
      if (at || playing) player.addEventListener("loadedmetadata", () => {
        if (destroyed || video !== player || player.dataset.src !== film.result.url) return;
        if (at) player.currentTime = Math.min(at, player.duration);
        if (playing) player.play().catch(() => {});
      }, { once: true });
      video.dataset.src = film.result.url;
      video.src = api.url(film.result.url);
    } else syncCaptionTrack();
    const switcher = films.length > 1 ? h("div", { class: "seg", role: "group", "aria-label": "Ouvir o corte" }, films.map((f, i) => h("button", {
      type: "button", "aria-pressed": String(i === watching.active), "data-ab": f.cutId, onclick: () => { watching.active = i; paintAB(); }
    }, `${String.fromCharCode(65 + i)} · ${project.cuts_view[f.cutId]?.label || f.cutId}`))) : null;
    const takes = Object.entries(entry.versions || {}).filter(([id]) => (project.shots.find(s => s.id === id)?.versions || []).length > 1);
    const changed = Object.entries(entry.versions || {}).filter(([id, v]) => project.shots.find(s => s.id === id)?.src !== v);
    const old = entry.signatures?.[film.cutId] !== project.cuts_view[film.cutId]?.signature;
    const watchingLine = h("p", { class: "cine-watching", "data-watching-revision": entry.revision },
      h("b", null, `Assistindo: exportação das ${clock(entry.finished || entry.at)} · revisão ${entry.revision}`),
      takes.length ? ` · ${takes.map(([id, v]) => `${id} v${versionNumber(v)}`).join(" · ")}` : "");
    const staleNote = old ? h("p", { class: "cine-stale", role: "status", "data-stale": "" }, icon("alert", "sm"),
      ` Exportação anterior: a timeline mudou depois deste render (revisão ${entry.revision} → ${project.revision}${changed.length ? `; ${changed.map(([id]) => id).join(", ")} mudou` : ""}). Exporte de novo para ver a mudança.`) : null;
    const voice = cut().lanes.voice || [];
    const longest = [...project.shots].sort((a, b) => (b.end - b.start) - (a.end - a.start))[0];
    const before = longest && voice.filter(c => c.at + c.dur <= longest.start + 0.5).pop();
    const black = [...project.shots].reverse().find(s => s.src?.color);
    const seek = t => () => { video.currentTime = Math.max(0, t); video.play(); };
    const marks = before || black ? h("div", { class: "row" },
      before ? h("button", { class: "btn sm", type: "button", "data-mark": "transicao", onclick: seek(before.at - 1) }, icon("play", "sm"), `Transição · «${(before.note || "").split(". ").pop()}»`) : null,
      black ? h("button", { class: "btn sm", type: "button", "data-mark": "preto", onclick: seek(black.start - 3) }, icon("play", "sm"), `Preto final · ${secs(black.end - black.start)}`) : null) : null;
    const facts = watching.ab ? h("p", { class: "muted", "data-ab-facts": "" },
      watching.ab.picture_identical ? "Imagem idêntica nos dois cortes (mesma junção, mesmo MD5 do vídeo). " : "A imagem difere entre os cortes. ",
      Number.isFinite(watching.ab.loudness_spread_lu) && Object.values(watching.ab.loudness).every(m => m.status ? m.status === "measured" : m.I > -70)
        ? `Diferença de volume de ${watching.ab.loudness_spread_lu.toLocaleString("pt-BR")} LU. Alvo de ${watching.ab.target.I} LUFS.`
        : "Diferença de volume indisponível entre os cortes.") : null;
    const selectedSound = entry.summary?.[film.cutId]?.loudness || Object.entries(watching.ab?.loudness || {})
      .find(([name]) => name === `${project.slug}-${film.cutId}`)?.[1];
    const keep = films.length > 1 && project.cuts_view[film.cutId] ? h("button", { class: "btn primary sm", type: "button", "data-act": "keep",
      onclick: () => edit("/cut", { cut: film.cutId }, `Corte escolhido: «${project.cuts_view[film.cutId].label}».`) }, icon("check", "sm"), "Ficar com este corte") : null;
    const review = h("button", { class: "btn sm", type: "button", "data-act": "review-continuity", onclick: async event => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const saved = await api.post("/assets", { from: { result: film.result.path }, job_id: entry.job_id });
        if (destroyed) return;
        store.prefill({ app: "flow:conferir_continuidade", values: { video: [{ id: saved.version.version_id, name: saved.asset.title }] } });
        navigate("#/flows/conferir_continuidade");
      } catch (error) { toast(error.message || "Não consegui preparar a conferência.", "err"); }
      finally { button.disabled = false; }
    } }, icon("check", "sm"), "Conferir continuidade");
    const subtitles = (watching.results || []).filter(r => [".srt", ".vtt"].some(ext => r.name?.endsWith(`-${film.cutId}${ext}`)));
    const subtitleLinks = subtitles.length ? h("div", { class: "row" }, subtitles.map(r => h("button", { class: "btn sm", type: "button",
      onclick: event => downloadExport(entry.job_id, r.name, event.currentTarget) }, `Baixar ${r.name.endsWith(".srt") ? "SRT" : "VTT"}`))) : null;
    const subtitleNote = entry.summary?.[film.cutId]?.subtitle === "sidecars_only" ?
      h("p", { class: "muted" }, "As legendas deste corte estão no player e nos arquivos SRT e VTT.") : null;
    fill(ab, h("h3", null, films.length > 1 ? "Sessão A/B" : "Assistir"), watchingLine, staleNote, switcher, video, subtitleLinks, subtitleNote, marks,
      soundMeasure(selectedSound, watching.ab?.target.TP), facts, keep, review);
  }

  // Sound: one row per clip. «Entra em» can be typed or snapped to the start of a shot (sync to a cut); gain in dB;
  // an empty duration plays the whole file. Voice is the project's (every cut); music and effects belong to the chosen cut.
  async function paintSound() {
    if (!project.shots.length) { clear(sound); return; }
    const c = cut();
    const anchors = project.shots.map((s, i) => ({ at: s.start, label: `início do Plano ${i + 1} · ${s.id} (${secs(s.start)})` }));
    const num = (value, attrs, apply) => {
      const input = h("input", { type: "number", class: "cine-num", value: value ?? "", ...attrs });
      input.addEventListener("change", () => apply(input.value === "" ? "" : Number(input.value)));
      return input;
    };
    const revision = project.revision, cutId = project.cut;
    const update = (track, index, fields) => edit(`/audio/${track}/${index}`, { ...fields, cut: cutId, expected_revision: revision });
    // The mix of this cut: what the engine applies, shown even when the cut never set it (an old project shows the defaults it
    // has always rendered with). A value equal to the default is not stored, so it does not change how an old project renders.
    const mix = c.mix_values, changedMix = new Set(c.mix_changed);
    const setMix = fields => edit("/mix", { mix: fields, cut: project.cut });
    const origin = key => changedMix.has(key) ? h("span", { class: "badge", "data-mix-origin": key }, "ajustado") : h("span", { class: "muted", "data-mix-origin": key }, "padrão da engine");
    const db = v => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toLocaleString("pt-BR", { maximumFractionDigits: 1 })} dB`;
    const [gLow, gHigh] = project.mix_range.voice;
    const trackGain = track => h("label", { class: "cine-track-gain" }, "pista",
      num(mix[track], { step: 0.5, min: gLow, max: gHigh, "data-mix": track, "aria-label": `Ganho da pista ${TRACKS[track][0]} neste corte (dB)` },
        v => setMix({ [track]: v === "" ? null : v })), "dB", origin(track));
    const duckKeys = ["duck", "duck_ratio", "duck_threshold", "duck_attack", "duck_release"];
    const toDb = lin => Math.round(200 * Math.log10(lin)) / 10;
    const ducking = () => h("div", { class: "cine-duck", "data-duck": String(mix.duck) },
      h("label", null, h("input", { type: "checkbox", checked: mix.duck, "data-mix": "duck", onchange: e => setMix({ duck: e.target.checked }) }), " música recua sob a voz"),
      duckKeys.some(k => changedMix.has(k)) ? h("span", { class: "badge", "data-mix-origin": "duck" }, "ajustado") : h("span", { class: "muted", "data-mix-origin": "duck" }, "padrão da engine"),
      mix.duck ? h("div", { class: "cine-clip-fields" },
        h("label", null, "intensidade", num(mix.duck_ratio, { step: 0.5, min: 1, max: 20, "data-mix": "duck_ratio", "aria-label": "Intensidade do recuo (razão)" }, v => setMix({ duck_ratio: v === "" ? null : v })), ":1"),
        h("label", null, "limiar", num(toDb(mix.duck_threshold), { step: 0.5, min: -60, max: -6, "data-mix": "duck_threshold", "aria-label": "Limiar do recuo (dBFS da voz)" },
          v => setMix({ duck_threshold: v === "" ? null : Number(Math.pow(10, v / 20).toFixed(6)) })), "dBFS"),
        h("label", null, "ataque", num(mix.duck_attack, { step: 10, min: 5, max: 2000, "data-mix": "duck_attack", "aria-label": "Ataque do recuo (ms)" }, v => setMix({ duck_attack: v === "" ? null : v })), "ms"),
        h("label", null, "retorno", num(mix.duck_release, { step: 50, min: 20, max: 5000, "data-mix": "duck_release", "aria-label": "Retorno do recuo (ms)" }, v => setMix({ duck_release: v === "" ? null : v })), "ms")) : null,
      duckKeys.some(k => changedMix.has(k))
        ? h("button", { class: "btn sm", type: "button", "data-act": "duck-reset", onclick: () => setMix({ duck: null, duck_ratio: null, duck_threshold: null, duck_attack: null, duck_release: null }) }, "Recuo padrão") : null);
    const tracks = Object.entries(TRACKS).map(([track, [name, scope]]) => {
      const clips = c.lanes[track] || [];
      return h("div", { class: "cine-track-edit", "data-track": track },
        h("div", { class: "cine-track-head" }, h("h4", null, name, h("span", { class: "muted" }, ` · ${scope}`)), trackGain(track)),
        track === "music" ? ducking() : null,
        clips.length ? clips.map(clip => {
          const anchor = h("select", { class: "cine-anchor", "aria-label": `Encaixar ${clip.title} no início de um plano`, "data-anchor": `${track}:${clip.index}` },
            h("option", { value: "" }, "encaixar no início de…"), anchors.map(a => h("option", { value: a.at }, a.label)));
          anchor.addEventListener("change", () => anchor.value !== "" && update(track, clip.index, { at: Number(anchor.value) }));
          const player = h("audio", { src: api.url(clip.url), preload: "none", controls: true, class: "cine-audio",
            "aria-label": `Ouvir o arquivo de origem de ${clip.title || name}` });
          const coverage = { outside: "Fora do filme. Mova a entrada para incluí-lo.",
            empty: "O ponto de entrada está no fim ou após os dados de áudio.",
            source_short: "O arquivo termina antes da duração escolhida.",
            film_short: "O clipe continua além do fim do filme.",
            unknown: "Não foi possível medir a duração do áudio." }[clip.coverage];
          return h("div", { class: "cine-clip-row", "data-clip": `${track}:${clip.index}` },
            h("div", { class: "cine-clip-title" }, h("b", null, clip.title || clip.src), h("span", { class: "muted" }, ` v${clip.version} · ${exact(clip.at)}${clip.dur > 0 ? `–${exact(clip.at + clip.dur)}` : ""}`)),
            coverage ? h("p", { class: "hint" }, coverage) : null,
            h("div", { class: "cine-clip-fields" },
              h("label", null, "entra em", num(clip.at, { step: 0.1, min: 0, "data-field": "at", "aria-label": "Entra em (s)" }, v => update(track, clip.index, { at: v })), "s"),
              anchor,
              h("label", null, "início no arquivo", num(clip.source_in, { step: .01, min: 0, "data-field": "in", "aria-label": "Início no arquivo (s)" }, v => update(track, clip.index, { in: v })), "s"),
              h("label", null, "clipe", num(clip.gain_db, { step: 0.5, min: -40, max: 12, "data-field": "gain_db", "aria-label": "Ganho do clipe (dB)" }, v => update(track, clip.index, { gain_db: v === "" ? 0 : v })), "dB",
                h("span", { class: "muted", "data-clip-total": `${track}:${clip.index}` }, ` + pista ${db(mix[track])} = ${db((clip.gain_db || 0) + mix[track])}`)),
              h("label", null, "dura", num(clip.set_dur, { step: 0.1, min: 0.1, placeholder: clip.natural_s ? secs(clip.natural_s) : "inteira", "data-field": "dur", "aria-label": "Duração (s, vazio = o arquivo inteiro)" }, v => update(track, clip.index, { dur: v })), "s"),
              h("label", null, "fade", num(clip.fade_in, { step: 0.1, min: 0, placeholder: "0", "data-field": "fade_in", "aria-label": "Fade de entrada (s)" }, v => update(track, clip.index, { fade_in: v })),
                "/", num(clip.fade_out, { step: 0.1, min: 0, placeholder: "0", "data-field": "fade_out", "aria-label": "Fade de saída (s)" }, v => update(track, clip.index, { fade_out: v })), "s"),
              h("button", { class: "btn sm", type: "button", "aria-label": `Tirar ${clip.title}`, "data-clip-remove": `${track}:${clip.index}`, onclick: () => update(track, clip.index, { remove: true }) }, icon("x", "sm"))),
            player);
        }) : h("p", { class: "muted" }, "vazio"));
    });
    const label = h("input", { type: "text", placeholder: "Nome do corte novo", maxlength: 40, "aria-label": "Nome do corte novo", "data-new-cut": "" });
    const cutForm = newCut ? h("form", { class: "cine-new", onsubmit: event => { event.preventDefault(); newCut = false; edit("/cuts", { label: label.value, from: project.cut }, "Corte novo criado a partir deste; a voz e a imagem são as mesmas."); } },
      label, h("button", { class: "btn primary sm", type: "submit" }, "Criar corte"), h("button", { class: "btn sm", type: "button", onclick: () => { newCut = false; paintSound(); } }, "Cancelar")) : null;
    const pickList = soundPicking ? h("div", { class: "cine-sound-picker" }, (audioAssets || []).map(a => h("div", { class: "cine-sound-pick", "data-audio": a.asset_id },
      h("div", null, h("b", null, a.title), h("small", { class: "muted" }, ` · v${a.current_version.number}${a.current_version.media?.duration_s ? ` · ${secs(a.current_version.media.duration_s)}` : ""}`)),
      h("audio", { src: api.url(a.current_version.url), preload: "none", controls: true, class: "cine-audio" }),
      h("div", { class: "row" }, Object.entries(TRACKS).map(([track, [name]]) => h("button", { class: "btn sm", type: "button", "data-add-to": track,
        onclick: () => { soundPicking = false; edit("/audio", { track, asset: a.asset_id, at: 0, cut: project.cut }, `«${a.title}» entrou em ${name.toLowerCase()} no início; ajuste a entrada.`); } }, `→ ${name}`)))))) : null;
    fill(sound, h("div", { class: "cine-sound-head" }, h("div", null, h("h3", null, `Som · ${c.label}`),
      h("p", { class: "muted" }, "Mudar só o som reaproveita a imagem inteira; mudar só a mix reaproveita também as trilhas.")),
      h("div", { class: "row" },
        h("button", { class: "btn sm", type: "button", "data-act": "add-sound", "aria-expanded": String(soundPicking), onclick: async () => { soundPicking = !soundPicking; if (soundPicking) await loadAudio(); paintSound(); } }, icon("plus", "sm"), "Adicionar som"),
        h("button", { class: "btn sm", type: "button", "data-act": "new-cut", onclick: () => { newCut = true; paintSound(); } }, icon("layers", "sm"), "Novo corte a partir deste"))),
      cutForm, pickList, tracks);
  }

  function paintCaptions() {
    if (!captionDraft || (!captionDirty && captionBase !== project.revision)) {
      captionDraft = (project.timeline?.captions || []).map(c => ({ ...c }));
      captionBase = project.revision;
    }
    const busy = captionSaving || pendingEdits > 0;
    const markDirty = () => {
      if (!captionDirty) { captionDirty = true; paintBar(); }
    };
    const save = async (body) => {
      captionSaving = true; paintCaptions();
      await edit("/captions", { ...body, expected_revision: captionBase }, "Legendas atualizadas.");
      captionSaving = false;
      if (!failedEdits.has("/captions")) { captionDraft = null; captionBase = null; captionDirty = false; }
      if (!destroyed) { paintCaptions(); paintBar(); }
    };
    const rows = captionDraft.map((cue, index) => {
      const coverage = captionDirty ? null : project.caption_coverage?.[index];
      const start = h("input", { type: "number", class: "cine-num", min: 0, max: project.duration_s, step: .001,
        value: cue.start, disabled: busy, "aria-label": `Início da legenda ${index + 1}`,
        onchange: e => { cue.start = e.currentTarget.value === "" ? null : Number(e.currentTarget.value); cue.timing = "manual"; markDirty(); } });
      const end = h("input", { type: "number", class: "cine-num", min: 0, max: project.duration_s, step: .001,
        value: cue.end, disabled: busy, "aria-label": `Fim da legenda ${index + 1}`,
        onchange: e => { cue.end = e.currentTarget.value === "" ? null : Number(e.currentTarget.value); cue.timing = "manual"; markDirty(); } });
      const text = h("textarea", { class: "input", rows: 2, maxlength: 500, value: cue.text, disabled: busy,
        "aria-label": `Texto da legenda ${index + 1}`, oninput: e => { cue.text = e.currentTarget.value; markDirty(); } });
      return h("div", { class: "cine-clip-row" }, h("div", { class: "cine-clip-fields" },
        h("label", null, "Início ", start, " s"), h("label", null, "Fim ", end, " s"),
        h("span", { class: "muted", title: "Tempos preenchidos a partir da duração da voz são estimativas." }, cue.timing === "voice_clip" ? "tempo estimado da voz" : "tempo manual"),
        h("button", { class: "btn sm", type: "button", disabled: busy, onclick: () => { captionDraft.splice(index, 1); markDirty(); paintCaptions(); } }, "Remover")), text,
      coverage === "outside" ? h("p", { class: "hint" }, "Fora da exportação. O intervalo fica guardado no projeto.") :
        coverage === "trimmed" ? h("p", { class: "hint" }, `Na exportação, termina em ${exact(project.duration_s)}.`) : null);
    });
    const importFile = h("input", { type: "file", accept: ".srt,.vtt,text/vtt,application/x-subrip", disabled: busy,
      "aria-label": "Importar legendas SRT ou VTT", onchange: async event => {
        const input = event.currentTarget, file = input.files?.[0];
        input.value = "";
        if (!file) return;
        if (file.size > 8_000_000) { toast("O arquivo de legendas deve ter até 8 MB.", "err"); return; }
        const format = file.name.toLowerCase().endsWith(".srt") ? "srt" : file.name.toLowerCase().endsWith(".vtt") ? "vtt" : null;
        if (!format) { toast("Escolha um arquivo SRT ou VTT.", "err"); return; }
        if ((captionDraft.length || captionDirty || (project.timeline?.captions || []).length) &&
            !window.confirm("Substituir as legendas e alterações ainda não salvas por este arquivo?")) return;
        const revision = captionBase, draftSnapshot = JSON.stringify(captionDraft);
        try {
          const import_text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
          if (destroyed) return;
          if (revision !== captionBase || draftSnapshot !== JSON.stringify(captionDraft) || pendingEdits || captionSaving) throw new Error("O projeto mudou durante a leitura. Tente importar novamente.");
          await save({ import_text, import_format: format });
        } catch (error) { if (!destroyed) toast(error.message || "Não consegui ler as legendas.", "err"); }
      } });
    fill(captions, h("div", { class: "cine-sound-head" }, h("div", null, h("h3", null, "Legendas"),
      h("p", { class: "muted" }, "Defina texto e intervalos na linha do tempo; revise os tempos antes de exportar.")),
      h("div", { class: "row" },
        h("button", { class: "btn sm", type: "button", disabled: busy || project.duration_s <= 0, onclick: () => {
          captionDraft.push({ start: 0, end: Math.min(2, project.duration_s), text: "", timing: "manual" }); markDirty(); paintCaptions();
        } }, "Adicionar legenda"),
        importFile,
        h("button", { class: "btn sm", type: "button", disabled: busy || captionDraft.length > 0,
          title: "Preenche a partir das notas da voz; os tempos são aproximados.", onclick: () => save({ from_voice: true }) }, "Usar notas da voz"),
        h("button", { class: "btn primary sm", type: "button", disabled: busy, onclick: () => save({ cues: captionDraft.map(c => ({ ...c })) }) }, captionSaving ? "Salvando…" : "Salvar legendas"),
        h("button", { class: "btn sm", type: "button", disabled: busy, onclick: () => {
          captionDraft = null; captionBase = null; captionDirty = false; failedEdits.delete("/captions"); paintCaptions(); paintBar();
        } }, "Descartar alterações"))),
      rows.length ? rows : h("p", { class: "muted" }, "Nenhuma legenda adicionada."));
  }

  let audioAssets = null;
  async function loadAudio() {
    try { audioAssets = (await api.get("/assets")).filter(a => a.kind === "audio"); } catch (error) { toast(error.message, "err"); audioAssets = []; }
  }

  function paintAll() { paintHead(); paintBar(); paintRuler(); paintSound(); paintCaptions(); paintShots(); paintExports(); paintAB(); }

  root.append(head, bar, ruler, sound, captions, picker, h("div", { class: "cine-grid" }, shots, h("div", { class: "cine-side" }, exportBox, ab)));
  await Promise.all([loadWatching(), loadAudio()]);
  const inFlight = project.exports.find(e => e.job_id === project.last_export && !FINAL.includes(e.status));
  if (inFlight) watch(inFlight.job_id);  // reopened while an export runs: follow it
  paintAll();
  return () => { destroyed = true; clearCaptionTrack(); pickerRevision++; follow?.stop(); };
}
