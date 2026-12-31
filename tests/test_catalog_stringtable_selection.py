import random
from sgpanel.catalog.pbo import Pbo, PboEntry


def _bundle(names):
    pbo = object.__new__(Pbo)
    pbo.entries = [PboEntry(name, 0, 0, 0, i) for i, name in enumerate(names)]
    return pbo


def _reference(pbo):
    matches = [entry for entry in pbo.entries if entry.is_stringtable]
    for entry in matches:
        if "/" not in entry.name and "\\" not in entry.name:
            return entry
    return matches[0] if matches else None


def test_stringtable_prefers_first_root_and_preserves_original_entry():
    cases = [
        ([], None),
        (["other.csv"], None),
        (["dir/StringTable.CSV", "dir2/stringtable.csv"], 0),
        (["STRINGTABLE.CSV", "dir/stringtable.csv", "stringtable.csv"], 0),
        (["dir\\stringtable.csv", "icon.paa", "StringTable.csv", "stringtable.csv"], 2),
        (["dir/stringtable.csv", "icon.paa", "STRINGTABLE.CSV"], 2),
    ]
    for names, index in cases:
        pbo = _bundle(names)
        expected = pbo.entries[index] if index is not None else None
        assert pbo.stringtable() is expected


def test_stringtable_selection_matches_reference_in_mixed_directories():
    rng = random.Random(144)
    names = [
        "stringtable.csv", "StringTable.CSV", "dir/stringtable.csv",
        "dir\\STRINGTABLE.CSV", "dir/other.txt", "config.cpp",
        "dir/stringtable.xml", "",
    ]
    for _ in range(2500):
        pbo = _bundle([rng.choice(names) for _ in range(rng.randrange(100))])
        assert pbo.stringtable() is _reference(pbo)


def test_first_root_stops_scanning_later_entries():
    class Counted(PboEntry):
        @property
        def is_stringtable(self):
            seen.append(self.name)
            return super().is_stringtable

    seen = []
    pbo = object.__new__(Pbo)
    pbo.entries = [
        Counted("dir/StringTable.csv", 0, 0, 0, 1),
        Counted("STRINGTABLE.CSV", 0, 0, 0, 2),
        Counted("other.paa", 0, 0, 0, 3),
        Counted("stringtable.csv", 0, 0, 0, 4),
    ]
    assert pbo.stringtable() is pbo.entries[1]
    assert seen == ["dir/StringTable.csv", "STRINGTABLE.CSV"]
