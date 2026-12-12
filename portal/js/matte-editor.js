import { api } from "./api.js";
import { h, clear } from "./ui.js";

// Both videos are paused. Seek to the middle of each frame, never to its boundary.
export function matteEditor(values, onChange, initialFrame = 0) {
  const el = h("section", { class: "panel matte-editor", hidden: true });
  let previous = "", revision = 0, dispose = () => {};
  const sync = async () => {
    const pair = [values.video[0], values.mask[0]];
    const key = pair.every(item => item?.id && !item.pending) ? JSON.stringify(pair.map(i => i.id)) : "";
    if (key === previous) return;
    if (previous) values.strokes.length = 0;
    previous = key;
    const ticket = ++revision;
    dispose();
    el.hidden = !key;
    clear(el);
    if (!key) return;
    const [video, mask] = pair;
    const status = h("p", { class: "hint", role: "status" }, "Conferindo os quadros da tomada e da máscara…");
    el.append(status);
    try {
      const info = await api.post("/matte/preview", { video: video.id, mask: mask.id });
      if (revision !== ticket) return;
      dispose = mount(el, pair, info, values.strokes, initialFrame, onChange);
      initialFrame = 0;
    } catch (error) {
      if (revision === ticket) status.textContent = error.message;
    }
  };
  return { el, sync, destroy() { revision++; dispose(); } };
}

function mount(el, files, info, strokes, initialFrame, onChange) {
  const { width, height, frames, fps, issues } = info;
  const [source, mask] = files.map(() => h("video", { muted: true, preload: "auto", playsinline: true }));
  const canvas = h("canvas", { width, height, "aria-label": "Pinte a máscara sobre a tomada" });
  canvas.style.maxWidth = `${56 * width / height}vh`;
  const layer = h("canvas", { width, height });
  const paint = layer.getContext("2d"), view = canvas.getContext("2d");
  const redo = [], cache = new Map();
  let fallback = false, stills = null, request = 0, timer, destroyed = false;
  function fetchPair() {
    const id = ++request, target = frame;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try {
        let images = cache.get(target);
        if (!images) {
          const pair = await api.post("/matte/preview", { video: files[0].id, mask: files[1].id, frame: target });
          if (destroyed || request !== id) return;
          images = await Promise.all(pair.images.map(async url => {
            const image = new Image();
            image.src = url;
            await image.decode();
            return image;
          }));
          if (cache.size >= 5) cache.delete(cache.keys().next().value);
          cache.set(target, images);
        }
        if (destroyed || request !== id) return;
        stills = images;
        show();
      } catch (e) {
        if (!destroyed && id === request) status.textContent = e.message || "Falha ao ler o quadro.";
      }
    }, cache.has(target) ? 0 : 95);
  }
  function switchToStills() {
    if (fallback || destroyed) return;
    fallback = true;
    ready = false;
    fetchPair();
  }
  let mode = "add", pending, cursor, ready = false;
  let frame = Number.isInteger(initialFrame) && initialFrame >= 0 && initialFrame < frames ? initialFrame : 0;
  const row = (...kids) => h("div", { class: "matte-tools" }, kids);
  const button = (label, onclick) => h("button", { class: "btn sm", type: "button", onclick }, label);
  const label = h("strong");
  const status = h("p", { class: "hint", role: "status" });
  const scrub = h("input", { type: "range", min: 1, max: frames, step: 1, "aria-label": "Quadro da máscara",
    oninput: () => seek(+scrub.value - 1) });
  const follow = h("input", { type: "checkbox" });
  const span = h("input", { class: "input", type: "number", required: true, min: 1, max: frames, value: 1, "aria-label": "Duração do traço em quadros" });
  const radius = h("input", { type: "range", min: 2, max: 250, value: 45, step: 1, "aria-label": "Raio do pincel", oninput: update });
  const measure = h("output");
  const add = button("Incluir", () => { mode = "add"; update(); });
  const remove = button("Excluir", () => { mode = "remove"; update(); });
  const undo = button("Desfazer", () => { if (strokes.length) redo.push(strokes.pop()); update(); onChange(); });
  const restore = button("Refazer", () => { if (redo.length) strokes.push(redo.pop()); update(); onChange(); });
  const display = h("select", { class: "input", "aria-label": "Visualização", onchange: draw },
    h("option", { value: "overlay" }, "Sobreposição"), h("option", { value: "mask" }, "Só máscara"),
    h("option", { value: "source" }, "Original"));
  const problems = h("div", { class: "matte-issues" }, issues.map(item =>
    button(`Q${item.frame + 1} · ${item.reason}`, () => seek(item.frame))));
  const active = h("span", { class: "hint" });
  const back = button("Anterior", () => seek(frame - 1)), next = button("Próximo", () => seek(frame + 1));
  const brushRadius = value => Math.max(1, Math.round(value * Math.min(width, height)));
  function update() {
    label.textContent = `Quadro ${frame + 1} / ${frames}`;
    back.disabled = !frame;
    next.disabled = frame === frames - 1;
    scrub.value = frame + 1;
    span.max = frames - frame;
    if (+span.value > +span.max) span.value = span.max;
    measure.textContent = `${brushRadius(+radius.value / 1000)} px`;
    add.setAttribute("aria-pressed", String(mode === "add"));
    remove.setAttribute("aria-pressed", String(mode === "remove"));
    undo.disabled = !strokes.length;
    restore.disabled = !redo.length;
    active.textContent = `${strokes.length}/80 traços · ${strokes.filter(s => s.start <= frame && frame <= s.end).length} neste quadro`;
    draw();
  }
  function stroke(s) {
    if (frame < s.start || frame > s.end) return;
    paint.strokeStyle = s.mode === "add" ? "#fff" : "#000";
    paint.lineWidth = 2 * brushRadius(s.radius) + 1;
    paint.lineCap = paint.lineJoin = "round";
    paint.beginPath();
    const dx = s.follow ? info.centers[frame][0] - info.centers[s.start][0] : 0;
    const dy = s.follow ? info.centers[frame][1] - info.centers[s.start][1] : 0;
    const point = ([x,y]) => [Math.round((x+dx)*(width-1))+.5, Math.round((y+dy)*(height-1))+.5];
    paint.moveTo(...point(s.points[0]));
    for (const p of s.points) paint.lineTo(...point(p));
    paint.stroke();
  }
  function draw() {
    if (!ready) return;
    paint.drawImage(stills?.[1] || mask, 0, 0, width, height);
    strokes.forEach(stroke);
    if (pending) stroke(pending);
    if (display.value === "mask") view.drawImage(layer, 0, 0);
    else {
      view.drawImage(stills?.[0] || source, 0, 0, width, height);
      if (display.value === "overlay") {
        paint.globalCompositeOperation = "multiply";
        paint.fillStyle = "#00dda1";
        paint.fillRect(0, 0, width, height);
        paint.globalCompositeOperation = "source-over";
        view.globalCompositeOperation = "screen";
        view.globalAlpha = .8;
        view.drawImage(layer, 0, 0);
        view.globalAlpha = 1;
        view.globalCompositeOperation = "source-over";
      }
    }
    if (cursor && display.value !== "source") {
      view.beginPath();
      view.arc(cursor[0]*width, cursor[1]*height, brushRadius(+radius.value/1000), 0, 2*Math.PI);
      view.lineWidth = 2; view.strokeStyle = mode === "add" ? "#fff" : "#ff745e"; view.stroke();
    }
  }
  function seek(index) {
    if (index < 0 || index >= frames) return;
    frame = index;
    pending = cursor = null;
    ready = false;
    canvas.style.opacity = ".45";
    status.textContent = "Localizando quadro…";
    update();
    if (fallback) return fetchPair();
    clearTimeout(timer);
    timer = setTimeout(switchToStills, 4000);
    for (const video of [source, mask]) {
      if (video.readyState >= 1) video.currentTime = (frame + .5) / fps;
    }
  }
  function loaded() {
    if (fallback || [source, mask].some(v => v.seeking || v.readyState < 2 || Math.abs(v.currentTime * fps - frame - .5) > .45)) return;
    clearTimeout(timer);
    show();
  }
  function show() {
    ready = true;
    canvas.style.opacity = "1";
    status.textContent = "Verde indica a seleção. A duração começa no quadro atual. O acompanhamento segue o centro da máscara, sem ajustar escala ou rotação.";
    update();
  }
  function point(event) {
    const r = canvas.getBoundingClientRect();
    const clamp = n => Math.max(0, Math.min(n, 1));
    return [clamp((event.clientX - r.left) / r.width), clamp((event.clientY - r.top) / r.height)];
  }
  canvas.onpointerdown = event => {
    if (!ready || pending || event.button !== 0 || !event.isPrimary) return;
    if (display.value === "source") { status.textContent = "Volte à sobreposição ou à máscara para pintar."; return; }
    if (!span.reportValidity() || !span.value) return;
    if (strokes.length >= 80) { status.textContent = "Gere esta versão antes de adicionar novos traços."; return; }
    if (follow.checked && info.centers.slice(frame, frame + Number(span.value)).includes(null)) {
      status.textContent = "O trecho tem máscara vazia. Desative o acompanhamento ou reduza a duração."; return;
    }
    canvas.setPointerCapture(event.pointerId);
    pending = { mode, follow: follow.checked, start: frame, end: frame + Number(span.value) - 1, radius: +radius.value / 1000, points: [point(event)] };
    draw();
  };
  canvas.onpointermove = event => {
    if (!event.isPrimary) return;
    cursor = point(event);
    if (pending && pending.points.length < 512) pending.points.push(cursor);
    draw();
  };
  canvas.onpointerup = event => {
    if (!pending || !event.isPrimary) return;
    if (pending.points.length < 512) pending.points.push(point(event));
    strokes.push(pending);
    pending = null;
    redo.length = 0;
    update(); onChange();
  };
  canvas.onpointercancel = canvas.onlostpointercapture = () => { pending = null; draw(); };
  canvas.onpointerleave = () => { cursor = null; draw(); };
  clear(el).append(row(label, display), canvas, row(back, scrub, next), status,
    row(add, remove, h("label", null, "Raio ", radius, measure)),
    row(h("label", null, "Duração ", span, " quadros"),
        button("Até o fim", () => { span.value = span.max; }),
        h("label", null, follow, "Acompanhar seleção")),
    row(undo, restore, active),
    issues.length ? h("details", {open: true}, h("summary", null, `Revisar máscara de entrada (${issues.length})`), problems) : "");
  seek(frame);
  [source, mask].forEach((video, i) => {
    video.onloadedmetadata = () => { video.currentTime = (frame + .5) / fps; };
    video.onseeked = video.onloadeddata = loaded;
    video.onerror = switchToStills;
    video.src = api.url(files[i].url);
  });
  return () => {
    destroyed = true; clearTimeout(timer); cache.clear();
    for (const video of [source, mask]) {
      video.onloadedmetadata = video.onloadeddata = video.onseeked = video.onerror = null;
      video.removeAttribute("src"); video.load();
    }
  };
}
