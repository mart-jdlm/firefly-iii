/* Placements page: PEA value, contributions, positions. */
import { json } from './api.js';
import { CATS } from './consts.js';
import { $, bubble, css, el, fail, mk, pill, skel } from './dom.js';
import { eur, eur2, mlabel } from './format.js';
import { all, memo, page, shown } from './state.js';
import { openLine } from './line.js';
import { openValue } from './manage.js';
import { dividendOutlook, diversify, lineGain, simulate, sortPositions, twr, UNCLASSED, xirr } from './logic.js';

const fr=(n,plus)=>(plus&&n>0?'+':n<0?'−':'')+eur2(Math.abs(n));
const pct=(g,base)=>base>0?`${g>=0?'+':'−'}${Math.abs(g/base*100).toFixed(1).replace('.',',')} %`:'';
const tone=g=>Math.abs(g)<.005?null:g>0;

/* One card per contract: value, money paid in, gain. */
function contractCard({name,sub,value,invested,extra,action}){
 const gain=value-invested;
 const p=el('span',{className:'pill'});p.textContent=`${fr(gain,true)}${invested>0?' · '+pct(gain,invested):''}`;p.className='pill'+(tone(gain)===true?' up':tone(gain)===false?' down':'');
 return el('section',{className:'card contract'},[
  el('div',{className:'c-head'},[el('div',{},[el('h3',{textContent:name}),el('small',{textContent:sub})]),...(action?[action]:[])]),
  el('div',{className:'kpi',textContent:eur2(value)}),
  el('div',{className:'c-line'},[p,el('span',{className:'when',textContent:'plus-value latente'})]),
  el('dl',{className:'c-facts'},[el('div',{},[el('dt',{textContent:'Versé'}),el('dd',{textContent:eur2(invested)})]),...(extra||[]).map(([k,x])=>el('div',{},[el('dt',{textContent:k}),el('dd',{textContent:x})]))])]);
}

function renderOverview(d,value,dayEur,hasDay){
 const life=(d&&d.life)||[],lifeVal=life.reduce((a,c)=>a+c.balance,0),lifeInv=life.reduce((a,c)=>a+c.invested,0);
 const total=value+lifeVal,inv=(d?d.invested:0)+lifeInv,gain=total-inv;
 $('iAll').textContent=eur2(total);
 pill('iAllGain',`${fr(gain,true)}${inv>0?' · '+pct(gain,inv):''}`,tone(gain));
 $('iAllWhen').textContent=`pour ${eur2(inv)} versés`;
 const parts=[['PEA',value,'--c1'],...life.map(c=>[c.name.replace(/^Assurance vie\s*-?\s*/,'Assurance vie ').trim(),c.balance,'--c4'])].filter(x=>x[1]>0);
 $('iSplit').replaceChildren(...parts.map(([n,v,c])=>{const s=el('span',{title:`${n} ${eur2(v)}`});s.style.cssText=`flex:${v};background:var(${c})`;return s}));
 $('iSplitLeg').replaceChildren(...parts.map(([n,v,c])=>{const i=el('i');i.style.background=`var(${c})`;return el('span',{},[i,`${n} `,el('b',{textContent:`${Math.round(v/total*100)} %`})])}));
 const cards=[];
 if(d){const day=hasDay?[['Aujourd\'hui',`${fr(dayEur,true)}`]]:[];
  cards.push(contractCard({name:'PEA',sub:`${d.positions.length} ligne${d.positions.length>1?'s':''}`,value,invested:d.invested,extra:day}))}
 life.forEach(c=>{const acc=all.months[all.months.length-1].net_worth.accounts.find(a=>a.name===c.name)||{name:c.name,balance:c.balance};
  const btn=el('button',{className:'btn small',type:'button',textContent:'Mettre à jour la valeur',onclick:()=>openValue(acc)});
  const since=c.opened?new Intl.DateTimeFormat('fr-FR',{month:'long',year:'numeric'}).format(new Date(c.opened+'-15')):'';
  cards.push(contractCard({name:c.name.replace(/^Assurance vie\s*-?\s*/,'')||c.name,sub:'Assurance vie'+(since?` · ouverte en ${since}`:''),value:c.balance,invested:c.invested,extra:c.notes?[['Supports',c.notes.replace(/^.*Support\s*:\s*/i,'').replace(/\.$/,'')]]:[],action:btn}))});
 $('iContracts').replaceChildren(...cards);

 // evolution: each contract's value per month, and the money paid in
 let rows=shown();
 const lifeAt=r=>r.net_worth.accounts.filter(a=>a.name.startsWith('Assurance vie')).reduce((a,x)=>a+x.balance,0);
 const peaAt=r=>r.net_worth.accounts.filter(a=>a.name.startsWith('PEA')).reduce((a,x)=>a+x.balance,0);
 const first=rows.findIndex(r=>peaAt(r)+lifeAt(r)!==0);rows=rows.slice(Math.max(0,first));
 const paid=m=>(d?Object.entries(d.contributions).filter(([k])=>k<=m).reduce((a,[,x])=>a+x,0):0)+life.reduce((a,c)=>a+Object.entries(c.contributions).filter(([k])=>k<=m).reduce((b,[,x])=>b+x,0),0);
 const sets=[{type:'bar',label:'PEA',data:rows.map(peaAt),backgroundColor:css('--c1'),stack:'v',borderRadius:6,borderSkipped:false,maxBarThickness:34,order:2}];
 if(life.length)sets.push({type:'bar',label:'Assurance vie',data:rows.map(lifeAt),backgroundColor:css('--c4'),stack:'v',borderRadius:6,borderSkipped:false,maxBarThickness:34,order:2});
 sets.push({type:'line',label:'Versements cumulés',data:rows.map(r=>paid(r.month)),borderColor:css('--fg'),borderDash:[5,4],stepped:true,borderWidth:2,pointRadius:0,pointHoverRadius:4,order:1});
 mk('cPlace',{data:{labels:rows.map(r=>mlabel(r.month)),datasets:sets},
  options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:'index',intersect:false},
   plugins:{legend:{display:false},tooltip:{callbacks:{label:c=>` ${c.dataset.label} : ${eur2(c.parsed.y)}`,footer:i=>{const b=i.filter(x=>x.dataset.type==='bar');return b.length>1?'Total : '+eur2(b.reduce((a,x)=>a+x.parsed.y,0)):''}}}},
   scales:{x:{stacked:true,grid:{display:false},border:{display:false},ticks:{maxRotation:0,autoSkip:true,maxTicksLimit:8}},y:{stacked:true,beginAtZero:true,border:{display:false},ticks:{callback:v=>eur(v),maxTicksLimit:5}}}}});
 $('iPlaceLeg').replaceChildren(...sets.map(s=>{const i=el('i');i.style.background=s.type==='line'?css('--fg'):s.backgroundColor;return el('span',{},[i,s.label])}));
}

const valueOf=d=>d.has_file?d.positions.filter(p=>p.value!==null).reduce((a,p)=>a+p.value,0)+d.cash:d.balance;

export async function renderInvest(){
 let d=memo.pea;
 renderOverview(d,d?valueOf(d):0,0,false);
 if(!d)$('iPositions').replaceChildren(...skel(3));
 try{if(!d)d=memo.pea=await json('/api/pea')}catch(e){$('iHoldings').hidden=false;$('iEmpty').hidden=true;fail($('iPositions'),'Cours indisponibles',renderInvest);return}
 if(page!=='invest')return;
 const priced=d.positions.filter(p=>p.value!==null);
 const value=valueOf(d);
 // day change of the positions, in euros
 const dayEur=priced.reduce((a,p)=>a+(p.day===null?0:p.value-p.value/(1+p.day/100)),0);
 renderOverview(d,value,dayEur,priced.length>0);

 // value against contributions, month by month
 const worth=r=>r.net_worth.accounts.filter(a=>a.name.startsWith('PEA')).reduce((a,x)=>a+x.balance,0);
 let rows=shown();const opened=rows.findIndex(r=>worth(r)!==0);rows=rows.slice(Math.max(0,opened-1));
 const today=new Date(),todayIso=new Date(today.getTime()-today.getTimezoneOffset()*6e4).toISOString().slice(0,10);
 const flows=d.flows||[],bench=d.benchmark&&flows.length?{label:d.benchmark.label,at:simulate(flows,d.benchmark.prices)}:null;
 const eom=m=>{const[y,mo]=m.split('-').map(Number),e=new Date(Date.UTC(y,mo,0)).toISOString().slice(0,10);return e<todayIso?e:todayIso};
 const total=m=>Object.entries(d.contributions).filter(([k])=>k<=m).reduce((a,[,v])=>a+v,0);
 mk('cPea',{type:'line',data:{labels:rows.map(r=>mlabel(r.month)),datasets:[
  {label:'Valeur',data:rows.map(worth),borderColor:css('--accent'),backgroundColor:css('--accent2'),fill:true,tension:.25,borderWidth:2.5,pointRadius:0,pointHoverRadius:5},
  {label:'Versements',data:rows.map(r=>total(r.month)),borderColor:css('--c7'),borderDash:[5,4],stepped:true,borderWidth:2,pointRadius:0,pointHoverRadius:4},
  ...(bench?[{label:'Même argent en '+bench.label,data:rows.map(r=>bench.at(eom(r.month))),borderColor:css('--c3'),borderDash:[2,3],tension:.25,borderWidth:2,pointRadius:0,pointHoverRadius:4}]:[])]},
  options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:'index',intersect:false},
   plugins:{legend:{display:false},tooltip:{backgroundColor:css('--fg'),titleColor:css('--bg'),bodyColor:css('--bg'),padding:10,cornerRadius:10,callbacks:{label:c=>` ${c.dataset.label} : ${eur2(c.parsed.y)}`}}},
   scales:{x:{grid:{display:false},border:{display:false},ticks:{color:css('--mute'),maxRotation:0,autoSkip:true,maxTicksLimit:7}},y:{beginAtZero:true,grid:{color:css('--line')},border:{display:false},ticks:{color:css('--mute'),callback:v=>eur(v),maxTicksLimit:5}}}}});

 $('iLegB').hidden=!bench;if(bench)$('iLegBn').textContent=bench.label;
 renderPerf({value,flows,bench,todayIso,worth,dividends:d.dividends||[],fees:d.fees||[]});
 renderDividends(d.dividends||[],todayIso);

 // positions, allocation and diversification
 const empty=!d.positions.length;
 $('iEmpty').hidden=!empty;$('iHoldings').hidden=empty;
 const wt=value||1;
 renderPositions(d);renderDiv(d);
 const slices=[...priced.map(p=>[p.label||p.symbol,p.value]),...(d.cash>0?[['Liquidités',d.cash]]:[])];
 $('iTotal').textContent=eur2(value);
 const col=i=>css(CATS[i%CATS.length]);
 mk('cPeaDonut',{type:'doughnut',data:{labels:slices.map(x=>x[0]),datasets:[{data:slices.map(x=>x[1]),backgroundColor:slices.map((_,i)=>col(i)),borderColor:css('--card'),borderWidth:3,borderRadius:6}]},
  options:{responsive:true,maintainAspectRatio:false,animation:false,cutout:'72%',plugins:{legend:{display:false},tooltip:{callbacks:{label:c=>` ${c.label} : ${eur2(c.parsed)}`}}}}});
 $('iAlloc').replaceChildren(...slices.map(([n,v],i)=>{const dot=el('span',{className:'dot'});dot.style.background=col(i);
  return el('div',{className:'item'},[dot,el('span',{className:'name',textContent:n}),el('span',{className:'pct',textContent:Math.round(v/wt*100)+' %'}),el('span',{className:'amt',textContent:eur2(v)})])}));
}

const signed=v=>(v>0?'+':v<0?'−':'')+eur2(Math.abs(v));
const pc1=v=>`${v>=0?'+':'−'}${Math.abs(v*100).toFixed(1).replace('.',',')} %`;
let sortBy='value',axis='classe';

/* Positions: price, purchase price (PRU, `pru=` in pea.txt), gain since purchase, day change, value. */
function renderPositions(d){
 const hasCost=d.positions.some(p=>p.cost);
 if(!hasCost&&sortBy==='gain')sortBy='value';
 document.querySelectorAll('#iSort button').forEach(b=>{b.hidden=b.dataset.s==='gain'&&!hasCost;b.setAttribute('aria-pressed',b.dataset.s===sortBy)});
 const gains=d.positions.map(lineGain),complete=hasCost&&gains.every(Boolean);
 $('iNote').textContent=!d.positions.length?'Aucun titre pour le moment':`${d.positions.length} ligne${d.positions.length>1?'s':''} · cours Yahoo Finance`
  +(complete?` · plus-value latente ${signed(gains.reduce((a,g)=>a+g.amount,0))}`:'');
 const col=(text,w,cls='')=>{const e=el('span',{className:'vs '+cls,textContent:text});e.style.width=w;return e};
 $('iCols').replaceChildren(...(d.positions.length?[el('div',{className:'item'},[el('span',{className:'name'}),col('Jour','64px','m-hide'),...(hasCost?[col('Gain','72px')]:[]),col('Valeur','84px')])]:[]));
 const rowsEl=sortPositions(d.positions,sortBy).map(p=>{
  const g=lineGain(p);
  const sub=el('small',{textContent:`${p.quantity.toLocaleString('fr-FR')} × ${p.price===null?'cours indisponible':eur2(p.price)+(p.as_of?` (cours du ${p.as_of.slice(8)}/${p.as_of.slice(5,7)})`:'')}${p.pru?' · PRU '+eur2(p.pru):''}${g?' · '+signed(g.amount):''}${p.label?' · '+p.label:''}`});
  const day=col(p.day===null?'':`${p.day>0?'+':p.day<0?'−':''}${Math.abs(p.day).toFixed(2).replace('.',',')} %`,'64px','m-hide'+(p.day===null?'':p.day>0?' up':p.day<0?' down':''));
  const gain=hasCost?[col(g?pc1(g.pct):'','72px',g?(g.pct>0?'up':g.pct<0?'down':''):'')]:[];
  if(g)gain[0].title='Plus-value '+signed(g.amount);
  return el('div',{className:'item click',tabIndex:0,role:'button','aria-label':`Détail de ${p.symbol}`,onclick:()=>openLine(p),onkeydown:e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();openLine(p)}}},[bubble(p.symbol),el('span',{className:'name'},[p.symbol,sub]),day,...gain,el('span',{className:'amt fix',textContent:p.value===null?'—':eur2(p.value)})]);
 });
 $('iPositions').replaceChildren(...(rowsEl.length?rowsEl:[el('div',{className:'empty',textContent:`Liquidités : ${eur2(d.cash)}`})]));
}

/* Diversification: the portfolio by asset class, zone or sector, from patrimoine/repartition.json. */
function renderDiv(d){
 const card=$('iDiv');card.hidden=!d.positions.length;if(card.hidden)return;
 document.querySelectorAll('#iAxis button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.a===axis));
 $('iAxis').hidden=!d.breakdown;
 if(!d.breakdown){
  $('iDivNote').textContent='';
  $('iDivRows').replaceChildren(el('div',{className:'empty',textContent:'Répartition non renseignée (patrimoine/repartition.json).'}));
  return;
 }
 const{rows,total}=diversify(d.positions,d.cash,d.breakdown,axis);
 const unknown=rows.find(r=>r.name===UNCLASSED);
 $('iDivNote').textContent=!rows.length?'':unknown?`${Math.round(unknown.value/total*100)} % non décrits dans repartition.json`:'';
 $('iDivRows').replaceChildren(...(rows.length?rows.map((r,i)=>{
  const share=r.value/total,color=r.name===UNCLASSED?css('--c7'):css(CATS[i%CATS.length]);
  const track=el('div',{className:'track'},[el('span')]);track.firstChild.style.cssText=`width:${Math.max(share*100,1)}%;background:${color}`;
  return el('div',{className:'dvrow'},[el('div',{className:'row'},[el('b',{textContent:r.name}),el('span',{textContent:`${(share*100).toFixed(share<.1?1:0).replace('.',',')} % · ${eur2(r.value)}`})]),track]);
 }):[el('div',{className:'empty',textContent:'Rien à répartir'})]));
}

/* Dividends: what the last 12 months paid, and what that suggests for the next 12 (an estimate from last year only). */
function renderDividends(dividends,todayIso){
 const card=$('iDivid');card.hidden=!dividends.length;if(card.hidden)return;
 const{received,expected}=dividendOutlook(dividends,todayIso);
 $('iDividNote').textContent=expected.length?`${eur2(received)} reçus sur les 12 derniers mois. Si les versements se répètent, ${eur2(received)} sont attendus sur les 12 prochains : une estimation d'après l'an dernier.`:'Aucun dividende sur les 12 derniers mois.';
 const start=new Date(todayIso+'T12:00:00Z'),months=Array.from({length:12},(_,k)=>{const d=new Date(Date.UTC(start.getUTCFullYear(),start.getUTCMonth()+k,1));return d.toISOString().slice(0,7)});
 const by=Object.fromEntries(months.map(m=>[m,0]));expected.forEach(e=>{if(e.date.slice(0,7) in by)by[e.date.slice(0,7)]+=e.amount});
 card.querySelector('.chart').hidden=!expected.length;
 if(expected.length)mk('cDivid',{type:'bar',data:{labels:months.map(m=>mlabel(m)),datasets:[{data:months.map(m=>by[m]),backgroundColor:css('--c3'),borderRadius:6,borderSkipped:false,maxBarThickness:22}]},
  options:{responsive:true,maintainAspectRatio:false,animation:false,plugins:{legend:{display:false},tooltip:{backgroundColor:css('--fg'),titleColor:css('--bg'),bodyColor:css('--bg'),padding:10,cornerRadius:10,callbacks:{label:c=>` ${eur2(c.parsed.y)} attendus`}}},
   scales:{x:{grid:{display:false},border:{display:false},ticks:{color:css('--mute'),maxRotation:0,autoSkip:true,maxTicksLimit:12}},y:{beginAtZero:true,grid:{color:css('--line')},border:{display:false},ticks:{color:css('--mute'),callback:v=>eur(v),maxTicksLimit:4}}}}});
 const fmt=iso=>new Intl.DateTimeFormat('fr-FR',{day:'numeric',month:'long',year:'numeric'}).format(new Date(iso+'T12:00:00'));
 $('iDividRows').replaceChildren(...expected.slice(0,6).map(e=>el('div',{className:'item'},[el('span',{className:'name',textContent:fmt(e.date)}),el('span',{className:'amt',textContent:'+'+eur2(e.amount)}),])));
}

$('iSort').addEventListener('click',e=>{const b=e.target.closest('button');if(!b||!memo.pea)return;sortBy=b.dataset.s;renderPositions(memo.pea)});

$('iAxis').addEventListener('click',e=>{const b=e.target.closest('button');if(!b||!memo.pea)return;axis=b.dataset.a;renderDiv(memo.pea)});

/* Performance card: yearly return, return without the deposits, and the same deposits in an index. */
function renderPerf({value,flows,bench,todayIso,worth,dividends,fees}){
 const pc=(v,d=1)=>`${v>=0?'+':'−'}${Math.abs(v*100).toFixed(d).replace('.',',')} %`;
 const row=(name,hint,text,tone)=>el('div',{className:'item'},[el('span',{className:'name',style:'white-space:normal'},[name,el('small',{textContent:hint})]),el('span',{className:'vs'+(tone===true?' up':tone===false?' down':''),textContent:text})]);
 if(!flows.length&&!dividends.length&&!fees.length){$('iPerf').hidden=true;return}
 $('iPerf').hidden=false;
 const r=xirr(flows,value,todayIso),t=twr(all.months.map(m=>({month:m.month,value:worth(m)})),flows);
 const out=[
  row('Rendement annualisé','Tient compte de la date de chaque versement',r===null?'après 3 mois':pc(r),r===null?null:r>=0),
  row('Performance des placements','Sans l\'effet des versements',t===null?'—':pc(t),t===null?null:t>=0)];
 const sum=l=>l.reduce((a,x)=>a+x.amount,0),year=todayIso.slice(0,4);
 const last12=l=>sum(l.filter(x=>x.date>`${+year-1}${todayIso.slice(4)}`));
 if(dividends.length)out.push(row('Dividendes reçus',`${eur2(last12(dividends))} sur les 12 derniers mois`,eur2(sum(dividends)),true));
 if(fees.length)out.push(row('Frais payés',`${eur2(last12(fees))} sur les 12 derniers mois`,'−'+eur2(sum(fees)),false));
 if(bench){
  const b=bench.at(todayIso),invested=flows.reduce((a,f)=>a+f.amount,0),diff=value-b;
  out.push(row(`Même argent en ${bench.label}`,"Versements placés à leur date",eur2(b),null),
   row(diff>=0?'Le PEA devance l\'indice':'Le PEA est derrière l\'indice',invested>0?`Indice : ${pc(b/invested-1)} sur les versements`:'',(diff>=0?'+':'−')+eur2(Math.abs(diff)),diff>=0));
 }
 $('iPerfNote').textContent=bench?'Indice de repère : ETF monde en euros, hors frais et fiscalité':'';
 $('iPerfRows').replaceChildren(...out);
}
