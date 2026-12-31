"""Atomic catalogue cache publication with isolated staging files."""
from __future__ import annotations

import concurrent.futures
import json
import os
import stat
import sys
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
            assert source.parent != destination.parent
            assert source.parent.parent == destination.parent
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
        assert Path(src).parent.parent == destination.parent
        assert json.loads(Path(src).read_text(encoding="utf-8")) == {"new": 1}
        raise OSError("replace failed")

    monkeypatch.setattr(store.os, "replace", failed_replace)
    with pytest.raises(OSError, match="replace failed"):
        store._write_json(destination, {"new": 1})
    assert destination.read_bytes() == previous
    assert unrelated.read_bytes() == b"other writer"
    assert len(staged) == 1
    assert not staged[0].exists()
    assert not staged[0].parent.exists()
    assert set(tmp_path.iterdir()) == {destination, unrelated}


def test_serialization_format_unchanged(tmp_path):
    destination = tmp_path / "cache.json"
    payload = {"z": [1, "café", True, None], "a": {"b": 2, "a": 1}}
    store._write_json(destination, payload)
    assert destination.read_bytes() == json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert list(tmp_path.iterdir()) == [destination]


def test_open_failure_removes_only_own_stage(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    previous = b'{"published":true}'
    destination.write_bytes(previous)
    unrelated = tmp_path / "other-writer.tmp"
    unrelated.write_bytes(b"other writer")
    def fail_open(*args, **kwargs):
        raise OSError("open failed")
    with monkeypatch.context() as patch:
        patch.setattr(store, "open", fail_open, raising=False)
        with pytest.raises(OSError, match="open failed"):
            store._write_json(destination, {"new": 1})
    assert destination.read_bytes() == previous
    assert unrelated.read_bytes() == b"other writer"
    assert set(tmp_path.iterdir()) == {destination, unrelated}


def test_stage_is_closed_before_publishing(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    handles = []
    real_open = open
    real_replace = os.replace
    def track_open(*args, **kwargs):
        handle = real_open(*args, **kwargs)
        handles.append(handle)
        return handle
    def verify_closed_replace(src, dst):
        assert len(handles) == 1 and handles[0].closed
        assert Path(src).parent.parent == Path(dst).parent
        assert json.loads(Path(src).read_text(encoding="utf-8")) == {"ready": True}
        real_replace(src, dst)
    with monkeypatch.context() as patch:
        patch.setattr(store, "open", track_open, raising=False)
        patch.setattr(store.os, "replace", verify_closed_replace)
        store._write_json(destination, {"ready": True})
    assert json.loads(destination.read_text(encoding="utf-8")) == {"ready": True}
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("boundary", ["stage = tmp_dir / path.name", "with open(stage,", "handle.write(json.dumps(", "os.replace(stage, path)"])
def test_interrupt_preserves_previous_and_private_stage_cleanup(tmp_path, monkeypatch, boundary):
    destination = tmp_path / "cache.json"
    previous = b'{"published":true}'
    destination.write_bytes(previous)
    unrelated = tmp_path / "other-writer.tmp"
    unrelated.write_bytes(b"other writer")
    handles = []
    real_open = open
    def track_open(*args, **kwargs):
        handle = real_open(*args, **kwargs)
        handles.append(handle)
        return handle
    import inspect
    lines, first = inspect.getsourcelines(store._write_json)
    matches = [first + i for i, line in enumerate(lines) if boundary in line]
    assert len(matches) == 1
    target = matches[0]
    reached = False
    def tracer(frame, event, arg):
        nonlocal reached
        if event == "line" and frame.f_code is store._write_json.__code__ and frame.f_lineno == target and not reached:
            reached = True
            raise KeyboardInterrupt("fixture interrupt")
        return tracer
    previous_trace = sys.gettrace()
    with monkeypatch.context() as patch:
        patch.setattr(store, "open", track_open, raising=False)
        try:
            sys.settrace(tracer)
            with pytest.raises(KeyboardInterrupt, match="fixture interrupt"):
                store._write_json(destination, {"new": 1})
        finally:
            sys.settrace(previous_trace)
    assert reached
    assert all(handle.closed for handle in handles)
    assert destination.read_bytes() == previous
    assert unrelated.read_bytes() == b"other writer"
    assert set(tmp_path.iterdir()) == {destination, unrelated}
    store._write_json(destination, {"new": 2})
    assert json.loads(destination.read_text(encoding="utf-8")) == {"new": 2}
    assert set(tmp_path.iterdir()) == {destination, unrelated}


@pytest.mark.skipif(os.name == "nt", reason="POSIX creation modes")
def test_destination_replacement_uses_regular_file_creation_mode(tmp_path):
    destination = tmp_path / "cache.json"
    reference = tmp_path / "reference.json"
    with open(reference, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("{}")
    expected = stat.S_IMODE(reference.stat().st_mode)
    reference.unlink()
    store._write_json(destination, {"mode": True})
    assert stat.S_IMODE(destination.stat().st_mode) == expected
