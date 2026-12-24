/* Overview page: net worth, split, insights and alerts. */
import { json } from './api.js';
import { $, css, el, fail, mk, pill, glyph } from './dom.js';
import { eur, eur2, mlabel, sign } from './format.js';
import { NONE, all, charts, gotoTransactions, memo, page, range, setSel, shown } from './state.js';
import { toast } from './edit.js';
import { computeAlerts, computeInsights, extraAlerts, monthLeft } from './logic.js';

function setHero(i){
 const rows=shown(),r=rows[i],ref=rows[0].net_worth.total-rows[0].change;
 $('nw').textContent=eur(r.net_worth.total);
 const d=r.net_worth.total-ref,p=ref?d/Math.abs(ref)*100:0;
 pill('nwDelta',`${sign(d)}${ref?` (${p>=0?'+':'−'}${Math.abs(p).toFixed(1).replace('.',',')} %)`:''}`,d>=0);
 $('nwWhen').textContent=i===rows.length-1?`depuis ${range===12?'1 an':range===24?'2 ans':range+' mois'}`:`${mlabel(r.month,true)} · depuis le début`;
}

const crosshair={id:'crosshair',afterDatasetsDraw(c){const a=c.tooltip?.getActiveElements?.();if(!a||!a.length)return;
 const{ctx,chartArea:{top,bottom}}=c,x=a[0].element.x;ctx.save();ctx.strokeStyle=css('--mute');ctx.globalAlpha=.4;ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();ctx.restore()}};

export function renderOverview(){
 const rows=shown(),line=css('--accent');
 setHero(rows.length-1);
 const ctx=$('cNw').getContext('2d'),h=$('cNw').parentElement.clientHeight||260;
 const g=ctx.createLinearGradient(0,0,0,h);g.addColorStop(0,css('--accent2'));g.addColorStop(1,'transparent');
 mk('cNw',{type:'line',plugins:[crosshair],data:{labels:rows.map(r=>mlabel(r.month)),datasets:[{data:rows.map(r=>r.net_worth.total),borderColor:line,backgroundColor:g,fill:true,tension:.25,borderWidth:2.5,pointRadius:0,pointHoverRadius:6,pointHoverBackgroundColor:line,pointHoverBorderColor:css('--card'),pointHoverBorderWidth:3}]},
  options:{responsive:true,maintainAspectRatio:false,animation:false,layout:{padding:{left:8,right:8,top:8}},interaction:{mode:'index',intersect:false},
   plugins:{legend:{display:false},tooltip:{enabled:false}},
   scales:{x:{grid:{display:false},border:{display:false},ticks:{color:css('--mute'),maxRotation:0,autoSkip:true,maxTicksLimit:7}},y:{display:false,grace:'10%'}},
   onHover:(e,els)=>{if(els.length)setHero(els[0].index)}}});
 $('cNw').onmouseleave=()=>{charts.cNw.setActiveElements([]);charts.cNw.update();setHero(rows.length-1)};
 renderBank();renderLeft();renderInsights();renderAlerts();renderBills();
}

/* the bank: when it was last read, and a button to read it now */
let bankTimer=null;
const moment=iso=>new Intl.DateTimeFormat('fr-FR',{day:'numeric',month:'long',hour:'2-digit',minute:'2-digit'}).format(new Date(iso));

function showBank(s){
 $('bank').hidden=!s.available;
 $('bankBtn').disabled=s.running;
 $('bankBtn').textContent=s.running?'En cours…':'Mettre à jour';
 $('bankNote').textContent=s.running?'Lecture de la banque, jusqu\'à quelques minutes'
  :s.error&&s.at?`${moment(s.at)} : ${s.error}`
  :s.ok&&s.at&&(!s.asked||new Date(s.asked)-new Date(s.at)<60000*15)?`${moment(s.at)} : ${s.new?`${s.new} nouvelle${s.new>1?'s':''} opération${s.new>1?'s':''}`:'rien de nouveau'}`
  :s.asked?`Dernière lecture le ${moment(s.asked)}`:'Jamais lue';
}

/* asks until the import is over, then loads the new figures */
function followBank(){
 clearTimeout(bankTimer);
 bankTimer=setTimeout(async()=>{
  let s;
  try{s=await json('/api/sync')}catch(e){followBank();return}
  showBank(s);
  if(s.running){followBank();return}
  toast(s.error||(s.new?`${s.new} nouvelle${s.new>1?'s':''} opération${s.new>1?'s':''}`:'Aucune nouvelle opération'),!!s.error);
  $('refresh').click();
 },3000);
}

async function renderBank(){
 $('bankBtn').onclick=async()=>{
  try{
   const r=await fetch('/api/sync',{method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'dashboard'},body:'{"action":"start"}'});
   const s=await r.json();
   if(!r.ok)throw new Error(s.error||'erreur '+r.status);
   showBank(s);followBank();
  }catch(e){toast(e.message,true)}
 };
 try{const s=await json('/api/sync');showBank(s);if(s.running)followBank()}catch(e){$('bank').hidden=true}
}

/* what is left to spend in this month's budgets */
async function renderLeft(){
 const month=all.months[all.months.length-1].month;
 let budgets,bills=null;
 try{budgets=memo.bud[month]||(memo.bud[month]=await json('/api/budgets?month='+month))}catch(e){fail($('ovLeft'),'Budgets indisponibles',renderLeft);return}
 try{bills=memo.bills||(memo.bills=await json('/api/bills'))}catch(e){}
 if(page!=='overview')return;
 const m=monthLeft(budgets,bills?.upcoming,new Date());
 if(!m){$('ovLeft').replaceChildren(el('div',{className:'empty',textContent:'Aucun plafond de budget ce mois-ci'}));return}
 const open=()=>{setSel(all.months.length-1);location.hash='#/budget'};
 $('ovLeft').replaceChildren(
  el('div',{className:'kpi'+(m.left<0?' down':''),textContent:m.left<0?`−${eur(-m.left)}`:eur(m.left)}),
  el('p',{className:'note',textContent:(m.left<0?`Budgets dépassés au total : ${eur(m.spent)} dépensés sur ${eur(m.limit)} prévus.`
    :`Soit ${eur(m.perDay)} par jour sur ${m.days} jour${m.days>1?'s':''}. ${eur(m.spent)} dépensés sur ${eur(m.limit)} prévus.`)
    +(m.due?` Prélèvements encore à venir ce mois-ci : ${eur2(m.due)}.`:'')}),
  el('div',{className:'list'},m.rows.map(r=>el('div',{className:'item click',tabIndex:0,role:'link',title:'Voir le budget',onclick:open,onkeydown:e=>{if(e.key==='Enter')open()}},[
   el('span',{className:'name',textContent:r.name}),el('span',{className:'amt'+(r.left<0?' down':''),textContent:r.left<0?`dépassé de ${eur(-r.left)}`:`reste ${eur(r.left)}`})]))));
}

async function renderInsights(){
 let bills=null;
 try{bills=memo.bills||(memo.bills=await json('/api/bills'))}catch(e){}
 const out=computeInsights(all.months,bills);
 $('insights').replaceChildren(...(out.length?out.map(([e,h])=>{const d=el('span',{className:'name'});d.innerHTML=h;d.style.whiteSpace='normal';return el('div',{className:'item'},[el('div',{className:'bubble',innerHTML:glyph(e)}),d])}):[el('div',{className:'empty',textContent:'Pas encore assez de données'})]));
}

/* alerts: budgets near or over their limit, bills due soon, thin safety margin */
async function renderAlerts(){
 let budgets=null,bills=null,extra=null;
 try{const month=all.months[all.months.length-1].month;budgets=memo.bud[month]||(memo.bud[month]=await json('/api/budgets?month='+month))}catch(e){}
 try{bills=memo.bills||(memo.bills=await json('/api/bills'))}catch(e){}
 try{extra=memo.alerts||(memo.alerts=await json('/api/alerts'))}catch(e){}
 const{items,budgetCount}=computeAlerts({budgets,bills,months:all.months,now:new Date()});
 items.push(...extraAlerts(extra));
 document.querySelectorAll('[data-page=budget] .badge').forEach(b=>{b.hidden=!budgetCount;b.textContent=budgetCount});
 if(page!=='overview')return;
 $('alerts').hidden=!items.length;
 $('alertList').replaceChildren(...items.map(([e,cls,title,text,link])=>el('div',link?{className:'item alert click '+cls,title:link.page?'Ouvrir la page':'Voir les transactions',tabIndex:0,role:'link',onclick:()=>openLink(link),onkeydown:ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();openLink(link)}}}:{className:'item alert '+cls},[el('div',{className:'bubble',innerHTML:glyph(e)}),el('span',{className:'name'},[el('b',{textContent:title}),el('small',{textContent:text})])])));
}

function openLink({month,cat,q,page:to}){
 if(to){location.hash='#/'+to;return}
 const i=all.months.findIndex(m=>m.month===month);
 if(i>=0)setSel(i);
 gotoTransactions({cat:cat==='none'?NONE:cat||'',q:q||''});
}


/* the next four payments, from the same bills as the Récurrent tab */
async function renderBills(){
 let d=null;
 try{d=memo.bills||(memo.bills=await json('/api/bills'))}catch(e){fail($('ovBills'),'Prélèvements indisponibles',renderBills);return}
 if(page!=='overview')return;
 const today=new Date();today.setHours(12,0,0,0);
 const days=s=>Math.round((new Date(s+'T12:00:00')-today)/864e5);
 $('ovBills').replaceChildren(...(d.upcoming.length?d.upcoming.slice(0,4).map(u=>{const n=days(u.date);
  return el('div',{className:'item'},[el('span',{className:'name'},[u.name,el('small',{textContent:n<=0?"aujourd'hui":n===1?'demain':`dans ${n} jours`})]),el('span',{className:'amt',textContent:eur2(u.amount)})])}):[el('div',{className:'empty',textContent:'Rien de prévu'})]));
}
