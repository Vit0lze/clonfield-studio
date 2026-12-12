"""Recipes: ready-made DAGs with a small form. Each recipe builds a typed graph (cf_dag) from a few variables, so the same engine runs it,
validates it, caches it per step and per item, and the agent can list and run it.

Fan-out (`each`) is what makes a recipe a queue: one step runs once per item, each item cached on its own.

STATE (honest): the CPU recipes run for real in tests/test_recipes.py (real images, real ffmpeg clips, real U²-Net). The GPU recipes are
validated structurally against the real capability registry (types, ports, parameters) but were never generated here: BLOQUEADO_GPU.
"""

import dataclasses
import re

import cf_character
import cf_director
import cf_finish
import cf_wan

MAX_BATCH = 12  # variable sets queued by one request
KINDS = ("image", "images", "video", "videos", "text", "lines", "number", "enum", "enumlist", "bool")


@dataclasses.dataclass
class Recipe:
    id: str
    title: str
    tagline: str
    group: str
    inputs: list
    build: object
    gpu: bool = False
    state: str = "TESTADO CPU"
    evidence: str = ""

    def public(self):
        inputs = self.inputs
        if self.id in ("storyboard_em_filme", "planos_em_filme"):
            inputs = [dict(item, hints=_film_hints()) if item["id"] == "video_model" else item for item in inputs]
        return dict(id=self.id, title=self.title, tagline=self.tagline, group=self.group, inputs=inputs, lane="gpu" if self.gpu else "cpu",
                    state=self.state, evidence=self.evidence, steps=len(self.build(self.defaults(), preview=True)["nodes"]))

    def defaults(self):
        out = {}
        for spec in self.inputs:
            if spec["kind"] in ("image", "images", "video", "videos"):
                out[spec["id"]] = "preview" if spec["kind"] in ("image", "video") else ["preview"]
            else:
                out[spec["id"]] = spec.get("default")
        return out


def resolve(recipe, raw):
    """Check the form values against the recipe's inputs. Raises ValueError with the reason in plain language."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("preencha um formulário com os campos da receita.")
    out = {}
    for spec in recipe.inputs:
        key, label = spec["id"], spec.get("label", spec["id"])
        value = raw.get(key, spec.get("default"))
        kind = spec["kind"]
        if kind in ("image", "video"):
            if not isinstance(value, str) or not re.fullmatch(r"[\w-]{1,64}", value):
                raise ValueError(f"«{label}»: envie {'uma imagem' if kind == 'image' else 'um vídeo'}.")
        elif kind in ("images", "videos"):
            value = value if isinstance(value, list) else ([value] if value else [])
            low, high = spec.get("min", 1), spec.get("max", 8)
            if not low <= len(value) <= high or any(not re.fullmatch(r"[\w-]{1,64}", str(v)) for v in value):
                raise ValueError(f"«{label}»: envie de {low} a {high} arquivos.")
        elif kind in ("text", "lines"):
            value = str(value or "").strip()
            if spec.get("required", True) and not value:
                raise ValueError(f"«{label}»: escreva um texto.")
            if kind == "lines":
                rows = [x for x in re.split(r"[\n;]+", value) if x.strip()]
                if not spec.get("min", 1) <= len(rows) <= spec.get("max", 12):
                    raise ValueError(f"«{label}»: use de {spec.get('min', 1)} a {spec.get('max', 12)} linhas.")
        elif kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not spec.get("min", float("-inf")) <= value <= spec.get("max", float("inf")):
                raise ValueError(f"«{label}»: use um número de {spec.get('min')} a {spec.get('max')}.")
        elif kind == "enum":
            if value not in spec["options"]:
                raise ValueError(f"«{label}»: escolha uma das opções ({', '.join(map(str, spec['options']))}).")
        elif kind == "enumlist":
            value = value if isinstance(value, list) else ([value] if value else [])
            if not value or any(v not in spec["options"] for v in value):
                raise ValueError(f"«{label}»: escolha entre {', '.join(map(str, spec['options']))}.")
        elif kind == "bool":
            value = bool(value)
        out[key] = value
    return out


def medias(ids):
    return [{"media": i} for i in ids]


# ---------------------------------------------------------------- CPU recipes
def build_video_review(v, preview=False):
    return {"nodes": [dict(id="continuity", label="Conferir continuidade", cap="video_quality_gate", inputs={"video": {"media": v["video"]}},
                           params=dict(freeze_seconds=v["freeze_seconds"], freeze_noise=v.get("freeze_noise", .003), black_seconds=v["black_seconds"],
                                       flicker_delta=v.get("flicker_delta", .18)))]}


def build_polish(v, preview=False):
    return {"nodes": [
        dict(id="frame", label="Enquadrar cada imagem", cap="frame", each="image", inputs={"image": medias(v["images"])}, params=dict(ratio=v["ratio"], fit="Preencher")),
        dict(id="look", label="Aplicar o look em cada uma", cap="look", each="image", inputs={"image": {"from": "frame.image"}}, params=dict(look=v["look"], strength=v["strength"])),
        dict(id="sheet", label="Folha de contatos", cap="contact_sheet", inputs={"images": {"from": "look.image"}}, params=dict(columns=4)),
        dict(id="best", label="Escolher a mais nítida", cap="pick_best", inputs={"images": {"from": "look.image"}}, params=dict(by="sharp")),
    ]}


def build_looks(v, preview=False):
    looks = list(cf_finish.LOOKS)
    return {"nodes": [
        dict(id="names", label="Os looks", cap="text_list", params=dict(text="\n".join(looks))),
        dict(id="graded", label="Um look por vez", cap="look", each="look", inputs={"image": {"media": v["image"]}}, bind={"look": "names.texts"}, params=dict(strength=v["strength"])),
        dict(id="sheet", label="Lado a lado", cap="contact_sheet", inputs={"images": {"from": "graded.image"}}, params=dict(columns=4, labels=looks)),
        dict(id="best", label="Maior contraste", cap="pick_best", inputs={"images": {"from": "graded.image"}}, params=dict(by="contrast")),
    ]}


def build_frames(v, preview=False):
    return {"nodes": [
        dict(id="frames", label="Quadros do vídeo", cap="video_frames", inputs={"video": {"media": v["video"]}}, params=dict(every_s=v["every_s"], max=v["max"])),
        dict(id="sheet", label="Folha de quadros", cap="contact_sheet", inputs={"images": {"from": "frames.frames"}}, params=dict(columns=4)),
        dict(id="best", label="Quadro mais nítido", cap="pick_best", inputs={"images": {"from": "frames.frames"}}, params=dict(by="sharp")),
    ]}


def build_sequence(v, preview=False):
    return {"nodes": [
        dict(id="join", label="Juntar os clipes", cap="video_join", inputs={"videos": medias(v["videos"])}, params=dict(ratio=v["ratio"], fit="Preencher", mute=v["mute"])),
        dict(id="seam", label="Medir a volta ao início", cap="loop_check", inputs={"video": {"from": "join.video"}}),
    ]}


def build_cutouts(v, preview=False):
    return {"nodes": [
        dict(id="cut", label="Remover o fundo de cada uma", cap="app.removebg", each="image", inputs={"image": medias(v["images"])}, params=dict(model="u2netp", background=v["background"])),
        dict(id="sheet", label="Folha de recortes", cap="contact_sheet", inputs={"images": {"from": "cut.result"}}, params=dict(columns=4)),
    ]}


def build_sweep(v, preview=False):
    count = int(v["count"])
    return {"nodes": [
        dict(id="values", label="As intensidades", cap="sweep", params=dict(start=v["start"], stop=v["stop"], count=count)),
        dict(id="graded", label="Um look por intensidade", cap="look", each="strength", inputs={"image": {"media": v["image"]}}, bind={"strength": "values.values"}, params=dict(look=v["look"])),
        dict(id="sheet", label="Lado a lado", cap="contact_sheet", inputs={"images": {"from": "graded.image"}}, params=dict(columns=min(4, count))),
        dict(id="best", label="A mais nítida", cap="pick_best", inputs={"images": {"from": "graded.image"}}, params=dict(by="sharp")),
    ]}


def build_check_and_fix(v, preview=False):
    gate = {"from": "gate.report", "path": "passed"}
    return {"nodes": [
        dict(id="gate", label="Conferir a imagem", cap="quality_gate", inputs={"image": {"media": v["image"]}}, params=dict(checks=v["checks"])),
        dict(id="keep", label="Passou: só enquadrar", cap="frame", inputs={"image": {"from": "gate.image"}}, when={**gate, "equals": True}, params=dict(ratio=v["ratio"], fit="Preencher")),
        dict(id="fix", label="Reprovou: ampliar e reforçar a nitidez", cap="upscale", inputs={"image": {"from": "gate.image"}}, when={**gate, "equals": True, "not": True},
             params=dict(scale=2, sharpen=v["sharpen"])),
        dict(id="reframe", label="Reprovou: enquadrar o resultado", cap="frame", inputs={"image": {"from": "fix.image"}}, params=dict(ratio=v["ratio"], fit="Preencher")),
        dict(id="final", label="Resultado (o ramo que rodou)", cap="first_of", inputs={"a": {"from": "keep.image"}, "b": {"from": "reframe.image"}}),
    ]}


def build_slideshow(v, preview=False):
    return {"nodes": [
        dict(id="frame", label="Enquadrar cada imagem", cap="frame", each="image", inputs={"image": medias(v["images"])}, params=dict(ratio=v["ratio"], fit="Preencher")),
        dict(id="look", label="Dar o mesmo look", cap="look", each="image", inputs={"image": {"from": "frame.image"}}, params=dict(look=v["look"], strength=60)),
        dict(id="show", label="Montar a apresentação", cap="slideshow", inputs={"images": {"from": "look.image"}},
             params=dict(seconds=v["seconds"], ratio=v["ratio"] if v["ratio"] in cf_finish.SEQUENCE_SIZES else "Paisagem · 16:9", zoom=v["zoom"], fade=True)),
        dict(id="seam", label="Medir a volta ao início", cap="loop_check", inputs={"video": {"from": "show.video"}}),
    ]}


def build_animatic(v, preview=False):
    """The pictures of a storyboard (e.g. the shots «Storyboard» made) in order: same frame, optional common grade, a numbered sheet and a silent animatic."""
    count = len(v["images"])
    nodes = [dict(id="frame", label="Enquadrar cada plano", cap="frame", each="image", inputs={"image": medias(v["images"])}, params=dict(ratio=v["ratio"], fit="Preencher"))]
    source = "frame.image"
    if v["look"] != NO_LOOK:
        nodes.append(dict(id="look", label="Mesmo look em todos os planos", cap="look", each="image", inputs={"image": {"from": "frame.image"}}, params=dict(look=v["look"], strength=60)))
        source = "look.image"
    nodes.append(dict(id="sheet", label="Folha numerada", cap="contact_sheet", inputs={"images": {"from": source}}, params=dict(columns=3 if count > 4 else count, labels=[f"Plano {i}" for i in range(1, count + 1)])))
    nodes.append(dict(id="show", label="Animatic com zoom e fade", cap="slideshow", inputs={"images": {"from": source}},
                      params=dict(seconds=v["seconds"], ratio=v["ratio"] if v["ratio"] in cf_finish.SEQUENCE_SIZES else "Paisagem · 16:9", zoom=v["zoom"], fade=v["fade"])))
    return {"nodes": nodes}


def build_best_of(v, preview=False):
    return {"nodes": [
        dict(id="keep", label="Descartar as que reprovam", cap="keep_passing", inputs={"images": medias(v["images"])}, params=dict(checks=v["checks"])),
        dict(id="top", label="Ficar com as primeiras", cap="take_images", inputs={"images": {"from": "keep.images"}}, params=dict(count=v["count"])),
        dict(id="look", label="Dar o look", cap="look", each="image", inputs={"image": {"from": "top.images"}}, params=dict(look=v["look"], strength=70)),
        dict(id="sheet", label="Folha das escolhidas", cap="contact_sheet", inputs={"images": {"from": "look.image"}}, params=dict(columns=4)),
        dict(id="best", label="A mais nítida de todas", cap="pick_best", inputs={"images": {"from": "look.image"}}, params=dict(by="sharp")),
    ]}


def build_boomerangs(v, preview=False):
    return {"nodes": [
        dict(id="boom", label="Boomerang de cada clipe", cap="video_fx", each="video", inputs={"video": medias(v["videos"])}, params=dict(op="boomerang")),
        dict(id="join", label="Juntar tudo", cap="video_join", inputs={"videos": {"from": "boom.video"}}, params=dict(ratio=v["ratio"], fit="Preencher", mute=True)),
        dict(id="seam", label="Medir a volta ao início", cap="loop_check", inputs={"video": {"from": "join.video"}}),
    ] if len(v["videos"]) > 1 else [
        dict(id="boom", label="Boomerang do clipe", cap="video_fx", inputs={"video": {"media": v["videos"][0]}}, params=dict(op="boomerang")),
        dict(id="seam", label="Medir a volta ao início", cap="loop_check", inputs={"video": {"from": "boom.video"}}),
    ]}


# ---------------------------------------------------------------- GPU recipes (structure validated, nothing generated here)
def build_best_of_seeds(v, preview=False):
    return {"nodes": [
        dict(id="seeds", label="As sementes", cap="sweep", params=dict(start=v["seed"], stop=v["seed"] + int(v["count"]) - 1, count=int(v["count"]), integer=True)),
        dict(id="direct", label="Direção de cinema", cap="direction", params=dict(prompt=v["prompt"], dir_genre=v["genre"])),
        dict(id="make", label="Uma imagem por semente", cap="app.create", each="seed", bind={"seed": "seeds.values", "prompt": "direct.text"}, params=dict(aspect=v["aspect"], quality="standard", variations=1)),
        dict(id="gate", label="Ficar só com as que passam", cap="keep_passing", inputs={"images": {"from": "make.result"}}, params=dict(checks=["not_blank", "sharp", "exposure"])),
        dict(id="best", label="A mais nítida", cap="pick_best", inputs={"images": {"from": "gate.images"}}, params=dict(by="sharp")),
        dict(id="up", label="Ampliar a escolhida", cap="upscale", inputs={"image": {"from": "best.image"}}, params=dict(scale=2)),
    ]}


def build_matrix(v, preview=False):
    genre = v["genre"]
    return {"nodes": [
        dict(id="matrix", label="Combinar os cenários", cap="scenario_matrix", params=dict(
            template=v["template"], axes={"a": [x.strip() for x in re.split(r"[\n;]+", v["axis_a"]) if x.strip()], "b": [x.strip() for x in re.split(r"[\n;]+", v["axis_b"]) if x.strip()]})),
        dict(id="direct", label="Direção de cinema", cap="direction", each="text", inputs={"text": {"from": "matrix.texts"}}, params={"dir_genre": genre}),
        dict(id="make", label="Uma imagem por cenário", cap="app.create", each="prompt", bind={"prompt": "direct.text"}, params=dict(aspect=v["aspect"], quality="standard", variations=1)),
        dict(id="sheet", label="Folha de cenários", cap="contact_sheet", inputs={"images": {"from": "make.result"}}, params=dict(columns=3)),
        dict(id="best", label="Mais nítida", cap="pick_best", inputs={"images": {"from": "make.result"}}, params=dict(by="sharp")),
    ]}


def build_cast_scene(v, preview=False):
    return {"nodes": [
        dict(id="make", label="Gerar a cena", cap="app.create", params=dict(prompt=v["prompt"], aspect=v["aspect"], quality="standard", variations=1, dir_genre=v["genre"])),
        dict(id="gate", label="Conferir a qualidade", cap="quality_gate", inputs={"image": {"from": "make.result"}}, params=dict(checks=["not_blank", "sharp", "exposure"])),
        dict(id="up", label="Ampliar se passou", cap="upscale", inputs={"image": {"from": "make.result"}}, when={"from": "gate.report", "path": "passed", "equals": True}, params=dict(scale=2)),
    ]}


def build_loop(v, preview=False):
    return {"nodes": [
        dict(id="clip", label="Animar até voltar ao começo", cap="app.flf2v", inputs={"image": {"media": v["image"]}}, params=dict(loop=True, prompt=v["prompt"], seconds=v["seconds"], fast=True)),
        dict(id="seam", label="Medir a emenda", cap="loop_check", inputs={"video": {"from": "clip.result"}}),
    ]}


FILM_MODELS = {
    "Wan 5B Q6 · 24 fps": ("5b-q6", False),
    "Wan A14B Q4 · 16 fps · 20 passos": ("a14b-q4", False),
    "Wan A14B Q4 · 16 fps · 4 passos com LightX2V": ("a14b-q4", True),
}


def _film_hints():
    hints = {}
    for name, (model, fast) in FILM_MODELS.items():
        total, missing = cf_wan.download_gb(model, cf_wan.IMAGE_MODE, fast=fast)
        count = "Dois estágios por plano." if model == "a14b-q4" else "Um estágio por plano."
        hints[name] = (f"{count} Pesos de vídeo de {total:g} GB compartilhados pelos planos. "
                       f"Faltam cerca de {missing:g} GB no cache atual.")
    return hints


def _film_motion(v):
    model, fast = FILM_MODELS[v["video_model"]]
    ratio = v["ratio"]
    size = {"Paisagem · 16:9": "Horizontal · 832 × 480", "Vertical · 9:16": "Vertical · 480 × 832",
            "Quadrado · 1:1": "Quadrado · 640 × 640"}[ratio]
    params = dict(prompt=v["motion"], seconds=v["seconds"], model=model, fast=fast, size=size,
                  negative="flicker, artifacts, blurry, subtitles")
    # At five seconds, 640² exceeds the T4 frame budget on both models.
    spec = cf_wan.MODELS[model]
    frames = cf_wan.frames_for(v["seconds"], spec["fps"])
    if ratio == "Quadrado · 1:1" and 640 * 640 * frames > cf_wan.budget(spec["kind"], 14.6):
        params.update(size="Personalizado", width=608, height=608)
    return params


def _shot_moves(v):
    return [line.strip() for line in v["motion"].splitlines() if line.strip()]


def _directed_film(v):
    """Keep each instruction tied to its own shot, including repeated source images."""
    moves = _shot_moves(v)
    story = "shots" in v
    shots = [x.strip() for x in re.split(r"[\n;]+", v["shots"]) if x.strip()] if story else v["images"]
    if len(moves) != len(shots):
        raise ValueError(f"Há {len(shots)} planos e {len(moves)} movimentos. Use uma linha para todos ou uma por plano.")
    nodes, animations, clips = [], [], []
    for n, (shot, move) in enumerate(zip(shots, moves), 1):
        if story:
            nodes.append(dict(id=f"direct{n}", label=f"Direção do plano {n}", cap="direction",
                              params=dict(prompt=shot, dir_genre=v["genre"])))
            nodes.append(dict(id=f"still{n}", label=f"Gerar plano {n}", cap="app.create",
                              bind={"prompt": f"direct{n}.text"},
                              params=dict(aspect=v["ratio"].split()[-1], quality="standard", variations=1)))
            source = f"still{n}.result"
        else:
            nodes.append(dict(id=f"frame{n}", label=f"Enquadrar plano {n}", cap="frame",
                              inputs={"image": {"media": shot}}, params=dict(ratio=v["ratio"], fit="Preencher")))
            source = f"frame{n}.image"
        animations.append(dict(id=f"move{n}", label=f"Animar plano {n}", cap="app.animate", each="image",
                               inputs={"image": {"from": source}}, params={**_film_motion(v), "prompt": move}))
        clips.append({"from": f"move{n}.result"})
    nodes.extend(animations)
    nodes.append(dict(id="film", label="Juntar o filme", cap="video_join", inputs={"videos": clips},
                      params=dict(ratio=v["ratio"], fit="Preencher", mute=True)))
    if not story:
        nodes.append(dict(id="seam", label="Medir o fim contra o começo", cap="loop_check",
                          inputs={"video": {"from": "film.video"}}))
    return {"nodes": nodes}


def build_story_clips(v, preview=False):
    if len(_shot_moves(v)) > 1:
        return _directed_film(v)
    return {"nodes": [
        dict(id="shots", label="Os planos", cap="text_list", params=dict(text=v["shots"])),
        dict(id="direct", label="Direção de cinema", cap="direction", each="text", inputs={"text": {"from": "shots.texts"}}, params={"dir_genre": v["genre"]}),
        dict(id="still", label="Imagem de cada plano", cap="app.create", each="prompt", bind={"prompt": "direct.text"}, params=dict(aspect=v["ratio"].split()[-1], quality="standard", variations=1)),
        dict(id="move", label="Animar cada imagem", cap="app.animate", each="image", inputs={"image": {"from": "still.result"}}, params=_film_motion(v)),
        dict(id="film", label="Juntar o filme", cap="video_join", inputs={"videos": {"from": "move.result"}}, params=dict(ratio=v["ratio"], fit="Preencher", mute=True)),
    ]}


def build_shots_to_film(v, preview=False):
    """Already-made shots (approved, edited or from «Storyboard») -> one clip per shot -> joined film. Unlike `storyboard_em_filme` nothing is regenerated."""
    if len(_shot_moves(v)) > 1:
        return _directed_film(v)
    return {"nodes": [
        dict(id="frame", label="Enquadrar cada plano", cap="frame", each="image", inputs={"image": medias(v["images"])}, params=dict(ratio=v["ratio"], fit="Preencher")),
        dict(id="move", label="Animar cada plano", cap="app.animate", each="image", inputs={"image": {"from": "frame.image"}}, params=_film_motion(v)),
        dict(id="film", label="Juntar o filme", cap="video_join", inputs={"videos": {"from": "move.result"}}, params=dict(ratio=v["ratio"] if v["ratio"] in cf_finish.SEQUENCE_SIZES else "Paisagem · 16:9", fit="Preencher", mute=True)),
        dict(id="seam", label="Medir o fim contra o começo", cap="loop_check", inputs={"video": {"from": "film.video"}}),
    ]}


def build_character(v, preview=False):
    return {"nodes": [
        dict(id="cut", label="Tirar o fundo", cap="app.removebg", inputs={"image": {"media": v["image"]}}, params=dict(model="u2netp", background="Transparente")),
        dict(id="sheet", label="Folha de personagem", cap="app.character_sheet", inputs={"image": {"from": "cut.result"}}, params=dict(set=v["set"])),
        dict(id="grade", label="Ampliar a folha", cap="upscale", inputs={"image": {"from": "sheet.result"}}, params=dict(scale=2)),
    ]}


def _enum(id_, label, options, default=None):
    return dict(id=id_, kind="enum", label=label, options=list(options), default=default if default is not None else list(options)[0])


NO_LOOK = "Sem look"
RATIOS = list(cf_finish.SIZES)
GENRES = [v for v, _ in cf_director.options("genre")]

RECIPES = {r.id: r for r in [
    Recipe("conferir_continuidade", "Conferir continuidade do vídeo", "Localiza congelamentos, escuro, oscilações de luz e lacunas na cadência.", "Vídeo",
           [dict(id="video", kind="video", label="Vídeo"),
            dict(id="freeze_seconds", kind="number", label="Pouca variação por pelo menos (s)", min=.1, max=60, default=1),
            dict(id="freeze_noise", kind="number", label="Limiar de pouca variação (0 a 1)", min=.000001, max=1, default=.003),
            dict(id="black_seconds", kind="number", label="Trecho escuro mínimo (s)", min=.1, max=60, default=1),
            dict(id="flicker_delta", kind="number", label="Variação mínima de luminosidade (0 a 1)", min=.01, max=1, default=.18)],
           build_video_review, evidence="FFmpeg em CPU com clipes reais de teste"),
    Recipe("polir_lote", "Polir um lote de imagens", "Enquadra e dá o mesmo look a até 16 imagens, uma de cada vez; monta a folha e separa a mais nítida.", "Lote",
           [dict(id="images", kind="images", label="Imagens", min=1, max=16), _enum("ratio", "Proporção", RATIOS), _enum("look", "Look", cf_finish.LOOKS),
            dict(id="strength", kind="number", label="Intensidade do look", min=0, max=100, default=70)], build_polish,
           evidence="tests/test_recipes.py: 4 imagens reais, 2 passos por item, cache por item"),
    Recipe("looks_lado_a_lado", "Todos os looks lado a lado", "Aplica cada look à mesma imagem e mostra a grade para você escolher.", "Lote",
           [dict(id="image", kind="image", label="Imagem"), dict(id="strength", kind="number", label="Intensidade", min=0, max=100, default=80)], build_looks,
           evidence="tests/test_recipes.py: 4 looks reais ligados por bind"),
    Recipe("folha_de_quadros", "Folha de quadros de um vídeo", "Tira um quadro a cada N segundos, monta a folha e indica o mais nítido (bom para capa).", "Vídeo",
           [dict(id="video", kind="video", label="Vídeo"), dict(id="every_s", kind="number", label="Um quadro a cada (s)", min=0.1, max=60, default=1),
            dict(id="max", kind="number", label="Quadros no máximo", min=1, max=32, default=8)], build_frames, evidence="tests/test_recipes.py: clipe real do ffmpeg"),
    Recipe("clipes_em_sequencia", "Clipes em sequência", "Emenda de 2 a 8 clipes no mesmo formato e mede a volta ao início do resultado.", "Vídeo",
           [dict(id="videos", kind="videos", label="Clipes", min=2, max=8), _enum("ratio", "Formato", cf_finish.SEQUENCE_SIZES), dict(id="mute", kind="bool", label="Sem som", default=True)],
           build_sequence, evidence="tests/test_recipes.py: 2 clipes reais emendados"),
    Recipe("recortes_em_lote", "Recortes em lote", "Remove o fundo de várias imagens (U²-Net no CPU) e junta numa folha.", "Lote",
           [dict(id="images", kind="images", label="Imagens", min=1, max=12), _enum("background", "Fundo", ["Transparente", "Branco", "Preto"])], build_cutouts,
           evidence="tests/test_recipes.py: U²-Net real (u2netp) em CPU"),
    Recipe("apresentacao_de_imagens", "Apresentação de imagens", "Enquadra e dá o mesmo look a até 12 imagens e monta um vídeo com zoom lento e fade.", "Vídeo",
           [dict(id="images", kind="images", label="Imagens", min=2, max=12), _enum("ratio", "Formato", cf_finish.SEQUENCE_SIZES), _enum("look", "Look", cf_finish.LOOKS),
            dict(id="seconds", kind="number", label="Segundos por imagem", min=0.5, max=8, default=2), dict(id="zoom", kind="bool", label="Zoom lento", default=True)], build_slideshow,
           evidence="tests/test_recipes.py: 4 imagens reais viram um MP4 de duração conferida"),
    Recipe("animatic_do_storyboard", "Animatic do storyboard", "Pega os planos já feitos (por exemplo os do app Storyboard), enquadra todos igual, dá o mesmo look se quiser e entrega uma folha numerada e um animatic com zoom e fade.", "Vídeo",
           [dict(id="images", kind="images", label="Planos, na ordem", min=2, max=12), _enum("ratio", "Formato", cf_finish.SEQUENCE_SIZES), _enum("look", "Look", [NO_LOOK, *cf_finish.LOOKS]),
            dict(id="seconds", kind="number", label="Segundos por plano", min=0.5, max=8, default=2), dict(id="zoom", kind="bool", label="Zoom lento", default=True), dict(id="fade", kind="bool", label="Fade entre planos", default=True)],
           build_animatic, evidence="tests/test_recipes.py: 4 planos reais viram folha numerada e MP4 de duração conferida"),
    Recipe("melhores_do_lote", "Melhores do lote", "Descarta as imagens que reprovam na conferência técnica, fica com as primeiras, dá o look e monta a folha.", "Lote",
           [dict(id="images", kind="images", label="Imagens", min=1, max=16), dict(id="checks", kind="enumlist", label="Conferências", options=["not_blank", "sharp", "exposure", "size", "structure"], default=["not_blank", "sharp"]),
            dict(id="count", kind="number", label="Quantas ficam", min=1, max=16, default=4), _enum("look", "Look", cf_finish.LOOKS)], build_best_of,
           evidence="tests/test_recipes.py: conferência real descarta uma imagem lisa"),
    Recipe("boomerang_de_clipes", "Boomerang de clipes", "Cada clipe vai e volta (loop natural); com vários, os loops são emendados.", "Vídeo",
           [dict(id="videos", kind="videos", label="Clipes", min=1, max=6), _enum("ratio", "Formato", cf_finish.SEQUENCE_SIZES)], build_boomerangs,
           evidence="tests/test_recipes.py: 2 clipes reais com boomerang e emenda"),
    Recipe("varredura_de_intensidade", "Varredura de intensidade", "Aplica o mesmo look em várias intensidades (de X a Y) e mostra tudo lado a lado, para escolher o ponto certo.", "Lote",
           [dict(id="image", kind="image", label="Imagem"), _enum("look", "Look", cf_finish.LOOKS), dict(id="start", kind="number", label="Intensidade inicial", min=0, max=100, default=20),
            dict(id="stop", kind="number", label="Intensidade final", min=0, max=100, default=100), dict(id="count", kind="number", label="Quantos valores", min=2, max=12, default=5)], build_sweep,
           evidence="tests/test_recipes.py: 5 intensidades reais ligadas por bind numérico"),
    Recipe("conferir_e_consertar", "Conferir e consertar", "Mede a imagem; se passar, só enquadra; se reprovar (mole, vazia, mal exposta), amplia reforçando a nitidez. Um se/senão de verdade.", "Lote",
           [dict(id="image", kind="image", label="Imagem"), dict(id="checks", kind="enumlist", label="Conferências", options=["not_blank", "sharp", "exposure", "size", "structure"], default=["sharp", "exposure"]),
            _enum("ratio", "Proporção final", RATIOS), dict(id="sharpen", kind="number", label="Reforço de nitidez se reprovar", min=0, max=200, default=100)], build_check_and_fix,
           evidence="tests/test_recipes.py: uma imagem nítida segue o ramo «passou», uma desfocada segue o «reprovou»"),
    Recipe("cenarios_em_matriz", "Cenários em matriz", "Combina dois eixos (ex.: personagem × lugar), aplica a direção de cinema e gera uma imagem por combinação.", "Criar",
           [dict(id="template", kind="text", label="Frase com {a} e {b}", default="{a} em {b}"), dict(id="axis_a", kind="lines", label="Valores de {a} (um por linha)", min=1, max=6, default="uma detetive\num robô velho"),
            dict(id="axis_b", kind="lines", label="Valores de {b} (um por linha)", min=1, max=6, default="um beco chuvoso\numa estação vazia"), _enum("genre", "Gênero", GENRES, "noir"),
            _enum("aspect", "Proporção", ["1:1", "16:9", "9:16", "4:5"], "16:9")], build_matrix, gpu=True, state="BLOQUEADO_GPU",
           evidence="grafo validado contra o registro real; nenhuma imagem gerada aqui"),
    Recipe("melhor_de_n_sementes", "Melhor de N sementes", "Gera a mesma cena com N sementes, descarta as que reprovam na conferência técnica, escolhe a mais nítida e amplia.", "Criar",
           [dict(id="prompt", kind="text", label="Cena", default="um farol à noite, mar agitado"), _enum("genre", "Gênero", GENRES, "drama"), _enum("aspect", "Proporção", ["1:1", "16:9", "9:16", "4:5"], "16:9"),
            dict(id="count", kind="number", label="Quantas sementes", min=2, max=8, default=4), dict(id="seed", kind="number", label="Semente inicial", min=0, max=999999, default=1000)],
           build_best_of_seeds, gpu=True, state="BLOQUEADO_GPU", evidence="grafo validado contra o registro; o bind numérico da semente foi testado em CPU com outro passo; nada gerado aqui"),
    Recipe("cena_com_elenco", "Cena com @elenco e conferência", "Gera a cena (os @nomes viram personagens do Elenco), confere a qualidade e só amplia se passar.", "Criar",
           [dict(id="prompt", kind="text", label="Cena (use @nome)", default="@Mira corre na chuva"), _enum("genre", "Gênero", GENRES, "drama"), _enum("aspect", "Proporção", ["1:1", "16:9", "9:16", "4:5"], "16:9")],
           build_cast_scene, gpu=True, state="BLOQUEADO_GPU", evidence="grafo validado; condição `when` testada em CPU com outro gerador"),
    Recipe("loop_de_imagem", "Imagem em loop perfeito", "Anima uma imagem de volta a ela mesma (Wan 2.2, rápido) e mede se a emenda aparece.", "Vídeo",
           [dict(id="image", kind="image", label="Imagem"), dict(id="prompt", kind="text", label="Movimento", default="slow gentle camera drift, subtle motion"),
            dict(id="seconds", kind="number", label="Duração (s)", min=2, max=5, default=3)], build_loop, gpu=True, state="BLOQUEADO_GPU", evidence="grafo validado; medidor testado com clipes reais"),
    Recipe("storyboard_em_filme", "Storyboard em filme", "Uma linha por plano: cada um vira imagem, depois clipe, e os clipes são emendados.", "Vídeo",
           [dict(id="shots", kind="lines", label="Planos (um por linha)", min=2, max=6, default="uma mulher abre uma porta velha\nela lê uma carta sobre a mesa\na luz da sala se apaga"),
            dict(id="motion", kind="text", label="Movimento dos clipes (uma linha para todos ou uma por plano)", multiline=True, default="slow push in, subtle motion"), _enum("genre", "Gênero", GENRES, "drama"),
            _enum("ratio", "Formato", cf_finish.SEQUENCE_SIZES), _enum("video_model", "Modelo de vídeo por plano", FILM_MODELS),
            dict(id="seconds", kind="number", label="Segundos por clipe", min=2, max=5, default=3)], build_story_clips, gpu=True, state="BLOQUEADO_GPU",
           evidence="grafo validado; junção testada com clipes reais"),
    Recipe("planos_em_filme", "Planos prontos em filme", "Anima cada plano que você já tem (sem gerar de novo) e junta os clipes na ordem, medindo a emenda final.", "Vídeo",
           [dict(id="images", kind="images", label="Planos, na ordem", min=2, max=8), dict(id="motion", kind="text", label="Movimento dos clipes (uma linha para todos ou uma por plano)", multiline=True, default="slow push in, subtle motion"),
            _enum("ratio", "Formato", cf_finish.SEQUENCE_SIZES), _enum("video_model", "Modelo de vídeo por plano", FILM_MODELS),
            dict(id="seconds", kind="number", label="Segundos por clipe", min=2, max=5, default=3)], build_shots_to_film, gpu=True, state="BLOQUEADO_GPU",
           evidence="grafo validado contra o registro; nenhum clipe gerado aqui"),
    Recipe("personagem_pronto", "Personagem pronto para usar", "Tira o fundo, monta a folha de vistas (offload de 24 GB) e amplia.", "Criar",
           [dict(id="image", kind="image", label="Imagem do personagem"), _enum("set", "Conjunto de vistas", list(cf_character.SETS))], build_character, gpu=True, state="BLOQUEADO_GPU",
           evidence="grafo validado; recorte testado com U²-Net real"),
]}


def _all(base=None):
    """Built-in recipes plus the flows saved under `base` (cf_myflows)."""
    if base is None:
        return RECIPES
    import cf_myflows
    return {**RECIPES, **cf_myflows.load(base)}


def get(recipe_id, base=None):
    found = _all(base)
    if recipe_id not in found:
        raise KeyError(recipe_id)
    return found[recipe_id]


def catalog(base=None):
    return [dict(r.public(), custom=r.id not in RECIPES) for r in _all(base).values()]


def graph_for(recipe_id, raw, base=None):
    recipe = get(recipe_id, base)
    return recipe.build(resolve(recipe, raw))
