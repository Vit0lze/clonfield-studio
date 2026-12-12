import { h, icon, clear } from "./ui.js";

// Box editor: drag over the picture to mark what changes. Boxes are fractions of the image (x, y, w, h in 0..1), so they survive any
// preview size; the server turns them into the mask. Click a box to select it, Delete (or the × in the list) removes it, arrows nudge it.
const MIN = 0.02;

export function boxEditor({ boxes, getImage, onChange, max = 16, detail = false, video = false, keyframes = false, trackBox = null }) {
  let selected = -1, drawing = null;
  let tracking = false, trackReview = null;
  const media = video ? h("video", { muted: true, playsinline: true, preload: "auto" }) : h("img", { alt: "", draggable: "false" });
  const empty = h("div", { class: "lempty" }, icon("frame"), h("b", null, video ? "Envie a tomada" : "Envie a imagem"),
    h("span", null, "Depois arraste sobre o quadro para desenhar as caixas."));
  const layer = h("div", { class: "blayer", role: "application", "aria-label": "Área para desenhar caixas sobre o quadro" });
  const surface = h("div", { class: "bsurface" }, media, layer);
  media.addEventListener(video ? "loadeddata" : "load", () => {
    const width = video ? media.videoWidth : media.naturalWidth;
    const height = video ? media.videoHeight : media.naturalHeight;
    if (height) surface.style.setProperty("--image-width", `${420 * width / height}px`);
  });
  const stage = h("div", { class: "lstage" }, empty, surface);
  const list = h("ul", { class: "blist" });
  const form = h("div", { class: "bform" });  // detail mode: what goes inside the selected box
  const clock = h("output");
  const seek = h("input", { type: "range", min: 0, max: 0, step: 0.01, value: 0, disabled: true,
    "aria-label": "Tempo da caixa em segundos", oninput: e => { media.currentTime = Number(e.currentTarget.value); } });
  const transport = h("div", { class: "box-keyframes" }, clock, seek);
  const keyPanel = h("div", { class: "box-keyframes" });
  const trackStatus = h("p", { class: "hint", role: "status" });
  const hint = h("p", { class: "dim bhint" }, video && keyframes
    ? "Arraste uma caixa para movê-la ou use as setas. Alt + setas redimensiona e Delete remove a caixa."
    : "Arraste ou use Adicionar caixa. Com a caixa em foco, mova com as setas, redimensione com Alt + setas e remova com Delete.");
  const clamp = (v, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));
  const emit = () => onChange(boxes);
  const now = () => Math.round((media.currentTime || 0) * 1e6) / 1e6;
  const keyAt = (box, time) => (box.keyframes || []).find(key => Math.abs(key.time - time) < .0005);
  const timecode = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const keyframeReady = () => Number.isFinite(media.duration) && media.duration > 0;
  function geometry(b) {
    if (!video || !keyframes) return b;
    const points = [{ time: 0, x: b.x, y: b.y, w: b.w, h: b.h }, ...(b.keyframes || []).filter(k => k.time > 0)].sort((a, c) => a.time - c.time);
    const right = points.findIndex(p => p.time >= now());
    if (right < 0) return points.at(-1);
    if (right === 0) return points[0];
    const a = points[right - 1], c = points[right], f = (now() - a.time) / (c.time - a.time);
    return Object.fromEntries(["x", "y", "w", "h"].map(k => [k, a[k] + (c[k] - a[k]) * f]));
  }
  function editable(b) {
    if (!video || !keyframes || now() === 0) return b;
    b.keyframes ||= [];
    let key = keyAt(b, now());
    if (!key && (b.keyframes.length >= 16 || now() >= media.duration)) return null;
    if (!key) { key = { time: now(), ...geometry(b) }; b.keyframes.push(key); b.keyframes.sort((a, c) => a.time - c.time); }
    return key;
  }
  function paintKeys() {
    clear(keyPanel);
    if (!video || !keyframes) return;
    const b = boxes[selected], time = now();
    seek.max = keyframeReady() ? media.duration : 0;
    seek.disabled = !keyframeReady();
    if (Math.abs(Number(seek.value) - time) > 0.005) seek.value = time;
    clock.textContent = `Tempo da tomada: ${timecode.format(time)} s`;
    if (!b) { keyPanel.append(h("p", { class: "hint" }, "Selecione uma caixa para editar as chaves.")); return; }
    const exact = keyAt(b, time), current = exact || geometry(b);
    if (trackBox) {
      const anchorReady = time === 0 || !!exact;
      const anchor = exact?.time ?? time;
      const later = (b.keyframes || []).some(k => k.time > anchor);
      const snapshot = box => JSON.stringify({ x: box.x, y: box.y, w: box.w, h: box.h, keyframes: box.keyframes || [] });
      const stillCurrent = review => boxes.includes(review.box) && getImage() === review.source && snapshot(review.box) === review.snapshot;
      if (trackReview && !stillCurrent(trackReview)) {
        trackReview = null;
        trackStatus.textContent = "";
      }
      const track = h("button", { type: "button", class: "btn sm",
        disabled: tracking || !keyframeReady() || !anchorReady || later || time >= media.duration || (b.keyframes || []).length >= 16,
        onclick: async () => {
          if (tracking || !anchorReady || later) return;
          const base = Object.fromEntries(["x", "y", "w", "h"].map(axis => [axis, current[axis]]));
          const review = { box: b, source: getImage(), snapshot: snapshot(b),
            retained: (b.keyframes || []).filter(k => k.time <= anchor).map(k => ({ ...k })) };
          trackReview = null;
          tracking = true; trackStatus.textContent = "Acompanhando a caixa…"; paintKeys();
          try {
            const result = await trackBox(base, anchor, 16 - review.retained.length);
            if (!stillCurrent(review)) {
              trackStatus.textContent = "A caixa ou a tomada mudou; o acompanhamento não foi aplicado."; return;
            }
            if (!Number.isFinite(result?.start) || result.start < 0 || result.start >= media.duration) throw new Error("O ponto inicial do acompanhamento é inválido.");
            let previous = Math.max(anchor, result.start);
            if (!Array.isArray(result.keyframes) || review.retained.length + result.keyframes.length > 16 || result.keyframes.some(k => {
              const valid = Number.isFinite(k.time) && k.time > previous && k.time <= media.duration && ["x", "y", "w", "h"].every(axis => Number.isFinite(k[axis])) && k.x >= 0 && k.y >= 0 && k.w > 0 && k.h > 0 && k.x + k.w <= 1 && k.y + k.h <= 1;
              previous = k.time; return !valid;
            })) throw new Error("O acompanhamento retornou chaves inválidas ou excedeu o limite de 16. Remova chaves e tente novamente.");
            review.keys = result.keyframes.map(k => ({ time: k.time, x: k.x, y: k.y, w: k.w, h: k.h }));
            if (result.stop != null) {
              if (!Number.isFinite(result.stop.time) || result.stop.time <= previous || result.stop.time > media.duration) throw new Error("O ponto de interrupção do acompanhamento é inválido.");
              review.stop = result.stop.time;
              trackReview = review;
              trackStatus.textContent = result.warning;
              return;
            }
            if (review.keys.length) b.keyframes = [...review.retained, ...review.keys];
            trackStatus.textContent = result.warning || (review.keys.length ? "Caixa acompanhada. Revise as chaves ao longo da tomada." : "Nenhuma chave foi encontrada; ajuste a caixa manualmente.");
            paint(); emit();
          } catch (error) { trackStatus.textContent = error.message || "Não consegui acompanhar esta caixa."; }
          finally { tracking = false; paintKeys(); }
        } }, tracking ? "Acompanhando…" : time ? "Retomar acompanhamento" : "Acompanhar caixa");
      keyPanel.append(track, h("p", { class: "hint" }, later
        ? "Há chaves posteriores; remova-as antes de retomar para protegê-las."
        : !anchorReady ? "Crie ou ajuste uma chave neste quadro antes de retomar."
        : "Acompanha a partir da chave atual. Revise o contorno e a posição."),
      !trackReview || trackReview.box === b ? trackStatus : null);
      if (trackReview?.box === b) {
        const review = trackReview;
        keyPanel.append(h("div", { class: "row" },
          h("button", { type: "button", class: "btn sm", onclick: () => { media.pause(); media.currentTime = review.stop; } }, `Revisar em ${timecode.format(review.stop)} s`),
          review.keys.length ? h("button", { type: "button", class: "btn sm", onclick: () => {
            if (!stillCurrent(review)) return;
            b.keyframes = [...review.retained, ...review.keys];
            trackReview = null; media.pause(); media.currentTime = review.stop;
            trackStatus.textContent = "Chaves anteriores à interrupção aplicadas. Ajuste a caixa a partir do ponto sinalizado.";
            paint(); emit();
          } }, "Aplicar chaves anteriores") : null));
      }
    }
    const rangeStatus = h("span", { class: "hint", role: "status" });
    const setBoundary = (name, raw) => {
      const next = raw === "" ? null : Math.round(Number(raw) * 1e6) / 1e6;
      const from = name === "active_from" ? next : (b.active_from ?? null);
      const until = name === "active_until" ? next : (b.active_until ?? null);
      if (next !== null && (!Number.isFinite(next) || next < 0 || (keyframeReady() && next > media.duration)) ||
          (from ?? 0) >= (until ?? (keyframeReady() ? media.duration : Infinity))) {
        rangeStatus.textContent = "Use um intervalo válido dentro da tomada, com fim depois do início.";
        return false;
      }
      if (next === null) delete b[name]; else b[name] = next;
      paint(); emit();
      return true;
    };
    const boundary = (name, label) => {
      const input = h("input", { class: "cine-num", type: "number", min: 0, max: keyframeReady() ? media.duration : undefined,
        step: .001, value: b[name] ?? "", placeholder: name === "active_from" ? "início" : "fim",
        "aria-label": `${label} da caixa em segundos`, onchange: e => {
          if (!setBoundary(name, e.currentTarget.value)) e.currentTarget.value = b[name] ?? "";
        } });
      return h("label", null, label, " ", input, " s ", h("button", { type: "button", class: "btn sm", disabled: !keyframeReady(),
        title: `Usar o tempo atual como ${label.toLowerCase()}`, onclick: () => setBoundary(name, time) }, "Usar tempo atual"));
    };
    keyPanel.append(h("div", { class: "box-keyframe-fields" }, boundary("active_from", "Ativa desde"), boundary("active_until", "Ativa até")),
      h("p", { class: "hint" }, "Limites vazios usam o início ou o fim da tomada. Fora do intervalo, a caixa fica esmaecida e continua editável."), rangeStatus);
    const keyList = (b.keyframes || []).length ? h("select", { class: "input", "aria-label": "Ir para chave", onchange: e => {
      if (e.currentTarget.value === "") return;
      media.pause();
      media.currentTime = Number(e.currentTarget.value);
    } }, h("option", { value: "" }, "Ir para chave"), h("option", { value: 0 }, "0,00 s"),
    b.keyframes.map(k => h("option", { value: k.time }, `${timecode.format(k.time)} s`))) : null;
    keyPanel.append(h("div", { class: "row" }, keyList, h("button", { type: "button", class: "btn sm", disabled: !keyframeReady() || time === 0 || time >= media.duration || !!exact || (b.keyframes || []).length >= 16, onclick: () => { editable(b); paint(); emit(); } }, "Criar chave"),
      h("button", { type: "button", class: "btn sm", disabled: !exact, onclick: () => { b.keyframes = b.keyframes.filter(k => k !== exact); if (!b.keyframes.length) delete b.keyframes; paint(); emit(); } }, "Remover chave")),
      h("p", { class: "hint" }, `Chaves: 0,00 s${(b.keyframes || []).map(k => ` · ${timecode.format(k.time)} s`).join("")}. Alterações criam uma chave no tempo atual.`));
    const fields = h("div", { class: "box-keyframe-fields" });
    for (const [axis, label] of [["x", "Esquerda"], ["y", "Topo"], ["w", "Largura"], ["h", "Altura"]]) {
      const input = h("input", { type: "number", min: axis === "w" || axis === "h" ? 2 : 0, max: 100, step: 1, value: Math.round(current[axis] * 1000) / 10, "aria-label": `${label} da caixa em porcentagem`, onchange: e => {
        const raw = e.currentTarget.value;
        const n = Number(raw); if (!raw || !Number.isFinite(n)) return;
        const target = editable(b); if (!target) return;
        if (axis === "x") target.x = clamp(n / 100, 0, 1 - target.w);
        if (axis === "y") target.y = clamp(n / 100, 0, 1 - target.h);
        if (axis === "w") target.w = clamp(n / 100, MIN, 1 - target.x);
        if (axis === "h") target.h = clamp(n / 100, MIN, 1 - target.y);
        paint(); emit();
      } });
      fields.append(h("label", null, label, input, "%"));
    }
    keyPanel.append(fields);
  }

  const place = (el, b) => { el.style.left = `${b.x * 100}%`; el.style.top = `${b.y * 100}%`; el.style.width = `${b.w * 100}%`; el.style.height = `${b.h * 100}%`; };
  function paintForm() {
    clear(form);
    const b = boxes[selected];
    if (!detail || !b) return;
    b.kind = b.kind || "obj";
    form.append(h("div", { class: "bform-head" }, h("b", null, `Caixa ${selected + 1}`),
        h("div", { class: "seg" }, [["obj", "Objeto"], ["text", "Texto"]].map(([value, label]) => h("button", { type: "button", "aria-pressed": String(b.kind === value),
          onclick: () => { b.kind = value; paintForm(); emit(); } }, label)))),
      b.kind === "text" ? h("label", { class: "field" }, h("span", { class: "label" }, "Palavras exatas que aparecem"),
        h("input", { class: "input", type: "text", value: b.text || "", maxlength: 200, "aria-label": `Texto da caixa ${selected + 1}`, oninput: e => { b.text = e.target.value; emit(); } })) : null,
      h("label", { class: "field" }, h("span", { class: "label" }, b.kind === "text" ? "Onde está o texto e como ele é (fonte, cor, em que superfície)" : "O que aparece nesta caixa"),
        h("textarea", { class: "input", rows: 2, maxlength: 600, "aria-label": `Descrição da caixa ${selected + 1}`, oninput: e => { b.desc = e.target.value; emit(); } }, b.desc || "")));
  }
  function paint() {
    clear(layer); clear(list);
    boxes.forEach((box, i) => {
      const b = geometry(box);
      const el = h("button", { type: "button", class: `bbox${i === selected ? " on" : ""}`, "data-index": String(i), "aria-label": `Caixa ${i + 1}: ${Math.round(b.w * 100)}% × ${Math.round(b.h * 100)}%`,
        onclick: e => { e.stopPropagation(); selected = i; paint(); },
        onkeydown: e => {
          const step = e.shiftKey ? 0.05 : 0.01;
          if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); remove(i); }
          else if (e.key.startsWith("Arrow")) {
            e.preventDefault();
            const b = editable(box); if (!b) return;
            if (e.altKey) {
              if (e.key === "ArrowLeft") b.w = clamp(b.w - step, MIN, 1 - b.x);
              if (e.key === "ArrowRight") b.w = clamp(b.w + step, MIN, 1 - b.x);
              if (e.key === "ArrowUp") b.h = clamp(b.h - step, MIN, 1 - b.y);
              if (e.key === "ArrowDown") b.h = clamp(b.h + step, MIN, 1 - b.y);
            } else {
              if (e.key === "ArrowLeft") b.x = clamp(b.x - step, 0, 1 - b.w);
              if (e.key === "ArrowRight") b.x = clamp(b.x + step, 0, 1 - b.w);
              if (e.key === "ArrowUp") b.y = clamp(b.y - step, 0, 1 - b.h);
              if (e.key === "ArrowDown") b.y = clamp(b.y + step, 0, 1 - b.h);
            }
            el.setAttribute("aria-label", `Caixa ${i + 1}: ${Math.round(b.w * 100)}% × ${Math.round(b.h * 100)}%`);
            place(el, b); paintKeys(); emit();
          }
        } }, h("span", null, i + 1));
      if (video && keyframes && (now() < (box.active_from ?? 0) || now() >= (box.active_until ?? Infinity))) {
        el.style.opacity = "0.4";
        el.title = "Caixa inativa neste tempo; continua editável.";
        el.setAttribute("data-inactive", "true");
      }
      place(el, b);
      layer.append(el);
      list.append(h("li", { class: i === selected ? "on" : "" }, h("button", { type: "button", class: "blink", onclick: () => { selected = i; paint(); } }, `Caixa ${i + 1}`),
        h("span", { class: "dim" }, `${Math.round(b.w * 100)}% × ${Math.round(b.h * 100)}%`),
        h("button", { type: "button", class: "btn ghost sm icon-only", "aria-label": `Remover caixa ${i + 1}`, onclick: () => remove(i) }, icon("x", "sm"))));
    });
    if (drawing) { const ghost = h("i", { class: "bghost" }); place(ghost, drawing.box); layer.append(ghost); }
    paintForm();
    paintKeys();
    addBox.disabled = boxes.length >= max;
  }
  function remove(i) { boxes.splice(i, 1); selected = -1; paint(); emit(); }
  const addBox = h("button", { type: "button", class: "btn sm", onclick: () => {
    if (boxes.length >= max) return;
    boxes.push({ x: 0.4, y: 0.4, w: 0.2, h: 0.2 });
    selected = boxes.length - 1;
    paint();
    layer.querySelector(`[data-index="${selected}"]`)?.focus();
    emit();
  } }, "Adicionar caixa");

  layer.addEventListener("pointerdown", e => {
    const hit = video && keyframes ? e.target.closest("[data-index]") : null;
    if (e.button !== 0 || (!hit && (e.target !== layer || boxes.length >= max))) return;
    e.preventDefault();
    layer.setPointerCapture(e.pointerId);
    const rect = layer.getBoundingClientRect();
    const x = clamp((e.clientX - rect.left) / rect.width), y = clamp((e.clientY - rect.top) / rect.height);
    const move = hit ? Number(hit.dataset.index) : null;
    if (move !== null) selected = move;
    const origin = move === null ? null : { ...geometry(boxes[move]) };
    drawing = { rect, x0: x, y0: y, move, origin, box: origin || { x, y, w: 0, h: 0 }, changed: false };
  });
  layer.addEventListener("pointermove", e => {
    if (!drawing) return;
    const x = clamp((e.clientX - drawing.rect.left) / drawing.rect.width), y = clamp((e.clientY - drawing.rect.top) / drawing.rect.height);
    const { x0, y0, origin } = drawing;
    if (origin) {
      drawing.changed ||= Math.hypot((x - x0) * drawing.rect.width, (y - y0) * drawing.rect.height) > 3;
      if (!drawing.changed) return;
      drawing.box = { ...origin, x: clamp(origin.x + x - x0, 0, 1 - origin.w), y: clamp(origin.y + y - y0, 0, 1 - origin.h) };
    } else {
      drawing.box = { x: Math.min(x, x0), y: Math.min(y, y0), w: Math.abs(x - x0), h: Math.abs(y - y0) };
    }
    paint();
  });
  const finish = () => {
    if (!drawing) return;
    const { box, move, changed } = drawing;
    drawing = null;
    if (move !== null && changed) {
      const target = editable(boxes[move]);
      if (target) { target.x = box.x; target.y = box.y; emit(); }
    } else if (move === null && box.w >= MIN && box.h >= MIN) {
      boxes.push(box);
      selected = boxes.length - 1;
      emit();
    }
    paint();
    if (move !== null) layer.querySelector(`[data-index="${move}"]`)?.focus();
  };
  layer.addEventListener("pointerup", finish);
  layer.addEventListener("pointercancel", () => { drawing = null; paint(); });
  if (video && keyframes) {
    media.addEventListener("loadedmetadata", paintKeys);
    media.addEventListener("seeking", paint);
    media.addEventListener("seeked", paint);
  }

  function sync() {
    const src = getImage();
    empty.hidden = Boolean(src);
    surface.hidden = !src;
    if (src && media.getAttribute("src") !== src) {
      surface.style.removeProperty("--image-width");
      media.src = src;
    } else if (!src && media.hasAttribute("src")) {
      media.removeAttribute("src");
      if (video) media.load();
    }
    hint.hidden = !src;
    addBox.hidden = !src;
    transport.hidden = !src || !keyframes;
    keyPanel.hidden = !src || !keyframes;
  }
  paint(); sync();
  function reset() {
    boxes.length = 0;
    selected = -1;
    drawing = null;
    paint();
  }
  return { el: h("div", { class: "boxeditor" }, stage, hint, addBox, list, transport, keyPanel, form), sync, reset };
}
