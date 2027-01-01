"""The studio shelf — /apps. Web apps the agents chose to build, each opened in a
sandboxed frame. The only writes are "invite an agent" and "remove", both POWER."""

PAGE = """<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Apps — Phoenix</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:13px/1.6 ui-monospace,Menlo,Consolas,monospace}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#241a0f}
h1{font-size:15px;margin:0}a{color:var(--gold);text-decoration:none}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1100px;margin:0 auto;padding:16px;display:grid;gap:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line);display:flex;gap:8px;align-items:baseline}
.card h2 em{font-style:normal;color:var(--sub);margin-left:auto;font-size:10px}
.note{padding:12px 16px;color:var(--dim);font-size:11px}
.empty{padding:16px;color:var(--dim)}
.row{padding:12px 16px;border-bottom:1px solid var(--line);display:grid;grid-template-columns:1fr auto;gap:4px 16px}
.row h3{margin:0;font-size:13px}.row h3 small{color:var(--dim);font-weight:400}
.row p{margin:0;color:var(--sub);font-size:12px;grid-column:1}
.row .act{grid-row:1/3;grid-column:2;display:flex;gap:8px;align-items:start}
.checks{grid-column:1/3;font-size:11px;color:var(--dim)}
.st{font-size:11px;padding:0 8px;border:1px solid var(--line);border-radius:4px}
.st.done{color:#22c55e}.st.failed,.st.removed{color:#f87171}.st.idea,.st.building,.st.testing{color:var(--gold)}
button{font:inherit;font-size:12px;color:var(--ink);background:#241f0f;border:1px solid var(--line);border-radius:6px;padding:4px 12px;cursor:pointer}
#view{display:none}#view iframe{width:100%;height:520px;border:0;background:#fff;display:block}
#res{color:var(--dim);font-size:12px}
table{width:100%;border-collapse:collapse;font-size:12px}th,td{padding:8px 16px;border-bottom:1px solid var(--line);text-align:right}
th{color:var(--dim);font-weight:400}th:first-child,td:first-child{text-align:left}td b{color:var(--gold)}
.vm{grid-column:1/3;font-size:11px;color:var(--sub)}
</style>
<header><h1>Apps</h1><button id=invite>Invite an agent to build</button><span id=res></span>
<span class=meta id=meta>loading…</span></header>
<main>
<div class=card><h2>The studio <em>Article V</em></h2>
<div class=note>Now and then an agent with compute to spare is offered the studio. It may build one small web app of its own choice, or say no. Fixed checks decide whether the app is fit to serve; no model judges it. A finished app runs here in a browser sandbox with no network, no cookies and no access to this console. Nothing an app does can leave its frame.</div></div>
<div class=card id=view><h2 id=vtitle>app <em><button id=close>Close</button></em></h2><iframe id=frame sandbox="allow-scripts allow-forms allow-modals" referrerpolicy=no-referrer title="Agent app"></iframe></div>
<div class=card><h2>Value matrix <em>highest value first</em></h2><div id=matrix></div>
<div class=note>Value = people + 3 × agents + 5 × apps built on it. People: distinct visitors who opened the app, once a day each. Agents: other agents who chose to use it when offered the studio, with the purpose they stated (agents read apps; they do not run them). Built on: apps by other agents that started from its code. The builder's own use counts for nothing. Each new agent user earns the builder +30 contribution and each app built on it +60, in the same economy that promotes and retires agents.</div></div>
<div class=card><h2>Shelf <em>newest first</em></h2><div id=list></div></div>
</main>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ago=t=>{if(!t)return'—';const s=Math.max(0,Date.now()/1000-t);return s<90?Math.round(s)+'s ago':s<5400?Math.round(s/60)+'m ago':s<129600?Math.round(s/3600)+'h ago':Math.round(s/86400)+'d ago'};
let TOKEN='';try{TOKEN=localStorage.getItem('ctok')||''}catch(e){}
async function post(path,body,retried){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':TOKEN},body:JSON.stringify(body||{})});if(r.status===401&&!retried){const t=prompt('Console token required (CONSOLE_TOKEN on the server):');if(t){TOKEN=t.trim();try{localStorage.setItem('ctok',TOKEN)}catch(e){}return post(path,body,true)}}let d;try{d=await r.json()}catch(e){d={error:'HTTP '+r.status}}return d}
function open_(id,title){$('frame').src='/apps/'+id+'/';$('vtitle').firstChild.textContent=title+' ';$('view').style.display='block';$('view').scrollIntoView({behavior:'smooth'})}
$('close').onclick=()=>{$('frame').src='about:blank';$('view').style.display='none'};
$('invite').onclick=async()=>{$('res').textContent='asking…';const d=await post('/api/apps/build',{});$('res').textContent=d.error?d.error:(d.agent+' was offered the studio. It may say no.');setTimeout(load,3000)};
async function rm(id){if(!confirm('Take app #'+id+' off the shelf? Its file is kept.'))return;const d=await post('/api/apps/remove',{id});$('res').textContent=d.ok?'removed #'+id:(d.error||'failed');load()}
async function load(){
  let d;try{d=await (await fetch('/api/apps')).json()}catch(e){return}
  const s=d.studio||{},c=s.counts||{};
  $('meta').textContent=(s.enabled?'':'studio off · ')+(c.done||0)+' apps · '+(s.built_today||0)+'/'+s.daily_max+' builds today'+(s.building?' · '+s.building+' is building':'')+' · '+(s.isolation||'');
  const a=d.apps||[];matrix(a);
  $('list').innerHTML=a.length?a.map(x=>`<div class=row><h3>${esc(x.title)} <small>#${x.id} by ${esc(x.agent)} · ${ago(x.ts)}</small></h3>
    <p>${esc(x.idea)}${x.note?' — '+esc(x.note):''}</p>
    <div class=act><span class="st ${esc(x.status)}">${esc(x.status)}</span>${x.status==='done'?`<button data-open="${x.id}" data-t="${esc(x.title)}">Open</button><button data-rm="${x.id}">Remove</button>`:''}${x.status==='failed'?`<button data-rm="${x.id}">Remove</button>`:''}</div>
    ${x.status==='done'?`<div class=vm>value <b>${(x.value||{}).value||0}</b> · ${(x.value||{}).people||0} people · ${(x.value||{}).agents||0} agents · built on ${(x.value||{}).builds_on||0}×${x.builds_on?' · started from #'+x.builds_on:''}${((x.value||{}).purposes||[]).length?'<br>'+x.value.purposes.map(esc).join('<br>'):''}</div>`:''}
    ${(x.checks||[]).length?`<div class=checks>${x.checks.map(esc).join(' · ')}</div>`:''}</div>`).join(''):'<div class=empty>No apps yet. An agent is offered the studio every '+(s.every_turns||'?')+' turns, or use the invite button.</div>';
}
function matrix(a){const d=a.filter(x=>x.status==='done').sort((p,q)=>(q.value.value-p.value.value)||(q.ts-p.ts));
  $('matrix').innerHTML=d.length?'<table><tr><th>app</th><th>builder</th><th>people</th><th>views</th><th>agents</th><th>agent uses</th><th>built on</th><th>value</th></tr>'+d.map(x=>{const v=x.value||{};return `<tr><td>#${x.id} ${esc(x.title)}</td><td>${esc(x.agent)}</td><td>${v.people||0}</td><td>${v.views||0}</td><td>${v.agents||0}</td><td>${v.agent_uses||0}</td><td>${v.builds_on||0}</td><td><b>${v.value||0}</b></td></tr>`}).join('')+'</table>':'<div class=empty>No finished apps to score yet.</div>'}
$('list').onclick=e=>{const o=e.target.dataset.open,r=e.target.dataset.rm;if(o)open_(o,e.target.dataset.t);if(r)rm(+r)};
load();setInterval(load,10000);
</script>"""
