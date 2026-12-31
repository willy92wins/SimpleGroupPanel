"""Atomic catalogue cache publication with isolated staging files."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import threading
import pytest

from sgpanel.catalog import store


def test_two_writers_use_independent_stages_and_publish_complete_payloads(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    initial = {"writer": 0, "rows": [0]}
    destination.write_text(json.dumps(initial), encoding="utf-8")
    payloads = {i: {"writer": i, "rows": [i] * (100 + i)} for i in (1, 2)}
    arrived = threading.Barrier(2)
    lock = threading.Lock()
    local = threading.local()
    real_replace = os.replace
    staged = []
    published = []

    def synchronized_replace(src, dst):
        # Both invocations have already closed their staging file.
        arrived.wait(timeout=10)
        with lock:
            source = Path(src)
            staged.append(source)
            assert source.parent == destination.parent
            assert json.loads(source.read_text(encoding="utf-8")) == payloads[local.writer]
            real_replace(src, dst)
            published.append(json.loads(destination.read_text(encoding="utf-8")))

    monkeypatch.setattr(store.os, "replace", synchronized_replace)

    def publish(i):
        local.writer = i
        store._write_json(destination, payloads[i])

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(publish, i) for i in payloads]
        for future in futures:
            future.result(timeout=15)

    assert len(set(staged)) == 2
    assert {item["writer"] for item in published} == {1, 2}
    assert json.loads(destination.read_text(encoding="utf-8")) in payloads.values()
    assert list(tmp_path.iterdir()) == [destination]


def test_serialization_failure_preserves_destination_and_other_stages(tmp_path):
    destination = tmp_path / "cache.json"
    previous = b'{"published":true}'
    destination.write_bytes(previous)
    unrelated = tmp_path / "other-writer.tmp"
    unrelated.write_bytes(b"other writer")
    with pytest.raises(TypeError):
        store._write_json(destination, {"bad": object()})
    assert destination.read_bytes() == previous
    assert unrelated.read_bytes() == b"other writer"
    assert set(tmp_path.iterdir()) == {destination, unrelated}


def test_replace_failure_preserves_previous_bytes_and_removes_only_own_stage(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    previous = b'{"published":true}'
    destination.write_bytes(previous)
    unrelated = tmp_path / "other-writer.tmp"
    unrelated.write_bytes(b"other writer")
    staged = []

    def failed_replace(src, dst):
        staged.append(Path(src))
        assert json.loads(Path(src).read_text(encoding="utf-8")) == {"new": 1}
        raise OSError("replace failed")

    monkeypatch.setattr(store.os, "replace", failed_replace)
    with pytest.raises(OSError, match="replace failed"):
        store._write_json(destination, {"new": 1})
    assert destination.read_bytes() == previous
    assert unrelated.read_bytes() == b"other writer"
    assert len(staged) == 1
    assert not staged[0].exists()
    assert set(tmp_path.iterdir()) == {destination, unrelated}


def test_serialization_format_unchanged(tmp_path):
    destination = tmp_path / "cache.json"
    payload = {"z": [1, "café", True, None], "a": {"b": 2, "a": 1}}
    store._write_json(destination, payload)
    assert destination.read_bytes() == json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert list(tmp_path.iterdir()) == [destination]


def test_fdopen_failure_does_not_leak_raw_descriptor_or_stage(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    previous = b'{"published":true}'
    destination.write_bytes(previous)
    descriptors = []

    def fail_before_ownership(fd, *args, **kwargs):
        descriptors.append(fd)
        raise OSError("open wrapper failed")

    with monkeypatch.context() as patch:
        patch.setattr(store.os, "fdopen", fail_before_ownership)
        with pytest.raises(OSError, match="open wrapper failed"):
            store._write_json(destination, {"new": 1})
    try:
        assert descriptors
        for fd in descriptors:
            with pytest.raises(OSError):
                os.fstat(fd)
        assert list(tmp_path.iterdir()) == [destination]
        assert destination.read_bytes() == previous
    finally:
        # Keep the deliberately failing baseline fixture from leaking its own test handles.
        for fd in descriptors:
            try:
                os.close(fd)
            except OSError:
                pass


def test_descriptor_is_closed_before_publishing(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    real_fdopen = os.fdopen
    real_replace = os.replace
    descriptors = []

    def track_fdopen(fd, *args, **kwargs):
        assert kwargs.get("closefd") is False
        descriptors.append(fd)
        return real_fdopen(fd, *args, **kwargs)

    def verify_closed_replace(src, dst):
        assert len(descriptors) == 1
        with pytest.raises(OSError):
            os.fstat(descriptors[0])
        real_replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(store.os, "fdopen", track_fdopen)
        patch.setattr(store.os, "replace", verify_closed_replace)
        store._write_json(destination, {"ready": True})
    assert json.loads(destination.read_text(encoding="utf-8")) == {"ready": True}
    assert list(tmp_path.iterdir()) == [destination]
