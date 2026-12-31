"""Exercise inventory socket matching in Node with synthetic DOM and item fixtures."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_socket_matching_preserves_order_identity_and_vacancies():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node not available")
    static = Path(__file__).resolve().parents[1] / "sgpanel" / "static" / "inventory-db.js"
    source = static.read_text(encoding="utf-8")
    start = source.index("function sockets(")
    end = source.index("\n  function positive(", start)
    check = r"""
const assert = require("node:assert/strict");
let calls = 0, maps = 0;
class Map extends globalThis.Map { constructor(...args){ super(...args); maps++; } }
const slotOf = o => {calls++; return o.at.slot?.toLowerCase() || "";};
const nameOf = o => o.id;
const el = (tag, cls, textContent) => ({tag,cls,textContent,children:[],attrs:{},
  append(...x){this.children.push(...x)},setAttribute(k,v){this.attrs[k]=v}});
const svg = (tag,attrs) => ({tag,attrs,children:[],append(...x){this.children.push(...x)}});
const button = (cls,label) => {const e=el("button",cls);e.setAttribute("aria-label",label);return e;};
const fold = (group,control,closed) => {group.hidden=closed;control.attrs["aria-expanded"]=String(!closed)};
const socket = (key,item,partial,parent) => ({key,id:item?.id??null,partial,parent:parent?.id??null});
const item = (id,slot) => ({id,at:{slot}});
function reference(keys,items,partial,parent){
  const remaining=new Set(items),rows=[],vacant=[];
  for(const key of keys){
    const found=items.find(obj=>(obj.at.slot?.toLowerCase()||"")===key.toLowerCase()&&remaining.has(obj));
    if(parent&&!found){vacant.push(key);continue;}
    remaining.delete(found);rows.push(socket(key,found,partial,parent));
  }
  for(const obj of remaining)rows.push(socket(obj.at.slot||"Sin ranura",obj,partial,parent));
  return {rows,vacant};
}
function compare(keys,items,partial,parent){
  calls=0; maps=0;
  const expected=reference(keys,items,partial,parent);
  const tree=sockets(keys,items,partial,parent);
  const visible=tree.children.filter(x=>Object.hasOwn(x,"key"));
  assert.deepEqual(visible,expected.rows);
  const group=tree.children.find(x=>x.cls==="vacancies");
  const toggle=tree.children.find(x=>x.cls==="show-vacant");
  assert.equal(Boolean(group),expected.vacant.length>0);
  assert.equal(Boolean(toggle),Boolean(group));
  assert.equal(tree.attrs.role,"group");
  if(group){
    assert.deepEqual(group.children,expected.vacant.map(k=>socket(k,null,partial,parent)));
    assert.equal(group.hidden,true);
    const n=expected.vacant.length;
    const label=n+" "+(n===1?"hueco":"huecos")+" "+(partial?"sin confirmar":n===1?"libre":"libres");
    const text=toggle.children.find(x=>x.tag==="span");
    assert.equal(text.textContent,"+"+label);
    assert.equal(toggle.attrs["aria-label"],"+"+label+" en "+parent.id);
    assert.equal(toggle.attrs["aria-expanded"],"false");
    toggle.onclick();assert.equal(group.hidden,false);
    assert.equal(text.textContent,label);
    assert.equal(toggle.attrs["aria-label"],label+" en "+parent.id);
    assert.equal(toggle.attrs["aria-expanded"],"true");
    toggle.onclick();assert.equal(group.hidden,true);
    assert.equal(text.textContent,"+"+label);
    assert.equal(toggle.attrs["aria-label"],"+"+label+" en "+parent.id);
    assert.equal(toggle.attrs["aria-expanded"],"false");
  }
  // Existing normalized slots need not be re-read for each configured key.
  assert.ok(calls <= new Set(items).size);
  if (!items.length || !keys.length) assert.equal(maps,0,"empty input must allocate no index");
}
const a=item("a","slotA"),b=item("b","SLOTA"),u=item("u",null);
compare(["slotA","SLOTA","slota","missing",""],[a,a,b,u,a],true,{id:"parent"});
compare(["B","b","a","A",""],[item("x","unknown"),item("y","B"),item("z",""),item("q","a")],false,null);
compare([],[a,b,a,u],true,{id:"parent"});
compare(["A","B"],[],false,null);
const dense=Array.from({length:48},(_,i)=>"Slot"+i);
compare(dense,dense.map((k,i)=>item("d"+i,k)),false,{id:"mod"});
let seed=4291;
const rand=n=>{seed=(Math.imul(seed,1664525)+1013904223)|0;return(seed>>>0)%n};
for(let n=0;n<1500;n++){
  const pool=Array.from({length:rand(60)},(_,i)=>item("id"+i,rand(12)===0?null:"slot"+rand(30)));
  const items=Array.from({length:rand(85)},()=>pool.length?pool[rand(pool.length)]:null).filter(Boolean);
  const keys=Array.from({length:rand(65)},()=>{const k=rand(35);return rand(2)?"Slot"+k:"slot"+k});
  compare(keys,items,!!rand(2),rand(2)?{id:"p"}:null);
}
"""
    subprocess.run(
        [node, "-"], input=source[start:end] + check, text=True, encoding="utf-8",
        capture_output=True, check=True, timeout=15,
    )