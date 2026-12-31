from pathlib import Path
import json,os,time
import pytest
from sgpanel.catalog import build_catalog,pbo,rap
from . import pbofake
from .test_catalog_cache import _config


def make_archive(tmp_path):
    server=tmp_path/'server';addons=server/'Addons';addons.mkdir(parents=True);p=addons/'generic.pbo';cache=tmp_path/'cache'
    old=pbofake.build_pbo([('config.bin',_config('Fixture',(2,3)))])
    new=pbofake.build_pbo([('config.bin',_config('Fixture',(8,9)))])
    assert len(old)==len(new) and old!=new
    return server,p,cache,old,new


def write_at(p,data,stamp):
    p.write_bytes(data);os.utime(p,ns=(stamp,stamp));s=p.stat();return s.st_size,s.st_mtime_ns


def instrument(monkeypatch):
    calls={'reads':0,'parse':0}
    read=pbo.Pbo.read;parse=rap.parse_config
    def tracked_read(self,member):
        calls['reads']+=1;return read(self,member)
    def tracked_parse(data):
        calls['parse']+=1;return parse(data)
    monkeypatch.setattr(pbo.Pbo,'read',tracked_read);monkeypatch.setattr(rap,'parse_config',tracked_parse)
    return calls


def test_legacy_index_is_revalidated_once_without_destroying_content_cache(tmp_path,monkeypatch):
    server,p,cache,old,new=make_archive(tmp_path)
    stamp=(time.time_ns()//1_000_000)*1_000_000-60_000_000_000
    sig=write_at(p,old,stamp);first=build_catalog(server,[],cache);assert first.state=='ready' and first.lookup('Fixture')['size']==[2,3]
    addon_before={x.name:x.read_bytes() for x in cache.glob('addon-*.json')};effective_before={x.name:x.read_bytes() for x in cache.glob('effective-*.json')};assert addon_before and effective_before
    path=cache/'index.json';legacy=json.loads(path.read_text(encoding='utf-8'));legacy['addons']={k:v[:3] for k,v in legacy['addons'].items()};path.write_text(json.dumps(legacy),encoding='utf-8')
    assert write_at(p,new,stamp)==sig
    calls=instrument(monkeypatch);second=build_catalog(server,[],cache);assert second.state=='ready' and second.lookup('Fixture')['size']==[8,9];assert calls['reads']>0 and calls['parse']==1
    assert all((cache/k).read_bytes()==v for k,v in {**addon_before,**effective_before}.items())
    calls.update(reads=0,parse=0);third=build_catalog(server,[],cache);assert third.fingerprint==second.fingerprint and third.lookup('Fixture')['size']==[8,9];assert calls=={'reads':0,'parse':0}


def test_recent_unchanged_promotion_reuses_parsed_and_then_is_zero_read(tmp_path,monkeypatch):
    server,p,cache,old,_=make_archive(tmp_path);stamp=(time.time_ns()//1_000_000)*1_000_000
    sig=write_at(p,old,stamp);monkeypatch.setattr(time,'time_ns',lambda:sig[1]+500_000_000)
    first=build_catalog(server,[],cache);assert first.state=='ready'
    calls=instrument(monkeypatch);later=sig[1]+60_000_000_000;monkeypatch.setattr(time,'time_ns',lambda:later);monkeypatch.setattr(time,'time',lambda:later/1_000_000_000)
    second=build_catalog(server,[],cache);assert second.state=='ready' and second.fingerprint==first.fingerprint;assert calls['reads']>0 and calls['parse']==0
    calls.update(reads=0,parse=0);third=build_catalog(server,[],cache);assert third.fingerprint==second.fingerprint and calls=={'reads':0,'parse':0}


def test_aged_file_remains_warm_without_member_reads(tmp_path,monkeypatch):
    server,p,cache,old,_=make_archive(tmp_path);stamp=(time.time_ns()//1_000_000)*1_000_000-60_000_000_000
    write_at(p,old,stamp);first=build_catalog(server,[],cache);assert first.state=='ready'
    calls=instrument(monkeypatch);second=build_catalog(server,[],cache);assert second.fingerprint==first.fingerprint and calls=={'reads':0,'parse':0}
