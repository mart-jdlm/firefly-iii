/* Patrimoine · Par compte: one account at a time, its balance day by day, what came in and went
   out, where it went, and every operation with the balance after it. */
import { json } from './api.js';
import { GROUPS } from './consts.js';
import { $, bubble, css, el, fail, mk, pill, skel } from './dom.js';
import { clean, esc, eur, eur2, mlabel, sign } from './format.js';
import { accountKey, accountStats, matches } from './logic.js';
import { openTransaction, openValue } from './manage.js';
import { memo, page } from './state.js';

const PAGE = 100;
const f = { span: 12, q: '', type: 'all', key: '' };
let current = null, limit = PAGE, list = null;

/* The account of the route (#/account/16), else the everyday account holding the most. */
const routeId = () => location.hash.split('/')[2] || '';
const day = d => new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'short', year: 'numeric' }).format(new Date(d + 'T12:00:00'));
const fromDate = n => { const t = new Date(); return new Date(t.getFullYear(), t.getMonth() - n + 1, 1).toLocaleDateString('sv-SE'); };

export async function renderAccount() {
  try { list = memo.accounts = memo.accounts || await json('/api/accounts'); }
  catch (e) { fail($('acList'), 'Comptes indisponibles', renderAccount); return; }
  const order = GROUPS.map(([k]) => k);
  const sorted = [...list].sort((a, b) => order.indexOf(a.group) - order.indexOf(b.group) || b.balance - a.balance);
  let id = routeId();
  if (!sorted.some(a => a.id === id)) id = sorted[0]?.id;
  if (!id) { $('acList').replaceChildren(el('div', { className: 'empty', textContent: 'Aucun compte' })); return; }
  const sel = $('acSel');
  sel.replaceChildren(...GROUPS.map(([k, n]) => sorted.filter(a => a.group === k)).map((g, i) => g.length
    ? el('optgroup', { label: GROUPS[i][1] }, g.map(a => el('option', { value: a.id, textContent: `${a.name} · ${eur(a.balance)}` }))) : null).filter(Boolean));
  sel.value = id;
  if (current?.id !== id) { Object.assign(f, { q: '', type: 'all', key: '' }); limit = PAGE; }
  let data = memo.account?.[id];
  if (!data) {
    ['acBal', 'acIn', 'acOut'].forEach(k => { $(k).textContent = '—'; });
    $('acList').replaceChildren(...skel(5));
    try { data = await json('/api/account?id=' + id); (memo.account = memo.account || {})[id] = data; }
    catch (e) { fail($('acList'), 'Impossible de charger le compte', renderAccount); return; }
    if (page !== 'account' || (routeId() && routeId() !== id)) return;
  }
  current = data;
  draw();
}

function draw() {
  const d = current, opened = d.opened && d.opened > fromDate(f.span) ? d.opened : null;
  const from = opened || fromDate(f.span), s = accountStats(d, from, clean);
  const months = monthsBetween(from);
  document.querySelectorAll('#acSpan button').forEach(b => b.setAttribute('aria-pressed', String(+b.dataset.m === f.span)));
  const spanTxt = opened ? `depuis l'ouverture (${day(opened)})` : `sur ${f.span === 12 ? '1 an' : f.span === 24 ? '2 ans' : f.span === 36 ? '3 ans' : f.span + ' mois'}`;
  const group = GROUPS.find(([k]) => k === d.group);
  $('acMeta').textContent = [group?.[1], d.opened && `ouvert le ${day(d.opened)}`, d.iban, d.last_activity && `dernière opération le ${day(d.last_activity)}`].filter(Boolean).join(' · ');
  $('acValue').hidden = !d.life;
  $('acValue').onclick = () => openValue({ name: d.name, balance: d.balance });

  $('acBal').textContent = eur(d.balance);
  pill('acBalD', `${sign(s.change)} ${spanTxt}`, Math.abs(s.change) < 1 ? null : s.change > 0);
  $('acIn').textContent = eur(s.in);
  pill('acInD', `${eur(s.in / months)} par mois en moyenne`, null);
  $('acOut').textContent = eur(s.out);
  pill('acOutD', `${eur(s.out / months)} par mois en moyenne`, null);

  balanceChart(s);
  flowChart(s, months);
  breakdown('acOutBy', s.outBy, s.out, '--c2', 'Aucune sortie sur la période');
  breakdown('acInBy', s.inBy, s.in, '--up', 'Aucune entrée sur la période');
  $('acPayees').replaceChildren(...(s.payees.length ? s.payees.slice(0, 8).map(p => el('div', { className: 'item click', title: 'Voir ces opérations', onclick: () => filterBy({ q: p.name, key: '' }) },
    [bubble(p.name), el('span', { className: 'name' }, [p.name, el('small', { textContent: `${p.count} opération${p.count > 1 ? 's' : ''} · dernière le ${day(p.last)}` })]), el('span', { className: 'amt', textContent: eur(p.total) })]))
    : [el('div', { className: 'empty', textContent: 'Aucune dépense sur la période' })]));
  $('acBig').replaceChildren(...(s.big.length ? s.big.map(t => el('div', { className: 'item click', title: 'Modifier la transaction', onclick: () => openTransaction(t) },
    [el('span', { className: 'name' }, [clean(t.description), el('small', { textContent: `${day(t.date)} · ${accountKey(t)}` })]),
      el('span', { className: 'amt' + (t.signed > 0 ? ' in' : ''), textContent: (t.signed > 0 ? '+' : '−') + eur2(Math.abs(t.signed)) })]))
    : [el('div', { className: 'empty', textContent: 'Aucune opération sur la période' })]));
  operations(s.rows);
}

function monthsBetween(from) {
  const a = new Date(from + 'T12:00:00'), b = new Date();
  return Math.max(1, (b.getFullYear() - a.getFullYear()) * 12 + b.getMonth() - a.getMonth() + 1);
}

function balanceChart(s) {
  const pts = s.daily, line = css('--accent');
  $('acBalNote').textContent = pts.length ? `Plus bas ${eur(s.low[1])} le ${day(s.low[0])} · plus haut ${eur(s.high[1])} le ${day(s.high[0])} · moyenne ${eur(s.mean)}` : ' ';
  mk('cAcBal', { type: 'line', data: { labels: pts.map(p => p[0]), datasets: [{ data: pts.map(p => p[1]), borderColor: line, fill: true, clip: false, stepped: false, tension: 0, borderWidth: 2, pointRadius: 0, pointHoverRadius: 5, pointHoverBackgroundColor: line, pointHoverBorderColor: css('--card'), pointHoverBorderWidth: 3 }] },
    options: { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false },
      plugins: { legend: { display: false }, tooltip: { displayColors: false, callbacks: { title: i => day(i[0].label), label: c => ' Solde : ' + eur2(c.parsed.y) } } },
      scales: { x: { grid: { display: false }, border: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 7, callback(v) { const l = this.getLabelForValue(v); return mlabel(l.slice(0, 7)); } } },
        y: { min: s.low[1] < 0 && s.low[1] > -0.05 * s.high[1] ? 0 : undefined, border: { display: false }, ticks: { callback: v => eur(v), maxTicksLimit: 5 } } } } });
}

function flowChart(s, months) {
  const rows = s.months;
  $('acFlowNote').textContent = rows.length ? `En moyenne ${eur(s.in / months)} d'entrées et ${eur(s.out / months)} de sorties par mois` : 'Aucune opération sur la période';
  mk('cAcFlow', { type: 'bar', data: { labels: rows.map(r => mlabel(r.month)), datasets: [
    { type: 'line', label: 'Variation du solde', data: rows.map(r => Math.round((r.in - r.out) * 100) / 100), borderColor: css('--fg'), backgroundColor: css('--fg'), borderWidth: 2, pointRadius: 3, order: 0 },
    { label: 'Entrées', data: rows.map(r => r.in), backgroundColor: css('--up'), maxBarThickness: 22, order: 1 },
    { label: 'Sorties', data: rows.map(r => -r.out), backgroundColor: css('--c2'), maxBarThickness: 22, order: 1 }] },
    options: { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false },
      plugins: { legend: { display: false }, tooltip: { callbacks: { label: c => ` ${c.dataset.label} : ${c.dataset.label === 'Sorties' ? eur(-c.parsed.y) : c.dataset.label === 'Entrées' ? eur(c.parsed.y) : sign(c.parsed.y)}`,
        footer: i => { const r = rows[i[0].dataIndex]; return `${r.count} opération${r.count > 1 ? 's' : ''}`; } } } },
      scales: { x: { stacked: true, grid: { display: false }, border: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 12 } },
        y: { stacked: true, border: { display: false }, ticks: { callback: v => eur(v), maxTicksLimit: 6 } } } } });
}

function breakdown(id, rows, total, color, empty) {
  const max = rows[0]?.total || 1, out = [];
  rows.slice(0, 10).forEach(r => {
    const dot = el('span', { className: 'dot' }); dot.style.background = css(color);
    out.push(el('div', { className: 'item click' + (f.key === r.name ? ' on' : ''), title: 'Voir ces opérations', onclick: () => filterBy({ key: f.key === r.name ? '' : r.name, q: '' }) },
      [dot, el('span', { className: 'name', textContent: r.name }), el('span', { className: 'pct', textContent: total ? Math.round(r.total / total * 100) + ' %' : '' }), el('span', { className: 'amt fix', textContent: eur(r.total) })]));
    const bar = el('div', { className: 'sub' }, [el('span')]); bar.firstChild.style.cssText = `width:${r.total / max * 100}%;background:${css(color)}`; out.push(bar);
  });
  if (rows.length > 10) out.push(el('div', { className: 'note', textContent: `et ${rows.length - 10} autres pour ${eur(rows.slice(10).reduce((a, r) => a + r.total, 0))}` }));
  $(id).replaceChildren(...(out.length ? out : [el('div', { className: 'empty', textContent: empty })]));
}

function filterBy(change) {
  Object.assign(f, change); limit = PAGE; $('acQ').value = f.q; draw();
  $('acList').closest('section').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function operations(rows) {
  const shown = rows.filter(t => (f.type === 'all' || (f.type === 'in' ? t.signed > 0 : t.signed < 0)) && (!f.key || accountKey(t) === f.key)
    && (!f.q || matches(f.q, `${t.description} ${t.other || ''} ${t.category || ''} ${t.notes || ''} ${eur2(Math.abs(t.signed))}`)));
  document.querySelectorAll('#acType button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.t === f.type)));
  const filtered = f.q || f.key || f.type !== 'all';
  $('acReset').hidden = !filtered;
  const net = shown.reduce((a, t) => a + t.signed, 0);
  $('acTxNote').textContent = `${shown.length} opération${shown.length > 1 ? 's' : ''}${f.key ? ' · ' + f.key : ''}${filtered ? ' · solde ' + sign(net) : ''}`;
  if (!shown.length) { $('acList').replaceChildren(el('div', { className: 'empty', textContent: 'Aucune opération ne correspond' })); return; }
  const out = [], months = {};
  shown.forEach(t => { const m = t.date.slice(0, 7); months[m] = (months[m] || 0) + t.signed; });
  let last = '';
  shown.slice(0, limit).forEach(t => {
    const m = t.date.slice(0, 7);
    if (m !== last) { last = m; out.push(el('div', { className: 'day' }, [el('span', { textContent: mlabel(m, true) }), el('span', { textContent: sign(months[m]) })])); }
    const k = accountKey(t), sub = [t.date.slice(8) + '/' + t.date.slice(5, 7), k, t.type !== 'transfer' && !/^\(/.test(t.other || '') ? t.other : ''].filter(Boolean).join(' · ');
    const det = el('div', { className: 'det', hidden: true });
    det.innerHTML = `<b>Libellé</b> : ${esc(t.description)}<br><b>${esc(t.source)}</b> → <b>${esc(t.destination)}</b>` + (t.budget ? `<br><b>Budget</b> : ${esc(t.budget)}` : '') + (t.tags.length ? `<br><b>Étiquettes</b> : ${esc(t.tags.join(', '))}` : '') + (t.notes ? `<br><b>Note</b> : ${esc(t.notes)}` : '');
    if (t.type !== 'opening balance') det.append(el('div', { className: 'edit-row' }, [el('button', { className: 'btn small', type: 'button', textContent: 'Modifier ou supprimer', onclick: e => { e.stopPropagation(); openTransaction(t); } })]));
    const amt = el('span', { className: 'amt acc-amt' }, [el('b', { className: t.signed > 0 ? 'in' : '', textContent: (t.signed > 0 ? '+' : '−') + eur2(Math.abs(t.signed)) }), el('small', { textContent: eur2(t.balance) })]);
    const row = el('div', { className: 'tx', tabIndex: 0, role: 'button', 'aria-expanded': 'false' }, [bubble(t.type === 'transfer' ? 'virement' : t.category), el('div', { className: 'name' }, [el('b', { textContent: clean(t.description) }), el('small', { textContent: sub })]), amt]);
    const toggle = () => { det.hidden = !det.hidden; row.setAttribute('aria-expanded', String(!det.hidden)); };
    row.onclick = toggle; row.onkeydown = e => { if (e.target === row && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); toggle(); } };
    out.push(row, det);
  });
  if (shown.length > limit) out.push(el('div', { className: 'empty' }, [`${limit} opérations sur ${shown.length} affichées`, el('button', { className: 'btn small', type: 'button', textContent: 'Afficher plus', onclick: () => { limit += PAGE * 3; draw(); } })]));
  $('acList').replaceChildren(...out);
}

$('acSel').addEventListener('change', e => { location.hash = '#/account/' + e.target.value; });
$('acSpan').addEventListener('click', e => { const b = e.target.closest('button'); if (!b || !current) return; f.span = +b.dataset.m; limit = PAGE; draw(); });
$('acType').addEventListener('click', e => { const b = e.target.closest('button'); if (!b || !current) return; f.type = b.dataset.t; limit = PAGE; draw(); });
let typing = 0;
$('acQ').addEventListener('input', e => { f.q = e.target.value; clearTimeout(typing); typing = setTimeout(() => { limit = PAGE; if (current) draw(); }, 120); });
$('acReset').addEventListener('click', () => { Object.assign(f, { q: '', type: 'all', key: '' }); $('acQ').value = ''; limit = PAGE; draw(); });
