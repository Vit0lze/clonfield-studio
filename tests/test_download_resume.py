"""Scripted HTTP responses: exercise resume without external network."""
import hashlib
import json
import threading
import time

import pytest
import requests

import cf_download


class Response:
    def __init__(self, status, headers=None, body=b""):
        self.status_code, self.headers, self.body = status, headers or {}, body
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def raise_for_status(self):
        if self.status_code >= 400:
            error = requests.HTTPError(f"HTTP {self.status_code}")
            error.response = self
            raise error
    def iter_content(self, chunk):
        yield self.body


@pytest.fixture
def scripted(monkeypatch):
    calls, queue = [], []
    def get(url, **kwargs):
        calls.append(kwargs["headers"])
        return queue.pop(0)
    monkeypatch.setattr(cf_download.requests, "get", get)
    monkeypatch.setattr(cf_download.time, "sleep", lambda _: None)
    return calls, queue


def seed_partial(dest, data=b"abc", url="https://example.test/model", etag='"v1"'):
    part = dest.with_suffix(".part")
    part.write_bytes(data)
    part.with_name(part.name + ".json").write_text(json.dumps({
        "url_sha256": hashlib.sha256((url + "\0").encode()).hexdigest(), "etag": etag}))


def test_valid_resume_checks_range_and_keeps_prefix(tmp_path, scripted):
    calls, queue = scripted
    dest = tmp_path / "model"
    seed_partial(dest)
    queue.append(Response(206, {"Content-Range": "bytes 3-5/6", "Content-Length": "3", "ETag": '"v1"'}, b"def"))
    assert cf_download.fetch("https://example.test/model", dest).read_bytes() == b"abcdef"
    assert calls[0]["Range"] == "bytes=3-" and calls[0]["If-Range"] == '"v1"'


@pytest.mark.parametrize("header", [None, "bytes */2", "bytes */4", "junk"])
def test_bad_416_restarts_instead_of_publishing_partial(tmp_path, scripted, header):
    calls, queue = scripted
    dest = tmp_path / "model"
    seed_partial(dest, b"bad")
    queue.extend([Response(416, {"Content-Range": header, "ETag": '"v1"'} if header else {"ETag": '"v1"'}),
                  Response(200, {"Content-Length": "4"}, b"good")])
    assert cf_download.fetch("https://example.test/model", dest).read_bytes() == b"good"
    assert calls[0]["Range"] == "bytes=3-" and "Range" not in calls[1]


def test_416_exact_total_accepts_complete_partial(tmp_path, scripted):
    _, queue = scripted
    dest = tmp_path / "model"
    seed_partial(dest)
    queue.append(Response(416, {"Content-Range": "bytes */3", "ETag": '"v1"'}))
    assert cf_download.fetch("https://example.test/model", dest).read_bytes() == b"abc"


@pytest.mark.parametrize("header,length", [(None, "3"), ("bytes 2-4/6", "3"), ("bytes 3-5/6", "2"), ("bytes 3-6/6", "4")])
def test_invalid_206_restarts_without_appending(tmp_path, scripted, header, length):
    calls, queue = scripted
    dest = tmp_path / "model"
    seed_partial(dest)
    headers = {"Content-Length": length, "ETag": '"v1"'}
    if header:
        headers["Content-Range"] = header
    queue.extend([Response(206, headers, b"bad"), Response(200, {"Content-Length": "4"}, b"good")])
    assert cf_download.fetch("https://example.test/model", dest).read_bytes() == b"good"
    assert "Range" not in calls[1]


def test_callback_exception_stops_download_and_keeps_partial(tmp_path, scripted, monkeypatch):
    _, queue = scripted
    dest = tmp_path / "model"
    queue.append(Response(200, {"Content-Length": "3"}, b"abc"))
    clock = iter([0, 2])
    monkeypatch.setattr(cf_download.time, "monotonic", lambda: next(clock))
    def cancel(*args, **kwargs):
        raise RuntimeError("cancelled")
    with pytest.raises(RuntimeError, match="cancelled"):
        cf_download.fetch("https://example.test/model", dest, progress=cancel)
    assert not dest.exists() and dest.with_suffix(".part").read_bytes() == b"abc"


@pytest.mark.parametrize("etag", [None, '"v2"', 'W/"v1"'])
def test_changed_or_unverifiable_etag_restarts(tmp_path, scripted, etag):
    calls, queue = scripted
    dest = tmp_path / "model"
    seed_partial(dest)
    headers = {"Content-Range": "bytes 3-5/6", "Content-Length": "3"}
    if etag: headers["ETag"] = etag
    queue.extend([Response(206, headers, b"def"), Response(200, {"Content-Length": "4"}, b"good")])
    assert cf_download.fetch("https://example.test/model", dest).read_bytes() == b"good"
    assert "Range" not in calls[1]


def test_416_requires_matching_etag(tmp_path, scripted):
    calls, queue = scripted
    dest = tmp_path / "model"
    seed_partial(dest)
    queue.extend([Response(416, {"Content-Range": "bytes */3", "ETag": '"v2"'}),
                  Response(200, {"Content-Length": "4"}, b"good")])
    assert cf_download.fetch("https://example.test/model", dest).read_bytes() == b"good"
    assert "Range" not in calls[1]


def test_legacy_partial_and_other_url_never_resume(tmp_path, scripted):
    calls, queue = scripted
    dest = tmp_path / "model"
    seed_partial(dest, url="https://other.test/model?token=secret")
    meta = dest.with_suffix(".part.json").read_text()
    assert "secret" not in meta and "other.test" not in meta
    queue.append(Response(200, {"Content-Length": "4"}, b"good"))
    assert cf_download.fetch("https://example.test/model", dest).read_bytes() == b"good"
    assert "Range" not in calls[0]


def test_same_destination_is_serialized(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    order = []
    class BlockedResponse(Response):
        def iter_content(self, chunk):
            order.append("start")
            if len(order) == 1:
                entered.set()
                assert release.wait(5)
            yield b"data"
            order.append("end")
    monkeypatch.setattr(cf_download.requests, "get", lambda *a, **k: BlockedResponse(200, {"Content-Length": "4"}))
    dest = tmp_path / "model"
    errors = []
    def run():
        try: cf_download.fetch("https://example.test/model", dest)
        except Exception as exc: errors.append(exc)
    first = threading.Thread(target=run)
    second = threading.Thread(target=run)
    first.start()
    assert entered.wait(5)
    second.start()
    time.sleep(0.1)
    assert order == ["start"]
    release.set()
    first.join(5)
    second.join(5)
    assert not errors and not first.is_alive() and not second.is_alive()
    assert order == ["start", "end", "start", "end"] and dest.read_bytes() == b"data"
