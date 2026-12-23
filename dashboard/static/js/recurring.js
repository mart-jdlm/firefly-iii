/* Récurrent page: upcoming payments, subscriptions, piggy banks. */
import { json } from './api.js';
import { $, bubble, el, fail, pill } from './dom.js';
import { eur, eur2 } from './format.js';
import { memo, page } from './state.js';
import { PER_MONTH, billCost, sortBills } from './logic.js';
import { openBill } from './manage.js';

const FREQ={monthly:'Mensuel',yearly:'Annuel',weekly:'Hebdo',quarterly:'Trimestriel','half-year':'Semestriel'};

let billSort='cost';

/* The next payments only: three months of monthly bills would push the list of bills far down. */
const UPCOMING=5;
let allUpcoming=false;

export async function renderRecurring(){
 let d=memo.bills;
 try{if(!d)d=memo.bills=await json('/api/bills')}catch(e){fail($('upcoming'),'Prélèvements indisponibles',renderRecurring);fail($('billList'),'Abonnements indisponibles',renderRecurring);return}
 if(page!=='recurring')return;
 const today=new Date();today.setHours(12,0,0,0);
 const days=s=>Math.round((new Date(s+'T12:00:00')-today)/864e5);
 const in30=d.upcoming.filter(u=>days(u.date)<=30);
 const monthly=d.bills.reduce((a,b)=>a+b.amount*(PER_MONTH[b.frequency]||1),0);
 $('rNext').textContent=eur2(in30.reduce((a,u)=>a+u.amount,0));pill('rNextN',`${in30.length} prélèvement${in30.length>1?'s':''}`);
 $('rMonth').textContent=eur2(monthly);pill('rMonthN',`${d.bills.length} abonnement${d.bills.length>1?'s':''}`);
 $('rYear').textContent=eur(monthly*12);
 const shown=allUpcoming?d.upcoming:d.upcoming.slice(0,UPCOMING),more=d.upcoming.length-UPCOMING;
 $('upcoming').replaceChildren(...(d.upcoming.length?shown.map(u=>{
  const dt=new Date(u.date+'T12:00:00'),n=days(u.date);
  const date=el('div',{className:'date'},[el('div',{},[el('b',{textContent:dt.getDate()}),el('small',{textContent:new Intl.DateTimeFormat('fr-FR',{month:'short'}).format(dt).replace('.','')})])]);
  const bill=d.bills.find(b=>b.name===u.name);
  return el('div',{className:'item'+(bill?' click':''),...(bill?{title:'Modifier',onclick:()=>openBill(bill)}:{})},[date,el('span',{className:'name'},[u.name,el('small',{textContent:n<=0?"aujourd'hui":n===1?'demain':`dans ${n} jours`})]),el('span',{className:'amt',textContent:eur2(u.amount)})]);
 }):[el('div',{className:'empty',textContent:'Rien de prévu'})]),
  ...(more>0?[el('button',{className:'btn small',type:'button',textContent:allUpcoming?'Réduire':`Afficher les ${more} suivants`,'aria-expanded':String(allUpcoming),onclick:()=>{allUpcoming=!allUpcoming;renderRecurring()}})]:[]));
 document.querySelectorAll('#bSort button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.s===billSort));
 const sorted=sortBills(d.bills,billSort);
 const billRows=[];let lastFreq=null;
 sorted.forEach(b=>{
  if(billSort==='freq'&&b.frequency!==lastFreq){lastFreq=b.frequency;billRows.push(el('div',{className:'sep',textContent:FREQ[b.frequency]||b.frequency}))}
  billRows.push(el('div',{className:'item click',title:'Modifier',onclick:()=>openBill(b)},[bubble(b.name),el('span',{className:'name'},[b.name,el('small',{textContent:(FREQ[b.frequency]||b.frequency)+' · '+(b.min===b.max?eur2(b.min):`${eur2(b.min)} à ${eur2(b.max)}`)})]),el('span',{className:'chip',textContent:FREQ[b.frequency]||b.frequency}),el('span',{className:'amt',textContent:eur2(billCost(b))+'/mois'})]));
 });
 $('billList').replaceChildren(...(billRows.length?billRows:[el('div',{className:'empty',textContent:'Aucun abonnement déclaré'})]));
}

$('billAdd').onclick=()=>openBill(null);
$('bSort').addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;billSort=b.dataset.s;renderRecurring()});
