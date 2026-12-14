"""A standalone, dependency-free viewer for the declared reconfiguration model."""
from __future__ import annotations

import json
from pathlib import Path

from .model import Instance, stable_loads, transition_level, transition_loads


def _loads(values):
    # Decimal strings preserve exact sums even beyond JavaScript's safe integers.
    return [[str(value) for value in row] for row in values]


def _path_data(instance, path):
    if path is None:
        return None
    if not isinstance(path, (list, tuple)) or not path:
        raise ValueError("path must be a nonempty sequence of placements")
    states = []
    for state in path:
        if not isinstance(state, (list, tuple)):
            raise ValueError("path placements must be sequences of host indices")
        # stable_loads validates vector length, integer indices and allowed hosts.
        stable_loads(instance, state)
        states.append(tuple(state))
    steps = []
    for index, (source, target) in enumerate(zip(states, states[1:])):
        changed = [i for i, (a, b) in enumerate(zip(source, target)) if a != b]
        required = transition_level(instance, source, target)
        try:
            peak = _loads(transition_loads(instance, source, target))
        except ValueError:
            peak = None
        steps.append({
            "index": index, "source": list(source), "target": list(target),
            "workload": changed[0] if len(changed) == 1 else None,
            "before": _loads(stable_loads(instance, source)), "overlap": peak,
            "after": _loads(stable_loads(instance, target)),
            "level": str(required) if required is not None else None,
        })
    return {"states": [list(state) for state in states], "steps": steps,
            "initial_loads": _loads(stable_loads(instance, states[0]))}


def _json_for_script(value):
    """JSON text safe inside a script element, including hostile labels."""
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e"))


def write_viewer(instance: Instance, analysis: dict, output_path,
                 path=None, verification=None) -> Path:
    """Write one self-contained HTML file; no network or browser is required.

    All user labels are embedded as escaped JSON and rendered with textContent
    or canvas text. Supplied verification metadata is displayed as metadata;
    opening this viewer does not independently verify a certificate.
    """
    if not isinstance(analysis, dict) or analysis.get("instance_sha256") != instance.fingerprint():
        raise ValueError("analysis fingerprint must match the displayed instance")
    if verification is not None and hasattr(verification, "to_dict"):
        verification = verification.to_dict()
    if verification is not None and not isinstance(verification, dict):
        raise ValueError("verification must be a dictionary or expose to_dict()")
    payload = {
        "instance": instance.to_dict(), "analysis": analysis,
        "path": _path_data(instance, path), "verification": verification,
        "state_requirements": {
            str(row["id"]): row["birth"] for row in analysis["states"]
        },
    }
    rendered = _HTML.replace("__REXA_PAYLOAD__", _json_for_script(payload))
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(rendered, encoding="utf-8")
    return destination


_HTML = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<title>Rexa | Capacity + reconfiguration</title>
<style>
:root{--paper:#f4f3ee;--panel:#fffefa;--ink:#24302d;--muted:#68736e;--line:#dadfd7;--accent:#087b6d;--blue:#235ca2;--orange:#b6531e;--red:#a12d31}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.5 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}main{max-width:1440px;margin:auto;padding:28px}h1{font-size:28px;line-height:1.15;margin:7px 0 12px;overflow-wrap:anywhere}h2{font-size:17px;margin:0 0 12px}p{margin:6px 0 12px}.eyebrow{font-size:12px;letter-spacing:.1em;text-transform:uppercase;color:var(--accent);font-weight:700}.muted,small{color:var(--muted)}.intro{max-width:900px}.status{padding:10px 14px;border:1px solid var(--line);border-left:4px solid var(--accent);background:var(--panel);margin:18px 0}.status.partial{border-left-color:var(--orange)}.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px;min-width:0}.controls{display:flex;flex-wrap:wrap;gap:14px;align-items:center}.headroom{flex:1;min-width:230px}.value{font-size:24px;font-weight:650;font-variant-numeric:tabular-nums}input[type=range]{width:100%;accent-color:var(--accent);cursor:pointer}select,button{font:inherit;padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:white;color:var(--ink);max-width:100%}button{cursor:pointer}button[aria-pressed=true]{background:var(--accent);color:white;border-color:var(--accent)}button:disabled{cursor:default;opacity:.5}select:focus,button:focus,input:focus{outline:2px solid var(--blue);outline-offset:2px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:14px 0}.stat{border:1px solid var(--line);background:var(--panel);border-radius:8px;padding:12px}.stat strong{font-size:25px;display:block;font-variant-numeric:tabular-nums}.stat span{font-size:12px;color:var(--muted)}.grid{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(340px,1fr);gap:16px}.graph-wrap{height:410px;position:relative}canvas{display:block;width:100%;height:100%}#graph{cursor:crosshair;border-radius:6px;background:#f8f9f5}.legend{display:flex;gap:16px;flex-wrap:wrap;font-size:12px;margin-top:10px}.dot{width:10px;height:10px;display:inline-block;border-radius:50%;margin-right:4px}.start{background:var(--blue)}.goal{background:var(--orange)}.inactive{background:#cbd0cb}.chart-wrap{height:130px;margin:10px 0 2px}#curve{cursor:pointer}.divider{border-top:1px solid var(--line);padding-top:14px;margin-top:14px}.resource{margin:12px 0}.resource-head{display:flex;justify-content:space-between;gap:12px;font-size:13px;overflow-wrap:anywhere}.meter{height:8px;margin-top:4px;border-radius:5px;background:#e6eae3;overflow:hidden}.fill{height:100%;background:var(--accent)}.over .fill{background:var(--red)}.over .resource-head{color:var(--red)}.host-label{margin:16px 0 2px;font-size:14px;font-weight:650;overflow-wrap:anywhere}.path-box{border:1px solid var(--line);padding:12px;border-radius:8px;margin-bottom:14px}.phase-buttons{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}.load-grid{max-height:480px;overflow:auto;padding-right:4px}table{width:100%;border-collapse:collapse;font-size:12px}td,th{text-align:left;border-bottom:1px solid var(--line);padding:7px 5px;vertical-align:top;overflow-wrap:anywhere}th{font-weight:650}.placement-table{max-height:220px;overflow:auto}details{margin-top:18px}summary{cursor:pointer;font-weight:600}pre{white-space:pre-wrap;word-break:break-word;font-size:12px}.bar-row{display:grid;grid-template-columns:135px 1fr;gap:10px;align-items:center;font-size:12px;margin:7px 0}.bar-track{height:8px;background:#edf0e9;position:relative;border-radius:3px}.bar-mark{position:absolute;height:8px;background:var(--accent);border-radius:3px}.notice{font-size:13px;padding:8px 0;color:var(--muted)}footer{font-size:12px;color:var(--muted);margin-top:24px}.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}[hidden]{display:none!important}@media(max-width:900px){main{padding:16px}.grid{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}.graph-wrap{height:350px}h1{font-size:24px}}
</style>
</head>
<body><main>
<header class="intro"><div class="eyebrow">Rexa / Capacity + reconfiguration</div><h1 id="name"></h1>
<p>Each vertex is a complete workload placement. Each edge is one serial copy-and-cutover move. Explore when placements and transfers become feasible as declared capacity headroom increases.</p></header>
<div id="status" class="status" role="status"></div>
<section class="panel" aria-labelledby="capacity-title"><h2 id="capacity-title">Capacity filtration</h2>
<div class="controls"><div class="headroom"><label for="level">Headroom level <span class="value" id="level-value"></span></label><input id="level" type="range" min="0" max="0" value="0" step="1"><small>Capacity = base + level × declared headroom. The slider selects exact activation events.</small></div><div><p id="threshold"></p><small id="level-index"></small></div></div>
</section>
<div class="stats" aria-live="polite"><div class="stat"><strong id="v-count"></strong><span>active placements</span></div><div class="stat"><strong id="e-count"></strong><span>active moves</span></div><div class="stat"><strong id="c-count"></strong><span>connected components</span></div><div class="stat"><strong id="connected"></strong><span>start / goal in the same component</span></div></div>
<div class="grid">
<section class="panel" aria-labelledby="graph-title"><h2 id="graph-title">Placement graph</h2>
<div class="controls"><label>Component <select id="component"><option value="all">All active components</option></select></label><label><input type="checkbox" id="inactive"> Show inactive placements</label></div>
<div class="graph-wrap"><canvas id="graph" role="img" aria-label="Placement graph. Use the placement selector below to inspect the same data without the canvas."></canvas></div>
<div class="legend"><span><i class="dot start"></i>Start outline</span><span><i class="dot goal"></i>Goal outline</span><span><i class="dot inactive"></i>Inactive</span><span>Fill colour identifies a component.</span></div>
<p id="graph-note" class="notice"></p>
<div class="divider"><h2>Component count across events</h2><div class="chart-wrap"><canvas id="curve" role="img" aria-label="Component count by capacity event. Click to choose an event."></canvas></div><small>Events are equally spaced here. New placements can increase the component count; merges decrease it.</small></div>
<details><summary>H0 component intervals</summary><p class="notice">Intervals are [birth, death). Simultaneous births and merges have zero length and are retained in the JSON merge records.</p><div id="bars"></div></details>
</section>
<section class="panel" aria-labelledby="loads-title"><h2 id="loads-title">Placement + transfer loads</h2>
<div id="path-box" class="path-box" hidden><strong id="step-label"></strong><input id="step" type="range" min="0" max="0" value="0" step="1" aria-label="Migration step"><div class="phase-buttons"><button data-phase="before" aria-pressed="false">Before</button><button data-phase="overlap" aria-pressed="true">Copy overlap</button><button data-phase="after" aria-pressed="false">After cutover</button></div><p id="path-status" class="notice"></p><button id="inspect-mode">Inspect a graph placement</button></div>
<label for="placement">Inspect placement</label> <select id="placement"></select>
<p id="placement-note" class="notice"></p><div class="placement-table"><table><thead><tr><th>Bundle</th><th>Reservation location</th></tr></thead><tbody id="assignment"></tbody></table></div>
<p id="load-note" class="notice"></p><div id="loads" class="load-grid"></div>
</section>
</div>
<details class="panel"><summary>Analysis scope + supplied checker report</summary><pre id="scope"></pre></details>
<footer>This page displays the declared serial-migration model and supplied analysis data. It does not independently verify certificates, establish physical-system safety or compute higher-dimensional topology. All code and data are embedded in this file; no network requests are made.</footer>
</main>
<script id="rexa-data" type="application/json">__REXA_PAYLOAD__</script>
<script>
"use strict";
(() => {
const data = JSON.parse(document.getElementById("rexa-data").textContent);
const I=data.instance,A=data.analysis,P=data.path,$=id=>document.getElementById(id);
const levels=A.levels,levelIndex=new Map(levels.map((x,i)=>[x,i]));
const states=A.states,byId=new Map(states.map(s=>[s.id,s]));
const byPlacement=new Map(states.map(s=>[s.state.join(","),s.id]));
const birthIndex=new Map(states.map(s=>[s.id,levelIndex.get(s.birth)]));
const edgeIndex=A.edges.map(e=>({...e,index:levelIndex.get(e.level)}));
let current=0,selected=A.endpoints.start_id??(states[0]?.id??null),selectedComponent="all";
let phase="overlap",step=0,pathMode=Boolean(P),componentOf=new Map(),groups=new Map(),activeEdges=[],positions=[];
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const option=(value,text)=>{const n=el("option",text);n.value=String(value);return n;};
const colour=id=>`hsl(${(id*137.508+160)%360} 51% 42%)`;
const asFraction=text=>{const p=String(text).split("/");return [BigInt(p[0]),p.length===2?BigInt(p[1]):1n];};
const gcd=(a,b)=>{while(b){const c=a%b;a=b;b=c;}return a;};
const fractionText=(n,d)=>{const g=gcd(n,d);n/=g;d/=g;return d===1n?String(n):`${n}/${d}`;};
const capacity=(base,headroom)=>{const [n,d]=asFraction(levels[current]);return [BigInt(base)*d+BigInt(headroom)*n,d];};
function stable(state){const rows=I.hosts.map(()=>I.resources.map(()=>0n));state.forEach((host,w)=>I.workloads[w].demand.forEach((v,r)=>{rows[host][r]+=BigInt(v);}));return rows;}
function rebuildComponents(){
 const parent=new Map();states.forEach(s=>{if(birthIndex.get(s.id)<=current)parent.set(s.id,s.id);});
 const find=id=>{let r=id;while(parent.get(r)!==r)r=parent.get(r);while(id!==r){const next=parent.get(id);parent.set(id,r);id=next;}return r;};
 activeEdges=edgeIndex.filter(e=>e.index<=current&&parent.has(e.source)&&parent.has(e.target));
 activeEdges.forEach(e=>{let a=find(e.source),b=find(e.target);if(a===b)return;if(birthIndex.get(a)>birthIndex.get(b)||(birthIndex.get(a)===birthIndex.get(b)&&a>b))[a,b]=[b,a];parent.set(b,a);});
 componentOf=new Map();groups=new Map();parent.forEach((_,id)=>{const root=find(id);componentOf.set(id,root);if(!groups.has(root))groups.set(root,[]);groups.get(root).push(id);});
 const select=$("component");select.replaceChildren(option("all","All active components"));
 [...groups.entries()].sort((a,b)=>b[1].length-a[1].length||a[0]-b[0]).forEach(([id,members])=>select.append(option(id,`C${id} / ${members.length} placements`)));
 if(selectedComponent!=="all"&&!groups.has(Number(selectedComponent)))selectedComponent="all";
 select.value=selectedComponent;
}
function canvasContext(canvas){const rect=canvas.getBoundingClientRect(),dpr=Math.min(window.devicePixelRatio||1,2);canvas.width=Math.max(1,Math.round(rect.width*dpr));canvas.height=Math.max(1,Math.round(rect.height*dpr));const ctx=canvas.getContext("2d");ctx.setTransform(dpr,0,0,dpr,0,0);return [ctx,rect.width,rect.height];}
function drawGraph(){
 const [ctx,w,h]=canvasContext($("graph"));ctx.clearRect(0,0,w,h);positions=[];
 const inactive=$("inactive").checked;
 const visible=states.filter(s=>(componentOf.has(s.id)||inactive)&&(selectedComponent==="all"||componentOf.get(s.id)===Number(selectedComponent)));
 const visibleIds=new Set(visible.map(s=>s.id)),pos=new Map();
 visible.forEach((s,i)=>{const a=i*2.399963229728653,r=Math.sqrt((i+.5)/Math.max(1,visible.length));const p={id:s.id,x:w/2+Math.cos(a)*r*Math.max(0,w/2-26),y:h/2+Math.sin(a)*r*Math.max(0,h/2-26)};positions.push(p);pos.set(s.id,p);});
 const eligible=activeEdges.filter(e=>visibleIds.has(e.source)&&visibleIds.has(e.target));
 const stride=Math.max(1,Math.ceil(eligible.length/12000));
 ctx.lineWidth=.7;ctx.strokeStyle="rgba(65,84,74,.16)";ctx.beginPath();eligible.forEach((e,i)=>{if(i%stride)return;const a=pos.get(e.source),b=pos.get(e.target);ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);});ctx.stroke();
 if(pathMode&&P.steps.length){const move=P.steps[step],a=pos.get(byPlacement.get(move.source.join(","))),b=pos.get(byPlacement.get(move.target.join(",")));if(a&&b){ctx.strokeStyle="#202c29";ctx.lineWidth=2.5;ctx.setLineDash([5,4]);ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();ctx.setLineDash([]);}}
 const size=visible.length>500?2.4:visible.length>100?3.5:5;
 visible.forEach(s=>{const p=pos.get(s.id),active=componentOf.has(s.id);ctx.fillStyle=active?colour(componentOf.get(s.id)):"#cbd0cb";ctx.beginPath();ctx.arc(p.x,p.y,size,0,2*Math.PI);ctx.fill();if(s.id===A.endpoints.start_id||s.id===A.endpoints.goal_id){ctx.strokeStyle=s.id===A.endpoints.start_id?"#235ca2":"#b6531e";ctx.lineWidth=2;ctx.beginPath();ctx.arc(p.x,p.y,size+3,0,2*Math.PI);ctx.stroke();}if(s.id===selected){ctx.strokeStyle="#111b16";ctx.lineWidth=1.5;ctx.beginPath();ctx.arc(p.x,p.y,size+6,0,2*Math.PI);ctx.stroke();ctx.fillStyle="#24302d";ctx.font="12px system-ui";ctx.fillText(`S${s.id}`,p.x+10,p.y-7);}});
 $("graph-note").textContent=visible.length===0?"No retained placements are visible at this event.":`${visible.length} placements displayed. ${stride>1?`Drawing every ${stride}th edge for readability; counts and components use all ${eligible.length} visible edges.`:"Click a vertex or use the placement selector to inspect its resource load."}`;
}
function drawCurve(){
 const [ctx,w,h]=canvasContext($("curve"));ctx.clearRect(0,0,w,h);const left=28,right=Math.max(left+1,w-12),top=12,bottom=h-22,max=A.curve.reduce((m,r)=>Math.max(m,r.components),1);
 const x=i=>left+(right-left)*i/Math.max(1,A.curve.length-1),y=v=>bottom-(bottom-top)*v/max;
 ctx.strokeStyle="#d9dfd5";ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(left,top);ctx.lineTo(left,bottom);ctx.lineTo(right,bottom);ctx.stroke();ctx.fillStyle="#68736e";ctx.font="11px system-ui";ctx.fillText(String(max),1,top+4);ctx.fillText("0",10,bottom+3);ctx.fillText("capacity events",left,bottom+17);
 ctx.strokeStyle="#087b6d";ctx.lineWidth=2;ctx.beginPath();A.curve.forEach((r,i)=>{if(!i)ctx.moveTo(x(i),y(r.components));else{ctx.lineTo(x(i),y(A.curve[i-1].components));ctx.lineTo(x(i),y(r.components));}});ctx.stroke();
 ctx.strokeStyle="#b6531e";ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(x(current),top);ctx.lineTo(x(current),bottom);ctx.stroke();
}
function frame(){
 if(pathMode&&P){if(P.steps.length){const move=P.steps[step];return {state:phase==="after"?move.target:move.source,loads:move[phase],move,peak:phase==="overlap"};}return {state:P.states[0],loads:P.initial_loads,move:null,peak:false};}
 const row=byId.get(selected);return row?{state:row.state,loads:stable(row.state),move:null,peak:false}:null;
}
function resourceRow(label,value,base,headroom){
 const [n,d]=capacity(base,headroom),v=BigInt(value),over=v*d>n,row=el("div",undefined,"resource"+(over?" over":"")),heading=el("div",undefined,"resource-head");
 heading.append(el("span",label),el("span",`${v} / ${fractionText(n,d)}${over?"  over capacity":""}`));row.append(heading);const meter=el("div",undefined,"meter"),fill=el("div",undefined,"fill");
 const ratio=n===0n?(v===0n?0:100):Math.min(100,Math.max(0,Number((v*d*10000n)/n)/100));fill.style.width=`${ratio}%`;meter.append(fill);row.append(meter);return row;
}
function renderLoads(){
 const f=frame(),assign=$("assignment"),loads=$("loads");assign.replaceChildren();loads.replaceChildren();if(!f){$("placement-note").textContent="No finite-activation placement was retained.";$("load-note").textContent="";return;}
 const id=byPlacement.get(f.state.join(","));selected=id??null;$("placement").value=id===undefined?"":String(id);
 const birth=id===undefined?null:byId.get(id).birth;$("placement-note").textContent=`${id===undefined?"Supplied placement outside the retained graph":`S${id} / activates at level ${birth}`}${pathMode?` / ${f.peak?"copy overlap":phase==="after"?"after cutover":"stable placement"}`:" / stable placement"}`;
 I.workloads.forEach((work,i)=>{const row=el("tr");let location=I.hosts[f.state[i]].id;if(f.peak&&f.move&&i===f.move.workload)location=`${I.hosts[f.move.source[i]].id} + ${I.hosts[f.move.target[i]].id} (two reservations)`;row.append(el("td",work.id),el("td",location));assign.append(row);});
 if(f.loads===null){$("load-note").textContent="This supplied step is not a single move along an allowed link. No transfer loads are displayed.";return;}
 const values=f.loads.map(row=>row.map(v=>BigInt(v)));$("load-note").textContent=f.peak?"Copy overlap reserves demand + copy overhead at both source and destination. Red rows exceed the selected capacity; green rows only describe resource fit.":"Stable placement demand / capacity at the selected headroom level.";
 I.hosts.forEach((host,h)=>{loads.append(el("div",host.id,"host-label"));I.resources.forEach((resource,r)=>loads.append(resourceRow(resource,values[h][r],host.capacity[r],host.headroom[r])));});
 if(I.pools.length){loads.append(el("h2","Shared pools","divider"));I.pools.forEach(pool=>{loads.append(el("div",pool.id,"host-label"));const hostIds=new Set(pool.hosts);I.resources.forEach((resource,r)=>{const sum=I.hosts.reduce((acc,host,h)=>acc+(hostIds.has(host.id)?values[h][r]:0n),0n);loads.append(resourceRow(resource,sum,pool.capacity[r],pool.headroom[r]));});});}
}
function updatePath(){
 if(!P)return;const report=data.verification,reportText=report?`Attached checker report: ${report.valid===true?"valid":report.valid===false?"rejected":"unspecified"}. `:"No checker report is attached. ";
 if(!P.steps.length){$("step-label").textContent="Single supplied placement";$("path-status").textContent=reportText;return;}
 const move=P.steps[step],work=move.workload===null?null:I.workloads[move.workload];$("step-label").textContent=`Move ${step+1} / ${P.steps.length}${work?` / ${work.id}: ${I.hosts[move.source[move.workload]].id} → ${I.hosts[move.target[move.workload]].id}`:" / invalid single-bundle transition"}`;
 $("path-status").textContent=reportText+(move.level===null?"This transition has no finite activation in the declared model.":`Transfer activates at level ${move.level}.`)+(pathMode?"":" Inspecting a graph placement; select a phase to return to the path.");
}
function drawBars(){const root=$("bars");A.bars.slice(0,100).forEach(bar=>{const row=el("div",undefined,"bar-row"),last=bar.death===null?(A.status==="complete"?"∞":"open"):bar.death;row.append(el("span",`S${bar.id}: [${bar.birth}, ${last})`));const track=el("div",undefined,"bar-track"),mark=el("div",undefined,"bar-mark"),start=levelIndex.get(bar.birth),end=bar.death===null?levels.length:levelIndex.get(bar.death);mark.style.left=`${100*start/Math.max(1,levels.length)}%`;mark.style.width=`${100*(end-start)/Math.max(1,levels.length)}%`;track.append(mark);row.append(track);root.append(row);});if(A.bars.length>100)root.append(el("p",`Showing 100 of ${A.bars.length} intervals. All intervals remain embedded in the analysis JSON.`));if(A.status!=="complete")root.append(el("p","These intervals belong only to the observed subgraph. Open intervals can merge when missing data is added.","notice"));}
function render(){
 $("level-value").textContent=levels[current];$("level-index").textContent=`Event ${current+1} / ${levels.length}`;const point=A.curve[current];$("v-count").textContent=point.vertices;$("e-count").textContent=point.edges;$("c-count").textContent=point.components;$("connected").textContent=point.start_goal_connected?"Yes":A.status==="complete"?"No":"Not observed";
 rebuildComponents();updatePath();renderLoads();drawGraph();drawCurve();
}
$("name").textContent=I.name;$("level").max=String(Math.max(0,levels.length-1));$("level").disabled=levels.length<=1;
$("status").classList.toggle("partial",A.status!=="complete");$("status").textContent=A.status==="complete"?`Complete enumeration / ${A.counts.states} finite placements, ${A.counts.edges} finite transfers. All curves describe the declared graph.`:`Partial enumeration / ${A.reason} A disconnected observed graph does not prove global unreachability.`;
$("threshold").textContent=A.status==="complete"?(A.critical_level===null?"No connection in the declared headroom family.":`Exact start / goal connection threshold: ${A.critical_level}`):(A.observed_connection_level===null?"Connection threshold unresolved.":`Observed connection upper bound: ${A.observed_connection_level}; exact threshold unresolved.`);
states.forEach(s=>$("placement").append(option(s.id,`S${s.id} / birth ${s.birth}${s.id===A.endpoints.start_id?" / start":""}${s.id===A.endpoints.goal_id?" / goal":""}`)));$("placement").disabled=states.length===0;
$("scope").textContent=JSON.stringify({counts:A.counts,limits:A.limits,scope:A.scope,verification:data.verification},null,2);
$("level").addEventListener("input",()=>{current=Number($("level").value);render();});$("component").addEventListener("change",()=>{selectedComponent=$("component").value;drawGraph();});$("inactive").addEventListener("change",drawGraph);
$("placement").addEventListener("change",()=>{selected=Number($("placement").value);pathMode=false;updatePath();renderLoads();drawGraph();});
$("graph").addEventListener("click",event=>{const rect=$("graph").getBoundingClientRect(),x=event.clientX-rect.left,y=event.clientY-rect.top;let hit=null,best=144;positions.forEach(p=>{const d=(p.x-x)**2+(p.y-y)**2;if(d<best){best=d;hit=p.id;}});if(hit!==null){selected=hit;pathMode=false;updatePath();renderLoads();drawGraph();}});
$("curve").addEventListener("click",event=>{const rect=$("curve").getBoundingClientRect();current=Math.max(0,Math.min(levels.length-1,Math.round((event.clientX-rect.left-28)/Math.max(1,rect.width-40)*(levels.length-1))));$("level").value=String(current);render();});
if(P){$("path-box").hidden=false;$("step").max=String(Math.max(0,P.steps.length-1));$("step").disabled=P.steps.length<=1;$("step").addEventListener("input",()=>{step=Number($("step").value);pathMode=true;render();});document.querySelectorAll("[data-phase]").forEach(button=>{button.disabled=P.steps.length===0;button.addEventListener("click",()=>{phase=button.dataset.phase;pathMode=true;document.querySelectorAll("[data-phase]").forEach(b=>b.setAttribute("aria-pressed",String(b===button)));render();});});$("inspect-mode").addEventListener("click",()=>{pathMode=false;updatePath();renderLoads();drawGraph();});}
drawBars();render();if(typeof ResizeObserver!=="undefined"){new ResizeObserver(()=>{drawGraph();drawCurve();}).observe(document.querySelector(".grid"));}else window.addEventListener("resize",()=>{drawGraph();drawCurve();});
})();
</script>
</body></html>
'''
