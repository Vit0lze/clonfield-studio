"""Content Factory adapter: project/episode pipeline with per-input stage cache, driven by ClonField's job runner.

Reuses jutsuhq/content-factory (MIT) vendored in vendor/content_factory (see VENDORED.md for commit and the one local
patch). This module only configures its paths, creates episodes from a script, and runs its stages with progress.
Remotion (the renderer) has its own licence; see VENDORED.md.
"""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "vendor" / "content_factory"
_state = {"data": None}
_render_lock = threading.Lock()


def configure(base):
    """Point the engine at <base>/factory. Must run before the first engine import (the engine reads env at import)."""
    data = Path(base) / "factory"
    if _state["data"] is not None and _state["data"] != data:
        raise RuntimeError("Content Factory já foi configurado com outra pasta nesta sessão.")
    data.mkdir(parents=True, exist_ok=True)
    os.environ["CF_ROOT"], os.environ["CF_DATA"] = str(ROOT), str(data)
    for entry in (str(ROOT / "engine"),):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    _state["data"] = data
    return data


def data():
    if _state["data"] is None:
        raise RuntimeError("Content Factory não configurado.")
    return _state["data"]


def ensure_render(log=lambda line: None):
    """DATA/render: the Remotion project copied from the vendored sources, with node_modules installed once."""
    with _render_lock:
        target = data() / "render"
        if not (target / "package.json").is_file() or not (target / "package-lock.json").is_file():
            shutil.copytree(ROOT / "render", target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("node_modules"))
        marker = target / ".clonfield-render-ready"
        fingerprint = hashlib.sha256((target / "package-lock.json").read_bytes()).hexdigest()
        if not (target / "node_modules").is_dir() or not marker.is_file() or marker.read_text() != fingerprint:
            marker.unlink(missing_ok=True)
            if not shutil.which("npm"):
                raise RuntimeError("npm (Node.js) não encontrado: necessário para renderizar o vídeo.")
            log("Instalando o renderizador Remotion (uma vez)")
            subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=target, check=True, capture_output=True, text=True)
            partial = marker.with_suffix(".part")
            try:
                partial.write_text(fingerprint)
                partial.replace(marker)
            finally:
                partial.unlink(missing_ok=True)
        return target


def ensure_profile():
    """profile.yaml from the engine's own doctor, then the CPU/Linux voice stack when it picked faster-whisper
    (upstream only ships MLX voices for Apple silicon; kokoro-onnx + faster-whisper are ClonField additions)."""
    from factory.core import paths
    from factory.core import profile as profile_module
    if not paths.PROFILE.exists():
        from factory import doctor
        with contextlib.redirect_stdout(io.StringIO()):
            doctor.run()
    current = profile_module.load_profile()
    if current.get("providers", {}).get("stt") == "faster-whisper" and current.get("stt_model", "").startswith("mlx-"):
        current["stt_model"] = "base"
        current["voices"] = {**current.get("voices", {}), "en": {"engine": "kokoro-onnx", "speaker": "af_heart", "language": "en"}}
        saved = {k: v for k, v in current.items() if k not in ("rife", "depth_model")}
        profile_module.save_profile(saved)


def formats():
    from factory.core import formats as f
    return [{"id": i, "title": f.load(i).get("title", i), "modes": list(f.load(i)["render_modes"])} for i in f.ids()]


def example_script(fmt="what-if", mode="drawn"):
    from factory.core import formats as f
    for path in f.examples(f.load(fmt)):
        script = json.loads(path.read_text(encoding="utf-8"))
        if script.get("render_mode") == mode:
            return script
    raise ValueError("Sem exemplo para esse modo.")


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "episodio"


def create(script, title=None, job_id=None):
    """Validate the script against its format's schema and write episodes/<slug>/beats.json. Returns the slug."""
    from jsonschema import ValidationError, validate
    from factory.core import formats as f
    from factory.core.paths import EPISODES
    fmt = f.load(script.get("format"))
    try:
        validate(script, f.schema(fmt))
    except ValidationError as exc:
        raise ValueError("Roteiro inválido: " + exc.message[:300] + (f" (em {'/'.join(map(str, exc.path))})" if exc.path else "")) from None
    from factory.studio import compose
    issues = compose.problems(script)
    if issues:
        raise ValueError("Roteiro com problemas: " + "; ".join(issues[:5]))
    slug = slugify(title or script.get("title") or "episodio")
    if job_id is not None:
        if not isinstance(job_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", job_id):
            raise ValueError("Identificador do job inválido para a fábrica.")
        slug = f"{slug}-{job_id.lower()}"
    folder = EPISODES / slug
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "beats.json").write_text(json.dumps(script, ensure_ascii=False, indent=1), encoding="utf-8")
    return slug


def status(slug):
    from factory import stages
    from factory.core import Episode
    ep = Episode.load(slug)
    out = ep.dir / "out"
    video = out / f"{slug}.mp4"
    qa = out / "qa.json"
    keys = sorted(p.name for p in (ep.dir / "work").rglob("*.key")) if (ep.dir / "work").exists() else []
    return dict(slug=slug, stages=stages.plan(ep), video=video if video.exists() else None,
                qa=json.loads(qa.read_text()) if qa.exists() else None, cached_outputs=len(keys))


def set_image_generator(fn):
    """Register the local scene generator (`fn(prompt, shape, refs, out)`) used by the `states` render mode. Pass None to remove it."""
    from factory.providers.image import private
    private.set_generator(fn)


def run(slug, progress=lambda fraction=None, desc=None: None, names=None, cache_identity=None, check=None):
    """Run the episode's stages; every stage skips outputs whose input hash is unchanged. Progress follows stage lines."""
    from factory import stages
    from factory.core import Episode
    from factory.core.profile import load_profile
    ensure_profile()
    ep = Episode.load(slug)
    todo = stages.plan(ep, names)
    if "render" in todo:
        ensure_render(lambda line: progress(0.05, desc=line))
    class Tap(io.StringIO):
        busy = False

        def write(self, text):
            if not Tap.busy:  # a progress callback that prints must not feed back into this tap
                Tap.busy = True
                try:
                    for line in text.splitlines():
                        if line.strip():
                            progress(None, desc=line.strip()[:140])
                finally:
                    Tap.busy = False
            return super().write(text)
    tap = Tap()
    profile = load_profile()
    if cache_identity is not None:
        profile["clonfield_cache_identity"] = cache_identity
    # Scenes come ONLY from the local worker (or none, in `drawn` mode): the paid image APIs the engine knows are never selected here.
    from factory.providers.image import private
    profile["providers"] = {**profile.get("providers", {}), "image": ({"clonfield": 1} if private.available() else {})}
    done = 0
    for name in todo:
        if check is not None:
            check()
        progress(done / max(len(todo), 1), desc=f"Etapa {name}")
        with contextlib.redirect_stdout(tap):
            stage = __import__(f"factory.stages.{name}", fromlist=["run"])
            if name == "render" and check is not None:
                stage.run(ep, profile, check=check)
            else:
                stage.run(ep, profile)
        done += 1
    progress(1.0, desc="Vídeo pronto")
    return status(slug)
