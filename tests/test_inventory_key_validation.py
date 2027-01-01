from __future__ import annotations

from collections import OrderedDict, UserDict, defaultdict
from types import MappingProxyType
from typing import Any

import pytest

from sgpanel.inventory_db import _keys


def _reference_keys(value: Any, expected: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"documento inválido: {where}: se esperaba un objeto")
    extra = sorted(set(value) - expected)
    missing = sorted(expected - set(value))
    if extra:
        raise ValueError(f"documento inválido: {where}: claves inesperadas: {', '.join(extra)}")
    if missing:
        raise ValueError(f"documento inválido: {where}: faltan claves: {', '.join(missing)}")
    return value


def _assert_parity(value: Any, expected: Any, where: str = "root") -> None:
    try:
        ref_result = _reference_keys(value, expected, where)
    except Exception as ref_exc:
        with pytest.raises(type(ref_exc)) as actual_exc:
            _keys(value, expected, where)
        if not isinstance(ref_exc, TypeError):
            assert str(actual_exc.value) == str(ref_exc)
        return

    actual_result = _keys(value, expected, where)
    assert actual_result is ref_result
    assert actual_result is value


class _SubDict(dict):
    pass


class _SpoofKeysDict(dict):
    def keys(self):
        return {"a", "b"}


class _CustomIterDict(dict):
    def __iter__(self):
        return iter(["a", "b"])


class _StrSub(str):
    pass


class _NeverEqualStr(str):
    def __hash__(self) -> int:
        return str.__hash__(self)

    def __eq__(self, other: object) -> bool:
        return False


class _AliasA:
    def __hash__(self) -> int:
        return hash("a")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, str) and other == "a"


class _NonTransitiveMatchA:
    def __init__(self, tag: int) -> None:
        self.tag = tag

    def __hash__(self) -> int:
        return hash("a")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, str) and other == "a"


class _CollidingExpected(str):
    def __hash__(self) -> int:
        return 12345

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _MatchAnyColliding):
            return True
        return str.__eq__(self, other)


class _MatchAnyColliding:
    def __hash__(self) -> int:
        return 12345

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _CollidingExpected)


class _ExplodingKey:
    def __hash__(self) -> int:
        return hash("a")

    def __eq__(self, other: object) -> bool:
        raise RuntimeError("boom")


def test_exact_success_and_identity() -> None:
    expected = frozenset({"id", "name", "tags"})
    payload = {"tags": [], "id": 1, "name": "alpha"}
    result = _keys(payload, expected, "record")
    assert result is payload
    assert result == {"tags": [], "id": 1, "name": "alpha"}

    empty: dict[str, Any] = {}
    assert _keys(empty, frozenset(), "empty") is empty

    set_expected_payload = {"a": 1, "b": 2}
    assert _keys(set_expected_payload, {"a", "b"}, "set_expected") is set_expected_payload


def test_extra_keys_sorted_diagnostic() -> None:
    expected = frozenset({"a", "b"})
    payload = {"a": 1, "b": 2, "z": 3, "c": 4}
    with pytest.raises(ValueError, match=r"^documento inválido: node: claves inesperadas: c, z$"):
        _keys(payload, expected, "node")
    _assert_parity(payload, expected, "node")


def test_missing_keys_sorted_diagnostic() -> None:
    expected = frozenset({"a", "b", "c"})
    payload = {"b": 2}
    with pytest.raises(ValueError, match=r"^documento inválido: node: faltan claves: a, c$"):
        _keys(payload, expected, "node")
    _assert_parity(payload, expected, "node")


@pytest.mark.parametrize(
    "payload",
    [
        {"a": 1, "x": 2},
        {"z": 9, "c": 3},
        {"a": 1, "z": 9, "m": 4},
    ],
)
def test_both_extra_and_missing_preserves_extra_precedence(payload: dict[str, Any]) -> None:
    expected = frozenset({"a", "b"})
    with pytest.raises(ValueError, match=r"^documento inválido: both: claves inesperadas: "):
        _keys(payload, expected, "both")
    _assert_parity(payload, expected, "both")


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        ["a"],
        ("a",),
        {"a"},
        "a",
        42,
        MappingProxyType({"a": 1}),
        UserDict({"a": 1}),
    ],
)
def test_non_dict_rejected(value: Any) -> None:
    expected = frozenset({"a"})
    with pytest.raises(ValueError, match=r"^documento inválido: bad: se esperaba un objeto$"):
        _keys(value, expected, "bad")
    _assert_parity(value, expected, "bad")


def test_dict_subclasses_preserve_identity_and_original_fallback() -> None:
    expected = frozenset({"a", "b"})

    sub = _SubDict({"a": 1, "b": 2})
    assert _keys(sub, expected, "sub") is sub

    ordered = OrderedDict([("b", 2), ("a", 1)])
    assert _keys(ordered, expected, "ordered") is ordered

    default = defaultdict(int, {"a": 1, "b": 2})
    assert _keys(default, expected, "default") is default

    invalid_sub = _SubDict({"a": 1, "extra": 2})
    with pytest.raises(ValueError, match=r"^documento inválido: sub: claves inesperadas: extra$"):
        _keys(invalid_sub, expected, "sub")
    _assert_parity(invalid_sub, expected, "sub")

    spoofed = _SpoofKeysDict({"a": 1, "extra": 2})
    with pytest.raises(ValueError, match=r"^documento inválido: spoof: claves inesperadas: extra$"):
        _keys(spoofed, expected, "spoof")
    _assert_parity(spoofed, expected, "spoof")

    custom_iter = _CustomIterDict({"x": 1})
    assert _keys(custom_iter, expected, "iter") is custom_iter
    _assert_parity(custom_iter, expected, "iter")


def test_unusual_str_subclass_and_alias_keys() -> None:
    expected = frozenset({"a", "b"})

    valid_sub_key = {_StrSub("a"): 1, "b": 2}
    assert _keys(valid_sub_key, expected, "subkey") is valid_sub_key
    _assert_parity(valid_sub_key, expected, "subkey")

    extra_sub_key = {"a": 1, "b": 2, _StrSub("z"): 3}
    with pytest.raises(ValueError, match=r"^documento inválido: subkey: claves inesperadas: z$"):
        _keys(extra_sub_key, expected, "subkey")
    _assert_parity(extra_sub_key, expected, "subkey")

    never_equal = {_NeverEqualStr("a"): 1}
    with pytest.raises(ValueError, match=r"^documento inválido: neq: claves inesperadas: a$"):
        _keys(never_equal, frozenset({"a"}), "neq")
    _assert_parity(never_equal, frozenset({"a"}), "neq")

    alias = {_AliasA(): 1, "b": 2}
    assert _keys(alias, expected, "alias") is alias
    _assert_parity(alias, expected, "alias")


def test_non_transitive_custom_keys_do_not_bypass_missing_check() -> None:
    expected = frozenset({"a", "b"})
    payload = {_NonTransitiveMatchA(1): 1, _NonTransitiveMatchA(2): 2}
    assert payload.keys() == expected
    assert set(payload) == expected

    with pytest.raises(ValueError, match=r"^documento inválido: custom: faltan claves: b$"):
        _keys(payload, expected, "custom")
    _assert_parity(payload, expected, "custom")


def test_colliding_expected_keys_do_not_bypass_extra_check() -> None:
    expected = frozenset({_CollidingExpected("a"), _CollidingExpected("b")})
    payload = {_MatchAnyColliding(): 1, "z": 2}
    assert expected == set(payload)

    with pytest.raises(ValueError, match=r"^documento inválido: collide: claves inesperadas: z$"):
        _keys(payload, expected, "collide")
    _assert_parity(payload, expected, "collide")


def test_mixed_non_str_and_incomparable_extra_keys_match_original_errors() -> None:
    _assert_parity({1: "x", "a": 2}, frozenset({"a"}), "mixed1")
    _assert_parity({1: "x"}, frozenset({"a"}), "mixed2")
    _assert_parity({1: "x", "z": 2}, frozenset({"a"}), "mixed3")
    _assert_parity({1: "x", 2: "y"}, frozenset({"a"}), "mixed4")


def test_exploding_key_and_non_set_expected_match_original_errors() -> None:
    _assert_parity({_ExplodingKey(): 1}, frozenset({"a"}), "boom1")
    _assert_parity({_ExplodingKey(): 1, "extra": 2}, frozenset({"a"}), "boom2")
    _assert_parity({"a": 1}, {"a": 2}.keys(), "dict_keys_expected")
    _assert_parity({"a": 1}, ["a"], "list_expected")

class _HashAfterInsertion(str):
    sealed = False

    def __hash__(self) -> int:
        if self.sealed:
            raise RuntimeError("unexpected hash")
        return str.__hash__(self)


class _CollisionExpectedKey(str):
    def __hash__(self) -> int:
        return 1

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _CollisionPayloadKey):
            return True
        return str.__eq__(self, other)


class _CollisionPayloadKey:
    def __init__(self, label: str, raises: bool = False) -> None:
        self.label = label
        self.raises = raises

    def __hash__(self) -> int:
        return 1

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _CollisionExpectedKey):
            if self.raises:
                raise RuntimeError(self.label)
            return True
        return False


class _OrderExpectedKey(str):
    def __hash__(self) -> int:
        return 1 if self == "a" else 2


class _OrderPayloadKey:
    def __init__(self, tag: str, hash_value: int) -> None:
        self.tag = tag
        self.hash_value = hash_value

    def __hash__(self) -> int:
        return self.hash_value

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _OrderExpectedKey):
            raise RuntimeError(self.tag)
        return False


def _make_collision_value(first_raises: bool, last_raises: bool) -> dict[Any, int]:
    dummy = _CollisionPayloadKey("dummy")
    first = _CollisionPayloadKey("first", first_raises)
    last = _CollisionPayloadKey("last", last_raises)
    result: dict[Any, int] = {dummy: 0, first: 1}
    del result[dummy]
    result[last] = 2
    assert tuple(result) == (first, last)
    return result


def test_sealed_hash_after_insertion_does_not_rehash() -> None:
    key = _HashAfterInsertion("a")
    payload = {key: 1}
    key.sealed = True
    assert _keys(payload, frozenset({"a"}), "sealed") is payload
    _assert_parity(payload, frozenset({"a"}), "sealed")


def test_collision_tombstone_probe_order_matches_original() -> None:
    expected = frozenset({_CollisionExpectedKey("a"), _CollisionExpectedKey("b")})

    raises_first = _make_collision_value(True, False)
    assert raises_first.keys() == expected
    with pytest.raises(RuntimeError, match=r"^first$"):
        _keys(raises_first, expected, "collide_accept")
    _assert_parity(raises_first, expected, "collide_accept")

    raises_last = _make_collision_value(False, True)
    assert raises_last.keys() == expected
    assert _keys(raises_last, expected, "collide_reject") is raises_last
    _assert_parity(raises_last, expected, "collide_reject")


def test_exception_order_follows_set_bucket_order() -> None:
    payload = {_OrderPayloadKey("b", 2): 0, _OrderPayloadKey("a", 1): 1}
    expected = frozenset({_OrderExpectedKey("a"), _OrderExpectedKey("b")})
    with pytest.raises(RuntimeError, match=r"^a$"):
        _keys(payload, expected, "order")
    _assert_parity(payload, expected, "order")

class _ToggleStr(str):
    def __new__(cls, text: str, pattern: tuple[bool, ...]) -> _ToggleStr:
        obj = super().__new__(cls, text)
        obj.pattern = pattern
        obj.calls = 0
        return obj

    def __hash__(self) -> int:
        return str.__hash__(self)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            idx = self.calls
            self.calls += 1
            return self.pattern[min(idx, len(self.pattern) - 1)]
        return False


class _CollidingToggleStr(str):
    def __new__(cls, text: str, pattern: tuple[bool, ...]) -> _CollidingToggleStr:
        obj = super().__new__(cls, text)
        obj.pattern = pattern
        obj.calls = 0
        return obj

    def __hash__(self) -> int:
        return hash("a")

    def __eq__(self, other: object) -> bool:
        idx = self.calls
        self.calls += 1
        return self.pattern[min(idx, len(self.pattern) - 1)]


class _CustomRsubExpected:
    def __init__(self, items: frozenset[str]) -> None:
        self._items = items
        self.rsub_calls = 0
        self.sub_calls = 0

    def __rsub__(self, other: set[Any]) -> set[Any]:
        self.rsub_calls += 1
        return other - self._items

    def __sub__(self, other: set[Any]) -> frozenset[str]:
        self.sub_calls += 1
        return self._items - other


def _outcome(fn, payload, expected, where):
    try:
        return ("return", fn(payload, expected, where) is payload)
    except Exception as exc:
        return (type(exc), str(exc))


@pytest.mark.parametrize("pattern", [
    (False, True), (True, False, True), (False, False, True), (True, True, False),
])
def test_stateful_toggle_equality_matches_original_and_call_counts(pattern):
    expected = frozenset({"a"})
    reference_key = _ToggleStr("a", pattern)
    actual_key = _ToggleStr("a", pattern)
    assert _outcome(_keys, {actual_key: 1}, expected, "toggle") == _outcome(
        _reference_keys, {reference_key: 1}, expected, "toggle"
    )
    assert actual_key.calls == reference_key.calls


def test_stateful_colliding_keys_preserve_both_materializations():
    expected = frozenset({"a", "b"})
    ref_k1 = _CollidingToggleStr("a", (False, False, True, False, True))
    ref_k2 = _CollidingToggleStr("b", (True,))
    act_k1 = _CollidingToggleStr("a", (False, False, True, False, True))
    act_k2 = _CollidingToggleStr("b", (True,))
    assert _outcome(_keys, {act_k1: 1, act_k2: 2}, expected, "collide_stateful") == _outcome(
        _reference_keys, {ref_k1: 1, ref_k2: 2}, expected, "collide_stateful"
    )
    assert (act_k1.calls, act_k2.calls) == (ref_k1.calls, ref_k2.calls)


def test_custom_expected_rsub_uses_verbatim_fallback() -> None:
    payload = {"a": 1}
    ref_exp = _CustomRsubExpected(frozenset({"a"}))
    act_exp = _CustomRsubExpected(frozenset({"a"}))

    assert _reference_keys(payload, ref_exp, "rsub") is payload
    assert _keys(payload, act_exp, "rsub") is payload
    assert (act_exp.rsub_calls, act_exp.sub_calls) == (ref_exp.rsub_calls, ref_exp.sub_calls) == (1, 1)


def test_dict_subclass_retains_original_temporary_lifetimes():
    import sys

    class Key(str):
        pass

    class RefCountDict(dict):
        def __init__(self):
            self.key = Key("z")
            self.counts = []

        def __iter__(self):
            count = sys.getrefcount(self.key)
            self.counts.append(count)
            if len(self.counts) > 1 and count - self.counts[0] > 1:
                raise RuntimeError("retained set")
            return iter([self.key])

    expected = frozenset()
    reference = RefCountDict()
    actual = RefCountDict()
    assert _outcome(_keys, actual, expected, "lifetime") == _outcome(
        _reference_keys, reference, expected, "lifetime"
    )
    assert actual.counts == reference.counts

def _p3_deepest_frame_locals(exc: BaseException) -> dict:
    tb = exc.__traceback__
    assert tb is not None
    while tb.tb_next is not None:
        tb = tb.tb_next
    return tb.tb_frame.f_locals

def test_p3_keys_mixed_extra_typeerror_traceback_locals():
    value = {1: None, "x": None, "ok": None}
    expected = frozenset({"ok"})
    with pytest.raises(TypeError) as exc_info:
        _keys(value, expected, "campo")
    locs = _p3_deepest_frame_locals(exc_info.value)
    assert set(locs) == {"value", "expected", "where"}
    assert "extra" not in locs

def test_p3_keys_mixed_missing_typeerror_traceback_locals():
    value = {"ok": None}
    expected = frozenset({"ok", 1, "falta"})
    with pytest.raises(TypeError) as exc_info:
        _keys(value, expected, "campo")
    locs = _p3_deepest_frame_locals(exc_info.value)
    assert set(locs) == {"value", "expected", "where", "extra"}
    assert locs["extra"] == []
    assert "missing" not in locs

def test_p3_keys_valid_and_ordinary_invalid_parity():
    value = {"a": 1, "b": 2}
    assert _keys(value, frozenset({"a", "b"}), "campo") is value
    assert _keys(value, set({"a", "b"}), "campo") is value
    with pytest.raises(ValueError) as extra_exc:
        _keys({"a": 1, "z": 2}, frozenset({"a"}), "campo")
    assert str(extra_exc.value) == "documento inválido: campo: claves inesperadas: z"
    with pytest.raises(ValueError) as missing_exc:
        _keys({"a": 1}, frozenset({"a", "b"}), "campo")
    assert str(missing_exc.value) == "documento inválido: campo: faltan claves: b"
    with pytest.raises(ValueError) as both_exc:
        _keys({"a": 1, "z": 2}, frozenset({"a", "b"}), "campo")
    assert str(both_exc.value) == "documento inválido: campo: claves inesperadas: z"
    with pytest.raises(ValueError) as type_exc:
        _keys([], frozenset(), "campo")
    assert str(type_exc.value) == "documento inválido: campo: se esperaba un objeto"
    class DictSub(dict):
        pass
    fallback_value = DictSub({"a": 1})
    assert _keys(fallback_value, frozenset({"a"}), "campo") is fallback_value
    with pytest.raises(ValueError) as fallback_exc:
        _keys(DictSub({"a": 1, "z": 2}), frozenset({"a"}), "campo")
    assert str(fallback_exc.value) == "documento inválido: campo: claves inesperadas: z"
