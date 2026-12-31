"""Local config operation folding parity, ownership and real patch extraction."""
import random
import pytest
from sgpanel.catalog.rap import RapClass, OP_SET, OP_APPEND, OP_DELETE
from sgpanel.catalog.merge import Addon


def reference(ops):
    value = None
    for op, payload in ops:
        if op == OP_SET:
            value = payload
        elif op == OP_APPEND:
            value = list(value) + list(payload) if isinstance(value, list) else list(payload)
        else:
            value = None
    return value


def test_own_differential_and_identity():
    rng = random.Random(140)
    for _ in range(1200):
        n = RapClass()
        ops = []
        for _ in range(rng.randrange(45)):
            op = rng.choice([OP_SET, OP_APPEND, OP_APPEND, OP_DELETE])
            value = rng.choice([[rng.randrange(10) for _ in range(rng.randrange(8))], (1, 2), "abc", 7, None]) if op == OP_SET else rng.choice([[1, 2], (), [3], "ab"]) if op == OP_APPEND else None
            ops.append((op, value))
        n.ops["fixture"] = ops
        want = reference(ops)
        got = n.own("FiXtUrE")
        assert got == want
        if ops and ops[-1][0] == OP_SET:
            assert got is ops[-1][1]
        if ops and ops[-1][0] == OP_APPEND:
            assert got is not n.own("fixture")
    assert RapClass().own("missing") is None


def test_append_does_not_mutate_source_and_delete_resets():
    base = [1, 2]
    add = [3]
    n = RapClass()
    n.set("fixture", base)
    for _ in range(30):
        n.append("fixture", add)
    a = n.own("fixture")
    b = n.own("fixture")
    assert a == b == base + add * 30 and a is not b
    a.append(4)
    assert base == [1, 2] and add == [3] and n.own("fixture") == b
    n.delete("fixture")
    assert n.own("fixture") is None
    n.append("fixture", (5, 6))
    assert n.own("fixture") == [5, 6]
    n.set("fixture", add)
    assert n.own("fixture") is add


def test_subclass_and_iterator_exceptions_match_original():
    class Distinct(list):
        def __iter__(self):
            return iter([8, 9])
    src = Distinct([1]); n = RapClass(); n.set("fixture", src)
    n.append("fixture", (3,)); n.append("fixture", (4,)); n.append("fixture", (5,))
    assert n.own("fixture") == [8, 9, 3, 4, 5]
    n.append("fixture", None)
    with pytest.raises(TypeError):
        n.own("fixture")
    assert list.__getitem__(src, 0) == 1


def test_actual_patch_extraction_reopened_properties():
    root = RapClass(); patches = root.add(RapClass("CfgPatches"))
    expected = {}
    for i in range(40):
        node = patches.add(RapClass(f"Fixture{i}"))
        node.set("requiredAddons", [f"base{j}" for j in range(12)])
        for j in range(30):
            node.append("requiredAddons", [f"addon{j*8+k}" for k in range(8)])
        expected[node.name] = reference(node.ops["requiredaddons"])
    addon = Addon("fixture", None, 0, [root])
    assert addon.patches() == expected
    assert addon.patches() == expected


def test_iterable_evaluation_order_and_raising_payload():
    def run(fold):
        events = []
        class Initial(list):
            def __iter__(self):
                events.append("initial")
                return iter([1])
        def payload(name, fail=False):
            events.append(name + "-start")
            yield 2
            events.append(name + "-end")
            if fail:
                raise ValueError(name)
        ops = [(OP_SET, Initial()), (OP_APPEND, payload("one")),
               (OP_APPEND, payload("two")), (OP_APPEND, payload("three", True)),
               (OP_APPEND, payload("never"))]
        with pytest.raises(ValueError, match="three"):
            fold(ops)
        return events
    def actual(ops):
        n = RapClass()
        n.ops["fixture"] = ops
        return n.own("fixture")
    assert run(actual) == run(reference) == ["initial", "one-start", "one-end", "two-start", "two-end", "three-start", "three-end"]
