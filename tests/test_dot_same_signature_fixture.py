from pathlib import Path
import os,time
import pytest
from sgpanel.catalog import build_catalog
from . import pbofake
from .test_catalog_cache import _config
from .test_catalog_strings import _config as named_config, _csv

@pytest.mark.parametrize('kind',['config','text'])
def test_fresh_ordinary_same_signature_update(tmp_path,kind,monkeypatch):
    server=tmp_path/'server';addons=server/'Addons';addons.mkdir(parents=True);p=addons/'generic.pbo';cache=tmp_path/'cache'
    if kind=='config':
        old=pbofake.build_pbo([('config.bin',_config('Fixture',(2,3)))])
        new=pbofake.build_pbo([('config.bin',_config('Fixture',(8,9)))])
        field, initial, expected='size',[2,3],[8,9]
    else:
        cfg=named_config('Fixture','$STR_demo')
        old=pbofake.build_pbo([('config.bin',cfg),('stringtable.csv',_csv([{'key':'str_demo','spanish':'OldName1'}]))])
        new=pbofake.build_pbo([('config.bin',cfg),('stringtable.csv',_csv([{'key':'str_demo','spanish':'NewName1'}]))])
        field, initial, expected='display_name','OldName1','NewName1'
    assert len(old)==len(new) and old!=new
    # Simulate the real observed Windows timestamp collision deterministically.
    recent_ns=(time.time_ns()//1_000_000)*1_000_000
    def write(payload):
        p.write_bytes(payload);os.utime(p,ns=(recent_ns,recent_ns));s=p.stat();return s.st_size,s.st_mtime_ns
    sig=write(old);monkeypatch.setattr(time,'time_ns',lambda:sig[1]+500_000_000)
    first=build_catalog(server,[],cache);assert first.state=='ready' and first.lookup('Fixture')[field]==initial
    assert write(new)==sig
    second=build_catalog(server,[],cache);assert second.state=='ready';assert second.lookup('Fixture')[field]==expected
    assert second.fingerprint!=first.fingerprint
