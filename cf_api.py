"""HTTP API and static hosting for the Studio web app. Pure Starlette so it runs under Gradio or alone."""

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import requests
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.datastructures import UploadFile
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import cf_apps
import cf_vace_review
import cf_matte_edit
import cf_matte_quality
import cf_object_video
import cf_registry as registry_mod
import cf_search
import cf_sizes
import cf_upscale
import cf_router
import cf_assets
import cf_agent
import cf_capabilities
import cf_chat
import cf_dag
import cf_myflows
import cf_recipes
import cf_contracts
import cf_cast
import cf_asset_graph
import cf_cinema
import cf_env
import cf_favorites
import cf_library
import cf_llm
import cf_civitai
import cf_jobs
import cf_loras
import cf_tiers
import cf_workflows as workflows
import cf_seedvr2 as seedvr2
import cf_storyboard
import cf_subtitles
from cf_jobs import JobError

PREFIX = "/clonfield/api"
MAX_UPLOAD = 1024**3
UPLOAD_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".mp4", ".mov", ".webm", ".mkv",
                   ".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a", ".json", ".safetensors"}
FILE_FIELDS = {"files"}


class RevalidatedFiles(StaticFiles):
    """Static files that the browser must revalidate (ETag), so a new Studio build never hides behind a cached module."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def worker_rss_gb():
    """Resident memory of the ComfyUI worker in GB, or None when it is not running."""
    import cf_worker
    import cf_workflows
    found = cf_worker.find(cf_worker.port_of(cf_workflows.SERVER))
    return cf_worker.rss_gb(found[0]) if found else None


def build_app(base, out_dir, verify, secret, portal_dir=None):
    base, out_dir = Path(base), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    uploads = base / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    cf_apps.configure(base, out_dir)
    cf_civitai.set_cover_cache(base / "cache" / "covers")
    manager = cf_jobs.Manager(out_dir)
    manager.before_gpu = cf_llm.release_gpu
    try:
        import cf_worker
        import cf_workflows
        cf_worker.capture(cf_workflows.SERVER)  # how the worker was started, so it can be restarted (memory only)
    except Exception:
        pass
    import cf_worker as _cf_worker
    cf_llm.set_gpu_guard(lambda: manager.gpu_active or _cf_worker.busy())  # a classic-mode prompt also holds the worker (V9-P0)
    cf_llm.set_gpu_reservation(manager.gpu_gate, _cf_worker.reserve_idle)

    def free_comfy():
        import requests as _requests
        with _requests.Session() as session:
            session.trust_env = False
            workflows.free_models(session)
    cf_llm.set_comfy_release(free_comfy)
    tier = cf_tiers.detect()
    secret = secret.encode() if isinstance(secret, str) else secret

    def sign(rel, ttl=6 * 3600):
        # The expiry is rounded to a fixed window, so the same file gets the SAME url on every poll within the window.
        # A url that changes every second makes the browser refetch (and repaint) every image on every refresh.
        window = ttl // 2
        expires = (int(time.time()) // window + 2) * window
        mac = hmac.new(secret, f"{rel}|{expires}".encode(), hashlib.sha256).hexdigest()[:32]
        return f"{PREFIX}/files/{rel}?e={expires}&s={mac}"

    def signed(rel, expires, mac):
        try:
            good = hmac.new(secret, f"{rel}|{int(expires)}".encode(), hashlib.sha256).hexdigest()[:32]
            return int(expires) > time.time() and hmac.compare_digest(good, mac)
        except (TypeError, ValueError):
            return False

    def authed(request):
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        return scheme.lower() == "bearer" and verify(token)

    def guard(handler):
        async def wrapped(request):
            if not authed(request):
                return JSONResponse({"detail": "Sessão inválida. Conecte novamente."}, 401, {"Cache-Control": "no-store"})
            try:
                return await handler(request)
            except JobError as exc:
                return JSONResponse({"detail": str(exc)}, 400)
            except ValueError as exc:
                return JSONResponse({"detail": str(exc)}, 400)
        return wrapped

    def public_job(job):
        data = job.snapshot(manager.position(job))
        data["results"] = [{**r, "url": sign(r["path"])} for r in data["results"]]
        run = (data.get("params") or {}).get("run")
        if run:
            data["run"] = run  # the DAG run record the screen reads for the per-step timeline
        plan = (data.get("params") or {}).get("plan")
        if plan:
            data["plan"] = plan  # the steps an agent job was built with (capability + params), available before the run record exists
        used = (data.get("params") or {}).get("_asset_versions")
        if used:
            data["asset_versions"] = used  # which AssetRef version each a_/v_ id resolved to (provenance)
        if job.app in ("sam2", "matte-edit") and job.status == "concluído":
            data["matte_review"] = (data.get("params") or {}).get("_matte_review")
            sources = job_media_ids(data.get("params") or {}, "video")
            if sources:
                data["source_video_id"] = sources[0]
        if job.app in ("vace", "recolor") and job.status == "concluído":
            review = dict((data.get("params") or {}).get("_object_review") or {})
            path = review.pop("preview_path", None)
            image = next((r for r in data["results"] if r["path"] == path and r["kind"] == "image"), None)
            if image:
                review["preview_url"] = image["url"]
                data["results"].remove(image)
            if review:
                data["object_review"] = review
        if job.app == "chroma":
            data["source_video_id"] = (data.get("params") or {}).get("_chroma_source")
            data["source_video_offset"] = ((data.get("params") or {}).get("_chroma_timing") or {}).get("source_picture_start", 0)
        if job.app == "openjutsu" and job.status == "concluído":
            data["openjutsu_review"] = True
        if job.app in cf_apps.wan.APP_IDS and job.status == "concluído":
            takes = (data.get("params") or {}).get("_video_takes")
            if takes:
                published = {result["path"]: result for result in data["results"]}
                previews = set()
                data["video_takes"] = []
                for take in takes:
                    public_take = {key: value for key, value in take.items() if key != "prompt"}
                    if "anchor_review" in take:
                        review = dict(take["anchor_review"])
                        image = published.get(review.pop("preview_path", None))
                        if image and image["kind"] == "image":
                            review["preview_url"] = image["url"]
                            previews.add(image["path"])
                        public_take["anchor_review"] = review
                    data["video_takes"].append(public_take)
                data["results"] = [item for item in data["results"] if item["path"] not in previews]
        if job.app == "create" and data["status"] == "concluído":
            takes = (data.get("params") or {}).get("_image_takes")
            if takes:
                data["image_takes"] = takes
        if job.app == "chroma-track" and data["status"] == "concluído":
            data["tracking"] = data["params"].get("_tracking")
        data.pop("params", None)
        return data

    # ---- read endpoints
    async def system(request):
        def read():
            info = {"tier": tier.public(), "version": 2}
            mem = {}
            try:
                for line in Path("/proc/meminfo").read_text().splitlines():
                    key, value = line.split(":", 1)
                    mem[key] = int(value.split()[0])
            except (OSError, ValueError):
                pass
            info["ram_gb"] = round(mem.get("MemTotal", 0) / 1024**2, 1)
            info["ram_free_gb"] = round(mem.get("MemAvailable", 0) / 1024**2, 1)
            info["worker_rss_gb"] = worker_rss_gb()  # the ComfyUI process only: shows its memory growing job after job
            usage = shutil.disk_usage(base)
            info["disk_free_gb"] = round(usage.free / 1024**3, 1)
            info["credentials"] = {"hf": bool(os.environ.get("HF_TOKEN")), "civitai": bool(os.environ.get("CIVITAI_TOKEN"))}
            try:
                with requests.Session() as session:
                    session.trust_env = False
                    stats = session.get(f"{workflows.SERVER}/system_stats", timeout=2).json()
                    queue = session.get(f"{workflows.SERVER}/queue", timeout=2).json()
                info["worker"] = {"ok": True, "running": len(queue.get("queue_running", [])),
                                  "pending": len(queue.get("queue_pending", [])),
                                  "version": stats.get("system", {}).get("comfyui_version")}
            except (requests.RequestException, ValueError):
                info["worker"] = {"ok": False, "log": workflows.worker_log_tail(8)}
            return info
        return JSONResponse(await run_in_threadpool(read), headers={"Cache-Control": "no-store"})

    async def apps(request):
        registry = cf_apps.registry()
        return JSONResponse([app.describe(tier) for app in registry.values() if not app.hidden])

    async def benchmarks(request):
        try:
            return JSONResponse(json.loads((cf_apps.ENV["base"] / "benchmarks.json").read_text()))
        except (OSError, ValueError):
            return JSONResponse([])

    async def route_request(request):
        body = await request.json()
        kinds = {k for k in (body.get("media") or []) if k in ("image", "video", "audio")}
        try:
            return JSONResponse(await run_in_threadpool(cf_router.route, str(body.get("request", ""))[:2000], kinds, cf_apps.registry(), tier))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)

    async def plan_request(request):
        body = await request.json()
        kinds = {k for k in (body.get("media") or []) if k in ("image", "video", "audio")}
        try:
            result = await run_in_threadpool(cf_router.plan, str(body.get("request", ""))[:2000], kinds, cf_apps.registry(), tier)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        return JSONResponse(result)

    def cast_item(item):
        return dict(id=item["id"], name=item["name"], description=item.get("description", ""), created=item.get("created"),
                    image=sign(f"cast/{item['image']}") if item.get("image") else None)

    async def cast_list(request):
        return JSONResponse([cast_item(i) for i in cf_cast.load(base)])

    async def cast_create(request):
        body = await request.json()
        image = None
        ident = str(body.get("upload") or "")
        if ident:
            if not re.fullmatch(r"[0-9a-f]{32}", ident):
                raise ValueError("Arquivo enviado inválido.")
            found = next(iter((uploads / ident).iterdir()), None) if (uploads / ident).is_dir() else None
            if found is None:
                raise ValueError("A imagem enviada expirou. Envie de novo.")
            image = found
        return JSONResponse(cast_item(cf_cast.add(base, body.get("name"), body.get("description"), image)))

    async def cast_delete(request):
        cf_cast.remove(base, request.path_params["ident"])
        return JSONResponse({"ok": True})

    async def slots(request):
        key = request.query_params.get("model", "")
        if key not in cf_apps.IMAGE_MODELS:
            return JSONResponse({"detail": "Modelo desconhecido."}, 404)
        return JSONResponse(await run_in_threadpool(registry_mod.slots, key, cf_apps.ENV["civitai"]))

    # ------------------------------------------------------------ chat sessions
    async def sessions_list(request):
        return JSONResponse(cf_chat.listing(base), headers={"Cache-Control": "no-store"})

    async def sessions_create(request):
        body = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
        return JSONResponse(cf_chat.create(base, str((body or {}).get("title", ""))), 201)

    def session_or_404(ident):
        try:
            return cf_chat.load(base, ident)
        except KeyError:
            return None

    def with_urls(session):
        for item in session["media"]:
            folder = uploads / item["id"]
            found = next(iter(folder.iterdir()), None) if folder.is_dir() else None
            item["url"] = sign(found.relative_to(base).as_posix()) if found else None
            item["gone"] = found is None
        return session

    async def sessions_get(request):
        session = session_or_404(request.path_params["id"])
        if session is None:
            return JSONResponse({"detail": "Conversa não encontrada."}, 404)
        return JSONResponse(with_urls(session), headers={"Cache-Control": "no-store"})

    async def sessions_delete(request):
        try:
            cf_chat.delete(base, request.path_params["id"])
        except KeyError:
            return JSONResponse({"detail": "Conversa não encontrada."}, 404)
        return JSONResponse({"ok": True})

    async def sessions_rename(request):
        title = str((await request.json()).get("title", "")).strip()[:80]
        if not title:
            return JSONResponse({"detail": "Dê um nome à conversa."}, 400)
        session = cf_chat.update(base, request.path_params["id"], lambda current: current.update(title=title))
        if session is None:
            return JSONResponse({"detail": "Conversa não encontrada."}, 404)
        return JSONResponse({"ok": True})

    def write_reply(session_id, reply_id, plan_id, snap):
        """Runs in a thread: the local model can take a while, so the plan is already on screen while it writes."""
        try:
            out = cf_llm.converse(snap["text"], snap["kinds"], snap["titles"], snap["conversation"], snap["history"], snap["apps"])
            error = None
        except (cf_llm.LLMError, requests.RequestException) as exc:
            out, error = None, str(exc)[:160]

        def apply(session):
            for m in session["messages"]:
                if m["id"] == reply_id:
                    m["pending"] = False
                    if out:
                        m["text"], m["question"], m["model"] = out["reply"], out["question"], cf_llm.models()[0]
                    else:
                        m["text"], m["error"] = f"Não consegui falar com o modelo local agora ({error}). O plano acima continua valendo.", True
                elif plan_id and m["id"] == plan_id and out and out.get("prompt") and m["plan"].get("prompt") == m["plan"].get("text") and not any(x["role"] == "job" for x in session["messages"]):
                    m["plan"]["prompt"] = out["prompt"]  # only fills the box if the user has not rewritten it and nothing has run yet
        cf_chat.update(base, session_id, apply)

    # ---- capabilities, DAG, agent
    def capability_registry():
        return cf_capabilities.Registry(cf_apps.registry(), tier)

    def dag_env(resolver):
        return cf_dag.Env(base, out_dir, tier, resolver)

    def media_file(ident, used=None):
        """The one place an id becomes a file: a 32-hex upload folder, or an asset id (v_ = exact version, a_ = its current one).
        Asset ids resolve to the blob itself (no copy); `used` collects {requested id: version_id} for provenance. None when unknown."""
        if not isinstance(ident, str):
            return None
        if re.fullmatch(r"[0-9a-f]{32}", ident):
            folder = uploads / ident
            return next(iter(folder.iterdir()), None) if folder.is_dir() else None
        found = cf_asset_graph.resolve_ref(base, ident)
        if found is None:
            return None
        if used is not None:
            used[ident] = found[1]["version_id"]
        return found[0]

    def upload_media(ident):
        """A media id (upload or asset version) as a DAG artifact source. Only ids that really exist resolve."""
        used = {}
        found = media_file(ident, used)
        if found is None:
            return None
        return dict(type=cf_jobs.KINDS.get(found.suffix.lower(), "file"), path=str(found), name=found.name,
                    version_id=used.get(ident))

    async def capabilities_list(request):
        q = request.query_params
        found = capability_registry().catalog(kind=q.get("kind") or None, query=q.get("q") or None, produces=q.get("produces") or None, accepts=q.get("accepts") or None)
        if q.get("app"):  # the capabilities one app uses or lets you insert around its result
            found = [c for c in found if any(x["app"] == q["app"] for x in c["consumers"] + c["insertable_in"])]
        return JSONResponse(found, headers={"Cache-Control": "no-store"})

    async def capability_get(request):
        try:
            return JSONResponse(capability_registry().describe(request.path_params["id"]))
        except KeyError:
            return JSONResponse({"detail": "Capacidade desconhecida."}, 404)

    async def dag_validate(request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Informe o grafo em um objeto JSON.")
        report = cf_dag.validate(body.get("graph") or {}, capability_registry(), tier, upload_media)
        return JSONResponse(dict(ok=report["ok"], errors=report["errors"], order=report["order"], resources=report["resources"]))

    def dag_requires_confirmation(reports):
        return any(report["resources"]["risk"] != "low" for report in reports)

    def dag_confirmation_response():
        return JSONResponse({"detail": "Este fluxo usa uma capacidade que exige confirmação para executar.", "needs_confirmation": True}, 409)

    async def dag_run(request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Informe o grafo em um objeto JSON.")
        registry = capability_registry()
        graph, env = dag_env(upload_media).pin_media(body.get("graph") or {})
        report = cf_dag.validate(graph, registry, tier, env.resolve_media)
        if not report["ok"]:
            return JSONResponse({"detail": "O grafo tem incompatibilidades.", "errors": report["errors"]}, 409)
        if dag_requires_confirmation((report,)) and body.get("confirm") is not True:
            return dag_confirmation_response()
        force = body.get("force", [])
        if not isinstance(force, list) or any(not isinstance(node, str) for node in force):
            raise ValueError("Informe em force uma lista de identificadores de nós.")
        title = "Grafo · " + ", ".join(n["cap"] for n in graph["nodes"])[:60]

        run_id = uuid.uuid4().hex[:12]

        def runner(ctx):
            return cf_dag.job_result(cf_dag.execute(graph, registry, env, ctx, run_id=run_id, force=force, job_id=ctx.job.id))

        job = manager.submit("dag", title, {"run": run_id, "_asset_versions": env.asset_versions}, report["resources"]["lane"], runner,
                             on_finish=lambda job: cf_dag.finish_publication(env, job), require_all_files=True)
        return JSONResponse(public_job(job), 202)

    async def cinema_validate(request):
        body = await request.json()
        timeline = body.get("timeline")
        try:
            sources = cf_cinema.validate(timeline, base)
        except ValueError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, 400)
        return JSONResponse({"ok": True, "duration_s": round(cf_cinema.duration(timeline), 3), "shots": len(timeline["video"]),
                             "versions": sorted(sources)})

    async def cinema_render(request):
        """Renders a Timeline.v1 on the CPU lane. Unchanged shots, stems and mix come from <base>/cinema/cache."""
        body = await request.json()
        timeline = body.get("timeline")
        try:
            sources = cf_cinema.validate(timeline, base)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)

        def runner(ctx):
            try:
                folder = ctx.out_dir / f"cinema_{ctx.job.id.removeprefix('job_')}"  # one folder per export: a later one never overwrites it
                record = cf_cinema.render(timeline, base, folder, ctx.progress, ctx.control)
            except cf_cinema.Cancelled:
                raise cf_jobs.JobError("Cancelado por você.", "cancelado")
            return cf_cinema.result_files(record, folder)

        title = "Cinema · " + str(timeline.get("title") or timeline.get("name") or "curta")[:60]
        job = manager.submit("cinema", title, {"_asset_versions": {v: v for v in sorted(sources)}}, "cpu", runner)
        return JSONResponse(public_job(job), 202)

    def cinema_project_public(project):
        """The project plus what the screen draws: each shot with its time span and the versions of its asset (signed urls),
        per cut the audio lanes and the current render signature (to tell whether an export still shows this timeline)."""
        history_actions = {action: bool(project.get("_" + action)) for action in ("undo", "redo")}
        project = {k: v for k, v in project.items() if k not in ("_undo", "_redo")}
        shots, end = [], 0.0
        fps = project["timeline"].get("fps", 24)
        spans = list(cf_cinema.shot_spans(project["timeline"]))
        specs = cf_cinema.picture_specs(project["timeline"]["video"])
        for shot, (start, count, overlap), limit in zip(project["timeline"]["video"], spans, cf_cinema.dissolve_limits(spans)):
            span = count / fps
            end = (start + count) / fps
            item = dict(shot, start=round(start / fps, 3), end=round(end, 3), spec=specs[shot["id"]],
                        dissolve_frames=overlap, dissolve_max_frames=limit)
            if isinstance(shot["src"], str):
                ref = cf_asset_graph.get_version(base, shot["src"])
                asset = cf_asset_graph.get(base, ref["asset_id"])
                versions = {v["version_id"]: v for v in cf_asset_graph.versions(base, ref["asset_id"])}
                item.update(asset_id=ref["asset_id"], asset_title=asset.get("title"), kind=ref["kind"], version=version_public(ref),
                            natural_s=(ref.get("media") or {}).get("duration_s"),
                            versions=[version_public(v) for v in versions.values()])
                if any(v["metadata"].get("source_window") for v in versions.values()):
                    item["take_alignment"] = {key: alignment for key, version in versions.items()
                                              if (alignment := cf_cinema.take_reference_alignment(shot, ref, version, versions, fps)) is not None}
                if ref["kind"] == "video":
                    path = cf_asset_graph.resolve(base, shot["src"])
                    entry = float(shot.get("in", 0))
                    natural, shown = cf_cinema.video_edit_clock(path, 0 if shot.get("loop") else entry)
                    if natural is not None:
                        item["natural_s"] = round(natural, 6)
                        item["source_in_s"] = round(entry % natural if shot.get("loop") else shown, 6)
                        if not shot.get("loop"):
                            playable = max(0, natural - shown) / float(shot.get("speed", 1))
                            if shot.get("pingpong"):
                                leg = cf_cinema.frames(playable, fps)
                                playable = (leg + max(0, leg - 2)) / fps
                            freeze = span - playable
                            if freeze >= 1 / fps:
                                item["freeze_s"] = round(freeze, 3)
                    if path is not None and shot.get("source_audio"):
                        try:
                            window = cf_cinema.source_audio_window(path, shot, span)
                        except ValueError:
                            window = None
                        item["source_audio_span"] = [round(t, 4) for t in window[2:]] if window else []
            shots.append(item)

        def lane(clips):
            out = []
            for index, clip in enumerate(clips):
                ref = cf_asset_graph.get_version(base, clip["src"])
                natural = (ref.get("media") or {}).get("duration_s")
                start = float(clip.get("at", 0))
                requested = clip.get("dur")
                if start >= end:
                    length, coverage = 0., "outside"
                else:
                    try:
                        length, decoded, before_film_end = cf_cinema.audio_clip_span(cf_asset_graph.resolve(base, clip["src"]), clip, end)
                    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
                        length, coverage = min(max(0., end - start), float(requested)) if requested else None, "unknown"
                    else:
                        natural = decoded if decoded is not None else natural
                        if length <= 0:
                            coverage = "empty"
                        elif before_film_end is not None and length < before_film_end - .001:
                            coverage = "film_short"
                        elif requested and length < requested - .001:
                            coverage = "source_short"
                        else:
                            coverage = "full"
                out.append(dict(index=index, src=clip["src"], at=start, dur=round(length, 6) if length is not None else None, set_dur=requested,
                                coverage=coverage, source_in=clip.get("in", 0),
                                natural_s=natural, title=(ref.get("metadata") or {}).get("title"), note=clip.get("note"),
                                gain_db=clip.get("gain_db", 0), fade_in=clip.get("fade_in"), fade_out=clip.get("fade_out"), version=ref["number"],
                                url=version_public(ref)["url"]))
            return out

        cuts = {cid: dict(label=cut.get("label", cid), note=cut.get("note"), mix=cut.get("mix", {}),
                          mix_values=cf_cinema.mix_values(cut.get("mix")), mix_changed=sorted(cf_cinema.mix_stored(cut.get("mix"))),
                          signature=cf_cinema.signature(project, cid),
                          lanes={track: lane(clips) for track, clips in cf_cinema.compose(project, cid, include_inactive=True)["audio"].items()})
                for cid, cut in project["cuts"].items()}
        return dict(project, history_actions=history_actions, shots=shots, cuts_view=cuts,
                    duration_s=round(end, 3), duration_exact_s=end,
                    caption_coverage=[cf_cinema.caption_coverage(cue, end) for cue in project["timeline"].get("captions", [])],
                    frame_size=project["timeline"].get("size", [1280, 720]),
                    shot_limits=list(cf_cinema.SHOT_DUR),
                    mix_default=cf_cinema.MIX_DEFAULT, mix_range=cf_cinema.MIX_RANGE)

    def cinema_call(change, status=200):
        """Run one project change in a worker thread and answer with the whole project (or the reason it was refused)."""
        async def answer(request):
            try:
                body = await request.json() if request.method == "POST" else {}
            except ValueError:
                return JSONResponse({"detail": "Informe os dados do projeto em JSON."}, 400)
            if not isinstance(body, dict):
                return JSONResponse({"detail": "Informe os dados do projeto em um objeto."}, 400)
            try:
                project = await run_in_threadpool(lambda: change(request.path_params, body))
                public = await run_in_threadpool(cinema_project_public, project)
            except KeyError:
                return JSONResponse({"detail": "Projeto não encontrado."}, 404)
            except cf_cinema.StaleProject as exc:
                return JSONResponse({"detail": str(exc)}, 409)
            except (ValueError, cf_asset_graph.NotFound) as exc:
                return JSONResponse({"detail": str(exc)}, 400)
            return JSONResponse(public, status, headers={"Cache-Control": "no-store"})
        return answer

    async def cinema_projects(request):
        if request.method == "GET":
            return JSONResponse(cf_cinema.list_projects(base), headers={"Cache-Control": "no-store"})
        return await cinema_call(lambda _, b: cf_cinema.create_project(base, b.get("title"), b.get("timeline"), b.get("cuts"), b.get("cut")), 201)(request)

    def shot_change(params, body):
        pid, shot = params["id"], params["shot"]
        revision = body.get("expected_revision")
        if "version" in body:
            if set(body) - {"version", "reset_entry", "align_entry", "mute_original", "expected_revision"}:
                raise ValueError("Use apenas os ajustes de início e áudio disponíveis na troca de tomada.")
            return cf_cinema.set_shot_version(base, pid, shot, body["version"], reset_entry=body.get("reset_entry", False),
                                              align_entry=body.get("align_entry", False),
                                              mute_original=body.get("mute_original", False), expected_revision=revision)
        if body.get("remove"):
            return cf_cinema.remove_shot(base, pid, shot, expected_revision=revision)
        if "dur" in body:
            return cf_cinema.set_shot_duration(base, pid, shot, body["dur"], expected_revision=revision)
        if "source_audio" in body:
            return cf_cinema.set_shot_source_audio(base, pid, shot, body["source_audio"], expected_revision=revision)
        if "crop" in body:
            return cf_cinema.set_shot_crop(base, pid, shot, body["crop"], expected_revision=body.get("expected_revision"))
        if "in" in body:
            return cf_cinema.set_shot_in(base, pid, shot, body["in"], expected_revision=body.get("expected_revision"))
        if "direction" in body:
            return cf_cinema.set_shot_direction(base, pid, shot, body["direction"], expected_revision=body.get("expected_revision"))
        if "dissolve_frames" in body:
            return cf_cinema.set_shot_dissolve(base, pid, shot, body["dissolve_frames"], expected_revision=body.get("expected_revision"))
        raise ValueError("Informe qual ajuste deseja aplicar ao plano.")

    def recover_cinema_project(params, _):
        with manager.cv:
            def job_state(ident):
                job = manager.get(ident)
                return job.snapshot() if job is not None else None
            return cf_cinema.recover_exports(base, params["id"], job_state)

    cinema_project = cinema_call(recover_cinema_project)
    cinema_project_add = cinema_call(lambda p, b: cf_cinema.add_shot(base, p["id"], b.get("asset"), b.get("dur"),
                                                                  expected_revision=b.get("expected_revision")))
    cinema_project_shot = cinema_call(shot_change)
    cinema_project_order = cinema_call(lambda p, b: cf_cinema.reorder(base, p["id"], b.get("order"),
                                                                     expected_revision=b.get("expected_revision")))
    cinema_project_history = cinema_call(lambda p, b: cf_cinema.step_history(base, p["id"], b.get("action"), b.get("expected_revision")))
    cinema_project_cut = cinema_call(lambda p, b: cf_cinema.set_cut(base, p["id"], b.get("cut")))
    cinema_project_cuts = cinema_call(lambda p, b: cf_cinema.add_cut(base, p["id"], b.get("label"), b.get("from"),
                                                                  expected_revision=b.get("expected_revision")))
    cinema_project_mix = cinema_call(lambda p, b: cf_cinema.set_mix(base, p["id"], b.get("mix") or {}, b.get("cut"),
                                                                  expected_revision=b.get("expected_revision")))

    def caption_change(params, body):
        cues = body.get("cues")
        from_voice = body.get("from_voice", False)
        if "import_text" in body or "import_format" in body:
            if "cues" in body or "from_voice" in body:
                raise ValueError("Envie um arquivo de legendas ou edite a faixa atual.")
            cues = [dict(cue, timing="manual")
                    for cue in cf_subtitles.parse(body.get("import_text"), body.get("import_format"))]
        return cf_cinema.set_captions(base, params["id"], cues, from_voice=from_voice, expected_revision=body.get("expected_revision"))

    cinema_project_captions = cinema_call(caption_change)
    cinema_project_audio_add = cinema_call(lambda p, b: cf_cinema.add_clip(base, p["id"], b.get("track"), b.get("asset"), b.get("at", 0),
                                                                           b.get("gain_db", 0), b.get("cut"),
                                                                           expected_revision=b.get("expected_revision")))

    def audio_change(params, body):
        try:
            index = int(params["index"])
        except ValueError:
            raise ValueError("Índice de som inválido.") from None
        fields = {k: body[k] for k in ("at", "gain_db", "dur", "fade_in", "fade_out", "in", "remove") if k in body}
        return cf_cinema.update_clip(base, params["id"], params["track"], index, fields, body.get("cut"),
                                     expected_revision=body.get("expected_revision"))

    cinema_project_audio = cinema_call(audio_change)

    async def cinema_project_export(request):
        """Export one cut, or several for an A/B session (one CPU job; the second cut reuses the whole picture).
        The attempt is logged on the project with its revision; only a finished one replaces `last_good`."""
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"detail": "Informe as opções de exportação."}, 400)
        if not isinstance(body, dict):
            return JSONResponse({"detail": "Informe as opções de exportação."}, 400)
        try:
            project = cf_cinema.load_project(base, request.path_params["id"])
        except KeyError:
            return JSONResponse({"detail": "Projeto não encontrado."}, 404)
        # The queued renderer only needs the current editorial state.
        project.pop("_undo", None)
        project.pop("_redo", None)
        if not project["timeline"]["video"]:
            return JSONResponse({"detail": "Adicione pelo menos um plano antes de exportar."}, 400)
        editorial = body.get("editorial", False)
        if not isinstance(editorial, bool):
            return JSONResponse({"detail": "A opção de pacote editorial deve ser verdadeira ou falsa."}, 400)
        cuts = body.get("cuts", [project["cut"]])
        if (not isinstance(cuts, list) or not cuts or any(not isinstance(c, str) or c not in project["cuts"] for c in cuts)
                or len(set(cuts)) != len(cuts)):
            return JSONResponse({"detail": "Cortes desconhecidos ou repetidos."}, 400)
        try:
            sources = set()
            for cut in cuts:
                sources |= set(cf_cinema.validate(cf_cinema.compose(project, cut), base, clamp_captions=True))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)

        summary = {}

        def runner(ctx):
            folder = ctx.out_dir / f"cinema_{ctx.job.id.removeprefix('job_')}"  # one folder per export: earlier A/B pairs stay intact
            try:
                records, files = cf_cinema.export_project(base, project, cuts, folder, ctx.progress, ctx.control, editorial=editorial)
            except cf_cinema.Cancelled:
                raise cf_jobs.JobError("Cancelado por você.", "cancelado") from None
            summary.update({r["timeline"]["name"].removeprefix(project["slug"] + "-"): dict(rendered=r["rendered"], reused=r["reused"],
                                                                                            seconds=r["seconds"], loudness=r["film"]["loudness"],
                                                                                            subtitle=r["film"].get("subtitle", {}).get("status"))
                            for r in records})
            return files

        def finish(job):
            if not job.persistence_warning:
                cf_cinema.finish_export(base, project["id"], job.id, job.status,
                                        summary=summary if job.status == "concluído" else None,
                                        message=job.message[-400:] or None, finished=job.finished)

        title = f"Cinema · {project['title']} · " + " + ".join(project["cuts"][c].get("label", c) for c in cuts)
        job = manager.submit("cinema", title[:90], {"_asset_versions": {v: v for v in sorted(sources)}, "project": project["id"], "cuts": cuts, "editorial": editorial}, "cpu", runner,
                             prepare=lambda pending: cf_cinema.begin_export(base, project, pending.id, cuts, editorial=editorial),
                             on_finish=finish, require_all_files=True)
        return JSONResponse(public_job(job), 202)

    async def dag_run_get(request):
        try:
            with manager.cv:
                run = cf_dag.load_run(dag_env(upload_media), request.path_params["id"])
                job = manager.get(run.get("job_id"))
                public = cf_dag.published_run(run, job.snapshot() if job else None)
            return JSONResponse(public)
        except (OSError, ValueError):
            return JSONResponse({"detail": "Execução não encontrada."}, 404)

    async def dag_run_exposable(request):
        try:
            previous = cf_dag.load_run(dag_env(upload_media), request.path_params["id"])
        except (OSError, ValueError):
            return JSONResponse({"detail": "Execução não encontrada."}, 404)
        return JSONResponse(cf_myflows.exposable(capability_registry(), previous["graph"]))

    async def dag_run_save(request):
        """Keep the graph of a finished run as a reusable flow ("Meus fluxos"): media become form slots, `expose` params become fields."""
        try:
            previous = cf_dag.load_run(dag_env(upload_media), request.path_params["id"])
        except (OSError, ValueError):
            return JSONResponse({"detail": "Execução não encontrada."}, 404)
        body = await request.json()
        try:
            saved = cf_myflows.save(base, capability_registry(), previous["graph"], body.get("title"), body.get("tagline", ""), body.get("expose") or [], upload_media, tier)
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        return JSONResponse(saved, 201)

    async def dag_run_revise(request):
        """Re-run a finished (or failed) run: optional edit ops on its graph, optional nodes to force; everything unchanged comes from the cache."""
        env, registry = dag_env(upload_media), capability_registry()
        try:
            previous = cf_dag.load_run(env, request.path_params["id"])
        except (OSError, ValueError):
            return JSONResponse({"detail": "Execução não encontrada."}, 404)
        body = await request.json()
        try:
            graph = cf_dag.edit(previous["graph"], body["ops"], registry) if body.get("ops") else previous["graph"]
            legacy = {ref["media"] for ref in cf_dag.media_refs(previous["graph"]) if cf_asset_graph.ASSET_ID.fullmatch(ref["media"])}
            if body.get("use_current_assets") is not True and any(ref["media"] in legacy for ref in cf_dag.media_refs(graph)):
                return JSONResponse({"detail": "A execução original não registrou a versão de todos os ativos. Refazer usará suas versões atuais.",
                                     "needs_asset_confirmation": True}, 409)
            graph, env = env.pin_media(graph)
            force = [str(f) for f in (body.get("force") or [])]
            unknown = [f for f in force if f not in {n["id"] for n in graph["nodes"]}]
            if unknown:
                raise ValueError(f"o passo «{unknown[0]}» não existe neste fluxo")
            report = cf_dag.validate(graph, registry, tier, env.resolve_media)
            if not report["ok"]:
                raise ValueError("; ".join(e["message"] for e in report["errors"][:3]))
        except (ValueError, TypeError) as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        if dag_requires_confirmation((report,)) and body.get("confirm") is not True:
            return dag_confirmation_response()
        run_id = uuid.uuid4().hex[:12]

        def runner(ctx):
            return cf_dag.job_result(cf_dag.execute(graph, registry, env, ctx, run_id=run_id, force=force, job_id=ctx.job.id))
        title = str(body.get("title") or "Execução refeita")[:80]
        job = manager.submit("dag", title, {"run": run_id, "revises": previous["id"], "_asset_versions": env.asset_versions}, report["resources"]["lane"], runner,
                             on_finish=lambda job: cf_dag.finish_publication(env, job), require_all_files=True)
        return JSONResponse(public_job(job), 202)

    def recipe_graphs(recipe_id, body):
        """Build and validate all submitted graphs against one asset snapshot before enqueueing any."""
        recipe = cf_recipes.get(recipe_id, base)
        sets = body.get("batch") if isinstance(body.get("batch"), list) else [body.get("vars") or {}]
        if not 1 <= len(sets) <= cf_recipes.MAX_BATCH:
            raise ValueError(f"A fila aceita de 1 a {cf_recipes.MAX_BATCH} execuções por vez.")
        registry, out = capability_registry(), []
        media_env, resolved = dag_env(upload_media), {}
        for index, raw in enumerate(sets, 1):
            try:
                values = cf_recipes.resolve(recipe, raw)
            except ValueError as exc:
                raise ValueError((f"Execução {index}: " if len(sets) > 1 else "") + str(exc)) from None
            graph, env = media_env.pin_media(recipe.build(values), resolved)
            report = cf_dag.validate(graph, registry, tier, env.resolve_media)
            if not report["ok"]:
                raise ValueError((f"Execução {index}: " if len(sets) > 1 else "") + "; ".join(e["message"] for e in report["errors"][:3]))
            out.append((graph, report, env))
        return recipe, out

    async def recipes_list(request):
        return JSONResponse(cf_recipes.catalog(base), headers={"Cache-Control": "no-store"})

    async def recipe_save(request):
        body = await request.json()
        try:
            saved = cf_myflows.save(base, capability_registry(), body.get("graph") or {}, body.get("title"), body.get("tagline", ""), body.get("expose") or [], upload_media, tier)
        except (ValueError, KeyError, TypeError) as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        return JSONResponse(saved, 201)

    async def recipe_delete(request):
        try:
            cf_myflows.delete(base, request.path_params["id"])
        except KeyError:
            return JSONResponse({"detail": "Só fluxos salvos por você podem ser apagados."}, 404)
        return JSONResponse({"ok": True})

    async def recipe_preview(request):
        try:
            recipe, built = recipe_graphs(request.path_params["id"], await request.json())
        except KeyError:
            return JSONResponse({"detail": "Receita desconhecida."}, 404)
        except ValueError as exc:  # a half-filled form is not a server error: say what is missing and keep the status 200
            return JSONResponse(dict(ok=False, detail=str(exc)))
        graph, report, _ = built[0]
        steps = [dict(id=n["id"], label=n.get("label") or n["cap"], cap=n["cap"], each=n.get("each"), when=bool(n.get("when")), when_not=bool((n.get("when") or {}).get("not"))) for n in graph["nodes"]]
        return JSONResponse(dict(ok=True, recipe=recipe.id, runs=len(built), steps=steps, resources=report["resources"], order=report["order"],
                                 needs_confirmation=dag_requires_confirmation(r for _, r, _ in built)))

    async def recipe_run(request):
        body = await request.json()
        try:
            recipe, built = recipe_graphs(request.path_params["id"], body)
        except KeyError:
            return JSONResponse({"detail": "Receita desconhecida."}, 404)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        if dag_requires_confirmation(r for _, r, _ in built) and body.get("confirm") is not True:
            return dag_confirmation_response()
        registry, jobs = capability_registry(), []
        for index, (graph, report, env) in enumerate(built, 1):
            run_id = uuid.uuid4().hex[:12]

            def runner(ctx, graph=graph, run_id=run_id, env=env):
                return cf_dag.job_result(cf_dag.execute(graph, registry, env, ctx, run_id=run_id, job_id=ctx.job.id))
            title = recipe.title + (f" · {index}/{len(built)}" if len(built) > 1 else "")
            jobs.append(public_job(manager.submit("dag", title, {"recipe": recipe.id, "run": run_id, "_asset_versions": env.asset_versions},
                                                  report["resources"]["lane"], runner,
                                                  on_finish=lambda job, env=env: cf_dag.finish_publication(env, job), require_all_files=True)))
        return JSONResponse(dict(recipe=recipe.id, jobs=jobs), 202)

    def adopt_results(session_id, files, job):
        """Copy files a graph produced into the conversation's uploads and attach them to it, like a single-app step does."""
        fresh, folders = [], []
        saved = None
        try:
            for path in dict.fromkeys(files):
                source = Path(path)
                ident = uuid.uuid4().hex
                target = uploads / ident
                target.mkdir()
                folders.append(target)
                copy = target / re.sub(r"[^\w.\- ]", "_", source.name)[:120]
                shutil.copyfile(source, copy)
                fresh.append({"id": ident, "name": copy.name, "kind": cf_jobs.KINDS.get(copy.suffix.lower(), "file")})
            if fresh:
                saved = cf_chat.update(base, session_id, lambda current: cf_chat.add_media(current, fresh, "result", app="dag", job=job.id))
        finally:
            if saved is None:
                for folder in folders:
                    shutil.rmtree(folder, ignore_errors=True)

    def run_agent_reply(session_id, reply_id, text, provider, history):
        """Runs in a thread: the model calls tools (real DAG jobs) and the conversation shows each step as it happens."""
        registry = capability_registry()

        def media_now():
            try:
                return [dict(id=m["id"], name=m["name"], kind=m["kind"], origin=m["origin"]) for m in cf_chat.load(base, session_id)["media"]]
            except KeyError:
                return []

        def resolver(ident):
            return upload_media(ident) if any(m["id"] == ident for m in media_now()) else None

        env = dag_env(resolver)
        host = cf_agent.LocalHost(registry, env, manager, media_now, on_result=lambda files, job: adopt_results(session_id, files, job),
                                  on_job=lambda job: cf_chat.update(base, session_id, lambda current: cf_chat.add_message(current, "job", job=job.id, app="dag", title=job.title)))

        def on_step(entry):
            def apply(session):
                for m in session["messages"]:
                    if m["id"] == reply_id:
                        m.setdefault("agent", {"trace": []})["trace"].append(dict(entry, args=json.dumps(entry["args"], ensure_ascii=False)[:300]))
            cf_chat.update(base, session_id, apply)

        try:
            cf_chat.load(base, session_id)
        except KeyError:
            return
        try:
            out = cf_agent.run_agent(provider, cf_agent.Toolbox(registry, env, host), text, history, on_step=on_step)
            error = None
        except (cf_agent.AgentError, requests.RequestException) as exc:
            out, error = None, str(exc)[:200]

        def finish(session):
            for m in session["messages"]:
                if m["id"] == reply_id:
                    m["pending"] = False
                    if out:
                        m["text"] = out["final"] or "Terminei os passos; confira os resultados acima."
                        m["agent"] = dict(m.get("agent") or {}, provider=out["provider"], model=out["model"], stop=out["stop"], steps=out["steps"])
                    else:
                        m["text"], m["error"] = f"Não consegui concluir com o agente ({error}).", True
        cf_chat.update(base, session_id, finish)

    async def favorites_list(request):
        return JSONResponse(cf_favorites.load(base), headers={"Cache-Control": "no-store"})

    async def favorites_toggle(request):
        body = await request.json()
        try:
            now = cf_favorites.toggle(base, str(body.get("kind", "")), body.get("id"), body.get("meta"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        return JSONResponse({"favorite": now})

    async def llm_info(request):
        def read():
            return dict(available=cf_llm.available(), model=cf_llm.models()[0],
                        backend=("colibri" if cf_llm.backend() == "colibri" else "llama-server") + " (local)",
                        url=cf_llm.base_url(), agent=cf_env.flag("agent"))
        return JSONResponse(await run_in_threadpool(read))

    async def sessions_message(request):
        body = await request.json()
        text = str(body.get("text", "")).strip()[:2000]
        attached = [m for m in (body.get("media") or []) if isinstance(m, dict) and cf_chat.valid(m.get("id")) and m.get("kind") in ("image", "video", "audio", "file")]
        if not text and not attached:
            return JSONResponse({"detail": "Escreva algo ou anexe uma mídia."}, 400)
        for m in attached:
            if not (uploads / m["id"]).is_dir():
                return JSONResponse({"detail": "Um arquivo anexado expirou. Envie de novo."}, 400)
        provider = await run_in_threadpool(cf_agent.choose_provider) if (text and cf_env.flag("agent")) else None
        state = {}
        def append_user(current):
            if provider is not None:
                state["history"] = cf_agent.history_from_session(current)
            cf_chat.add_media(current, [{"id": m["id"], "name": str(m.get("name", "arquivo"))[:120], "kind": m["kind"]} for m in attached], "upload")
            cf_chat.add_message(current, "user", text=text, media=[m["id"] for m in attached])
            cf_chat.retitle(current, text)
            if text and provider is not None:
                state["reply"] = cf_chat.add_message(current, "assistant", text="", pending=True, kind="text", agent=dict(trace=[]))["id"]
        session = cf_chat.update(base, request.path_params["id"], append_user)
        if session is None:
            return JSONResponse({"detail": "Conversa não encontrada."}, 404)
        if text and provider is not None:
            threading.Thread(target=run_agent_reply, args=(session["id"], state["reply"], text, provider, state["history"]), daemon=True).start()
            return JSONResponse(with_urls(session))
        if text:
            registry = cf_apps.registry()
            plan = await run_in_threadpool(cf_router.plan, text, cf_chat.kinds(session), registry, tier)
            conversation = bool(plan.get("conversation"))
            note = "" if conversation else "Sem agente neste ambiente: a heurística local sugere um passo."
            available = cf_llm.available()
            planned = [(step, registry[step["app"]], registry[step["app"]].fields(tier)) for step in plan["steps"] if step.get("app")]
            apps = [{"id": a.id, "titulo": a.title, "faz": a.tagline} for a in registry.values() if not a.hidden]
            def append_plan(current):
                steps = []
                for step, app, fields in planned:
                    try:
                        cf_chat.build_params(app, fields, text, current)
                        missing = []
                    except cf_chat.Missing as gap:
                        missing = gap.labels
                    steps.append(dict(app=step["app"], title=step["title"], probability=step.get("probability"), missing=missing))
                plan_id = None
                if steps and not conversation:
                    plan_id = cf_chat.add_message(current, "assistant", plan=dict(provider=plan.get("provider", "local"), steps=steps, text=text, prompt=text, note=note))["id"]
                reply = cf_chat.add_message(current, "assistant", text="", pending=available, kind="text")
                if not available:
                    reply["text"] = ("" if steps else "Entendi, mas o modelo local do chat não está rodando neste ambiente, então só consigo sugerir passos quando o pedido for uma tarefa.")
                else:
                    state.update(reply=reply["id"], plan=plan_id, snapshot=dict(text=text, kinds=cf_chat.kinds(current), titles=[s["title"] for s in steps],
                                  conversation=conversation or not steps, history=cf_chat.history_for_llm(current)[:-1],
                                  apps=apps))
            session = cf_chat.update(base, session["id"], append_plan)
            if session is None:
                return JSONResponse({"detail": "Conversa não encontrada."}, 404)
            if available:
                threading.Thread(target=write_reply, args=(session["id"], state["reply"], state["plan"], state["snapshot"]), daemon=True).start()
        return JSONResponse(with_urls(session))

    async def sessions_run(request):
        session = session_or_404(request.path_params["id"])
        if session is None:
            return JSONResponse({"detail": "Conversa não encontrada."}, 404)
        body = await request.json()
        registry = cf_apps.registry()
        app = registry.get(str(body.get("app", "")))
        if app is None:
            return JSONResponse({"detail": "App desconhecido."}, 404)
        if app.blocked_for(tier):
            return JSONResponse({"detail": app.describe(tier)["blocked_reason"]}, 409)
        step_ref = {}
        if "plan_id" in body or "step_index" in body:
            plan_id, step_index = body.get("plan_id"), body.get("step_index")
            plan = next((m["plan"] for m in session["messages"] if m["id"] == plan_id and m.get("plan")), None)
            if plan is None or type(step_index) is not int or not 0 <= step_index < len(plan["steps"]):
                raise ValueError("O passo não existe neste plano.")
            if plan["steps"][step_index]["app"] != app.id:
                raise ValueError("O app selecionado não corresponde ao passo do plano.")
            step_ref = {"plan_id": plan_id, "step_index": step_index}
        text = str(body.get("text", "")).strip()[:2000]
        try:
            params = cf_chat.build_params(app, app.fields(tier), text, session)
            resolved = resolve_files(app, params)
            await prepare_job_inputs(app, params, resolved)
        except cf_chat.Missing as gap:
            return JSONResponse({"detail": str(gap), "missing": gap.labels}, 409)
        lane = app.lane_for(resolved)
        session_id = session["id"]

        def runner(ctx):
            outputs = app.runner(ctx, resolved, tier)
            fresh = []
            for path in outputs or []:
                source = Path(path)
                if not source.is_file():
                    continue
                ident = uuid.uuid4().hex
                target = uploads / ident
                target.mkdir()
                copy = target / re.sub(r"[^\w.\- ]", "_", source.name)[:120]
                shutil.copyfile(source, copy)
                fresh.append({"id": ident, "name": copy.name, "kind": cf_jobs.KINDS.get(copy.suffix.lower(), "file")})
            # False when the conversation was deleted while the job ran; the job result still stands.
            cf_chat.update(base, session_id, lambda current: cf_chat.add_media(current, fresh, "result", app=app.id, job=ctx.job.id))
            return outputs

        def attach_job(job):
            saved = cf_chat.update(base, session_id, lambda current: cf_chat.add_message(
                current, "job", job=job.id, app=app.id, title=app.title, **step_ref))
            if saved is None:
                raise ValueError("A conversa foi apagada antes de iniciar o passo.")

        job = manager.submit(app.id, app.title + (" · " + text[:40] if text else ""), params, lane, runner, prepare=attach_job)
        return JSONResponse(public_job(job), 202)

    async def models(request):
        sizes = await run_in_threadpool(cf_sizes.sizes_for, base)
        return JSONResponse([cf_apps.model_card(key, tier, sizes) for key in cf_apps.IMAGE_MODELS])

    async def upscalers(request):
        return JSONResponse(cf_upscale.status(base))

    async def upscaler_install(request):
        name = str((await request.json()).get("name", ""))
        if name not in cf_upscale.MODELS:
            return JSONResponse({"detail": "Upscaler desconhecido."}, 400)
        job = manager.submit("install-upscaler", f"Instalar {cf_upscale.short(name)}", {"name": name}, "cpu", lambda ctx: cf_apps.install_upscaler(ctx, name))
        return JSONResponse(public_job(job), 202)

    def library_context():
        return dict(base=base, civitai_dir=cf_apps.ENV["civitai"], tier=tier, info=cf_apps.MODEL_INFO, sizes=cf_sizes.sizes_for(base),
                    cover=lambda entry: cover_url(entry["model"], entry["version"], entry["covers"]),
                    card_cover=lambda card: sign(f"cover/{card['cover_id']}").replace("/files/", "/", 1) if card.get("cover_id") else None)

    async def library_categories(request):
        return JSONResponse([dict(c, views=list(c["views"]), sources=list(c["sources"]), roles=list(c["roles"])) for c in cf_contracts.CATEGORIES])

    async def library_items(request):
        q = request.query_params
        try:
            items, nxt = await run_in_threadpool(cf_library.library, q.get("kind", ""), q.get("view", "recommended"), library_context(),
                                                 q.get("family", "qwen21"), q.get("source", "civitai"), q.get("q", "")[:180], q.get("cursor") or None)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        except (requests.RequestException, cf_assets.CivitaiHTTPError, OSError) as exc:
            return JSONResponse({"detail": f"A fonte não respondeu agora: {str(exc)[:160]}"}, 502)
        return JSONResponse({"items": items, "next": nxt}, headers={"Cache-Control": "no-store"})

    async def recipe_file_install(request):
        body = await request.json()
        repo, filename = str(body.get("repo", "")), str(body.get("file", ""))
        job = manager.submit("install-component", f"Instalar {Path(filename).name}", {"file": filename}, "cpu", lambda ctx: cf_apps.install_recipe_file(ctx, repo, filename))
        return JSONResponse(public_job(job), 202)

    async def lora_families(request):
        """Every recipe family that can take LoRAs, with whether its model is installed and how many LoRAs are ready."""
        out = []
        for key, preset in cf_apps.lab.PRESETS.items():
            if key not in cf_apps.LORA_FAMILIES or key not in cf_apps.MODEL_INFO:
                continue  # only the models the Studio can actually run: no SDXL / SD 1.5 in the lists
            info = cf_apps.MODEL_INFO.get(key, {})
            files = [cf_apps.lab.models_root() / Path(f[1]).parts[-2] / Path(f[1]).name for f in preset.files.values()]
            installed = bool(files) and all(p.is_file() for p in files)
            if not preset.files:  # checkpoint families: "installed" when some Civitai checkpoint is in the inventory
                installed = bool(cf_civitai.inventory(cf_apps.ENV["civitai"], preset, "Checkpoint"))
            ready = int(cf_loras.available(base, cf_loras.comfy_loras().parent, key)["counts"]["installed_for_family"])
            out.append(dict(key=key, title=info.get("name") or preset.title, tagline=info.get("tagline", "Checkpoint do Civitai"),
                            installed=installed, loras_installed=ready))
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def model_detail(request):
        key = request.path_params["key"]
        if key not in cf_apps.IMAGE_MODELS:
            return JSONResponse({"detail": "Modelo desconhecido."}, 404)
        sizes = await run_in_threadpool(cf_sizes.sizes_for, base, [key])
        return JSONResponse(cf_apps.model_card(key, tier, sizes))

    def cover_url(model, version, covers):
        key = cf_civitai.register_cover(model, version, covers)
        return sign(f"cover/{key}").replace("/files/", "/", 1)

    async def loras(request):
        family = request.query_params.get("family", "")
        if family not in cf_apps.LORA_FAMILIES:
            return JSONResponse({"detail": "Escolha um modelo da lista."}, 400)
        result = await run_in_threadpool(cf_loras.available, base, cf_loras.comfy_loras().parent, family)
        for item in result["items"]:
            if item.get("covers") and item.get("model"):
                item["cover"] = cover_url(item["model"], item["version"], item["covers"])
            item.pop("covers", None)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def civitai_loras(request):
        family = request.query_params.get("family", "qwen21")
        if family not in cf_apps.LORA_FAMILIES:
            return JSONResponse({"detail": "Escolha um modelo da lista."}, 400)
        sort = request.query_params.get("sort", "downloads")
        cards, nxt = await run_in_threadpool(cf_civitai.browse_loras, cf_apps.lab.PRESETS[family],
                                             request.query_params.get("q", ""), request.query_params.get("cursor") or None, sort)
        have = {i["name"] for i in cf_loras.local(base)}
        for card in cards:
            card["cover"] = sign(f"cover/{card['cover_id']}").replace("/files/", "/", 1)
            card["cover_kind"] = (card["covers"][0]["type"] if card["covers"] else "none")
            card["installed"] = any(n.endswith(f'__cv{card["version"]}.safetensors') for n in have)
            del card["covers"]
        return JSONResponse({"items": cards, "next": nxt}, headers={"Cache-Control": "no-store"})

    async def search_components(request):
        q = request.query_params
        try:
            items, nxt = await run_in_threadpool(cf_search.search, q.get("role", ""), q.get("family", ""), q.get("source", "local"),
                                                 q.get("q", "")[:180], cf_apps.ENV["civitai"], q.get("cursor") or None)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        except (requests.RequestException, cf_assets.CivitaiHTTPError, OSError) as exc:
            return JSONResponse({"detail": f"A fonte não respondeu agora: {str(exc)[:160]}"}, 502)
        return JSONResponse({"items": items, "next": nxt}, headers={"Cache-Control": "no-store"})

    def expected_variant(body):
        """What the list showed the user for the file being installed. Only known keys, typed; the server re-checks it against Civitai."""
        raw = body.get("expect")
        if not isinstance(raw, dict):
            return None
        out = {}
        for key in ("name", "quant", "sha256"):
            if isinstance(raw.get(key), str):
                out[key] = raw[key][:200]
        if isinstance(raw.get("size_bytes"), int) and not isinstance(raw.get("size_bytes"), bool):
            out["size_bytes"] = raw["size_bytes"]
        return out or None

    async def install_component(request):
        body = await request.json()
        family, role = str(body.get("family", "")), str(body.get("role", ""))
        if family not in cf_apps.lab.PRESETS or role not in ("Difusão", "Checkpoint", "Encoder", "VAE", "Upscaler"):
            return JSONResponse({"detail": "Pedido de instalação inválido."}, 400)
        try:
            model, version, file = int(body["model"]), int(body["version"]), int(body["file"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"detail": "Pedido de instalação inválido."}, 400)
        job = manager.submit("install-component", f"Instalar {role} {model}", {"model": model}, "cpu",
                             lambda ctx: cf_apps.install_civitai_component(ctx, family, role, model, version, file, expected_variant(body)))
        return JSONResponse(public_job(job), 202)

    async def civitai_install(request):
        body = await request.json()
        family = str(body.get("family", ""))
        if family not in cf_apps.LORA_FAMILIES:
            return JSONResponse({"detail": "Escolha um modelo da lista."}, 400)
        try:
            model, version, file = int(body["model"]), int(body["version"]), int(body["file"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"detail": "Pedido de instalação inválido."}, 400)
        job = manager.submit("install-lora", f"Instalar LoRA {model}", {"model": model}, "cpu",
                             lambda ctx: cf_apps.install_civitai_lora(ctx, family, model, version, file, expected_variant(body)))
        return JSONResponse(public_job(job), 202)

    async def cover(request):
        key = request.path_params["key"]
        if not signed(f"cover/{key}", request.query_params.get("e"), request.query_params.get("s")):
            return JSONResponse({"detail": "Link da capa expirou."}, 401)
        try:
            data, media_type = await run_in_threadpool(cf_civitai.read_catalog_cover, key)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 404)
        except OSError as exc:
            return JSONResponse({"detail": str(exc)}, 502)
        etag = f'"{key[:32]}"'  # the key is a hash of what the cover is, so it never changes for one key
        headers = {"Cache-Control": "private, max-age=86400", "ETag": etag, "X-Content-Type-Options": "nosniff"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(data, media_type=media_type, headers=headers)

    async def install_model(request):
        key = request.path_params["key"]
        if key not in cf_apps.IMAGE_MODELS:
            return JSONResponse({"detail": "Modelo desconhecido."}, 404)
        title = cf_apps.model_card(key)["title"]
        job = manager.submit("install-model", f"Instalar {title}", {"model": key}, "cpu",
                             lambda ctx: cf_apps.install_model(ctx, key))
        return JSONResponse(public_job(job), 202)

    async def install_lora(request):
        body = await request.json()
        name = Path(str(body.get("name", ""))).name
        job = manager.submit("install-lora", f"Instalar {name}", {"name": name}, "cpu",
                             lambda ctx: cf_apps.install_lora(ctx, name))
        return JSONResponse(public_job(job), 202)

    # ---- jobs
    def storyboard_draft(params):
        if not manager.gpu_gate.acquire(blocking=False):
            raise JobError("A GPU está em uso. Aguarde para planejar ou escreva os planos manualmente.")
        try:
            with _cf_worker.reserve_idle() as idle:
                if not idle:
                    raise JobError("O ComfyUI está em uso. Aguarde para planejar ou escreva os planos manualmente.")
                return cf_apps.plan_storyboard(params)
        finally:
            manager.gpu_gate.release()

    async def prepare_storyboard(params):
        plan = params.get("shot_plan")
        if plan is None:
            return await run_in_threadpool(storyboard_draft, params)
        names = [item["name"] for item in cf_cast.load(base)]
        return cf_storyboard.validate_plan(plan, names)

    async def prepare_job_inputs(app, params, resolved):
        if app.id == "vace":
            resolved["_guidance"] = cf_vace_review.resolve(base, resolved)
        if app.id == "storyboard":
            resolved["shot_plan"] = params["shot_plan"] = await prepare_storyboard(params)
        if app.id == "audio" and resolved.get("reprompt"):
            resolved["_audio_expansion"] = await run_in_threadpool(cf_apps.prepare_audio_prompt, resolved)

    async def storyboard_plan(request):
        params = await request.json()
        if not isinstance(params, dict):
            raise ValueError("Envie uma história e a quantidade de planos.")
        return JSONResponse(await run_in_threadpool(storyboard_draft, params))

    def resolve_files(app, params, used=None):
        schema = {f["id"]: f for f in app.fields(tier)}
        resolved = dict(params)
        for field_id, field in schema.items():
            # API clients may omit fields the portal always sends (including hidden ones): fill the form default
            if field["type"] not in FILE_FIELDS and field["type"] != "lights" and field_id not in resolved and "default" in field:
                resolved[field_id] = field["default"]
            if field["type"] not in FILE_FIELDS:
                continue
            ids = params.get(field_id) or []
            ids = [ids] if isinstance(ids, str) else ids
            if not isinstance(ids, list):
                raise ValueError(f"{field['label']}: envie uma lista de arquivos.")
            strict_inputs = app.id in ("chroma", "openjutsu", "sam2", "vace", "recolor", "matte-edit") or app.id in cf_apps.wan.APP_IDS
            if strict_inputs and len(ids) > field["max"]:
                raise ValueError(f"{field['label']}: envie até {field['max']} arquivo(s).")
            paths = []
            for ident in ids:
                ident = str(ident.get("id") if isinstance(ident, dict) else ident)
                if not re.fullmatch(r"[0-9a-f]{32}|[av]_[0-9a-f]{16}", ident):
                    raise ValueError("Arquivo enviado inválido.")
                found = media_file(ident, used)
                if found is None:
                    raise ValueError("Esse ativo não existe mais." if ident[:2] in ("a_", "v_") else "Um arquivo enviado expirou. Envie novamente.")
                if strict_inputs and cf_asset_graph.media_kind(found) not in field["accept"].split(","):
                    raise ValueError(f"{field['label']}: formato de mídia inválido.")
                paths.append(str(found))
            if len(paths) < field.get("min", 0):
                raise ValueError(f"{field['label']}: envie ao menos {field['min']} arquivo(s).")
            resolved[field_id] = paths
        return resolved

    async def create_job(request):
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("app"), str):
            raise ValueError("Informe o identificador do app.")
        app = cf_apps.registry().get(body.get("app"))
        if app is None:
            return JSONResponse({"detail": "App desconhecido."}, 404)
        if app.blocked_for(tier):
            return JSONResponse({"detail": app.describe(tier)["blocked_reason"]}, 409)
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("Informe os parâmetros em um objeto.")
        if app.id in ("create", "frame", "openjutsu", "sam2", "vace", "recolor", "matte-edit"):
            params = {field["id"]: params[field["id"]] for field in app.fields(tier) if field["id"] in params}
        used = {}
        resolved = resolve_files(app, params, used)
        if app.id == "sam2":
            cf_object_video.selection(resolved.get("boxes"))
        if app.id == "matte-edit":
            cf_matte_edit.validate(resolved["strokes"])
        if app.id == "vace":
            if not isinstance(resolved["prompt"], str) or not resolved["prompt"].strip() or not isinstance(resolved["negative"], str):
                raise ValueError("Descreva o resultado esperado da edição.")
            if type(resolved["cfg"]) not in (int, float) or not 1 <= resolved["cfg"] <= 10:
                raise ValueError("Escolha um CFG entre 1 e 10.")
            resolved["steps"] = cf_apps.wan.integer_control(resolved["steps"], "Passos", 1, 50)
            seed = cf_apps.wan.integer_control(resolved["seed"], "Seed", -1, 2**53 - 1)
            resolved["seed"] = secrets.randbits(32) if seed == -1 else seed
            params.update({key: resolved[key] for key in ("prompt", "negative", "cfg", "steps", "seed")})
        if app.id == "create":
            count = cf_apps.wan.integer_control(resolved["variations"], "Variações", 1, 4)
            resolved["seed"] = cf_apps.wan.integer_control(resolved["seed"], "Seed", -1, 2**53 - count)
            resolved["variations"] = count
            params = {field["id"]: (params if field["type"] in FILE_FIELDS else resolved)[field["id"]]
                      for field in app.fields(tier) if field["id"] in (params if field["type"] in FILE_FIELDS else resolved)}
        if app.id in cf_apps.wan.APP_IDS:
            resolved["mode"] = next(field["default"] for field in app.fields(tier) if field["id"] == "mode")
            limits = (8, 60) if resolved.get("model") == "ltxv-2b" else cf_apps.wan.STEPS
            cf_apps.wan.generation_controls(resolved, 24, steps=limits)
            if app.id == "animate" and resolved.get("model") == "ltxv-2b":
                resolved["ltx_strength"] = cf_apps.ltxv.reference_strength(resolved["ltx_strength"])
            saved = {}
            for field in app.fields(tier):
                values = params if field["type"] in FILE_FIELDS else resolved
                if field["id"] in values:
                    saved[field["id"]] = values[field["id"]]
            params = saved
        await prepare_job_inputs(app, params, resolved)
        if used:
            params["_asset_versions"] = used  # which asset version each a_/v_ id resolved to (provenance); not part of `resolved`
        if app.id == "chroma":
            for field in app.fields(tier):
                if field["type"] not in FILE_FIELDS and field["id"] in resolved:
                    params[field["id"]] = resolved[field["id"]]
            videos = params["video"]
            ident = videos if isinstance(videos, str) else videos[0]
            ident = str(ident["id"] if isinstance(ident, dict) else ident)
            params["_chroma_source"] = used.get(ident, ident)
        if app.id == "openjutsu":
            module = cf_apps.openjutsu
            graph = module.build_graph(resolved["start"], resolved["seconds"], resolved["quality"],
                                       resolved["direction"], resolved["seed"], bool(resolved["anchor"]))
            params.update({name: resolved[name] for name in ("start", "seconds", "quality", "direction", "seed")})
            params["_openjutsu_run"] = {
                "seed": graph["801"]["inputs"]["seed"],
                "workflow_revision": module.UPSTREAM_REVISION,
                "workflow_sha256": hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest(),
            }
            resolved["seed"] = params["_openjutsu_run"]["seed"]
        for field in app.fields(tier):
            if field.get("required") and not str(resolved.get(field["id"], "")).strip():
                raise ValueError(f"Preencha: {field['label']}.")
        title = app.title
        prompt = str(params.get("prompt", "")).strip()
        if prompt:
            title += " · " + (prompt[:48] + "…" if len(prompt) > 48 else prompt)
        lane = app.lane_for(resolved)
        job = manager.submit(app.id, title, params, lane, lambda ctx: app.runner(ctx, resolved, tier))
        return JSONResponse(public_job(job), 202)

    async def list_jobs(request):
        limit = min(200, int(request.query_params.get("limit", 60)))
        return JSONResponse([public_job(j) for j in manager.recent(limit)], headers={"Cache-Control": "no-store"})

    async def get_job(request):
        job = manager.get(request.path_params["id"])
        if job is None:
            return JSONResponse({"detail": "Job não encontrado."}, 404)
        return JSONResponse(public_job(job), headers={"Cache-Control": "no-store"})

    async def cancel_job(request):
        ok = manager.cancel(request.path_params["id"])
        return JSONResponse({"cancelled": ok})

    async def clear_queue(request):
        return JSONResponse({"cancelled": await run_in_threadpool(manager.clear_queue)})

    async def job_events(request):
        job = manager.get(request.path_params["id"])
        if job is None:
            return JSONResponse({"detail": "Job não encontrado."}, 404)

        async def stream():
            seen, beat = -1, time.monotonic()
            while True:
                if await request.is_disconnected():
                    return
                if job.version != seen:
                    seen = job.version
                    yield f"data: {json.dumps(public_job(job), ensure_ascii=False)}\n\n"
                    beat = time.monotonic()
                    if job.status in cf_jobs.FINAL:
                        return
                elif time.monotonic() - beat >= 10:
                    yield ": heartbeat\n\n"
                    beat = time.monotonic()
                await asyncio.sleep(0.4)
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ---- files
    async def upload(request):
        async with request.form(max_files=8, max_part_size=MAX_UPLOAD) as form:
            files = []
            for item in form.getlist("files"):
                if not isinstance(item, UploadFile):
                    raise ValueError("Envie os arquivos de mídia no campo files.")
                name = re.sub(r"[^\w.\- ]", "_", Path(item.filename or "arquivo").name)[:120]
                if Path(name).suffix.lower() not in UPLOAD_SUFFIXES:
                    raise ValueError(f"Formato não aceito: {name}")
                if item.size is not None and item.size > MAX_UPLOAD:
                    return JSONResponse({"detail": f"{name} ultrapassa o limite por arquivo."}, 413)
                files.append((item, name))
            out, folders = [], []
            try:
                for item, name in files:
                    ident = uuid.uuid4().hex
                    folder = uploads / ident
                    folder.mkdir()
                    folders.append(folder)
                    target = folder / name
                    with target.open("wb") as handle:
                        while block := await item.read(1 << 20):
                            handle.write(block)
                    rel = target.relative_to(base).as_posix()
                    kind = cf_jobs.KINDS.get(target.suffix.lower(), "file")
                    out.append({"id": ident, "name": name, "kind": kind, "size": target.stat().st_size, "url": sign(rel)})
            except BaseException:
                for folder in folders:
                    shutil.rmtree(folder, ignore_errors=True)
                raise
        return JSONResponse(out)

    def media_details(ident):
        found = cf_asset_graph.resolve_ref(base, ident)
        if found is not None:
            path, version = found
            return {"id": version["version_id"], "asset_id": version["asset_id"], "version_id": version["version_id"],
                    "name": version["metadata"].get("title") or path.name, "kind": cf_jobs.KINDS.get(path.suffix.lower(), "file"),
                    "asset_kind": version["kind"], "size": version["bytes"], "url": sign(path.relative_to(base).as_posix())}
        found = media_file(ident)
        if found is None:
            return None
        return {"id": ident, "name": found.name, "kind": cf_jobs.KINDS.get(found.suffix.lower(), "file"),
                "size": found.stat().st_size, "url": sign(found.relative_to(base).as_posix())}

    async def matte_preview(request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Informe os arquivos da tomada e da máscara.")
        # Accept only exact version IDs and uploads, so a newer version cannot change the brush target.
        paths = []
        for key in ("video", "mask"):
            ident = body.get(key)
            if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}|v_[0-9a-f]{16}", ident):
                raise ValueError("Escolha um arquivo enviado ou uma versão de vídeo.")
            path = media_file(ident)
            if path is None or cf_asset_graph.media_kind(path) != "video":
                raise ValueError("Vídeo indisponível. Envie a tomada e a máscara novamente.")
            paths.append(path)

        def inspect_pair():
            clip = cf_object_video.inspect(paths[0])
            if cf_object_video.inspect(paths[1]) != clip:
                raise ValueError("Use a mesma resolução, duração e taxa de quadros nos dois arquivos.")
            if "frame" in body:
                if type(body["frame"]) is not int or not 0 <= body["frame"] < clip.frames:
                    raise ValueError("Quadro inválido para a tomada.")
                return cf_matte_edit.preview_frame(paths, body["frame"])
            review = cf_matte_quality.review(paths[1], clip, lambda: None, tracking=True)
            return dict(width=clip.width, height=clip.height, **review)

        return JSONResponse(await run_in_threadpool(inspect_pair), headers={"Cache-Control": "no-store"})

    async def upload_info(request):
        details = media_details(request.path_params["ident"])
        if details is None:
            return JSONResponse({"detail": "Arquivo enviado não encontrado."}, 404)
        return JSONResponse(details, headers={"Cache-Control": "no-store"})

    def job_media_ids(params, field):
        refs = params.get(field) or []
        if isinstance(refs, str):
            refs = [refs]
        pinned = params.get("_asset_versions") or {}
        ids = [ref["id"] if isinstance(ref, dict) else ref for ref in refs]
        return [pinned.get(ident, ident) for ident in ids]

    async def frame_source(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "frame" or job.status != "concluído":
            return JSONResponse({"detail": "Enquadramento não encontrado."}, 404)
        params = job.snapshot(0)["params"]
        ids = job_media_ids(params, "image")
        source = media_details(ids[0]) if ids and not ids[0].startswith("a_") else None
        if not source or source["kind"] != "image":
            return JSONResponse({"detail": "A imagem original deste enquadramento não está mais disponível."}, 410)
        settings = {name: params[name] for name in ("ratio", "fit", "focus") if name in params}
        return JSONResponse({"source": source, "settings": settings}, headers={"Cache-Control": "no-store"})

    def job_form_values(app_id, params):
        values = {}
        for field in cf_apps.registry()[app_id].fields(tier):
            name = field["id"]
            if field["type"] != "files":
                if name in params:
                    values[name] = params[name]
                continue
            media = []
            for ident in job_media_ids(params, name):
                details = media_details(ident)
                if details is None:
                    raise FileNotFoundError(f"{field['label']} não está mais disponível.")
                media.append(details)
            values[name] = media
        return values

    def wan_take_values(app_id, params, take):
        fields = cf_apps.registry()[app_id].fields(tier)
        defaults = {field["id"]: field.get("default") for field in fields if field["id"].startswith("dir_")}
        values = {field["id"]: params[field["id"]] for field in fields if field["id"] in params}
        if app_id == "animate" and take["model"] == "ltxv-2b":
            values["ltx_strength"] = take.get("ltx_strength", params.get("ltx_strength", cf_apps.ltxv.TEMPLATE_STRENGTH))
        return {**values, **defaults, "prompt": take["prompt"], "seed": take["seed"], "variations": 1,
                "fps": take["planned"]["fps"], "model": take["model"], "_asset_versions": params.get("_asset_versions", {})}

    async def wan_settings(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app not in cf_apps.wan.APP_IDS or job.status != "concluído":
            return JSONResponse({"detail": "Tomada de vídeo não encontrada."}, 404)
        params = job.snapshot(0)["params"]
        takes = params.get("_video_takes") or []
        ordinal = request.path_params["ordinal"]
        if not 1 <= ordinal <= len(takes):
            return JSONResponse({"detail": "Variação não encontrada."}, 404)
        take = takes[ordinal - 1]
        try:
            values = job_form_values(job.app, wan_take_values(job.app, params, take))
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"job": public_job(job), "values": values}, headers={"Cache-Control": "no-store"})

    def image_take_values(params, take):
        names = {field["id"] for field in cf_apps.registry()["create"].fields(tier)}
        values = {key: value for key, value in params.items() if key in names or key == "_asset_versions"}
        return {**values, "set": "Manual", "seed": take["seed"], "variations": 1}

    async def image_settings(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "create" or job.status != "concluído":
            return JSONResponse({"detail": "Variação de imagem não encontrada."}, 404)
        params = job.snapshot(0)["params"]
        takes = params.get("_image_takes") or []
        ordinal = request.path_params["ordinal"]
        if not 1 <= ordinal <= len(takes):
            return JSONResponse({"detail": "Variação de imagem não encontrada."}, 404)
        try:
            values = job_form_values(job.app, image_take_values(params, takes[ordinal - 1]))
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"job": public_job(job), "values": values}, headers={"Cache-Control": "no-store"})

    async def chroma_track(request):
        import cf_track

        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Envie a tomada e a caixa no quadro escolhido.")
        box = cf_track.validate_box(body.get("box"))
        start = cf_track.validate_start(body.get("start", 0))
        max_keyframes = cf_track.validate_keyframe_limit(body.get("max_keyframes", cf_track.MAX_KEYFRAMES))
        used = {}
        ident = body.get("video")
        source = media_file(ident, used)
        if source is None or cf_jobs.KINDS.get(source.suffix.lower()) != "video":
            raise ValueError("Escolha uma tomada de vídeo disponível.")
        params = {"video": used.get(ident, ident), "box": box, "start": start, "max_keyframes": max_keyframes}

        def runner(ctx):
            try:
                tracked = cf_track.track(source, box, start=start, max_keyframes=max_keyframes,
                                         control=ctx.control, progress=ctx.progress)
            except cf_cinema.Cancelled:
                raise JobError("Cancelado por você.", "cancelado") from None
            except (ValueError, TimeoutError) as exc:
                raise JobError(str(exc)) from None
            ctx.job.params["_tracking"] = tracked
            return cf_jobs.Effect(tracked.get("warning") or "Acompanhamento pronto para revisão.", "json")

        job = manager.submit("chroma-track", "Acompanhar caixa na tomada", params, "cpu", runner)
        return JSONResponse(public_job(job), 202)

    async def object_settings(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app not in ("vace", "recolor") or job.status != "concluído":
            return JSONResponse({"detail": "Edição não encontrada."}, 404)
        try:
            values = job_form_values(job.app, job.snapshot(0)["params"])
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"job": public_job(job), "values": values}, headers={"Cache-Control": "no-store"})

    async def matte_settings(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "matte-edit" or job.status != "concluído":
            return JSONResponse({"detail": "Retoque não encontrado."}, 404)
        try:
            values = job_form_values("matte-edit", job.snapshot(0)["params"])
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"job": public_job(job), "values": values}, headers={"Cache-Control": "no-store"})

    async def chroma_settings(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "chroma":
            return JSONResponse({"detail": "Composição não encontrada."}, 404)
        try:
            values = job_form_values("chroma", job.snapshot(0)["params"])
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"job": public_job(job), "values": values}, headers={"Cache-Control": "no-store"})

    async def chroma_asset_settings(request):
        try:
            version = cf_asset_graph.get_version(base, request.path_params["version_id"])
        except cf_asset_graph.NotFound as exc:
            return JSONResponse({"detail": str(exc)}, 404)
        if version["producer"].get("app") != "chroma":
            return JSONResponse({"detail": "A versão não é uma composição em chroma."}, 404)
        parents = {item["role"]: item["version_id"] for item in version["parents"]}
        params = dict(version["recipe"]["params"])
        if "source" not in parents:
            return JSONResponse({"detail": "A composição não tem uma tomada original registrada."}, 410)
        params["video"] = [parents["source"]]
        for role, (field, _) in cf_asset_graph.CHROMA_INPUTS.items():
            if role in parents:
                params[field] = [parents[role]]
        try:
            values = job_form_values("chroma", params)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"values": values}, headers={"Cache-Control": "no-store"})

    def openjutsu_recipe(params):
        values = {field["id"]: params[field["id"]] for field in cf_apps.registry()["openjutsu"].fields(tier)
                  if field["id"] in params}
        record = params.get("_openjutsu_run") or {}
        effective = record.get("seed")
        recipe = dict(params=values, seed=effective, requested_seed=values.get("seed", -1),
                      model_variant="MiniMax H3", workflow_revision=record.get("workflow_revision"),
                      workflow_sha256=record.get("workflow_sha256"))
        if effective is not None:
            values["seed"] = effective
        return recipe

    async def openjutsu_settings(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "openjutsu":
            return JSONResponse({"detail": "Troca de personagem não encontrada."}, 404)
        params = job.snapshot(0)["params"]
        values = {**openjutsu_recipe(params)["params"], "_asset_versions": params.get("_asset_versions", {})}
        try:
            form = job_form_values("openjutsu", values)
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"job": public_job(job), "values": form}, headers={"Cache-Control": "no-store"})

    async def openjutsu_review(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "openjutsu":
            return JSONResponse({"detail": "Troca de personagem não encontrada."}, 404)
        params = job.snapshot(0)["params"]
        sources = job_media_ids(params, "video")
        ident = sources[0] if len(sources) == 1 else None
        if not isinstance(ident, str) or cf_asset_graph.ASSET_ID.fullmatch(ident):
            return JSONResponse({"detail": "O job não registrou a versão da tomada original."}, 410)
        source = media_details(ident)
        path = media_file(ident)
        if source is None or path is None:
            return JSONResponse({"detail": "A tomada original não está mais disponível."}, 410)
        start, seconds = float(params.get("start", 0)), float(params.get("seconds", 5))
        window = await run_in_threadpool(cf_apps.openjutsu.review_window, path, start, seconds)
        return JSONResponse({"source": source, **window, "start": start, "requested_duration": seconds},
                            headers={"Cache-Control": "no-store"})

    async def openjutsu_asset_settings(request):
        try:
            version = cf_asset_graph.get_version(base, request.path_params["version_id"])
        except cf_asset_graph.NotFound as exc:
            return JSONResponse({"detail": str(exc)}, 404)
        if version["producer"].get("app") != "openjutsu" or not any(p["role"] == "source" for p in version["parents"]):
            return JSONResponse({"detail": "A versão não tem uma troca de personagem com referências registradas."}, 404)
        try:
            values = job_form_values("openjutsu", version["recipe"]["params"])
        except FileNotFoundError as exc:
            return JSONResponse({"detail": str(exc)}, 410)
        return JSONResponse({"values": values}, headers={"Cache-Control": "no-store"})

    def published_result(rel, job_id=None):
        if not isinstance(rel, str) or not rel:
            raise ValueError("Caminho de resultado inválido.")
        if job_id is not None and (not isinstance(job_id, str) or not job_id):
            raise ValueError("Job de origem inválido.")
        with manager.cv:
            jobs = manager.jobs.values() if job_id is None else [manager.get(job_id)]
            matches = [(job, result) for job in jobs
                       if job is not None and job.status == "concluído" and not job.persistence_warning
                       for result in job.results if result.get("path") == rel]
        if not matches:
            raise ValueError("O arquivo não foi publicado como resultado de um job concluído.")
        source = (out_dir / rel).resolve()
        if not source.is_file() or not source.is_relative_to(out_dir.resolve()):
            raise ValueError("Resultado não encontrado.")
        size = source.stat().st_size
        matches = [(job, result) for job, result in matches if result.get("size", size) == size]
        if not matches:
            raise ValueError("O tamanho do arquivo mudou desde a publicação do resultado.")
        return source, matches, size

    def copy_published_result(rel, job_id):
        source, _, size = published_result(rel, job_id)
        ident = uuid.uuid4().hex
        suffix = source.suffix
        name = re.sub(r"[^\w.\- ]", "_", source.stem)[:max(1, 120 - len(suffix))]
        name += re.sub(r"[^\w.\- ]", "_", suffix)
        target = uploads / ident / name
        with tempfile.TemporaryDirectory(prefix=".import-", dir=uploads) as temp:
            staged = Path(temp) / ident
            staged.mkdir()
            copied = staged / name
            try:
                shutil.copyfile(source, copied)
            except FileNotFoundError:
                raise ValueError("Resultado não encontrado.") from None
            if copied.stat().st_size != size:
                raise ValueError("O arquivo mudou durante a cópia do resultado.")
            staged.rename(target.parent)
        kind = cf_jobs.KINDS.get(target.suffix.lower(), "file")
        return {"id": ident, "name": target.name, "kind": kind, "size": size,
                "url": sign(target.relative_to(base).as_posix())}

    async def import_result(request):
        """Copy a completed result into uploads so it can feed another app."""
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Informe o caminho do resultado.")
        return JSONResponse(await run_in_threadpool(copy_published_result, body.get("path"), body.get("job_id")))

    async def files(request):
        rel = request.path_params["path"]
        if not signed(rel, request.query_params.get("e"), request.query_params.get("s", "")):
            return JSONResponse({"detail": "Link expirado."}, 403)
        for root in (out_dir, base):
            target = (root / rel).resolve()
            if target.is_file() and (target.is_relative_to(out_dir.resolve()) or target.is_relative_to(uploads.resolve()) or target.is_relative_to(cf_cast.folder(base).resolve()) or target.is_relative_to(cf_asset_graph.folder(base).resolve())):
                return FileResponse(target, media_type={".vtt": "text/vtt", ".opus": "audio/ogg"}.get(target.suffix.lower()),
                                    headers={"Cache-Control": "private, max-age=3600",
                                             "X-Content-Type-Options": "nosniff"})
        return JSONResponse({"detail": "Arquivo não encontrado."}, 404)

    # ---- asset graph (AssetRef.v1)
    asset_roots = [out_dir, uploads, cf_cast.folder(base)]

    def version_public(version):
        return dict(version, url=sign(f"assets/{version['storage_ref']}"))

    def asset_public(asset, current=None):
        out = dict(asset)
        if current is not None:
            out["current_version"] = version_public(current)
            out["url"] = out["current_version"]["url"]
        return out

    def job_producer(matches):
        """Return the producer and recipe if the published result identifies one job."""
        candidates = {job.id: job for job, _ in matches}
        if len(candidates) != 1:
            return dict(kind="import"), {}
        job = next(iter(candidates.values()))
        if job.app == "openjutsu":
            return dict(kind="job", job_id=job.id, app=job.app), openjutsu_recipe(job.params)
        if job.app == "create":
            paths = {result["path"] for _, result in matches}
            take = next((item for item in job.params.get("_image_takes", []) if item["path"] in paths), None)
            if take is not None:
                params = image_take_values(job.params, take)
                assets = params.pop("_asset_versions", {})
                generation = {key: value for key, value in take.items() if key != "path"}
                return dict(kind="job", job_id=job.id, app=job.app), dict(params=params, seed=take["seed"],
                                                                         asset_versions=assets, image_generation=generation)
        if job.app in cf_apps.wan.APP_IDS:
            paths = {result["path"] for _, result in matches}
            take = next((item for item in job.params.get("_video_takes", []) if item["path"] in paths), None)
            if take is not None:
                params = wan_take_values(job.app, job.params, take)
                assets = params.pop("_asset_versions")
                delivery = {k: v for k, v in take.items() if k not in ("prompt", "path")}
                if "anchor_review" in delivery:
                    delivery["anchor_review"] = {k: v for k, v in delivery["anchor_review"].items() if k != "preview_path"}
                recipe = dict(params=params, seed=take["seed"], model_variant=take["model"], asset_versions=assets,
                              graph_sha256=take["graph_sha256"], video_delivery=delivery)
                return dict(kind="job", job_id=job.id, app=job.app), recipe
        params = {k: v for k, v in (job.params or {}).items() if k not in ("run", "_asset_versions")}
        run = (job.params or {}).get("run")
        recipe = dict(params=params)
        if job.app in ("vace", "recolor") and "_object_review" in params:
            recipe["object_review"] = {k: v for k, v in params.pop("_object_review").items() if k != "preview_path"}
        versions = (job.params or {}).get("_asset_versions")
        if versions:
            recipe["asset_versions"] = versions
        return dict(kind="job", job_id=job.id, app=job.app, graph_run_id=run if isinstance(run, str) else None), recipe

    def asset_source(spec, job_id=None):
        """{"result": rel} | {"upload": 32hex} | {"cast": id} -> (kind of the call, kwargs for cf_asset_graph)."""
        if not isinstance(spec, dict) or len(spec) != 1:
            raise ValueError('"from" precisa de exatamente um de: result, upload, cast.')
        key, value = next(iter(spec.items()))
        if key == "result":
            source, matches, _ = published_result(value, job_id)
            producer, recipe = job_producer(matches)
            return dict(source=source, producer=producer, recipe=recipe)
        if key == "upload":
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
                raise ValueError("Arquivo enviado inválido.")
            found = media_file(value)
            if found is None:
                raise ValueError("O arquivo enviado não existe mais. Envie de novo.")
            return dict(source=found, producer=dict(kind="upload"))
        raise ValueError("Origem não aceita: use result, upload ou cast.")

    def asset_answer(done, status=200):
        asset, version = done["asset"], done["version"]
        current = version if asset["current"] == version["version_id"] else cf_asset_graph.get_version(base, asset["current"])
        public_version = version_public(version)
        return JSONResponse(dict(asset=asset_public(asset, current), version=public_version,
                                 url=public_version["url"], deduplicated=done["deduplicated"]), status)

    def asset_job_id(body, spec):
        if "job_id" not in body:
            return None
        ident = body["job_id"]
        if not isinstance(ident, str) or not ident or not isinstance(spec, dict) or set(spec) != {"result"}:
            raise ValueError("Informe um job válido apenas para publicação de resultado.")
        return ident

    async def publish_chroma(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "chroma":
            return JSONResponse({"detail": "Composição não encontrada."}, 404)
        snapshot = job.snapshot(0)
        ident = (snapshot.get("params") or {}).get("_chroma_source")
        videos = [item for item in snapshot["results"] if item["kind"] == "video"
                  and not item["name"].startswith("chroma-mascara-video-")]
        if snapshot["status"] != "concluído" or not ident or len(videos) != 1:
            raise ValueError("Conclua uma composição antes de salvar a tomada.")
        result, _, _ = published_result(videos[0]["path"], job.id)
        producer = dict(kind="job", job_id=job.id, app=job.app)
        recipe = dict(params={key: value for key, value in snapshot["params"].items() if not key.startswith("_")})
        source_version = ident if cf_asset_graph.VERSION_ID.fullmatch(ident) else None
        auxiliary = {}
        for role, (field, _) in cf_asset_graph.CHROMA_INPUTS.items():
            inputs = job_media_ids(snapshot["params"], field)
            if inputs:
                ref = inputs[0]
                version_id = ref if cf_asset_graph.VERSION_ID.fullmatch(ref) else None
                auxiliary[role] = (version_id, None if version_id else media_file(ref))
        source = None if source_version else media_file(ident)
        try:
            done = await run_in_threadpool(cf_asset_graph.publish_chroma_take, base, source, source_version,
                                           result, asset_roots, producer, recipe, auxiliary)
        except cf_asset_graph.NotFound as exc:
            return JSONResponse({"detail": str(exc)}, 404)
        return asset_answer(done, 200 if done["deduplicated"] else 201)

    async def publish_openjutsu(request):
        job = manager.get(request.path_params["id"])
        if job is None or job.app != "openjutsu":
            return JSONResponse({"detail": "Troca de personagem não encontrada."}, 404)
        snapshot = job.snapshot(0)
        videos = [item for item in snapshot["results"] if item["kind"] == "video"]
        if snapshot["status"] != "concluído" or len(videos) != 1:
            raise ValueError("Conclua uma troca de personagem com um resultado de vídeo antes de salvar.")
        result, _, _ = published_result(videos[0]["path"], job.id)
        params = snapshot["params"]
        fields = cf_apps.openjutsu.INPUTS
        inputs = {}
        for role, (field, _) in fields.items():
            refs = job_media_ids(params, field)
            if refs:
                ident = refs[0]
                if not isinstance(ident, str) or cf_asset_graph.ASSET_ID.fullmatch(ident):
                    raise ValueError("A versão original de uma referência não foi registrada para este job.")
                version = ident if cf_asset_graph.VERSION_ID.fullmatch(ident) else None
                inputs[role] = (version, None if version else media_file(ident))
        if "source" not in inputs or "character" not in inputs:
            raise ValueError("O job não registrou a tomada e a referência de personagem.")
        recipe = openjutsu_recipe(params)
        window = {"start": recipe["params"].get("start", 0), "duration": recipe["params"].get("seconds", 5)}
        done = await run_in_threadpool(cf_asset_graph.publish_derived_take, base, inputs.pop("source"), result, asset_roots,
                                       dict(kind="job", job_id=job.id, app=job.app), recipe, inputs, fields,
                                       "Troca de personagem · OpenJutsu", metadata={"source_window": window})
        return asset_answer(done, 200 if done["deduplicated"] else 201)

    async def assets_create(request):
        body = await request.json()
        spec = body.get("from")
        title = str(body["title"]).strip()[:120] if body.get("title") else None
        kind = body.get("kind") or None
        explicit_job = asset_job_id(body, spec)
        if isinstance(spec, dict) and set(spec) == {"cast"}:
            if kind not in (None, "character"):
                raise ValueError("Um personagem do Elenco é publicado como character.")
            try:
                done = await run_in_threadpool(cf_asset_graph.publish_cast, base, str(spec["cast"]), asset_roots)
            except cf_asset_graph.NotFound as exc:
                return JSONResponse({"detail": str(exc)}, 404)
        else:
            source = asset_source(spec, explicit_job)
            done = await run_in_threadpool(lambda: cf_asset_graph.publish(base, source.pop("source"), asset_roots, kind=kind, title=title, **source))
        return asset_answer(done, 200 if done["deduplicated"] else 201)

    async def assets_list(request):
        return JSONResponse([asset_public(a, a["current_version"]) for a in cf_asset_graph.list_assets(base)], headers={"Cache-Control": "no-store"})

    async def assets_get(request):
        try:
            asset = cf_asset_graph.get(base, request.path_params["asset_id"])
            found = cf_asset_graph.versions(base, asset["asset_id"])
        except cf_asset_graph.NotFound as exc:
            return JSONResponse({"detail": str(exc)}, 404)
        return JSONResponse(dict(asset_public(asset, next(v for v in found if v["version_id"] == asset["current"])),
                                 versions=[version_public(v) for v in found]), headers={"Cache-Control": "no-store"})

    async def assets_add_version(request):
        body = await request.json()
        spec = body.get("from")
        source = asset_source(spec, asset_job_id(body, spec))
        note = str(body["note"]).strip()[:300] if body.get("note") else None
        try:
            done = await run_in_threadpool(lambda: cf_asset_graph.add_version(base, request.path_params["asset_id"], source.pop("source"), asset_roots,
                                                                              metadata=dict(note=note) if note else None, **source))
        except cf_asset_graph.NotFound as exc:
            return JSONResponse({"detail": str(exc)}, 404)
        return asset_answer(done, 200 if done["deduplicated"] else 201)

    async def assets_version(request):
        try:
            version = cf_asset_graph.get_version(base, request.path_params["version_id"])
        except cf_asset_graph.NotFound as exc:
            return JSONResponse({"detail": str(exc)}, 404)
        verified = await run_in_threadpool(cf_asset_graph.verify, base, version["version_id"])
        return JSONResponse(dict(version_public(version), verified=verified), headers={"Cache-Control": "no-store"})

    async def logs(request):
        return JSONResponse({"worker": workflows.worker_log_tail(60, sep="\n", limit=12000)})

    routes = [
        Route(f"{PREFIX}/system", guard(system)),
        Route(f"{PREFIX}/apps", guard(apps)),
        Route(f"{PREFIX}/slots", guard(slots)),
        Route(f"{PREFIX}/llm", guard(llm_info)),
        Route(f"{PREFIX}/lora-families", guard(lora_families)),
        Route(f"{PREFIX}/capabilities", guard(capabilities_list)),
        Route(f"{PREFIX}/capabilities/{{id}}", guard(capability_get)),
        Route(f"{PREFIX}/dag/validate", guard(dag_validate), methods=["POST"]),
        Route(f"{PREFIX}/dag/run", guard(dag_run), methods=["POST"]),
        Route(f"{PREFIX}/dag/runs/{{id}}", guard(dag_run_get)),
        Route(f"{PREFIX}/dag/runs/{{id}}/exposable", guard(dag_run_exposable)),
        Route(f"{PREFIX}/dag/runs/{{id}}/save", guard(dag_run_save), methods=["POST"]),
        Route(f"{PREFIX}/dag/runs/{{id}}/revise", guard(dag_run_revise), methods=["POST"]),
        Route(f"{PREFIX}/recipes", guard(recipes_list)),
        Route(f"{PREFIX}/recipes", guard(recipe_save), methods=["POST"]),
        Route(f"{PREFIX}/recipes/{{id}}", guard(recipe_delete), methods=["DELETE"]),
        Route(f"{PREFIX}/recipes/{{id}}/preview", guard(recipe_preview), methods=["POST"]),
        Route(f"{PREFIX}/recipes/{{id}}/run", guard(recipe_run), methods=["POST"]),
        Route(f"{PREFIX}/library/categories", guard(library_categories)),
        Route(f"{PREFIX}/library", guard(library_items)),
        Route(f"{PREFIX}/components/recipe-file", guard(recipe_file_install), methods=["POST"]),
        Route(f"{PREFIX}/upscalers", guard(upscalers)),
        Route(f"{PREFIX}/upscalers/install", guard(upscaler_install), methods=["POST"]),
        Route(f"{PREFIX}/cast", guard(cast_list)),
        Route(f"{PREFIX}/cast/create", guard(cast_create), methods=["POST"]),
        Route(f"{PREFIX}/cast/{{ident}}", guard(cast_delete), methods=["DELETE"]),
        Route(f"{PREFIX}/favorites", guard(favorites_list)),
        Route(f"{PREFIX}/favorites/toggle", guard(favorites_toggle), methods=["POST"]),
        Route(f"{PREFIX}/sessions", guard(sessions_list), methods=["GET"]),
        Route(f"{PREFIX}/sessions", guard(sessions_create), methods=["POST"]),
        Route(f"{PREFIX}/sessions/{{id}}", guard(sessions_get), methods=["GET"]),
        Route(f"{PREFIX}/sessions/{{id}}/delete", guard(sessions_delete), methods=["POST"]),
        Route(f"{PREFIX}/sessions/{{id}}/rename", guard(sessions_rename), methods=["POST"]),
        Route(f"{PREFIX}/sessions/{{id}}/message", guard(sessions_message), methods=["POST"]),
        Route(f"{PREFIX}/sessions/{{id}}/run", guard(sessions_run), methods=["POST"]),
        Route(f"{PREFIX}/search", guard(search_components)),
        Route(f"{PREFIX}/components/install", guard(install_component), methods=["POST"]),
        Route(f"{PREFIX}/benchmarks", guard(benchmarks)),
        Route(f"{PREFIX}/route", guard(route_request), methods=["POST"]),
        Route(f"{PREFIX}/plan", guard(plan_request), methods=["POST"]),
        Route(f"{PREFIX}/storyboard/plan", guard(storyboard_plan), methods=["POST"]),
        Route(f"{PREFIX}/models", guard(models)),
        Route(f"{PREFIX}/models/{{key}}", guard(model_detail)),
        Route(f"{PREFIX}/models/{{key}}/install", guard(install_model), methods=["POST"]),
        Route(f"{PREFIX}/loras", guard(loras)),
        Route(f"{PREFIX}/civitai/loras", guard(civitai_loras)),
        Route(f"{PREFIX}/civitai/install", guard(civitai_install), methods=["POST"]),
        Route(f"{PREFIX}/cover/{{key}}", cover),
        Route(f"{PREFIX}/loras/install", guard(install_lora), methods=["POST"]),
        Route(f"{PREFIX}/jobs", guard(list_jobs), methods=["GET"]),
        Route(f"{PREFIX}/jobs", guard(create_job), methods=["POST"]),
        Route(f"{PREFIX}/jobs/{{id}}", guard(get_job)),
        Route(f"{PREFIX}/chroma/track", guard(chroma_track), methods=["POST"]),
        Route(f"{PREFIX}/jobs/{{id}}/object-settings", guard(object_settings)),
        Route(f"{PREFIX}/jobs/{{id}}/matte-settings", guard(matte_settings)),
        Route(f"{PREFIX}/jobs/{{id}}/chroma-settings", guard(chroma_settings)),
        Route(f"{PREFIX}/jobs/{{id}}/publish-chroma", guard(publish_chroma), methods=["POST"]),
        Route(f"{PREFIX}/jobs/{{id}}/openjutsu-settings", guard(openjutsu_settings)),
        Route(f"{PREFIX}/jobs/{{id}}/wan-settings/{{ordinal:int}}", guard(wan_settings)),
        Route(f"{PREFIX}/jobs/{{id}}/image-settings/{{ordinal:int}}", guard(image_settings)),
        Route(f"{PREFIX}/jobs/{{id}}/frame-source", guard(frame_source)),
        Route(f"{PREFIX}/jobs/{{id}}/openjutsu-review", guard(openjutsu_review)),
        Route(f"{PREFIX}/jobs/{{id}}/publish-openjutsu", guard(publish_openjutsu), methods=["POST"]),
        Route(f"{PREFIX}/jobs/{{id}}/events", guard(job_events)),
        Route(f"{PREFIX}/jobs/{{id}}/cancel", guard(cancel_job), methods=["POST"]),
        Route(f"{PREFIX}/queue/clear", guard(clear_queue), methods=["POST"]),
        Route(f"{PREFIX}/matte/preview", guard(matte_preview), methods=["POST"]),
        Route(f"{PREFIX}/uploads/{{ident}}", guard(upload_info)),
        Route(f"{PREFIX}/upload", guard(upload), methods=["POST"]),
        Route(f"{PREFIX}/import", guard(import_result), methods=["POST"]),
        Route(f"{PREFIX}/cinema/validate", guard(cinema_validate), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects", guard(cinema_projects), methods=["GET", "POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}", guard(cinema_project)),
        Route(f"{PREFIX}/cinema/projects/{{id}}/shots", guard(cinema_project_add), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/shots/{{shot}}", guard(cinema_project_shot), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/order", guard(cinema_project_order), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/history", guard(cinema_project_history), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/cut", guard(cinema_project_cut), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/cuts", guard(cinema_project_cuts), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/mix", guard(cinema_project_mix), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/captions", guard(cinema_project_captions), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/audio", guard(cinema_project_audio_add), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/audio/{{track}}/{{index}}", guard(cinema_project_audio), methods=["POST"]),
        Route(f"{PREFIX}/cinema/projects/{{id}}/export", guard(cinema_project_export), methods=["POST"]),
        Route(f"{PREFIX}/cinema/render", guard(cinema_render), methods=["POST"]),
        Route(f"{PREFIX}/assets", guard(assets_create), methods=["POST"]),
        Route(f"{PREFIX}/assets", guard(assets_list), methods=["GET"]),
        Route(f"{PREFIX}/assets/versions/{{version_id}}/chroma-settings", guard(chroma_asset_settings)),
        Route(f"{PREFIX}/assets/versions/{{version_id}}/openjutsu-settings", guard(openjutsu_asset_settings)),
        Route(f"{PREFIX}/assets/versions/{{version_id}}", guard(assets_version)),
        Route(f"{PREFIX}/assets/{{asset_id}}/versions", guard(assets_add_version), methods=["POST"]),
        Route(f"{PREFIX}/assets/{{asset_id}}", guard(assets_get)),
        Route(f"{PREFIX}/logs", guard(logs)),
        Route(f"{PREFIX}/files/{{path:path}}", files),
    ]
    portal = Path(portal_dir or Path(__file__).resolve().parent / "portal")
    if portal.is_dir():
        routes.append(Mount("/studio", RevalidatedFiles(directory=portal, html=True), name="studio"))
    app = Starlette(routes=routes, middleware=[Middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"], max_age=600)])
    app.state.manager, app.state.tier = manager, tier
    return app
