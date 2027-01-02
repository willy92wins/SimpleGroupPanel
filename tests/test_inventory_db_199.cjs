const fs=require("node:fs"),path=require("node:path"),test=require("node:test"),assert=require("node:assert/strict");
const source=fs.readFileSync(process.env.INVENTORY_DB_JS || path.join(__dirname,"../sgpanel/static/inventory-db.js"),"utf8");
const hide=source.slice(source.indexOf("    function hide()"),source.indexOf("    function positionTip()"));
const position=source.slice(source.indexOf("    function positionTip()"),source.indexOf("    function show(control)"));
const box=(left,top,right,bottom)=>({left,top,right,bottom,width:right-left,height:bottom-top});
function run({anchorRect,winRect=null,layout=box(300,20,1100,898),dialog=null,viewport=1400,mobile=false,connected=true}){
  const element=rect=>({getBoundingClientRect:()=>rect,querySelectorAll:()=>[]});
  const win=winRect?{...element(winRect),closest:s=>s==="dialog"&&dialog?element(dialog):null}:null;
  const anchor={isConnected:connected,getBoundingClientRect:()=>anchorRect,closest(selector){
    if(selector===".invdb-window")return win;
    if(selector===".invdb-contents"&&winRect)return element(box(winRect.left,winRect.top+30,winRect.right,winRect.bottom-20));
    if(selector===".invdb-grid"&&winRect)return element(box(winRect.left+10,winRect.top+35,winRect.left+80,winRect.top+90));
    return null;
  }};
  const tip={hidden:false,offsetWidth:160,offsetHeight:56,style:{setProperty(k,v){this[k]=v}}};
  const wrapper={querySelector:s=>element(layout),querySelectorAll:()=>[]};
  const f=new Function("anchor","tip","wrapper","innerWidth","innerHeight","mobile",hide+position+"\npositionTip();return {hidden:tip.hidden,left:tip.style.left,top:tip.style.top,limit:tip.style['--invdb-tip-limit']};");
  return f(anchor,tip,wrapper,viewport,1000,{matches:mobile});
}
test("desktop dragged left and right use viewport, not layout bounds",()=>{
  const a=run({anchorRect:box(18,366,58,406),winRect:box(8,320,258,480)});
  assert.equal(a.hidden,false);assert.equal(a.left,"98px");assert.equal(a.top,"488px");
  const b=run({anchorRect:box(1152,366,1192,406),winRect:box(1142,320,1392,480)});
  assert.equal(b.hidden,false);assert.equal(b.left,"1232px");assert.equal(b.top,"488px");
});
test("desktop dialog limits horizontal placement",()=>{
  const a=run({anchorRect:box(218,366,258,406),winRect:box(208,320,458,480),dialog:box(200,20,1160,980)});
  assert.equal(a.left,"298px");assert.equal(a.limit,"944px");
  const b=run({anchorRect:box(912,366,952,406),winRect:box(902,320,1152,480),dialog:box(200,20,1160,980)});
  assert.equal(b.left,"992px");
});
test("inline layout remains the horizontal limit",()=>{
  assert.deepEqual(run({anchorRect:box(310,330,350,360)}),{hidden:false,left:"358px",top:"317px",limit:"784px"});
});
test("mobile uses the floating window as canvas",()=>{
  const a=run({anchorRect:box(18,366,58,406),winRect:box(8,320,258,480),viewport:420,mobile:true});
  assert.equal(a.limit,"234px");assert.equal(a.left,"16px");assert.equal(a.hidden,false);
});
test("narrow viewport and disconnected anchor",()=>{
  const a=run({anchorRect:box(18,366,58,406),winRect:box(8,320,258,480),layout:box(0,20,641,898),viewport:641});
  assert.equal(a.left,"98px");assert.equal(a.limit,"625px");
  assert.equal(run({anchorRect:box(18,366,58,406),winRect:box(8,320,258,480),connected:false}).hidden,true);
});
