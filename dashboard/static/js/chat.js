/* Assistant panel. */
import { PAGES } from './consts.js';
import { $, el } from './dom.js';
import { esc, mlabel } from './format.js';
import { NONE, all, filtering, hooks, page, range, sel, txf } from './state.js';

const SUGGEST={
 overview:["Fais-moi un point sur mon patrimoine","Comment évolue mon épargne ces derniers mois ?","Puis-je me payer un voyage à 600 € en mars ?"],
 budget:["Où puis-je réduire mes dépenses ce mois-ci ?","Pourquoi mon budget Divers est-il dépassé ?","Compare ce mois à mes moyennes"],
 transactions:["Y a-t-il des dépenses inhabituelles ce mois-ci ?","Quelles transactions n'ont pas de catégorie ?"],
 invest:["Simule 50 € par mois sur mon PEA pendant 10 ans","Que faut-il savoir avant d'acheter mon premier ETF ?"],
 future:["Analyse la stratégie","Quel ETF pour le PEA ?","Salaire nécessaire pour acheter en 2032","Effet de 100 € d'épargne en plus par mois"],
 trip:["Où en est mon budget voyage ?","Combien dois-je mettre de côté par mois ?","Quelles nuits me reste-t-il à réserver ?","Classe mes dépenses non classées du voyage"],
 goals:["Où en sont mes tirelires ?","Quelle tirelire dois-je remplir en premier ?"],
 recurring:["Quels abonnements pourrais-je résilier ?","Combien me coûtent mes abonnements par an ?"]};

let chatSession=null,chatBusy=false;

const msgs=$('msgs');

const fmt=t=>esc(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>');

function say(text,cls){const d=el('div',{className:'m '+cls});if(cls==='bot')d.innerHTML=fmt(text);else d.textContent=text;msgs.append(d);msgs.scrollTop=msgs.scrollHeight;return d}

function chatStart(){
 chatSession=null;msgs.replaceChildren();
 const box=el('div',{className:'sugg'},[el('p',{textContent:'Quelques idées :'})]);
 (SUGGEST[page]||SUGGEST.overview).forEach(t=>box.append(el('button',{type:'button',textContent:t,onclick:()=>chatAsk(t)})));
 msgs.append(box);
}

/* what the user is looking at, so "this month" or "this page" means the same for the assistant */
function context(){
 const m=all?mlabel(all.months[sel].month,true):'',parts=[`page « ${PAGES[page]} »`];
 if(['overview','budget','transactions','review'].includes(page)&&m)parts.push(`mois affiché : ${m} (${all.months[sel].month})`);
 if(['overview','assets'].includes(page))parts.push(`période des graphiques : ${range} mois`);
 if(page==='transactions'&&filtering()){
  const f=[txf.q&&`recherche « ${txf.q} »`,txf.cat&&`catégorie ${txf.cat===NONE?'(aucune)':txf.cat}`,txf.bud&&`budget ${txf.bud===NONE?'(aucun)':txf.bud}`,
   txf.type!=='all'&&`type ${txf.type}`,txf.period==='custom'?`du ${txf.from} au ${txf.to}`:txf.period!=='month'&&`période ${txf.period}`].filter(Boolean);
  parts.push('filtres : '+f.join(', '));
 }
 return `(Contexte : l'utilisateur consulte le dashboard, ${parts.join(' ; ')}. dashboard_view donne ce que montre chaque onglet, dashboard_action fait ce que font ses formulaires.)\n`;
}

export async function chatAsk(text){
 text=(text||'').trim();if(!text||chatBusy)return;
 msgs.querySelector('.sugg')?.remove();
 say(text,'me');$('chatQ').value='';$('chatQ').style.height='';
 chatBusy=true;$('chatSend').disabled=true;const w=say('…','bot wait');
 try{
  const r=await fetch('/chat/ask',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:context()+text,session:chatSession})});
  const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);
  chatSession=j.session;w.className='m bot';w.innerHTML=fmt(j.answer||'(pas de réponse)');
  // the assistant may have changed data: its writes made the server drop its cache, so load again
  // (same month and page) to show the app as it is now
  hooks.reload();
 }catch(e){w.className='m err';w.textContent='Erreur : '+e.message}
 chatBusy=false;$('chatSend').disabled=false;msgs.scrollTop=msgs.scrollHeight;
}

// On a phone the keyboard shrinks the visible area but not the layout viewport: size the panel to what is visible.
function fit(){const v=window.visualViewport;if(!v)return;$('chat').style.setProperty('--vvh',v.height+'px');$('chat').style.transform=`translateY(${v.offsetTop}px)`;msgs.scrollTop=msgs.scrollHeight}
window.visualViewport?.addEventListener('resize',fit);window.visualViewport?.addEventListener('scroll',fit);

export function chatToggle(open){document.body.classList.toggle('chat-open',open);if(open)fit();$('chat').hidden=!open;$('chatOpen').hidden=open;if(open){if(!msgs.children.length)chatStart();$('chatQ').focus()}}

$('chatOpen').onclick=()=>chatToggle(true);$('chatClose').onclick=()=>chatToggle(false);$('chatNew').onclick=chatStart;

$('chatForm').onsubmit=e=>{e.preventDefault();chatAsk($('chatQ').value)};

$('chatQ').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!/Mobi|Android/.test(navigator.userAgent)){e.preventDefault();chatAsk($('chatQ').value)}});

$('chatQ').addEventListener('input',e=>{e.target.style.height='auto';e.target.style.height=e.target.scrollHeight+'px'});

addEventListener('keydown',e=>{if(e.key==='Escape'&&!$('chat').hidden)chatToggle(false)});

// The floating button steps aside while reading (scrolling down) and comes back on the way up,
// at the very top, at the very bottom, or when it takes keyboard focus.
let lastY=scrollY;
addEventListener('scroll',()=>{
 const y=scrollY,fab=$('chatOpen');
 if(Math.abs(y-lastY)<6)return;
 const atBottom=innerHeight+y>=document.documentElement.scrollHeight-8;
 fab.classList.toggle('away',y>lastY&&y>80&&!atBottom);
 lastY=y;
},{passive:true});
$('chatOpen').addEventListener('focus',()=>$('chatOpen').classList.remove('away'));
