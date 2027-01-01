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
