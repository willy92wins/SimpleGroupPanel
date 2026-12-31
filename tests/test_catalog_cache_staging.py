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
            assert source.parent == destination.parent
            assert len(source.name) == 13 and source.name.endswith(".tmp")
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
        assert Path(src).parent == destination.parent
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
        assert Path(src).parent == Path(dst).parent
        assert json.loads(Path(src).read_text(encoding="utf-8")) == {"ready": True}
        real_replace(src, dst)
    with monkeypatch.context() as patch:
        patch.setattr(store, "open", track_open, raising=False)
        patch.setattr(store.os, "replace", verify_closed_replace)
        store._write_json(destination, {"ready": True})
    assert json.loads(destination.read_text(encoding="utf-8")) == {"ready": True}
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("boundary", ["owned_path = candidate", "handle.write(serialized)", "replace_uncertain = True"])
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


def test_collision_retry_and_exhaustion_preserve_unowned_stage(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    neighbor = tmp_path / ("." + "a" * 8 + ".tmp")
    neighbor.write_bytes(b"other writer")
    tokens = iter(["a" * 8, "b" * 8])
    with monkeypatch.context() as patch:
        patch.setattr(store.secrets, "token_hex", lambda n: next(tokens))
        store._write_json(destination, {"new": 1})
    assert json.loads(destination.read_text(encoding="utf-8")) == {"new": 1}
    assert neighbor.read_bytes() == b"other writer"
    calls = []
    def collide(n):
        calls.append(n)
        return "a" * 8
    with monkeypatch.context() as patch:
        patch.setattr(store.secrets, "token_hex", collide)
        with pytest.raises(FileExistsError):
            store._write_json(destination, {"new": 2})
    assert 0 < len(calls) <= 32 and set(calls) == {4}
    assert json.loads(destination.read_text(encoding="utf-8")) == {"new": 1}
    assert neighbor.read_bytes() == b"other writer"
    assert set(tmp_path.iterdir()) == {destination, neighbor}


def test_serializes_before_opening_stage(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    destination.write_text("{}", encoding="utf-8")
    def must_not_open(*args, **kwargs):
        raise AssertionError("opened stage before serialization")
    with monkeypatch.context() as patch:
        patch.setattr(store, "open", must_not_open, raising=False)
        with pytest.raises(TypeError):
            store._write_json(destination, {"bad": object()})
    assert destination.read_text(encoding="utf-8") == "{}"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("failure", ["write", "close"])
def test_write_and_close_failure_cleanup(tmp_path, monkeypatch, failure):
    destination = tmp_path / "cache.json"
    destination.write_text("{}", encoding="utf-8")
    neighbor = tmp_path / "other-writer.tmp"
    neighbor.write_bytes(b"other writer")
    handles = []
    real_open = open
    class FailingHandle:
        def __init__(self, handle):
            self.handle = handle
            self.name = handle.name
            self.failed = False
        def write(self, data):
            if failure == "write":
                raise OSError("fixture write")
            return self.handle.write(data)
        def close(self):
            if failure == "close" and not self.failed:
                self.failed = True
                raise OSError("fixture close")
            self.handle.close()
    def fail_open(*args, **kwargs):
        h = FailingHandle(real_open(*args, **kwargs))
        handles.append(h)
        return h
    with monkeypatch.context() as patch:
        patch.setattr(store, "open", fail_open, raising=False)
        with pytest.raises(OSError, match="fixture " + failure):
            store._write_json(destination, {"new": 1})
    assert len(handles) == 1 and handles[0].handle.closed
    assert destination.read_text(encoding="utf-8") == "{}"
    assert neighbor.read_bytes() == b"other writer"
    assert set(tmp_path.iterdir()) == {destination, neighbor}


def test_long_destination_uses_short_sibling_and_no_unlink_after_success(tmp_path, monkeypatch):
    destination = tmp_path / ("effective-" + "a" * 64 + ".json")
    real_replace = os.replace
    observed = []
    def replace(src, dst):
        source = Path(src)
        assert source.parent == destination.parent
        assert len(source.name) == 13 and len(source.name) < len(destination.name)
        observed.append(source)
        real_replace(src, dst)
    def unexpected_unlink(*args, **kwargs):
        raise AssertionError("unlinked after successful publication")
    with monkeypatch.context() as patch:
        patch.setattr(store.os, "replace", replace)
        patch.setattr(store.os, "unlink", unexpected_unlink)
        store._write_json(destination, {"ok": True})
    assert len(observed) == 1 and not observed[0].exists()
    assert json.loads(destination.read_text(encoding="utf-8")) == {"ok": True}


def test_uncertain_replace_interrupt_does_not_unlink_other_writer(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    destination.write_text("{}", encoding="utf-8")
    allow_b = threading.Event()
    b_at_replace = threading.Event()
    resume_b = threading.Event()
    real_replace = os.replace
    errors = []
    def replace(src, dst):
        if threading.current_thread().name == "cache-writer-B":
            b_at_replace.set()
            assert resume_b.wait(5)
            return real_replace(src, dst)
        real_replace(src, dst)
        allow_b.set()
        assert b_at_replace.wait(5)
        raise KeyboardInterrupt("fixture interrupted across replace return")
    def write_b():
        try:
            assert allow_b.wait(5)
            store._write_json(destination, {"writer": "B"})
        except BaseException as exc:
            errors.append(exc)
    with monkeypatch.context() as patch:
        patch.setattr(store.secrets, "token_hex", lambda n: "a" * (2 * n))
        patch.setattr(store.os, "replace", replace)
        worker = threading.Thread(target=write_b, name="cache-writer-B")
        worker.start()
        try:
            with pytest.raises(KeyboardInterrupt, match="fixture interrupted"):
                store._write_json(destination, {"writer": "A"})
        finally:
            resume_b.set()
            worker.join(5)
        assert not worker.is_alive()
    assert not errors, [repr(exc) for exc in errors]
    assert json.loads(destination.read_text(encoding="utf-8")) == {"writer": "B"}
    assert list(tmp_path.iterdir()) == [destination]


def test_interruption_with_uncertain_replace_can_leave_own_stage_safely(tmp_path, monkeypatch):
    destination = tmp_path / "cache.json"
    previous = b"{}"
    destination.write_bytes(previous)
    neighbor = tmp_path / "other-writer.tmp"
    neighbor.write_bytes(b"other writer")
    import inspect
    lines, first = inspect.getsourcelines(store._write_json)
    targets = [first + i for i, line in enumerate(lines) if "os.replace(owned_path, path)" in line]
    assert len(targets) == 1
    target = targets[0]
    reached = False
    def tracer(frame, event, arg):
        nonlocal reached
        if event == "line" and frame.f_code is store._write_json.__code__ and frame.f_lineno == target and not reached:
            reached = True
            raise KeyboardInterrupt("fixture uncertain replace")
        return tracer
    previous_trace = sys.gettrace()
    try:
        sys.settrace(tracer)
        with pytest.raises(KeyboardInterrupt, match="fixture uncertain replace"):
            store._write_json(destination, {"value": 1})
    finally:
        sys.settrace(previous_trace)
    assert reached and destination.read_bytes() == previous
    orphan = set(tmp_path.iterdir()) - {destination, neighbor}
    assert len(orphan) == 1
    stage = orphan.pop()
    assert len(stage.name) == 13 and stage.name.endswith(".tmp")
    orphan_value = stage.read_bytes()
    with monkeypatch.context() as patch:
        tokens = iter([stage.name[1:-4], "b" * 8 if stage.name[1:-4] != "b" * 8 else "c" * 8])
        patch.setattr(store.secrets, "token_hex", lambda n: next(tokens))
        store._write_json(destination, {"value": 2})
    assert json.loads(destination.read_text(encoding="utf-8")) == {"value": 2}
    assert stage.read_bytes() == orphan_value and neighbor.read_bytes() == b"other writer"
    assert set(tmp_path.iterdir()) == {destination, neighbor, stage}
