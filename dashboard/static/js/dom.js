/* DOM and Chart.js helpers. */
import { icon } from './format.js';
import { charts } from './state.js';

export const $=id=>document.getElementById(id);

export const css=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim();

/* A row with the class "click" opens something: it is reachable with Tab and opens with Enter or
   Space like a link (see the keydown handler below), unless it says otherwise. */
export function el(tag,props={},kids=[]){const e=document.createElement(tag);for(const k in props){if(k.startsWith('aria-'))e.setAttribute(k,props[k]);else e[k]=props[k]}
 if(/(^| )click( |$)/.test(props.className||'')){if(!('tabIndex' in props))e.tabIndex=0;if(!('role' in props))e.setAttribute('role','link')}
 kids.forEach(k=>e.append(k));return e}

addEventListener('keydown',e=>{const t=e.target;if((e.key==='Enter'||e.key===' ')&&t instanceof HTMLElement&&t.classList.contains('click')&&!e.defaultPrevented&&!t.onkeydown){e.preventDefault();t.click()}});

/* monotone curves: between two points a line never goes above or below both (a smooth curve
   with tension would draw dips and peaks that are not in the data) */
if(globalThis.Chart){Chart.defaults.elements.line.cubicInterpolationMode='monotone';Chart.defaults.font.family='Manrope,system-ui,sans-serif';Chart.defaults.font.weight=600}

/* One look for every chart: theme colours, dashed faint grid, dark tooltip, soft gradient under filled lines. */
function theme(){
 const D=Chart.defaults,mute=css('--mute');
 D.color=mute;D.borderColor=css('--line');D.font.size=11.5;
 D.scale.grid.color=css('--line');D.scale.grid.tickBorderDash=[3,4];D.scale.border.dash=[3,4];
 const t=D.plugins.tooltip;
 Object.assign(t,{backgroundColor:css('--fg'),titleColor:css('--bg'),bodyColor:css('--bg'),footerColor:css('--bg'),padding:12,cornerRadius:10,boxPadding:5,usePointStyle:true,titleFont:{weight:700,size:12.5},bodyFont:{weight:600,size:12.5}});
 D.elements.point.hoverBorderWidth=3;D.elements.bar.borderRadius=5;D.elements.bar.borderSkipped=false;
}
const hex=c=>/^#[0-9a-f]{6}$/i.test(c||'');
const fade=color=>c=>{const{ctx,chartArea}=c.chart;if(!chartArea)return color+'22';const g=ctx.createLinearGradient(0,chartArea.top,0,chartArea.bottom);g.addColorStop(0,color+'40');g.addColorStop(1,color+'00');return g};

export function mk(id,cfg){
 if(charts[id])charts[id].destroy();
 theme();
 (cfg.data.datasets||[]).forEach(s=>{if(s.fill===true&&hex(s.borderColor)&&(cfg.type||s.type)!=='bar')s.backgroundColor=fade(s.borderColor)});
 charts[id]=new Chart($(id),cfg);
}

export function pill(id,text,good){const e=$(id);e.textContent=text||' ';e.className='pill'+(good===true?' up':good===false?' down':good==='warn'?' warn':'')}

export const skel=(n=3)=>Array.from({length:n},()=>el('div',{className:'skel'}));

export function fail(box,msg,retry){box.replaceChildren(el('div',{className:'empty'},[msg,el('button',{className:'btn small',type:'button',textContent:'Réessayer',onclick:retry})]))}

/* A letter on a tint taken from the name, so the same category or account always looks the same. */
const TINTS=['--c1','--c2','--c3','--c4','--c5','--c6'];
export function bubble(name,color){
 const b=el('div',{className:'bubble',textContent:icon(name)});
 const n=String(name||'?');let h=0;for(const ch of n)h=(h*31+ch.charCodeAt(0))>>>0;
 const v=TINTS[h%TINTS.length];
 b.style.background=color||`color-mix(in srgb,var(${v}) 15%,transparent)`;b.style.color=`var(${v})`;
 return b}

export function spark(values,color){
 const w=96,h=30,min=Math.min(...values),max=Math.max(...values),span=(max-min)||1;
 const pts=values.map((v,i)=>`${(i/(values.length-1||1))*w},${h-3-((v-min)/span)*(h-6)}`).join(' ');
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox',`0 0 ${w} ${h}`);svg.setAttribute('class','spark');
 const p=document.createElementNS(ns,'polyline');p.setAttribute('points',pts);p.setAttribute('stroke',color);svg.append(p);return svg;
}

export function legend2(id,items){const box=$(id);box.replaceChildren(...items.map(([n,c])=>{const i=el('i');i.style.background=css(c);return el('span',{},[i,n])}))}

/* Status icons (SVG, drawn in the page's colours) for alerts, insights and to-dos. The key is the
   historical emoji of the item or one of: alert, info, up, down, check, search. */
const PATHS={alert:'<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/>',info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.5h.01"/>',
 up:'<path d="M4 16l6-6 4 4 6-7"/><path d="M15 7h5v5"/>',down:'<path d="M4 8l6 6 4-4 6 7"/><path d="M15 17h5v-5"/>',
 check:'<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.8 2.8L16 9.5"/>',search:'<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4 4"/>'};
const KIND={'🚨':'alert','⚠️':'alert','🛟':'alert','!':'alert','🔍':'search','?':'search','📈':'up','🔺':'up','💰':'up','📉':'down','✅':'check','✓':'check'};
export const glyph=e=>`<svg viewBox="0 0 24 24" aria-hidden="true">${PATHS[KIND[e]||(PATHS[e]?e:'info')]}</svg>`;
