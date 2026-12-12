// Fluxos: ready-made multi-step recipes. One form, a preview of the steps, and a queue: every queued set of values is its own job.
import { api, isFinal, store } from "../api.js";
import { h, icon, toast, clear, field, switchRow } from "../ui.js";

const KIND_MEDIA = { image: "image/*", images: "image/*", video: "video/*", videos: "video/*" };
const STATE_CLASS = { "BLOQUEADO_GPU": "gpu", "TESTADO CPU": "ok" };

export async function flowsView(id, navigate) {
  const recipes = await api.get("/recipes");
  const root = h("div", { class: "view" });
  const followers = [];
  let destroyed = false;
  const recipe = id && recipes.find(r => r.id === id);
  if (id && !recipe) {
    root.append(h("div", { class: "empty" }, icon("alert"), h("h3", null, "Esta receita não existe"), h("a", { class: "btn", href: "#/flows" }, "Ver todas")));
    return { el: root };
  }
  recipe ? detail(recipe) : list();
  return { el: root, destroy() { destroyed = true; followers.forEach(f => f.stop()); } };

  function list() {
    const groups = [...new Set(recipes.map(r => r.group))];
    root.append(h("div", { class: "section-head" }, h("div", null, h("h2", null, "Fluxos"), h("p", null, "Receitas com vários passos: cada passo roda uma vez por item, e só o que mudou é refeito."))));
    if (!recipes.some(r => r.custom)) root.append(h("p", { class: "muted flow-hint" }, "Peça ao agente do chat para montar um fluxo e guardá-lo: ele aparece aqui, em «Meus fluxos», pronto para rodar com outros arquivos."));
    for (const group of groups) {
      root.append(h("h3", { class: "flow-group" }, group), h("div", { class: "flow-grid" }, recipes.filter(r => r.group === group).map(r =>
        h("a", { class: "flow-card", href: `#/flows/${r.id}`, "data-recipe": r.id },
          h("div", { class: "flow-top" }, h("strong", null, r.title), h("span", { class: `sr-chip ${r.lane}` }, r.lane === "gpu" ? "GPU" : "CPU")),
          h("p", { class: "muted" }, r.tagline),
          h("div", { class: "flow-meta" }, r.custom ? h("span", { class: "sr-chip" }, "seu fluxo") : null, h("span", { class: "sr-chip" }, `${r.steps} passos`), h("span", { class: `sr-chip ${STATE_CLASS[r.state] || ""}`, title: r.evidence }, r.state))))));
    }
  }

  function detail(rec) {
    const values = {};
    const queue = [];
    const uploads = new Map();
    const pendingUploads = new Set();
    let previewRevision = 0;
    const controls = h("div", { class: "flow-form" });
    const steps = h("ol", { class: "flow-steps", "aria-label": "Passos da receita" });
    const queueBox = h("div", { class: "flow-queue" });
    const jobsBox = h("div", { class: "flow-jobs", "aria-live": "polite" });
    const note = h("p", { class: "muted flow-note" });
    const jobKey = `flow:${rec.id}`;
    const carried = store.takePrefill(jobKey);

    for (const spec of rec.inputs) controls.append(control(spec));

    function control(spec) {
      const key = spec.id;
      const label = spec.label || key;
      if (KIND_MEDIA[spec.kind]) {
        const many = spec.kind.endsWith("s");
        const status = h("span", { class: "muted", "data-status": key }, many ? `Escolha de ${spec.min || 1} a ${spec.max || 8} arquivos.` : "Escolha um arquivo.");
        const given = (carried[key] || []).slice(0, spec.max || 8);
        if (given.length) {
          values[key] = many ? given.map(g => g.id) : given[0].id;
          status.textContent = `${given.length} ${given.length === 1 ? "arquivo vindo" : "arquivos vindos"} da tela anterior: ${given.map(g => g.name).join(", ")}`;
        }
        const input = h("input", { type: "file", accept: KIND_MEDIA[spec.kind], multiple: many, "aria-label": label, onchange: async () => {
          const files = [...(input.files || [])].slice(0, spec.max || 8);
          if (!files.length) return;
          const revision = (uploads.get(key) || 0) + 1;
          uploads.set(key, revision);
          pendingUploads.add(key);
          delete values[key];
          refresh();
          status.textContent = "Enviando…";
          try {
            const sent = [];
            for (const file of files) sent.push(await api.upload(file));
            if (uploads.get(key) !== revision) return;
            values[key] = many ? sent.map(s => s.id) : sent[0].id;
            status.textContent = sent.map(s => s.name).join(", ");
          } catch (error) { if (uploads.get(key) !== revision) return; delete values[key]; status.textContent = error.message; }
          pendingUploads.delete(key);
          refresh();
        } });
        return field(label, h("div", { class: "row" }, input, status));
      }
      values[key] = spec.default ?? (spec.kind === "bool" ? false : "");
      if (spec.kind === "enumlist") {
        values[key] = [...(spec.default || [])];
        return field(label, h("div", { class: "flow-checks", role: "group", "aria-label": label }, spec.options.map(o => h("label", { class: "flow-check" },
          h("input", { type: "checkbox", checked: values[key].includes(o), "data-option": o, onchange: e => {
            values[key] = e.target.checked ? [...values[key], o] : values[key].filter(x => x !== o);
            refresh();
          } }), h("span", null, o)))));
      }
      if (spec.kind === "bool") return switchRow(label, values[key], v => { values[key] = v; refresh(); });
      if (spec.kind === "enum") {
        const hint = spec.hints ? h("p", { class: "hint flow-model-hint", role: "status" }, spec.hints[values[key]]) : null;
        const select = h("select", { class: "input", onchange: () => {
          values[key] = select.value;
          if (hint) hint.textContent = spec.hints[select.value] || "";
          refresh();
        } }, spec.options.map(o => h("option", { value: o, selected: o === values[key] }, o)));
        return field(label, hint ? h("div", null, select, hint) : select);
      }
      if (spec.kind === "number") {
        const input = h("input", { class: "input", type: "number", min: spec.min, max: spec.max, step: "any", value: values[key], oninput: () => { values[key] = input.value === "" ? "" : Number(input.value); refresh(); } });
        return field(label, input);
      }
      const area = h(spec.kind === "lines" || spec.multiline ? "textarea" : "input", { class: "input", rows: spec.kind === "lines" || spec.multiline ? 5 : undefined, value: values[key], oninput: () => { values[key] = area.value; refresh(); } });
      return field(label, area);
    }

    let timer = null;
    function refresh() {
      clearTimeout(timer);
      const revision = ++previewRevision;
      run.disabled = add.disabled = true;
      timer = setTimeout(() => preview(revision), 250);
    }
    async function preview(revision) {
      if (pendingUploads.size) return;
      try {
        const out = await api.post(`/recipes/${rec.id}/preview`, { vars: values });
        if (revision !== previewRevision) return;
        if (!out.ok) throw new Error(out.detail);
        clear(steps).append(...out.steps.map(s => h("li", { "data-step": s.id }, h("span", null, s.label),
          s.each ? h("small", { class: "sr-chip" }, "um por item") : null, s.when ? h("small", { class: "sr-chip" }, s.when_not ? "só se reprovar" : "só se passar") : null)));
        note.textContent = out.resources.slow?.length ? "Alguns passos usam offload (mais lentos)." : "";
        run.disabled = add.disabled = false;
        steps.dataset.ok = "1";
      } catch (error) {
        if (revision !== previewRevision) return;
        steps.dataset.ok = "0";
        clear(steps).append(h("li", { class: "bad" }, error.message));
        run.disabled = add.disabled = true;
      }
    }

    const add = h("button", { class: "btn", type: "button", disabled: true, onclick: () => {
      if (queue.length >= 12) return toast("A fila aceita até 12 execuções.", "err");
      queue.push(JSON.parse(JSON.stringify(values)));
      paintQueue();
    } }, icon("plus", "sm"), "Colocar na fila");
    const run = h("button", { class: "btn primary", type: "button", disabled: true, onclick: () => submit(queue.length ? queue : [values]) }, icon("bolt", "sm"), "Rodar");

    function paintQueue() {
      clear(queueBox);
      if (!queue.length) return void (run.lastChild.textContent = "Rodar");
      queue.forEach((q, i) => queueBox.append(h("div", { class: "flow-q" }, h("span", null, `Execução ${i + 1}`), h("button", { class: "btn sm", type: "button", "aria-label": `Tirar a execução ${i + 1} da fila`,
        onclick: () => { queue.splice(i, 1); paintQueue(); } }, icon("x", "sm")))));
      run.lastChild.textContent = `Rodar a fila (${queue.length})`;
    }

    async function runWithConfirmation(path, body) {
      try {
        return await api.post(path, body);
      } catch (error) {
        const key = error.needsAssetConfirmation ? "use_current_assets" : error.needsConfirmation ? "confirm" : null;
        if (error.status !== 409 || !key || body[key] === true) throw error;
        if (!confirm(error.message)) return null;
        return runWithConfirmation(path, { ...body, [key]: true });
      }
    }

    async function submit(sets) {
      run.disabled = true;
      try {
        const out = await runWithConfirmation(`/recipes/${rec.id}/run`, { batch: structuredClone(sets) });
        if (!out) return;
        queue.length = 0; paintQueue();
        out.jobs.forEach(watch);
        toast(out.jobs.length > 1 ? `${out.jobs.length} execuções na fila.` : "Receita iniciada.");
      } catch (error) { toast(error.message, "err"); } finally { run.disabled = false; }
    }

    async function removeFlow() {
      if (!confirm(`Apagar o fluxo «${rec.title}»? Os resultados já gerados ficam na Biblioteca.`)) return;
      try { await api.del(`/recipes/${rec.id}`); toast("Fluxo apagado."); navigate("#/flows"); } catch (error) { toast(error.message, "err"); }
    }

    async function redo(job, stepId) {
      try {
        const next = await runWithConfirmation(`/dag/runs/${job.run}/revise`, { force: [stepId], title: `${job.title.replace(/ · refeito$/, "")} · refeito` });
        if (!next) return;
        watch(next);
        toast("Refazendo deste passo; o que não mudou vem do cache.");
      } catch (error) { toast(error.message, "err"); }
    }

    function watch(job) {
      if (destroyed) return;
      store.lastJob(jobKey, job.id);
      const bar = h("div", { class: "light" }, h("i"));
      const line = h("p", { class: "stage-line" }, job.desc || "Na fila");
      const out = h("div", { class: "flow-out" });
      const report = h("div", { class: "flow-report" });
      const players = new Map();
      const timeline = h("ol", { class: "flow-timeline", "aria-label": "Andamento por passo" });
      const card = h("article", { class: "flow-job", "data-job": job.id }, h("strong", null, job.title), bar, line, timeline, report, out);
      let seq = 0;
      const readRun = async j => {
        if (!j.run) return;
        const mine = ++seq;  // only the newest read paints, so a slow early read can never hide the Refazer buttons of the final one
        try {
          const run = await api.get(`/dag/runs/${j.run}`);
          if (!destroyed && mine === seq) {
            paintTimeline(timeline, run, isFinal(j.status) ? id => redo(j, id) : null);
            const steps = (run.graph?.nodes || []).filter(node => node.cap === "video_quality_gate");
            clear(report).append(...steps.flatMap(node => {
              const outputs = run.nodes?.[node.id]?.outputs || run.final?.[node.id];
              const clips = Array.isArray(outputs?.video) ? outputs.video : [outputs?.video];
              const checks = Array.isArray(outputs?.report) ? outputs.report : [outputs?.report];
              return checks.flatMap((item, index) => {
                if (!item?.value) return [];
                const path = clips[index]?.path;
                const player = path && [...players].find(([relative]) => path === relative || path.endsWith(`/${relative}`))?.[1];
                return [continuityReport(item.value, player)];
              });
            }));
          }
        } catch { /* the record appears once the first step starts */ }
      };
      jobsBox.prepend(card);
      const paint = j => {
        bar.style.setProperty("--p", String(j.fraction || 0));
        bar.classList.toggle("indeterminate", j.status === "fila" || (j.fraction || 0) <= 0.011);
        line.textContent = j.status === "fila" ? `Na fila${j.position ? ` · posição ${j.position}` : ""}` : j.status === "concluído" ? `Concluído · ${(j.results || []).length} arquivo(s)` : (j.desc || j.message || j.status);
        card.dataset.status = j.status;
        readRun(j);
        if (!isFinal(j.status)) return;
        clear(out);
        players.clear();
        for (const r of j.results || []) {
          const media = r.kind === "image" ? h("a", { href: api.url(r.url), target: "_blank", rel: "noopener" },
            h("img", { src: api.url(r.url), alt: r.name, loading: "lazy" })) : r.kind === "video"
            ? h("video", { src: api.url(r.url), controls: true, muted: true, playsinline: true })
            : h("a", { class: "btn sm", href: api.url(r.url), download: r.name }, icon("download", "sm"), r.name);
          if (r.kind === "video") players.set(r.path, media);
          const actions = h("figcaption", { class: "row" });
          if (["image", "video", "audio"].includes(r.kind)) actions.append(h("button", { class: "btn sm", type: "button", onclick: async event => {
            const button = event.currentTarget;
            button.disabled = true;
            try {
              const saved = await api.post("/assets", { from: { result: r.path }, job_id: j.id });
              clear(actions).append(h("a", { class: "btn sm", href: `#/assets/${saved.asset.asset_id}` }, "Ver ativo"));
            } catch (error) { toast(error.message, "err"); button.disabled = false; }
          } }, "Salvar nos Ativos"));
          out.append(actions.childElementCount ? h("figure", { class: "flow-result" }, media, actions) : media);
        }
        if (j.status === "falhou") line.textContent = j.message || "Falhou.";
      };
      paint(job);
      if (!isFinal(job.status)) followers.push(api.follow(job.id, paint));
    }

    root.append(h("div", { class: "section-head" }, h("div", null, h("a", { class: "muted", href: "#/flows" }, "← Fluxos"), h("h2", null, rec.title), h("p", null, rec.tagline))),
      h("div", { class: "flow-layout" }, h("section", null, controls, h("div", { class: "row flow-actions" }, add, run), queueBox, note),
        h("section", null, h("h3", null, "Passos"), steps, h("span", { class: `sr-chip ${STATE_CLASS[rec.state] || ""}`, title: rec.evidence }, rec.state),
          rec.custom ? h("p", null, h("button", { class: "btn sm", type: "button", "data-action": "delete-flow", onclick: removeFlow }, icon("trash", "sm"), "Apagar este fluxo")) : null)),
      jobsBox);
    refresh();
    const last = store.lastJob(jobKey);
    if (last) api.get(`/jobs/${encodeURIComponent(last)}`).then(job => {
      if (!destroyed && store.lastJob(jobKey) === last) watch(job);
    }).catch(error => {
      if (error.status === 404 && store.lastJob(jobKey) === last) store.lastJob(jobKey, null);
    });
  }
}

const RUN_LABEL = { pendente: "espera", executando: "rodando", "concluído": "feito", "em cache": "em cache", ignorado: "ignorado", falhou: "falhou", cancelado: "cancelado" };

function continuityReport(result, player) {
  const time = value => `${Number(value).toLocaleString("pt-BR", { maximumFractionDigits: 2 })} s`;
  const jump = at => {
    const offset = Number.isFinite(result.picture_start) ? result.picture_start : 0;
    const seek = () => { player.pause(); player.currentTime = Math.max(0, Number.isFinite(player.duration) ? Math.min(at + offset, player.duration) : at + offset); };
    if (player.readyState) seek();
    else player.addEventListener("loadedmetadata", seek, { once: true });
    player.scrollIntoView({ block: "nearest" });
    player.focus({ preventScroll: true });
  };
  const intervals = [["Pouca variação entre quadros", result.freeze], ["Trecho escuro", result.black]].flatMap(([label, entries]) =>
    (entries || []).map(interval => ({ label, ...interval }))).sort((a, b) => a.start - b.start);
  const review = [["Oscilação de luminosidade", result.flicker], ["Lacuna na cadência", result.gaps]].flatMap(([label, entries]) =>
    (entries || []).map(interval => ({ label, ...interval }))).sort((a, b) => a.start - b.start);
  const list = entries => h("ul", { class: "flow-intervals" }, entries.map(({ label, start, end }) => {
    const text = `${label} · ${time(start)}–${time(end)}`;
    return h("li", null, player ? h("button", { type: "button", class: "btn sm", onclick: () => jump(start) }, text) : text);
  }));
  return h("section", { "aria-label": "Relatório de continuidade" }, h("h4", null, "Continuidade do vídeo"),
    Number.isFinite(result.frame_count) ? h("p", { class: "muted" }, `${result.frame_count} quadros analisados.`) : null,
    h("p", { class: "muted" }, intervals.length ? "Trechos com pouca variação ou escuros atingiram os limiares técnicos." : "Nenhum trecho atingiu os limiares de pouca variação ou escuro."),
    intervals.length ? list(intervals) : null,
    review.length ? h("div", null, h("h5", null, "Para revisão"), list(review)) : null);
}

// One line per step of the run record: what it is, its state, how many items, how many came from the cache.
export function paintTimeline(list, run, redo) {
  const labels = Object.fromEntries((run.graph?.nodes || []).map(n => [n.id, n.label || n.id]));
  clear(list).append(...(run.order || []).map(id => {
    const n = run.nodes?.[id] || {};
    const state = n.status || "pendente";
    const detail = n.status === "ignorado" ? (n.reason || "condição não atendida")
      : n.items ? `${n.items} itens${n.cached_items ? ` · ${n.cached_items} em cache` : ""}`
      : n.status === "falhou" ? (n.error || "falhou") : "";
    return h("li", { "data-step": id, "data-state": state }, h("span", { class: "tl-name" }, labels[id] || id),
      h("span", { class: `sr-chip tl-${state.replace(/\s+/g, "-")}` }, RUN_LABEL[state] || state), detail ? h("small", { class: "muted" }, detail) : null,
      redo && state !== "ignorado" ? h("button", { class: "btn sm", type: "button", "data-action": "redo", "aria-label": `Refazer a partir de «${labels[id] || id}»`, onclick: () => redo(id) }, icon("refresh", "sm"), "Refazer") : null);
  }));
}
