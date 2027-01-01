import pytest
from sgpanel.catalog.cfgtext import parse_cpp
from sgpanel.catalog.merge import Addon, build_entries
from sgpanel.catalog.rap import parse_config
from tests import pbofake


def _keys(*groups):
    addons=[]
    for i, group in enumerate(groups):
        configs=[]
        for entry in group:
            if isinstance(entry,bytes):
                config=parse_config(entry)
            else:
                config,partial=parse_cpp(entry)
                assert not partial
            configs.append(config)
        addons.append(Addon(str(i),None,i,configs))
    entries,warnings=build_entries(addons)
    assert warnings == []
    return sorted(entries)


@pytest.mark.parametrize("root",["CfgVehicles","CfgWeapons","CfgMagazines"])
def test_recognized_root_tombstone_grouping_and_reopen(root):
    a=f"class {root} {{class Keep {{}};}};"
    b=f"delete {root};"
    c=f"class {root} {{class New {{}};}};"
    f=f"class {root};"
    assert _keys([a],[b+c]) == ["new"]
    assert _keys([a],[b,c]) == ["new"]
    assert _keys([a],[b],[c]) == ["new"]
    assert _keys([a],[b]) == []
    assert _keys([a],[b],[f]) == []
    assert _keys([a],[b+f]) == []
    assert _keys([a],[b+f+c]) == ["new"]
    assert _keys([a],[b],[f],[c]) == ["new"]
    assert _keys([a],[c]) == ["keep","new"]


def test_binary_recognized_root_delete_split_and_grouped():
    a=pbofake.RapBuilder();a.cls("CfgVehicles").cls("Keep")
    b=pbofake.RapBuilder();b.root.delete("CfgVehicles")
    c=pbofake.RapBuilder();c.cls("CfgVehicles").cls("New")
    d=pbofake.RapBuilder();d.root.delete("CfgVehicles");d.cls("CfgVehicles").cls("New")
    f=pbofake.RapBuilder();f.extern("CfgVehicles")
    assert _keys([a.build()],[d.build()]) == ["new"]
    assert _keys([a.build()],[b.build(),c.build()]) == ["new"]
    assert _keys([a.build()],[b.build()],[f.build()]) == []
    assert _keys([a.build()],[b.build()],[f.build()],[c.build()]) == ["new"]


def test_recognized_root_reset_is_local_to_same_root():
    a="class CfgVehicles {class Vehicle {};}; class CfgWeapons {class Tool {};}; class CfgMagazines {class Spare {};};"
    b="delete CfgVehicles; delete Unrecognized;"
    c="class CfgVehicles {class NewVehicle {};};"
    assert _keys([a],[b])==["spare","tool"]
    assert _keys([a],[b],[c])==["newvehicle","spare","tool"]


def test_root_tombstone_rebuild_from_compatible_parsed_pbo_cache(tmp_path, monkeypatch):
    import os
    import time
    from sgpanel.catalog import build_catalog, rap
    server=tmp_path/"server"
    addons=server/"Addons"
    addons.mkdir(parents=True)
    a=pbofake.RapBuilder();a.cls("CfgVehicles").cls("Keep");a.cls("CfgWeapons").cls("Tool")
    b=pbofake.RapBuilder();b.root.delete("CfgVehicles")
    c=pbofake.RapBuilder();c.cls("CfgVehicles").cls("New")
    stamp=time.time_ns()-60_000_000_000
    for name,builder in (("a_base",a),("b_delete",b),("c_recreate",c)):
        p=addons/(name+".pbo")
        p.write_bytes(pbofake.build_pbo([("config.bin",builder.build())]))
        os.utime(p,ns=(stamp,stamp))
    cache=tmp_path/"cache"
    cold=build_catalog(server,[],cache)
    assert cold.state=="ready",cold.error
    assert cold.lookup("Keep") is None
    assert cold.lookup("New") is not None
    assert cold.lookup("Tool") is not None
    assert len(list(cache.glob("addon-*.json")))==3
    for p in cache.glob("effective-*.json"):
        p.unlink()
    count=0
    parse=rap.parse_config
    def counted(data):
        nonlocal count
        count+=1
        return parse(data)
    monkeypatch.setattr(rap,"parse_config",counted)
    warm=build_catalog(server,[],cache)
    assert warm.state=="ready",warm.error
    assert warm.fingerprint==cold.fingerprint
    assert warm.lookup("Keep") is None
    assert warm.lookup("New") is not None
    assert warm.lookup("Tool") is not None
    assert count==0


@pytest.mark.parametrize("separate",[False,True])
@pytest.mark.parametrize("local",[False,True])
def test_root_template_precedence_stable_when_rebuilding_parsed_cache(tmp_path, monkeypatch, separate, local):
    import os
    import time
    from sgpanel.catalog import build_catalog, cfgtext
    server=tmp_path/"server"
    addons=server/"Addons"
    addons.mkdir(parents=True)
    local_decl="class Template {itemsCargoSize[]={11,12};};" if local else ""
    vehicles="class CfgVehicles { class Template { itemsCargoSize[]={2,3}; }; class Probe { " + local_decl + " class Cargo:Template {}; }; };"
    parts=[("a", "delete CfgWeapons; "+vehicles)] if not separate else [("a", "delete CfgWeapons;"),("b",vehicles)]
    parts.append(("z", "class CfgWeapons {class Template {itemsCargoSize[]={7,8};};};"))
    stamp=time.time_ns()-60_000_000_000
    for name,text in parts:
        f=addons/(name+".pbo")
        f.write_bytes(pbofake.build_pbo([("config.cpp",text.encode())]))
        os.utime(f,ns=(stamp,stamp))
    cache=tmp_path/"cache"
    cold=build_catalog(server,[],cache)
    assert cold.state=="ready",cold.error
    expected=[11,12] if local else [2,3]
    actual_cold=cold.lookup("Probe")["cargo"]
    assert len(list(cache.glob("addon-*.json")))==len(parts)
    for p in cache.glob("effective-*.json"):
        p.unlink()
    count=0
    parse=cfgtext.parse_cpp
    def counted(data):
        nonlocal count
        count+=1
        return parse(data)
    monkeypatch.setattr(cfgtext,"parse_cpp",counted)
    warm=build_catalog(server,[],cache)
    assert warm.state=="ready",warm.error
    assert cold.fingerprint==warm.fingerprint
    assert count==0
    assert actual_cold==warm.lookup("Probe")["cargo"]==expected


def test_root_template_fallback_uses_weapons_before_magazines_with_no_vehicles_template():
    # Reverse declaration order, then reverse grouping: the tie-break remains
    # the explicit catalogue root order, not source or JSON insertion order.
    configs=("class CfgMagazines {class Template {itemsCargoSize[]={7,8};};};", "class CfgWeapons {class Template {itemsCargoSize[]={2,3};};};", "class CfgVehicles {class Probe {class Cargo:Template {};};};")
    for parts in (configs,tuple(reversed(configs))):
        addons=[Addon(str(i),None,i,[parse_cpp(text)[0]]) for i,text in enumerate(parts)]
        entries,warnings=build_entries(addons)
        assert warnings==[]
        assert entries["probe"]["cargo"]==[2,3]
