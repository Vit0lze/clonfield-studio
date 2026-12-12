"""Factory narration state and transcription cache regressions."""
import pytest

import cf_factory

@pytest.fixture(scope="module", autouse=True)
def factory_environment(tmp_path_factory):
    if cf_factory._state["data"] is None:
        cf_factory.configure(tmp_path_factory.mktemp("factory-voice"))


class Episode:
    language = "en"
    beats = {"voice": True, "beats": [{"seconds": 2, "vo": ""}]}
    format = {"id": "fixture"}
    def __init__(self, root): self.root = root
    def work(self, *parts):
        target = self.root.joinpath(*parts)
        target.mkdir(parents=True, exist_ok=True)
        return target


def test_blank_voice_ignores_stale_audio_and_words(tmp_path, monkeypatch):
    from factory.stages import render

    ep = Episode(tmp_path)
    voice = ep.work("voice")
    (voice / "01.wav").write_bytes(b"old audio")
    (voice / "01.words.json").write_text('[{"word":"old"}]')
    monkeypatch.setattr(render.stages, "plan", lambda ep: [])
    monkeypatch.setattr(render.formats, "styles", lambda _: {})
    monkeypatch.setattr(render.formats, "mode", lambda *args: "drawn")
    monkeypatch.setattr(render.audio, "duration", lambda _: pytest.fail("old audio was read"))
    timeline = render.timeline(ep)
    assert timeline["beats"][0]["voice"] is None and timeline["beats"][0]["words"] == []


def test_alignment_cache_tracks_provider_model_and_language(tmp_path, monkeypatch):
    from factory.stages import align

    monkeypatch.setattr(align.text, "prepare", lambda line, _language: line)
    ep = Episode(tmp_path)
    ep.beats = {"voice": True, "beats": [{"seconds": 2, "vo": "hello"}]}
    (ep.work("voice") / "01.wav").write_bytes(b"same audio")
    calls = []
    def words(provider, wav, language, model):
        calls.append((provider, language, model))
        return [{"word": "hello", "start": 0, "end": 0.5}]
    monkeypatch.setattr(align.stt, "words", words)
    profile = {"providers": {"stt": "backend-a"}, "stt_model": "model-a"}
    align.run(ep, profile)
    align.run(ep, profile)
    profile["stt_model"] = "model-b"
    align.run(ep, profile)
    profile["providers"]["stt"] = "backend-b"
    align.run(ep, profile)
    ep.language = "es"
    align.run(ep, profile)
    assert calls == [("backend-a", "en", "model-a"), ("backend-a", "en", "model-b"),
                     ("backend-b", "en", "model-b"), ("backend-b", "es", "model-b")]
