/* Voyage page: a trip's budget, what is booked, what is spent on the spot, and the pace against the plan. */
import { json } from './api.js';
import { $, bubble, css, el, fail, mk, pill } from './dom.js';
import { clean, dlabel, eur, eur2, sign } from './format.js';
import { charts, gotoTransactions, memo, page } from './state.js';

const day=s=>new Intl.DateTimeFormat('fr-FR',{day:'numeric',month:'short'}).format(new Date(s+'T12:00:00'));

const plural=(n,w)=>`${n} ${w}${n>1?'s':''}`;

export async function renderTrip(){
 let d=memo.trip;
 try{if(!d)d=memo.trip=await json('/api/trip')}catch(e){fail($('tMain'),'Voyage indisponible',renderTrip);return}
 if(page!=='trip')return;
 $('tConfig').hidden=d.configured;$('tMain').hidden=!d.configured;
 if(!d.configured)return;
 const over=d.remaining<0,share=Math.min(d.spent/d.budget*100,100);
 $('tName').textContent=`${d.name} · ${day(d.start)} au ${day(d.end)}`;
 $('tLeft').textContent=over?`−${eur(-d.remaining)}`:eur(d.remaining);
 $('tWhen').textContent=over?' de dépassement':' restants sur '+eur(d.budget);
 const state=d.status==='before'?[d.days_to_go?`Départ dans ${plural(d.days_to_go,'jour')}`:'Départ demain',null]
  :d.status==='during'?[`Jour ${d.day} sur ${d.days}`,over?false:d.ahead>0?'warn':true]:['Voyage terminé',over?false:true];
 pill('tState',...state);
 const bar=$('tTrack').firstChild;bar.style.cssText=`width:${share}%;background:${over?css('--down'):share>85?css('--c5'):css('--accent')}`;
 $('tTrackNote').textContent=`${eur(d.spent)} dépensés sur ${eur(d.budget)} · ${Math.round(d.spent/d.budget*100)} %`;
 $('tBudget').textContent=eur(d.budget);pill('tBudgetN',`${eur(d.daily_budget)} par jour sur place`);
 const booked=d.rows.filter(r=>r.booked).length;
 $('tBooked').textContent=eur(d.booked);pill('tBookedN',booked?plural(booked,'réservation'):d.tag?`étiquette « ${d.tag} »`:'aucune');
 $('tOnsite').textContent=eur(d.onsite);
 if(d.status==='during')pill('tOnsiteN',`Aujourd'hui ${eur(d.today_spent)} sur ${eur(d.today_allowance)}`,d.today_spent<=d.today_allowance);
 else pill('tOnsiteN',d.status==='before'?'pas encore parti':d.ahead>0?`${sign(d.ahead)} vs prévu`:'sous le prévu',d.status==='before'?null:d.ahead<=0);
 const p=d.piggy;$('tPiggy').hidden=!p;
 if(p){const pct=Math.min(p.saved/p.target*100,100);$('tPiggyBar').style.cssText=`width:${pct}%;background:${pct>=100?css('--up'):css('--accent')}`;
  $('tPiggyNote').textContent=`${p.name} : ${eur(p.saved)} épargnés sur ${eur(p.target)}`+(p.saved<d.budget?` · il manque ${eur(d.budget-p.saved)} pour couvrir le budget`:'')}
 renderPace(d);
 const cats=d.categories,max=cats.length?cats[0][1]:1,rows=[];
 cats.forEach(([n,v],i)=>{const c=css(['--c1','--c2','--c3','--c4','--c5','--c6'][i%6]),dot=el('span',{className:'dot'});dot.style.background=c;
  rows.push(el('div',{className:'item click',title:'Voir les transactions',onclick:()=>gotoTransactions({cat:n==='(sans catégorie)'?'__none__':n})},[dot,el('span',{className:'name',textContent:n}),el('span',{className:'amt',textContent:eur(v)})]));
  const sub=el('div',{className:'sub'},[el('span')]);sub.firstChild.style.cssText=`width:${v/max*100}%;background:${c}`;rows.push(sub)});
 $('tCats').replaceChildren(...(rows.length?rows:[el('div',{className:'empty',textContent:'Aucune dépense pour le moment'})]));
 $('tRowsNote').textContent=d.tag?`Les dépenses des dates du voyage, plus tout ce qui porte l'étiquette « ${d.tag} », même avant le départ.`:'Les dépenses des dates du voyage.';
 $('tRows').replaceChildren(...(d.rows.length?d.rows.map(t=>el('div',{className:'item click',title:'Voir la transaction',onclick:()=>gotoTransactions({q:t.description})},
  [bubble(t.category||t.description),el('span',{className:'name'},[clean(t.description),el('small',{textContent:`${day(t.date)}${t.category?' · '+t.category:''}${t.booked?' · réservé avant le départ':''}`})]),el('span',{className:'amt',textContent:eur2(t.amount)})])):[el('div',{className:'empty',textContent:'Rien pour le moment : étiquette tes réservations « '+(d.tag||'japon')+' » dans Firefly III'})]));
}

function renderPace(d){
 const s=d.series,pace=$('tPace');
 if(d.status==='before'){
  pace.hidden=false;
  $('tPaceNote').textContent=`Une fois les réservations payées, il reste ${eur(d.budget-d.booked)} pour ${plural(d.days,'jour')} sur place, soit ${eur2(d.daily_budget)} par jour.`;
 }else{
  pace.hidden=false;
  const gap=d.ahead;
  $('tPaceNote').textContent=(Math.abs(gap)<1?'Pile sur le rythme prévu.':gap>0?`${eur(gap)} de plus que le rythme prévu (${eur2(d.daily_budget)} par jour).`:`${eur(-gap)} de moins que le rythme prévu (${eur2(d.daily_budget)} par jour).`)
   +(d.status==='during'?` À ce rythme, le voyage coûterait ${eur(d.projected)} au total${d.projected>d.budget?', soit '+eur(d.projected-d.budget)+' de trop':''}.`:'');
 }
 if(!d.onsite&&d.status==='before'){if(charts.cTrip){charts.cTrip.destroy();delete charts.cTrip}$('cTrip').parentElement.hidden=true;return}
 $('cTrip').parentElement.hidden=false;
 mk('cTrip',{type:'line',data:{labels:s.map(x=>x.date),datasets:[
  {label:'Dépensé',data:s.map(x=>x.spent),borderColor:css('--accent'),backgroundColor:css('--accent2'),fill:true,tension:.15,borderWidth:2.5,pointRadius:0,pointHoverRadius:5,spanGaps:false},
  {label:'Rythme prévu',data:s.map(x=>x.target),borderColor:css('--c7'),borderDash:[5,4],tension:0,borderWidth:2,pointRadius:0,pointHoverRadius:4}]},
  options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:'index',intersect:false},
   plugins:{legend:{display:false},tooltip:{backgroundColor:css('--fg'),titleColor:css('--bg'),bodyColor:css('--bg'),padding:10,cornerRadius:10,callbacks:{title:c=>dlabel(c[0].label),label:c=>` ${c.dataset.label} : ${eur(c.parsed.y)}`}}},
   scales:{x:{grid:{display:false},border:{display:false},ticks:{color:css('--mute'),maxRotation:0,autoSkip:true,maxTicksLimit:8,callback:function(v){return day(this.getLabelForValue(v))}}},y:{beginAtZero:true,grid:{color:css('--line')},border:{display:false},ticks:{color:css('--mute'),callback:v=>eur(v),maxTicksLimit:5}}}}});
}
