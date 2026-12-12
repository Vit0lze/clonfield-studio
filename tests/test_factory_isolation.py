"""Factory job isolation and frame cache identity, with local image callbacks."""
import copy
import threading

import pytest
from PIL import Image

import cf_factory

@pytest.fixture(scope="module", autouse=True)
def factory_environment(tmp_path_factory):
    if cf_factory._state["data"] is None:
        cf_factory.configure(tmp_path_factory.mktemp("factory-isolation"))


def test_callbacks_are_bound_to_worker_not_global(tmp_path):
    from factory.providers.image import private
    from factory.providers.image.job import ImageJob

    ready = threading.Barrier(2)
    outputs = {}
    def owner(label):
        def generate(prompt, shape, refs, out): out.write_text(label)
        private.set_generator(generate)
        worker = private.ClonFieldWorker()
        ready.wait(timeout=5)
        private.set_generator(None)
        dest = tmp_path / label
        thread = threading.Thread(target=lambda: worker.generate(ImageJob("prompt", dest)))
        thread.start()
        thread.join(5)
        outputs[label] = dest.read_text()
    threads = [threading.Thread(target=owner, args=(label,)) for label in ("first", "second")]
    for thread in threads: thread.start()
    for thread in threads: thread.join(5)
    assert all(not thread.is_alive() for thread in threads)
    assert outputs == {"first": "first", "second": "second"}


def test_job_id_isolates_episodes():
    script = cf_factory.example_script()
    first = cf_factory.create(copy.deepcopy(script), "Mesmo título", job_id="job_a")
    second = cf_factory.create(copy.deepcopy(script), "Mesmo título", job_id="job_b")
    assert first != second
    assert (cf_factory.data() / "episodes" / first / "beats.json").is_file()
    assert (cf_factory.data() / "episodes" / second / "beats.json").is_file()
    with pytest.raises(ValueError, match="Identificador"):
        cf_factory.create(copy.deepcopy(script), "Título", job_id="../outro")


def test_frame_cache_changes_with_model_or_seed(tmp_path, monkeypatch):
    from factory.stages import frames

    class Episode:
        def work(self, part):
            target = tmp_path / part
            target.mkdir(exist_ok=True)
            return target
    made = []
    monkeypatch.setattr(frames, "_prompts", lambda ep: ["first", "second"])
    monkeypatch.setattr(frames, "_cast", lambda ep: ("", []))
    def generate(jobs, workers):
        for job in jobs:
            made.append(job.out.name)
            Image.new("RGB", (20, 30), "red").save(job.out)
        return []
    monkeypatch.setattr(frames, "run_jobs", generate)
    ep = Episode()
    profile = {"providers": {"image": {}}, "clonfield_cache_identity": {"model": "a", "seed": 1}}
    frames.run(ep, profile)
    frames.run(ep, profile)
    assert len(made) == 2
    profile["clonfield_cache_identity"] = {"model": "b", "seed": 1}
    frames.run(ep, profile)
    profile["clonfield_cache_identity"] = {"model": "b", "seed": 2}
    frames.run(ep, profile)
    assert len(made) == 6
