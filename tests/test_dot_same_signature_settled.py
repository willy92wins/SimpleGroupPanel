from pathlib import Path
import os,time
import pytest
from sgpanel.catalog import build_catalog
from . import pbofake
from .test_catalog_cache import _config

# Fresh archive first observed, then a different same-signature update occurs
# and no catalogue build runs until the archive has become quiescent.
def test_same_signature_update_before_quiescent_revalidation(tmp_path,monkeypatch):
    server=tmp_path/'server';addons=server/'Addons';addons.mkdir(parents=True);p=addons/'generic.pbo';cache=tmp_path/'cache'
    old=pbofake.build_pbo([('config.bin',_config('Fixture',(2,3)))])
    new=pbofake.build_pbo([('config.bin',_config('Fixture',(8,9)))])
    assert len(old)==len(new) and old!=new
    recent_ns=(time.time_ns()//1_000_000)*1_000_000
    def write(payload):
        p.write_bytes(payload);os.utime(p,ns=(recent_ns,recent_ns));s=p.stat();return s.st_size,s.st_mtime_ns
    sig=write(old);monkeypatch.setattr(time,'time_ns',lambda:sig[1]+500_000_000)
    first=build_catalog(server,[],cache);assert first.state=='ready' and first.lookup('Fixture')['size']==[2,3]
    assert write(new)==sig
    # Simulate later observation without changing the file signature.
    later=sig[1]+60_000_000_000
    monkeypatch.setattr(time,'time_ns',lambda:later)
    monkeypatch.setattr(time,'time',lambda:later/1_000_000_000)
    second=build_catalog(server,[],cache);assert second.state=='ready';assert second.lookup('Fixture')['size']==[8,9]
    assert second.fingerprint!=first.fingerprint
    third=build_catalog(server,[],cache);assert third.fingerprint==second.fingerprint and third.lookup('Fixture')['size']==[8,9]
