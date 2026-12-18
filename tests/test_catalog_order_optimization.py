"""Regressions for stable ordering with shared providers and cycles."""
from sgpanel.catalog.merge import Addon, order_addons
from sgpanel.catalog.rap import RapClass


def _addon(key, order, *patches):
    root = RapClass()
    cfg = RapClass(name="CfgPatches")
    for name, requirements in patches:
        patch = RapClass(name=name)
        patch.set("requiredAddons", list(requirements))
        cfg.add(patch)
    root.add(cfg)
    return Addon(key=key, mod=None, order=order, configs=[root])


def test_shared_and_self_providers_preserve_priority_and_warning_spelling():
    left = _addon("same", 1, ("Shared", []), ("Other", []))
    right = _addon("same", 1, ("shared", []))
    consumer = _addon(
        "consumer", 0,
        ("Consumer", ["SHARED", "other", "Missing", "Consumer", "Missing"]),
        ("Tail", ["shared", "MISSING", "Missing"]),
    )
    ordered, warnings = order_addons([consumer, left, right])
    assert [id(addon) for addon in ordered] == [id(left), id(right), id(consumer)]
    assert warnings == [
        "consumer: requiredAddons ausente «Missing»",
        "consumer: requiredAddons ausente «MISSING»",
    ]


def test_cycle_keeps_stable_fallback_and_emits_warning_last():
    first = _addon("tie", 2, ("A", ["B", "unknown"]))
    second = _addon("tie", 2, ("B", ["A"]))
    dependent = _addon("dependent", 1, ("C", ["A"]))
    ready = _addon("ready", 99, ("D", []))
    ordered, warnings = order_addons([first, second, dependent, ready])
    assert [id(addon) for addon in ordered] == [
        id(ready), id(dependent), id(first), id(second),
    ]
    assert warnings == [
        "tie: requiredAddons ausente «unknown»",
        "ciclo en requiredAddons; se cae al orden de la lista: dependent, tie, tie",
    ]
