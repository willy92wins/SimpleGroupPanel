"""The large default-table path must keep ordered first-match totals."""
from sgpanel.sources import storagecounts as storage


def _reference(items, table):
    out = dict.fromkeys(table, 0)
    out[storage.OTHERS] = 0
    for classname, count in items.items():
        out[storage.match_category(classname, table)] += count
    return list(out.items())


def test_large_default_uses_first_match_and_preserves_totals(monkeypatch):
    table = {
        "First": ("Case*", "Bracket[0-9]*"),
        "Second": ("CaseExact", "B[!0]*"),
    }
    monkeypatch.setattr(storage, "DEFAULT_CATEGORIES", table)
    items = {"CaseExact": 7, "caseExact": 3, "Bracket3X": 5, "B2": 1}
    items.update({f"unmatched{i}": i for i in range(28)})
    expected = _reference(items, table)
    for count in (0, 1, 15, 16, len(items)):
        sample = dict(list(items.items())[:count])
        assert list(storage.categorize(sample).items()) == _reference(sample, table)
    assert list(storage.categorize(items, {}).items()) == expected
    table["First"] = ("New*",)
    assert list(storage.categorize(items).items()) == _reference(items, table)


def test_large_custom_keeps_precedence_and_zero_categories():
    custom = {"A": ("A[0-9]*",), "B": ("A1*",), "Empty": ()}
    items = {f"A{i:02}": i for i in range(32)}
    assert list(storage.categorize(items, custom).items()) == _reference(items, custom)
