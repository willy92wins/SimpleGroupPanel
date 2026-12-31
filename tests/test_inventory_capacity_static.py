"""Exercise inventory capacity in Node without starting the browser or a server."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_capacity_matches_cell_union():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node not available")
    static = Path(__file__).resolve().parents[1] / "sgpanel" / "static" / "inventory-db.js"
    source = static.read_text(encoding="utf-8")
    start = source.index("function capacity(")
    end = source.index("\n  function contents(", start)
    check = r"""
const assert = require("node:assert/strict");
const cell = (x, y, w, h) => ({
  at: { col: x, row: y }, ...(w === undefined ? {} : {span: [w, h]}),
});
const grid = {w: 6, h: 5};
assert.equal(capacity(grid, []), "(0/30)");
assert.equal(capacity(grid, [cell(0,0,3,2),cell(1,2,2,1),cell(2,1,2,2),cell(5,4)]), "(\u226511/30)");
let seed = 233023;
const rand = n => {seed = (Math.imul(seed,1664525)+1013904223)|0; return (seed>>>8)%n;};
for (let i=0; i<500; i++) {
  const g={w:1+rand(16),h:1+rand(16)};
  const cargo = Array.from({length:rand(45)}, () => {
    const x=rand(g.w), y=rand(g.h);
    return rand(6) ? cell(x,y,1+rand(g.w-x),1+rand(g.h-y)) : cell(x,y);
  });
  const cells=new Set();
  for (const {at,span} of cargo) {
    const [w,h]=span||[1,1];
    for(let y=at.row;y<at.row+h;y++) for(let x=at.col;x<at.col+w;x++) cells.add(y*g.w+x);
  }
  const marker = cargo.some(item => !item.span) ? "\u2265" : "";
  assert.equal(capacity(g,cargo), "("+marker+cells.size+"/"+g.w*g.h+")");
}

// Keep historical IEEE-754 accumulation order when grid area is not a safe integer.
const W=2**27,H=2**26;
const huge={w:W+224,h:H+448};
const hugeCargo=[cell(0,448,W,H),...Array.from({length:224},(_,i)=>cell(W+i,2*i,1,1))];
assert.equal(capacity(huge,hugeCargo),"(9007199254741216/9007274416769024)");

// Invalid direct-call inputs still use the historical band calculation.
const fallbackCargo=()=>Array.from({length:500},(_,i)=>cell(i%50,3*i,1,1));
const fallbackGrid={w:60,h:1800};
assert.equal(capacity(fallbackGrid,[...fallbackCargo(),cell(0.5,2.25,2.5,0.5)]),"(501.25/108000)");
assert.equal(capacity(fallbackGrid,[...fallbackCargo(),cell(-2,5,4,1)]),"(502/108000)");
assert.equal(capacity(fallbackGrid,[...fallbackCargo(),cell(58,5,5,2)]),"(510/108000)");
assert.equal(capacity(fallbackGrid,[...fallbackCargo(),cell(6,5,0,2)]),"(500/108000)");
assert.equal(capacity({w:60.5,h:1800},fallbackCargo()),"(500/108900)");
assert.equal(capacity({w:2**40,h:4096},fallbackCargo()),"(500/4503599627370496)");

// Exercise sparse large mod grids and heavily overlapping/touching footprints.
// Oracle counts individual cells; production must not allocate a huge grid.
function oracle(g,cargo) {
  const cells=new Set();
  for(const {at,span} of cargo){
    const [w,h]=span||[1,1];
    for(let y=at.row;y<at.row+h;y++) for(let x=at.col;x<at.col+w;x++) cells.add(y*g.w+x);
  }
  return "("+(cargo.some(item=>!item.span)?"\u2265":"")+cells.size+"/"+g.w*g.h+")";
}
function largeCheck(g,cargo) {
  cargo.forEach(item=>{Object.freeze(item.at); if(item.span)Object.freeze(item.span);Object.freeze(item);});
  Object.freeze(cargo);Object.freeze(g);
  assert.equal(capacity(g,cargo),oracle(g,cargo));
}
largeCheck({w:60,h:1800},Array.from({length:500},(_,i)=>i%17===0?cell(i%60,i*3):cell(i%60,i*3,1,1)));
largeCheck({w:40,h:1200},Array.from({length:500},(_,i)=>cell(i%35,i*2,3,2)));
for(let i=0;i<80;i++){
  const g={w:40+rand(40),h:800+rand(400)};
  const cargo=Array.from({length:200+rand(300)},()=>{
    const x=rand(g.w),y=rand(g.h);
    return rand(8)?cell(x,y,Math.min(5,g.w-x),Math.min(5,g.h-y)):cell(x,y);
  });
  largeCheck(g,cargo);
}

"""
    subprocess.run(
        [node, "-"], input="'use strict';\n" + source[start:end] + check, text=True, encoding="utf-8",
        capture_output=True, check=True, timeout=15,
    )
