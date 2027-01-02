const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const test = require("node:test");
const src = fs.readFileSync(process.env.INVENTORY_DB_JS || path.join(__dirname, "../sgpanel/static/inventory-db.js"), "utf8");
const hide = src.slice(src.indexOf("    function hide()"), src.indexOf("    function positionTip()"));
const position = src.slice(src.indexOf("    function positionTip()"), src.indexOf("    function show(control)"));
const box = (left, top, right, bottom) => ({left, top, right, bottom, width: right-left, height: bottom-top});
const viewport = box(0,0,1000,800), bounds=box(100,300,300,450);
function run(rect, ancestors, connected=true) {
  const anchor = {isConnected:connected, getBoundingClientRect:()=>rect, closest(selector) {
    const classes = selector.split(",").map(x=>x.trim());
    const match = ancestors.find(([kind])=>classes.includes(kind));
    return match ? {getBoundingClientRect:()=>match[1],querySelectorAll:()=>[],closest:()=>null} : null;
  }};
  const tip={hidden:false,offsetWidth:150,offsetHeight:55,style:{setProperty(){}}};
  const wrapper={querySelector:()=>({getBoundingClientRect:()=>viewport}),querySelectorAll:()=>[]};
  const f=new Function("anchor","tip","wrapper","innerWidth","innerHeight","mobile",hide+position+"\npositionTip();return {hidden:tip.hidden,left:tip.style.left,top:tip.style.top};");
  return f(anchor,tip,wrapper,1000,800,{matches:false});
}
const area = kind => [[kind,bounds]];
const above=box(130,250,160,280), below=box(130,480,160,510), visible=box(130,330,160,360);
test("hands hide completely clipped anchors",()=> {
  for (const rect of [above,below,box(130,270,160,300),box(130,450,160,480)]) assert.equal(run(rect,area(".invdb-hands")).hidden,true);
});
test("hands retain partial/visible anchors and original placement",()=> {
  for(const rect of [visible,box(130,290,160,310),box(130,440,160,460)]) {
    const result=run(rect,area(".invdb-hands"));assert.equal(result.hidden,false);assert.deepEqual(result,run(rect,area(".invdb-packs")));
  }
});
test("hands and the original nearest clipping ancestor both apply",()=> {
  const board=box(100,100,300,750), panel=box(100,400,300,600);
  for (const ancestors of [
    [[".invdb-hands",bounds],[".invdb-board",board]],
    [[".invdb-board",board],[".invdb-hands",bounds]],
  ]) assert.equal(run(above,ancestors).hidden,true);
  for (const ancestors of [
    [[".invdb-hands",bounds],[".invdb-panel",panel]],
    [[".invdb-panel",panel],[".invdb-hands",bounds]],
  ]) {
    assert.equal(run(visible,ancestors).hidden,true);
    assert.equal(run(box(130,370,160,400),ancestors).hidden,true);
    assert.equal(run(box(130,450,160,470),ancestors).hidden,true);
    assert.equal(run(box(130,399,160,401),ancestors).hidden,false);
    assert.equal(run(box(130,449,160,451),ancestors).hidden,false);
    assert.equal(run(box(130,410,160,430),ancestors).hidden,false);
  }
  assert.equal(run(visible,[[".invdb-board",board],[".invdb-panel",panel]]).hidden,false);
  assert.equal(run(visible,[[".invdb-panel",panel],[".invdb-board",board]]).hidden,true);
});
test("disjoint or touch-only hands and original clipping areas never overlap",()=> {
  for(const panel of [box(100,500,300,600), box(100,450,300,600)]) {
    for(const ancestors of [
      [[".invdb-hands",bounds],[".invdb-panel",panel]],
      [[".invdb-panel",panel],[".invdb-hands",bounds]],
    ]) assert.equal(run(box(130,440,160,510),ancestors).hidden,true);
  }
  assert.equal(run(box(130,790,160,850),[[".invdb-hands",box(100,810,300,880)]]).hidden,true);
});
test("existing clipped ancestors unchanged",()=> {
  for(const kind of [".invdb-packs",".invdb-panel",".invdb-board"]){
    for(const rect of [above,below,box(130,270,160,300),box(130,450,160,480)]) assert.equal(run(rect,area(kind)).hidden,true);
    assert.deepEqual(run(visible,area(kind)),{hidden:false,left:"168px",top:"317.5px"});
  }
});
test("disconnected, zero-width and viewport boundaries",()=> {
  assert.equal(run(visible,area(".invdb-hands"),false).hidden,true);
  assert.equal(run(box(130,330,130,360),area(".invdb-hands")).hidden,true);
  assert.equal(run(box(130,-30,160,0),[]).hidden,true);
  assert.equal(run(box(130,800,160,830),[]).hidden,true);
  assert.equal(run(visible,[]).hidden,false);
});
test("window placement remains unchanged",()=> {
  const window=box(100,250,500,500);
  assert.deepEqual(run(visible,[[".invdb-hands",bounds],[".invdb-window",window]]),run(visible,[[".invdb-packs",bounds],[".invdb-window",window]]));
  assert.equal(run(visible,[[".invdb-window",window]]).hidden,false);
});
