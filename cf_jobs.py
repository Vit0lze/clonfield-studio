"""Job queue for the Studio API: one GPU lane, a small CPU pool, persisted snapshots, cancel."""

import json
import threading
import time
import uuid
from collections import deque
from pathlib import Path

import cf_workflows as workflows

FINAL = ("concluído", "falhou", "cancelado", "travado")
KINDS = {".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "image", ".avif": "image",
         ".bmp": "image", ".mp4": "video", ".webm": "video", ".mkv": "video", ".mov": "video",
         ".wav": "audio", ".mp3": "audio", ".flac": "audio", ".ogg": "audio", ".opus": "audio", ".m4a": "audio"}


class Effect:
    """What a runner returns when its result is not a file. `kind`: "effect" (an install checked by SHA-256), "text" or "json" (values kept in
    the DAG run record). Any other runner must return at least one file inside the output folder: a job is never "concluído" with nothing to
    show (V9-P0, audit of cf_jobs.py:178-180). The job's snapshot carries `outcome` = "media" or this kind."""
    KINDS = ("effect", "text", "json")

    def __init__(self, note, kind="effect"):
        if kind not in self.KINDS:
            raise ValueError(f"Effect kind must be one of {self.KINDS}")
        self.note, self.kind = str(note), kind


class JobError(Exception):
    def __init__(self, message, status="falhou"):
        super().__init__(message)
        self.status = status


class Job:
    def __init__(self, app, title, params, lane):
        self.id = "job_" + uuid.uuid4().hex[:16]
        self.app, self.title, self.params, self.lane = app, title, params, lane
        self.status, self.fraction, self.desc, self.message = "fila", 0.0, "Na fila", ""
        self.results, self.created = [], time.time()
        self.outcome = "media"
        self.started = self.finished = None
        self.on_cancel = None
        self.on_finish = None
        self.require_all_files = False
        self.committed = False  # guarded by manager.cv
        self.control = workflows.Control()
        self.version = 0
        self.persistence_warning = False
        self.lock = threading.Lock()

    def update(self, **fields):
        with self.lock:
            for key, value in fields.items():
                setattr(self, key, value)
            self.version += 1

    def snapshot(self, position=None):
        return {"id": self.id, "app": self.app, "title": self.title, "status": self.status,
                "fraction": round(self.fraction, 4), "desc": self.desc, "message": self.message,
                "results": self.results, "created": self.created, "started": self.started,
                "finished": self.finished, "lane": self.lane, "position": position,
                "params": self.params, "version": self.version, "outcome": self.outcome,
                "persistence_warning": self.persistence_warning}


class Context:
    def __init__(self, job, out_dir, manager):
        self.job, self.out_dir, self.manager = job, Path(out_dir), manager
        self.control = job.control

    def progress(self, fraction=None, desc=None, **_):
        # Downloads and ComfyUI waits report progress often, which makes this the cancellation point.
        self.check()
        fields = {}
        if fraction is not None:
            fields["fraction"] = min(1.0, max(0.0, float(fraction)))
        if desc:
            fields["desc"] = str(desc)
        self.job.update(**fields)

    def check(self):
        if self.control.cancelled:
            raise JobError("Cancelado por você.", "cancelado")

    def commit(self):
        """Linearization point for publication: cancellation cannot win after this."""
        with self.manager.cv:
            if self.job.committed:
                return
            self.check()
            self.job.committed = True


class Manager:
    def __init__(self, out_dir, cpu_workers=2):
        self.out_dir = Path(out_dir)
        self.store = self.out_dir / "jobs"
        self.store.mkdir(parents=True, exist_ok=True)
        self.jobs, self.order = {}, deque(maxlen=500)
        self.queues = {"gpu": deque(), "cpu": deque()}
        self.cv = threading.Condition()
        self.gpu_gate = threading.RLock()  # coordinates a planner with the GPU lane
        self.gpu_active = False  # True from the moment a GPU job is picked until it ends
        self.before_gpu = None   # callable() -> True/False/None: unload the text model first (False = it is still loaded)
        self.save_lock = threading.Lock()
        self.runners = {}
        self._load()
        threading.Thread(target=self._loop, args=("gpu",), daemon=True, name="cf-gpu").start()
        for index in range(cpu_workers):
            threading.Thread(target=self._loop, args=("cpu",), daemon=True, name=f"cf-cpu-{index}").start()

    def _load(self):
        for path in sorted(self.store.glob("job_*.json"), key=lambda p: p.stat().st_mtime):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                job = Job(data["app"], data["title"], data.get("params", {}), data.get("lane", "cpu"))
                job.id, job.created = data["id"], data["created"]
                job.status, job.fraction, job.desc = data["status"], data["fraction"], data["desc"]
                job.message, job.results = data.get("message", ""), data.get("results", [])
                job.outcome = data.get("outcome", "media")
                job.started, job.finished = data.get("started"), data.get("finished")
                if job.status not in FINAL:
                    job.status, job.message = "falhou", "A sessão foi encerrada durante este job."
                self.jobs[job.id] = job
                self.order.append(job.id)
            except (OSError, ValueError, KeyError):
                continue

    def _save(self, job):
        """Persist a snapshot. Never raises: a full disk must not kill the worker lane."""
        with self.save_lock:
            path = self.store / f"{job.id}.json"
            tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
            try:
                snapshot = job.snapshot()
                # A successful replacement records the recovered state in the file itself.
                snapshot["persistence_warning"] = False
                tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
                tmp.replace(path)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                if not job.persistence_warning:
                    job.update(persistence_warning=True)
            else:
                if job.persistence_warning:
                    job.update(persistence_warning=False)

    def submit(self, app, title, params, lane, runner, *, prepare=None, on_cancel=None, on_finish=None, require_all_files=False):
        job = Job(app, title, params, lane)
        job.on_cancel = on_cancel
        job.on_finish = on_finish
        job.require_all_files = require_all_files
        with self.cv:
            if prepare is not None:
                prepare(job)
            self.jobs[job.id] = job
            self.order.append(job.id)
            self.runners[job.id] = runner
            self.queues[lane].append(job.id)
            self.cv.notify_all()
        self._save(job)
        return job

    def _notify_cancel(self, job):
        callback, job.on_cancel = job.on_cancel, None
        if callback is not None:
            try:
                callback(job)
            except Exception:
                import traceback
                traceback.print_exc()

    def _notify_finished(self, job):
        if job.status == "cancelado":
            self._notify_cancel(job)
        else:
            job.on_cancel = None
        callback, job.on_finish = job.on_finish, None
        if callback is not None:
            try:
                callback(job)
            except Exception:
                import traceback
                traceback.print_exc()

    def position(self, job):
        queue = self.queues.get(job.lane, ())
        try:
            return list(queue).index(job.id) + 1
        except ValueError:
            return None

    def get(self, job_id):
        return self.jobs.get(job_id)

    def recent(self, limit=60):
        return [self.jobs[i] for i in reversed(self.order) if i in self.jobs][:limit]

    def cancel(self, job_id):
        with self.cv:
            job = self.jobs.get(job_id)
            if not job or job.status in FINAL or job.committed:
                return False
            if job.id in self.queues[job.lane]:
                self.queues[job.lane].remove(job.id)
                self.runners.pop(job.id, None)
                job.update(status="cancelado", message="Cancelado antes de começar.", finished=time.time(), desc="Cancelado")
                self._save(job)
                self._notify_finished(job)
                return True
            job.control.cancelled = True
        if job.lane == "gpu" and job.control.prompt_id:  # without an id /interrupt stops WHATEVER runs (another owner's prompt)
            workflows.interrupt(job.control.prompt_id)
        return True

    def clear_queue(self):
        cancelled = 0
        for job in list(self.jobs.values()):
            cancelled += bool(self.cancel(job.id))
        return cancelled

    def _loop(self, lane):
        while True:
            with self.cv:
                while not self.queues[lane]:
                    self.cv.wait()
                job = self.jobs[self.queues[lane].popleft()]
                runner = self.runners.pop(job.id, None)
                if job.control.cancelled or runner is None:
                    job.update(status="cancelado", message="Cancelado antes de começar.", finished=time.time(), desc="Cancelado")
                    self._save(job)
                    self._notify_finished(job)
                    continue
                job.update(status="executando", started=time.time(), desc="Preparando")
            self._save(job)
            ctx = Context(job, self.out_dir, self)
            if lane == "gpu":
                self.gpu_gate.acquire()
                self.gpu_active = True
            try:
                ctx.check()
                if lane == "gpu" and self.before_gpu is not None:
                    job.update(desc="Liberando a GPU do modelo de texto")
                    if self.before_gpu() is not True:
                        raise JobError("Não foi possível confirmar que o modelo de texto liberou a GPU. Aguarde o llama adormecer ou pare o Colibri antes de gerar mídia.")
                ctx.check()
                outcome = runner(ctx)
                ctx.check()
                if isinstance(outcome, Effect):
                    ctx.commit()
                    completed = dict(status="concluído", fraction=1.0, desc="Concluído", results=[], message=outcome.note, outcome=outcome.kind)
                else:
                    files = list(outcome or [])
                    results = self._publish(job, files)
                    if not results:
                        ctx.check()
                        raise JobError("O job terminou sem nenhum arquivo de resultado." + (
                            f" {len(files)} arquivo(s) fora da pasta de saída ou inexistente(s) foram descartados." if files else ""))
                    dropped = len(files) - len(results)
                    if dropped and job.require_all_files:
                        raise JobError(f"A exportação ficou incompleta. {dropped} arquivo(s) não puderam ser publicados.")
                    message = job.message
                    if dropped:
                        notice = f"{dropped} arquivo(s) fora da pasta de saída ou inexistente(s) não foram publicados."
                        message = f"{message} {notice}".strip()
                    ctx.commit()
                    completed = dict(status="concluído", fraction=1.0, desc="Concluído", results=results, message=message)
            except JobError as exc:
                completed = dict(status=exc.status, message=str(exc), desc=exc.status.capitalize())
            except (Exception, SystemExit) as exc:  # vendored CLI functions may use SystemExit for setup errors
                import traceback
                traceback.print_exc()
                completed = dict(status="falhou", message=f"{type(exc).__name__}: {exc}", desc="Falhou")
            finally:
                if lane == "gpu":
                    self.gpu_active = False
                    self.gpu_gate.release()
            with self.cv:
                job.update(finished=time.time(), **completed)
                self._save(job)
            self._notify_finished(job)

    def _publish(self, job, files):
        results = []
        root = self.out_dir.resolve()
        for entry in files:
            path = Path(entry)
            try:
                rel = path.resolve().relative_to(root)
            except ValueError:
                continue
            if not path.is_file():
                continue
            kind = KINDS.get(path.suffix.lower(), "file")
            results.append({"path": rel.as_posix(), "name": path.name, "kind": kind, "size": path.stat().st_size})
        return results
