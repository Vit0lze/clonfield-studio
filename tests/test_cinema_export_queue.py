import json
import threading

import cf_cinema as cinema
from cf_jobs import Effect, Manager


def setup_export(base):
    project = cinema.create_project(base, "Filme", timeline={"schema": "Timeline.v1", "name": "teste",
                                    "video": [{"id": "s01", "src": {"color": "black"}, "dur": 1.0}]})

    def register(job):
        return cinema.begin_export(base, project, job.id, [project["cut"]])

    def close_cancel(job):
        return cinema.finish_export(base, project["id"], job.id, job.status)

    return project, register, close_cancel


def test_export_history_uses_the_snapshot_and_exists_before_worker_starts(tmp_path):
    snapshot, register, _ = setup_export(tmp_path)
    new = cinema.set_shot_duration(tmp_path, snapshot["id"], "s01", 2)
    manager = Manager(tmp_path / "outputs")
    done = threading.Event()
    observed = []

    def runner(ctx):
        live = cinema.load_project(tmp_path, snapshot["id"])
        observed.append(next(e for e in live["exports"] if e["job_id"] == ctx.job.id))
        cinema.finish_export(tmp_path, snapshot["id"], ctx.job.id, "concluído")
        done.set()
        return Effect("Exportação confirmada")

    manager.submit("cinema", "Filme", {}, "cpu", runner, prepare=register)
    assert done.wait(3)
    assert observed[0]["revision"] == snapshot["revision"] < new["revision"]
    assert observed[0]["shots"]["s01"] == cinema.shot_spec(snapshot["timeline"]["video"][0])
    assert cinema.load_project(tmp_path, snapshot["id"])["revision"] == new["revision"]


def test_cancelled_pending_export_closes_history_without_starting_render(tmp_path):
    snapshot, register, close_cancel = setup_export(tmp_path)
    manager = Manager(tmp_path / "outputs")
    release = threading.Event()
    called = threading.Event()
    try:
        # Occupy the serial lane so the export remains pending until cancelled.
        manager.submit("test", "Espera", {}, "gpu", lambda ctx: release.wait(4) and Effect("Liberado"))
        pending = manager.submit("cinema", "Filme", {}, "gpu", lambda ctx: called.set(),
                                 prepare=register, on_cancel=close_cancel)
        assert manager.cancel(pending.id)
        entry, = cinema.load_project(tmp_path, snapshot["id"])["exports"]
        assert entry["status"] == "cancelado"
        assert not called.wait(0.1)
    finally:
        release.set()


def test_reconciliation_cannot_observe_completion_before_persistence(tmp_path, monkeypatch):
    snapshot, register, _ = setup_export(tmp_path)
    manager = Manager(tmp_path / "outputs", cpu_workers=2)
    saving, release, finished = threading.Event(), threading.Event(), threading.Event()
    save = manager._save
    allow_completion = threading.Event()

    def save_slowly(job):
        if job.finished is not None:
            saving.set()
            if not release.wait(5):
                raise AssertionError("O teste não liberou a persistência.")
        save(job)

    def finish(job):
        path = manager.store / f"{job.id}.json"
        if json.loads(path.read_text())["status"] == "concluído":
            cinema.finish_export(tmp_path, snapshot["id"], job.id, job.status, finished=job.finished)
            finished.set()

    monkeypatch.setattr(manager, "_save", save_slowly)
    job = manager.submit("cinema", "Filme", {}, "cpu", lambda _: allow_completion.wait(5) and Effect("Renderizado"),
                         prepare=register, on_finish=finish)
    try:
        allow_completion.set()
        assert saving.wait(3)
        acquired = manager.cv.acquire(timeout=.1)
        if acquired:
            manager.cv.release()
        assert not acquired
        assert cinema.load_project(tmp_path, snapshot["id"])["last_good"] is None
    finally:
        release.set()
    assert finished.wait(3)
    assert cinema.load_project(tmp_path, snapshot["id"])["last_good"] == job.id
