/* Projets, Stratégie tab (and the Tirelires tab below): the strategy computed by the server (plan.py), the levers, the piggy banks, the profile. */
import { json } from './api.js';

import { $, bubble, css, el, fail, mk } from './dom.js';
import { eur, eur2, mlabel, icon } from './format.js';
import { all, memo, page } from './state.js';

let plan=null,levers={},real=true;

const dlong=iso=>new Intl.DateTimeFormat('fr-FR',{day:'numeric',month:'long',year:'numeric'}).format(new Date(iso+'T12:00:00'));

const mlong=iso=>new Intl.DateTimeFormat('fr-FR',{month:'long',year:'numeric'}).format(new Date(iso+'T12:00:00'));

const ym=m=>m?mlong(m+'-01'):'—';

const pc=v=>Math.round(v*100)+' %';

const GRADE={good:['Bien','up'],warn:['À surveiller','warn'],bad:['À corriger','down'],info:['Repère','']};

const LEVEL={now:['Maintenant','down'],soon:['Bientôt','warn'],info:['Bon à savoir',''],later:['Plus tard','']};

const SPLIT=[['projects','Projets datés','--c2'],['reserve','Réserve de sécurité','--c3'],['home','Apport résidence','--c6'],['long_term','Long terme (PEA)','--c1']];

function splitRows(s){const rows=[];
 for(const [k,label,color] of SPLIT){
  if(k==='projects'){Object.entries(s.projects).forEach(([n,v],i)=>v>=1&&rows.push({label:n,v,color:i?'--c5':color}))}
  else if(s[k]>=1)rows.push({label,v:s[k],color});
 }return rows}

function splitBar(bar,leg,s){
 const rows=splitRows(s),tot=rows.reduce((a,r)=>a+r.v,0);
 bar.replaceChildren(...(tot?rows.map(r=>{const d=el('span',{title:`${r.label} : ${eur(r.v)}`});d.style.cssText=`flex:${r.v};background:var(${r.color})`;return d}):[el('span',{className:'none'})]));
 leg.replaceChildren(...(tot?rows.map(r=>{const i=el('i');i.style.background=`var(${r.color})`;return el('span',{},[i,r.label+' ',el('b',{textContent:eur(r.v)})])}):[el('span',{textContent:'Rien à répartir : dépenses supérieures aux revenus.'})]));
}

function renderHead(){
 const d=plan.diagnosis,sc=$('pScore'),deg=d.score*3.6,col=d.score>=70?'--up':d.score>=45?'--c5':'--down';
 sc.style.background=`conic-gradient(var(${col}) ${deg}deg,var(--soft) 0)`;
 sc.replaceChildren(el('div',{},[el('b',{textContent:d.score}),el('small',{textContent:'santé / 100'})]));
 sc.title='Score : taux d\'épargne, réserve, régularité des revenus, mois dans le rouge';
 const cap=plan.capacity;
 $('pSplitT').replaceChildren('Ce mois-ci : ',el('b',{textContent:eur(cap.now)}),' à répartir');
 splitBar($('pSplit'),$('pSplitL'),plan.split_now);
 if(plan.split_after){
  const bar=el('div',{className:'split'}),leg=el('div',{className:'split-leg'});splitBar(bar,leg,plan.split_after);
  $('pAfter').replaceChildren(el('div',{className:'split-title'},[`Après l'embauche (${ym(cap.job_start)}) : `,el('b',{textContent:eur(cap.after)}),' par mois']),bar,leg);
 }else $('pAfter').replaceChildren();
}

function fmtDiag(r){
 if(r.value===null||r.value===undefined)return '—';
 return r.fmt==='pct'?pc(r.value):r.fmt==='months'?String(r.value).replace('.',',')+' mois':r.fmt==='cv'?(r.value<.2?'Stables':r.value<.4?'Variables':'Très variables'):String(r.value);
}

function renderDiag(){
 const d=plan.diagnosis,st=plan.stats;
 const extra=[{name:'Patrimoine net',val:eur(d.net_worth),detail:d.growth_12m!==null?`${d.growth_12m>=0?'+':'−'}${eur(Math.abs(d.growth_12m))} en 12 mois`:'',g:'info'},
  {name:'Revenus / dépenses',val:`${eur(st.income_median)} / ${eur(st.spend_median)}`,detail:'médianes mensuelles',g:'info'}];
 $('pDiag').replaceChildren(...d.rows.map(r=>{const [lab,cls]=GRADE[r.grade];
  return el('div',{className:'dtile'},[el('div',{className:'dn'},[r.name,el('span',{className:'pill '+cls,textContent:lab})]),el('div',{className:'dv',textContent:fmtDiag(r),title:r.detail}),])}),
  ...extra.map(x=>el('div',{className:'dtile'},[el('div',{className:'dn',textContent:x.name}),el('div',{className:'dv',textContent:x.val}),el('small',{textContent:x.detail})])));
}

function renderSteps(){
 $('pSteps').replaceChildren(...plan.steps.map(s=>{
  if(s.missing)return el('li',{className:'step todo'},[el('div',{className:'sh'},[el('b',{textContent:s.name}),el('span',{className:'pill warn',textContent:'À paramétrer'})]),
   el('small',{},['Prix et année à renseigner ',el('a',{href:'#pProfileCard',textContent:'dans le profil',onclick:e=>{e.preventDefault();setTab('profile');$('pf_home_price').focus()}}),'.'])]);
  const p=s.target?Math.min(1,s.current/s.target):0,done=p>=.999;
  const chance=s.chance!==undefined&&s.chance!==null?el('span',{className:'pill '+(s.chance>=.75?'up':s.chance>=.4?'warn':'down'),textContent:`${pc(s.chance)} de chances${s.key==='fi'?' dans l\'horizon':' à temps'}`}):done?el('span',{className:'pill up',textContent:'Atteint ✓'}):null;
  const track=el('div',{className:'track'},[el('span')]);track.firstChild.style.cssText=`width:${p*100}%;background:var(${done?'--up':'--accent'})`;
  const facts=[['Objectif',eur(s.target)+(s.key==='reserve'?` (${String(s.months).replace('.',',')} mois)`:'')],['Aujourd\'hui',eur(s.current)],['Ce mois-ci',eur(s.monthly)+' / mois'],['Où',s.where]];
  if(s.key==='fi')facts.push(['Date médiane',s.date?ym(s.date):'au-delà de l\'horizon'],['8 chances sur 10',`${s.range[0]?ym(s.range[0]):'?'} – ${s.range[1]?ym(s.range[1]):'plus tard'}`]);
  else if(s.key==='home')facts.push(['Achat visé',ym(s.date)],['Apport réuni (médiane)',s.realistic?ym(s.realistic):'au-delà de l\'horizon']);
  else facts.push([s.key==='project'?'Échéance':'Complète (médiane)',ym(s.date)]);
  return el('li',{className:'step'+(done?' done':'')},[el('div',{className:'sh'},[el('b',{textContent:s.name}),...(chance?[chance]:[])]),track,
   el('div',{className:'sfacts'},facts.map(([k,v])=>el('span',{},[k+' : ',el('b',{textContent:v})])))]);
 }));
}

function renderRecs(){
 $('pRecs').replaceChildren(...plan.recommendations.map(r=>{const [lab,cls]=LEVEL[r.level];
  return el('details',{className:'rec',open:false},[el('summary',{},[el('span',{className:'pill '+cls,textContent:lab}),el('b',{textContent:r.title})]),el('p',{textContent:r.why})])}));
}

function renderProjection(){
 const pr=plan.projection,b=pr.band,now=new Date(plan.today+'T12:00:00'),y0=now.getFullYear(),k=real?'r':'';
 // one point a year: the net worth a year ago, today, then the projection
 const hist=[plan.history[0],plan.history[plan.history.length-1]],labels=[mlabel(hist[0].month),"Aujourd'hui",...b.slice(1).map(x=>String(y0+x.year))];
 const pad=hist.length-1,nulls=n=>Array(n).fill(null),ser=key=>[...nulls(pad),...b.map(x=>x[key+k])];
 mk('cPlan',{type:'line',data:{labels,datasets:[
  {label:'Défavorable (1 chance sur 10)',data:ser('p10'),borderColor:css('--accent')+'55',borderWidth:1,pointRadius:0,fill:false},
  {label:'Favorable (1 chance sur 10)',data:ser('p90'),borderColor:css('--accent')+'55',borderWidth:1,pointRadius:0,fill:'-1',backgroundColor:css('--accent2')},
  {label:'Médiane',data:ser('p50'),borderColor:css('--accent'),borderWidth:3,pointRadius:0,pointHoverRadius:5,fill:false},
  {label:'Historique',data:[...hist.map(h=>h.nw),...nulls(b.length-1)],borderColor:css('--fg'),borderWidth:2.5,pointRadius:0,pointHoverRadius:5,fill:false}]},
  options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:'index',intersect:false},
   plugins:{legend:{display:false},tooltip:{backgroundColor:css('--fg'),titleColor:css('--bg'),bodyColor:css('--bg'),padding:10,cornerRadius:10,filter:c=>c.parsed.y!==null,itemSort:(a,c)=>c.parsed.y-a.parsed.y,callbacks:{label:c=>` ${c.dataset.label} : ${eur(c.parsed.y)}`}}},
   scales:{x:{grid:{display:false},border:{display:false},ticks:{color:css('--mute'),maxRotation:0,autoSkip:true,maxTicksLimit:9}},y:{grid:{color:css('--line')},border:{display:false},ticks:{color:css('--mute'),callback:v=>compact(v),maxTicksLimit:6}}}}});
 const a=plan.assumptions;
 $('pProjNote').textContent=`${a.runs} scénarios · actions ${String(a.rate_pea).replace('.',',')} % (volatilité ${a.volatility} %) · livrets ${String(a.rate_livret).replace('.',',')} % · inflation ${String(a.inflation).replace('.',',')} % · `+(real?'euros constants':'euros courants');
 const years=[...new Set([1,5,10,20,a.years].filter(y=>y<=a.years))].slice(0,5),by=plan.profile.birth_year;
 $('pMiles').replaceChildren(...years.map(y=>{const x=b[y];
  return el('div',{className:'mile'},[el('div',{className:'when2',textContent:`Dans ${y} an${y>1?'s':''} · ${y0+y}${by?` · ${y0+y-by} ans`:''}`}),el('div',{className:'val',textContent:eur(x['p50'+k])}),
   el('small',{textContent:`entre ${eur(x['p10'+k])} et ${eur(x['p90'+k])}`})])}));
}

function renderStress(){
 const rows=plan.stress,base=rows[0];
 const cell=(v,ref,later)=>{const t=el('td',{textContent:v?ym(v):'—'});if(ref!==undefined&&v!==ref){t.className=(!v||ref&&v>ref)===later?'down':'up'}return t};
 const hasHome=rows.some(r=>r.home),hasFi=rows.some(r=>r.fi);
 $('pStress').replaceChildren(el('thead',{},[el('tr',{},[el('th',{textContent:'Scénario'}),el('th',{textContent:'Réserve complète'}),...(hasHome?[el('th',{textContent:'Achat résidence'})]:[]),...(hasFi?[el('th',{textContent:'Indépendance'})]:[]),el('th',{textContent:'Patrimoine à 10 ans'})])]),
  el('tbody',{},rows.map(r=>{const isBase=r===base,nw=el('td',{textContent:eur(r.nw10)});
   if(!isBase&&r.nw10!==base.nw10)nw.className=r.nw10<base.nw10?'down':'up';
   return el('tr',{className:isBase?'base':''},[el('td',{},[el('b',{textContent:r.name}),el('small',{textContent:r.detail})]),cell(r.reserve,isBase?undefined:base.reserve,true),
    ...(hasHome?[cell(r.home,isBase?undefined:base.home,true)]:[]),...(hasFi?[cell(r.fi,isBase?undefined:base.fi,true)]:[]),nw])})));
}

/* levers: cutting a spending category frees money each month; its effect comes from the server's
   sensitivity table (10-year net worth for +0, +25… € a month), read by interpolation */
function leverGain(){return Object.values(levers).reduce((a,l)=>a+l.gain,0)}

function lastDone(n){return all.months.slice(-1-n,-1)}

function interp(extra,key){const s=plan.sensitivity;let i=1;while(i<s.length-1&&s[i].extra<extra)i++;
 const a=s[i-1],b=s[i];return a[key]+(b[key]-a[key])*(extra-a.extra)/(b.extra-a.extra)}

function renderLevers(){
 const done=lastDone(3),cats={};
 done.forEach(m=>Object.entries(m.expenses).forEach(([c,v])=>cats[c]=(cats[c]||0)+v/done.length));
 const top=Object.entries(cats).filter(([c])=>c!=='(sans catégorie)').sort((a,b)=>b[1]-a[1]).slice(0,6);
 $('levers').replaceChildren(...top.map(([c,avgv])=>{
  const g=el('span',{className:'gain'}),setPct=pct=>{if(pct)levers[c]={pct,gain:avgv*pct/100};else delete levers[c];
   g.textContent=pct?`+${eur(avgv*pct/100)}/mois`:'';row.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',+b.dataset.p===pct));renderLeverSum()};
  const seg=el('div',{className:'seg2'},[0,10,20,30].map(p=>{const b=el('button',{type:'button',textContent:p?`−${p} %`:'Aucune',onclick:()=>setPct(p)});b.dataset.p=p;b.setAttribute('aria-pressed',(levers[c]?.pct||0)===p);return b}));
  const row=el('div',{className:'lrow'},[bubble(c),el('span',{className:'name'},[c,el('small',{textContent:`${eur(avgv)} par mois en moyenne`})]),seg,g]);
  if(levers[c])g.textContent=`+${eur(levers[c].gain)}/mois`;
  return row}));
 renderLeverSum();
}

function renderLeverSum(){
 const g=leverGain();
 if(!g||!plan){$('lSum').textContent='Aucun levier sélectionné.';return}
 const top=plan.sensitivity[plan.sensitivity.length-1].extra,x=Math.min(g,top),more=interp(x,'nw10')-plan.sensitivity[0].nw10;
 $('lSum').replaceChildren('Économie : ',el('b',{textContent:`${eur(g)} par mois`}),' · patrimoine à 10 ans : ',el('b',{textContent:`+${eur(more)}`}),
  (g>top?` (calcul plafonné à ${eur(top)} par mois)`:''));
}

/* the profile form */
const FIELDS=['birth_year','situation','risk','job_start','job_net','spend_after','monthly','emergency_months','home_enabled','home_price','home_year','home_down_pct','fi_enabled','fi_spending','fi_rate','rate_livret','rate_pea','volatility','inflation','horizon'];

function fillForm(){
 const pr=plan.profile;
 $('pf_situation').replaceChildren(...Object.entries(plan.situations).map(([v,t])=>el('option',{value:v,textContent:t})));
 for(const f of FIELDS){const i=$('pf_'+f);if(i.type==='checkbox')i.checked=!!pr[f];else i.value=pr[f]??''}
 $('pf_monthly_h').textContent=`vide : ${eur(plan.capacity.suggested)} (médiane 12 mois, moyenne ${eur(plan.capacity.mean)})`;
 $('pf_spend_after_h').textContent=`vide : ${eur(plan.capacity.spend_after)} (dépenses actuelles + 25 %)`;
 const sync=()=>{for(const f of ['home_price','home_year','home_down_pct'])$('pf_'+f).disabled=!$('pf_home_enabled').checked;
  for(const f of ['fi_spending','fi_rate'])$('pf_'+f).disabled=!$('pf_fi_enabled').checked};
 $('pf_home_enabled').onchange=$('pf_fi_enabled').onchange=sync;sync();
}

$('pForm').onsubmit=async e=>{e.preventDefault();$('pErr').textContent='';
 const profile={};for(const f of FIELDS){const i=$('pf_'+f);profile[f]=i.type==='checkbox'?i.checked:i.value.trim()}
 $('pSave').disabled=true;$('pSave').textContent='Calcul en cours…';
 try{
  const r=await fetch('/api/plan',{method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'dashboard'},body:JSON.stringify({action:'save',profile})});
  if(!r.ok)throw new Error((await r.json().catch(()=>({}))).error||('erreur '+r.status));
  memo.plan=null;await renderPlan();$('pErr').className='up';$('pErr').textContent='Enregistré : la stratégie est à jour.';
 }catch(err){$('pErr').className='down';$('pErr').textContent='Impossible d\'enregistrer : '+err.message}
 finally{$('pSave').disabled=false;$('pSave').textContent='Enregistrer et recalculer'}};

$('pReal').onchange=e=>{real=e.target.checked;if(plan)renderProjection()};


async function renderPlan(){
 try{if(!memo.plan)memo.plan=await json('/api/plan')}catch(e){fail($('pSteps'),'Stratégie indisponible : '+e.message,renderPlan);return}
 if(page!=='future')return;
 plan=memo.plan;
 renderHead();renderDiag();renderSteps();renderRecs();renderProjection();renderStress();fillForm();renderLevers();
}

/* goals = Firefly III piggy banks (tirelires) */

const STATUS={reached:['Atteint ✓','up'],on_track:['Dans les temps','up'],late:['En retard','warn'],stalled:['Sans progrès','']};

let editing=null;

/* where the money is: everything at a glance, then account by account */
const PIGGY_COLORS=['--c1','--c4','--c5','--c2','--c3','--c6'];
function renderSplit(split){
 $('gSplit').hidden=!split.length;
 if(!split.length)return;
 const names=[...new Set(split.flatMap(a=>a.piggies.map(p=>p.name)))];
 const color=n=>PIGGY_COLORS[names.indexOf(n)%PIGGY_COLORS.length];
 const FREE={savings:['Épargne libre','--up'],current:['Comptes courants','--c7'],investments:['Placements','--accent']};
 const bar=parts=>{const b=el('div',{className:'bstack',role:'img'});
  b.setAttribute('aria-label',parts.map(([n,v])=>`${n} ${eur(v)}`).join(', '));
  b.replaceChildren(...parts.filter(p=>p[1]>0.5).map(([n,v,c,free])=>{const s=el('span',{title:`${n} : ${eur(v)}`,className:free?'open':''});s.style.cssText=`flex:${v};background-color:var(${c})`;return s}));return b};
 const legend=(parts,total)=>el('div',{className:'split-rows'},parts.map(([n,v,c,free])=>{const dot=el('i',{className:free?'open':''});dot.style.backgroundColor=`var(${c})`;
  return el('div',{},[dot,el('span',{textContent:n}),el('small',{textContent:total>0?Math.round(v/total*100)+' %':''}),el('b',{className:v<0?'down':'',textContent:(v<0?'−':'')+eur(Math.abs(v))})])}));
 const total=split.reduce((a,x)=>a+x.balance,0),reserved=split.reduce((a,x)=>a+x.piggies.reduce((b,p)=>b+p.amount,0),0);
 const all_=[...names.map(n=>[n,split.reduce((a,x)=>a+x.piggies.filter(p=>p.name===n).reduce((b,p)=>b+p.amount,0),0),color(n)]),
  ...Object.entries(FREE).map(([k,[n,c]])=>[n,split.filter(x=>x.kind===k).reduce((a,x)=>a+Math.max(x.free,0),0),c,true]).filter(p=>p[1]>0.5)];
 $('gSplitBody').replaceChildren(
  el('p',{className:'split-total'},[el('b',{textContent:eur(total)}),` dont ${eur(reserved)} en tirelires`]),
  bar(all_),legend(all_,total),
  el('div',{className:'sep',textContent:'Compte par compte'}),
  ...split.map(a=>{const parts=[...a.piggies.map(p=>[p.name,p.amount,color(p.name)]),...(Math.abs(a.free)>=0.5?[['Libre',a.free,FREE[a.kind][1],true]]:[])];
   return el('div',{className:'split-acc'},[el('div',{className:'split-head'},[el('b',{textContent:a.name}),el('span',{textContent:eur(a.balance)})]),bar(parts),
    ...(a.piggies.length?[legend(parts,a.balance)]:[]),
    ...(a.free<=-1?[el('small',{className:'down',textContent:`Les tirelires dépassent le solde de ${eur(-a.free)}`})]:[])])}));
}

async function renderGoals(){
 let d=memo.goals;
 try{if(!d)d=memo.goals=await json('/api/goals')}catch(e){fail($('goals'),'Tirelires indisponibles',renderGoals);return}
 if(page!=='goals')return;
 renderSplit(d.split||[]);
 try{if(!memo.plan)memo.plan=await json('/api/plan')}catch{}
 plan=memo.plan;
 if(page!=='goals')return;
 const keep=$('gAcc').value;
 $('gAcc').replaceChildren(...d.accounts.map(a=>el('option',{value:a.name,textContent:`${a.name} · ${eur2(a.free)} libre`})));
 if(keep)$('gAcc').value=keep;
 const capacity=plan?plan.capacity.now:0,due=d.goals.filter(g=>g.status!=='reached'&&g.needed_monthly),need=due.reduce((a,g)=>a+g.needed_monthly,0);
 const best=capacity;
 $('gSummary').textContent=!d.goals.length?'Aucune tirelire pour le moment.':
  due.length?`Pour tenir tes échéances, il faut ${eur(need)} par mois. Ta capacité d'épargne est d'environ ${eur(capacity)} par mois${need<=capacity?' : c\'est jouable.':' : il manque '+eur(need-best)+' par mois. Décale une échéance ou utilise les leviers.'}`
  :`${d.goals.length} tirelire${d.goals.length>1?'s':''} suivie${d.goals.length>1?'s':''}.`;
 $('goals').replaceChildren(...(d.goals.length?d.goals.map(g=>{
  const pct=g.target?Math.min(g.balance/g.target*100,100):0,[label,cls]=STATUS[g.status]||['',''];
  const track=el('div',{className:'track'},[el('span')]);track.firstChild.style.cssText=`width:${pct}%;background:${g.status==='reached'?css('--up'):g.status==='late'?css('--c5'):css('--accent')}`;
  const facts=[['Rythme actuel',`${g.pace>=0?'+':'−'}${eur(Math.abs(g.pace))} / mois`]];
  if(g.eta)facts.push(['Arrivée estimée',mlong(g.eta)]);
  if(g.deadline)facts.push(['Échéance',dlong(g.deadline)]);
  if(g.needed_monthly)facts.push(['Pour tenir l\'échéance',`${eur(g.needed_monthly)} / mois`]);
  const head=el('div',{className:'gh'},[el('div',{className:'bubble',textContent:icon(g.name)}),el('div',{className:'gt'},[el('b',{textContent:g.name}),el('small',{textContent:(g.kind==='piggy'?'Tirelire · ':'Objectif sur compte · ')+g.source})]),el('span',{className:'pill '+cls,textContent:label})]);
  let act=null;
  if(g.kind==='piggy'){
   const amt=el('input',{type:'number',min:'0',step:'1',placeholder:'Montant',inputMode:'decimal',className:'mini'});
   const msg=el('small',{className:'down'});
   const go=sign=>async()=>{const v=parseFloat(amt.value);if(!(v>0)){msg.textContent='Entre un montant';return}
    try{await gPost({action:'move',name:g.name,amount:sign*v});renderGoals()}catch(e){msg.textContent=e.message}};
   act=el('div',{className:'gact'},[amt,el('button',{className:'btn small primary',type:'button',textContent:'Verser',onclick:go(1)}),el('button',{className:'btn small',type:'button',textContent:'Retirer',onclick:go(-1)}),
    el('button',{className:'btn small',type:'button',textContent:'Modifier',onclick:()=>openGoalForm(g)}),el('button',{className:'btn small',type:'button',textContent:'Supprimer',onclick:()=>removeGoal(g.name)}),
    g.free!==null&&g.free!==undefined?(g.free<0?el('small',{className:'down',title:'Les tirelires de ce compte réservent plus que son solde : retire de l\'argent d\'une tirelire ou approvisionne le compte.',textContent:`⚠ ${g.source} ne couvre plus ses tirelires : ${eur2(-g.free)} réservés en trop`}):el('small',{textContent:`Libre sur le compte : ${eur2(g.free)}`})):el('small'),msg]);
  }
  return el('div',{className:'goal'},[head,track,el('div',{className:'gnums'},[el('span',{},[el('b',{textContent:eur2(g.balance)}),' sur '+eur(g.target)]),el('span',{textContent:Math.round(pct)+' %'})]),
   el('div',{className:'facts'},facts.map(([k,v])=>el('span',{},[k+' : ',el('b',{textContent:v})]))),...(act?[act]:[])]);
 }):[el('div',{className:'empty',textContent:'Aucune tirelire'})]));
}

function openGoalForm(g){
 editing=g?g.name:null;
 $('gForm').hidden=false;$('gErr').textContent='';
 $('gName').value=g?g.name:'';$('gTarget').value=g?g.target:'';$('gDate').value=g?.deadline||'';
 $('gAcc').disabled=!!g;if(g)$('gAcc').value=g.source;
 $('gSave').textContent=g?'Enregistrer les modifications':'Créer la tirelire';$('gName').focus();
}

async function gPost(body){
 const r=await fetch('/api/piggy',{method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'dashboard'},body:JSON.stringify(body)});
 if(!r.ok)throw new Error((await r.json().catch(()=>({}))).error||('erreur '+r.status));
 memo.goals=null;memo.plan=null;
}

async function removeGoal(name){
 if(!confirm(`Supprimer la tirelire « ${name} » ? L'argent reste sur le compte.`))return;
 try{await gPost({action:'delete',name});renderGoals()}catch(e){alert('Suppression impossible : '+e.message)}
}

$('gNew').onclick=()=>openGoalForm(null);

$('gCancel').onclick=()=>{$('gForm').hidden=true};

$('gForm').onsubmit=async e=>{e.preventDefault();$('gErr').textContent='';
 const name=$('gName').value.trim(),target=parseFloat($('gTarget').value),date=$('gDate').value||null;
 try{
  if(editing)await gPost({action:'update',name:editing,new_name:name!==editing?name:null,target,date});
  else await gPost({action:'create',name,account:$('gAcc').value,target,date});
  $('gForm').hidden=true;renderGoals()}catch(err){$('gErr').textContent='Impossible d\'enregistrer : '+err.message}};

const compact=v=>v>=1e6?String(v/1e6).replace('.',',')+' M€':v>=1e3?Math.round(v/1e3)+' k€':v+' €';
let ptab='plan';
function setTab(t){
 ptab=t;
 document.querySelectorAll('#pTabs button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.t===t));
 document.querySelectorAll('[data-ptab]').forEach(s=>s.hidden=s.dataset.ptab!==t);
 window.scrollTo(0,0);
}
$('pTabs').onclick=e=>{const b=e.target.closest('button');if(b)setTab(b.dataset.t)};

export function renderFuture(){
 setTab(ptab);
 renderPlan();
}

export function renderGoalsPage(){
 renderGoals();
}
