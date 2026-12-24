/* Voyage page, in three phases. Before: is the money ready, what is left to book, what each day on
   the spot may cost. During: what today still allows and the pace day after day. After: what the
   trip cost against the budget. Figures come from GET /api/trip (see trip.py); everything is edited
   on the page (see tripedit.js and lodging.js). */
import { json } from './api.js';
import { $, bubble, css, el, fail, mk, pill, glyph } from './dom.js';
import { clean, dlabel, eur, eur2 } from './format.js';
import { charts, gotoTransactions, memo, page } from './state.js';
import { postTrip, renderLodging } from './lodging.js';
import { toast } from './edit.js';
import { openAddExpense, openAttach, openEnvelope, openItem, openExpense, openSave, openTrip } from './tripedit.js';

const day = s => new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'short' }).format(new Date(s + 'T12:00:00'));
const longDay = s => new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'long', year: 'numeric' }).format(new Date(s + 'T12:00:00'));
const plural = (n, w) => `${n} ${w}${n > 1 ? 's' : ''}`;
const UNSORTED = 'Non classé';
const ROWS = 12;  // expenses on the spot shown before « Tout afficher »
let showAll = false;

export async function renderTrip() {
  let d = memo.trip;
  try { if (!d) { d = memo.trip = await json('/api/trip' + (memo.tripId ? '?id=' + memo.tripId : '')); memo.tripId = d.id || null; } } catch (e) { fail($('tMain'), 'Voyage indisponible : ' + e.message, renderTrip); return; }
  if (page !== 'trip') return;
  $('tConfig').hidden = d.configured; $('tMain').hidden = !d.configured;
  renderTabs(d); renderHistory(d);
  if (!d.configured) { $('tCreate').onclick = () => openTrip(null, reload); return; }
  const over = d.status === 'after';
  $('tLodge').hidden = over && !d.lodging.stays.length;
  $('tProgRows').closest('.card').hidden = over && !d.program.length;
  $('tEnvRows').closest('.card').hidden = over && !d.envelopes;
  renderHero(d); renderRoom(d); renderTiles(d); renderLodging(d, reload); renderProgram(d); renderEnvelopes(d); renderPace(d); renderSide(d); renderRows(d);
}

/* after a write: the trip again from the server (its cache was dropped) */
function reload() { memo.trip = null; memo.tripHistory = null; renderTrip(); }

/* one button per trip, and one to add another */
function renderTabs(d) {
  $('tTabs').hidden = !d.configured;
  if (!d.configured) return;
  const open = id => { memo.tripId = id; showAll = false; reload(); };
  $('tTabs').replaceChildren(...d.trips.map(t => el('button', { type: 'button', className: 'trip-tab' + (t.status === 'after' ? ' past' : ''), 'aria-pressed': t.id === d.id, onclick: () => open(t.id) }, [
    el('b', { textContent: t.name }), el('small', { textContent: `${t.status === 'during' ? 'en cours' : t.status === 'after' ? 'terminé' : day(t.start)} · ${eur(t.budget)}` })])),
  el('button', { type: 'button', className: 'trip-tab add', onclick: () => openTrip(d, reload, true) }, [el('b', { textContent: '＋' }), el('small', { textContent: 'Nouveau voyage' })]));
}

/* every trip already made, and what they add up to */
async function renderHistory(d) {
  $('tHist').hidden = true;
  if (!d.configured || !d.trips.some(t => t.status !== 'before')) return;
  let h;
  try { h = memo.tripHistory || (memo.tripHistory = await json('/api/trip/history')); } catch { return; }
  if (page !== 'trip' || !h.trips.length) return;
  const year = String(new Date().getFullYear()), mine = h.trips.filter(t => t.start.startsWith(year));
  const sum = list => list.reduce((a, t) => a + t.spent, 0), days = h.trips.reduce((a, t) => a + t.days, 0);
  const cats = {};
  h.trips.forEach(t => t.categories.forEach(([n, v]) => { cats[n] = (cats[n] || 0) + v; }));
  const ranked = Object.entries(cats).sort((a, b) => b[1] - a[1]).slice(0, 6), max = ranked.length ? ranked[0][1] : 1;
  const rows = [el('p', { className: 'split-total' }, [el('b', { textContent: eur(sum(mine)) }), ` en ${year} · ${plural(mine.length, 'voyage')}`]),
    el('p', { className: 'note', textContent: `${plural(h.trips.length, 'voyage')} suivi${h.trips.length > 1 ? 's' : ''} : ${eur(sum(h.trips))}, soit ${eur(sum(h.trips) / h.trips.length)} par voyage et ${eur(sum(h.trips) / days)} par jour.` })];
  const list = [];
  h.trips.forEach(t => list.push(el('div', { className: 'item click', tabIndex: 0, onclick: () => { memo.tripId = t.id; reload(); window.scrollTo(0, 0); } }, [
    el('span', { className: 'name' }, [t.name, el('small', { textContent: `${day(t.start)} ${t.start.slice(0, 4)} · ${plural(t.days, 'jour')} · ${eur(t.per_day)} par jour` })]),
    el('span', { className: 'amt', textContent: eur(t.spent) })])));
  list.push(el('div', { className: 'sep', textContent: 'Où part l\'argent en voyage' }));
  ranked.forEach(([n, v]) => {
    list.push(el('div', { className: 'item' }, [el('span', { className: 'name', textContent: n }), el('span', { className: 'amt', textContent: eur(v) })]));
    const bar = el('div', { className: 'sub' }, [el('span')]); bar.firstChild.style.cssText = `width:${Math.max(v, 0) / max * 100}%;background:var(--c2)`; list.push(bar);
  });
  $('tHistBody').replaceChildren(...rows, el('div', { className: 'list' }, list));
  $('tHist').hidden = false;
}

/* before leaving: how much money can go into this trip, and whether its cost fits */
function renderRoom(d) {
  const r = d.room;
  $('tRoom').hidden = !r;
  if (!r) return;
  const cost = d.forecast, verdict = cost <= r.easy + 0.5
    ? ['up', `Le coût prévu (${eur(cost)}) tient sans toucher à ton épargne, avec ${eur(r.easy - cost)} de marge.`]
    : cost <= r.most + 0.5
      ? ['warn', `Le coût prévu (${eur(cost)}) demande de prendre ${eur(cost - r.easy)} sur ton épargne libre.`]
      : ['down', `Le coût prévu (${eur(cost)}) dépasse de ${eur(cost - r.most)} ce que tu peux y mettre sans entamer ta réserve.`];
  const line = (name, hint, v) => el('div', { className: 'item' }, [el('span', { className: 'name' }, [name, el('small', { textContent: hint })]), el('span', { className: 'amt', textContent: (v < 0 ? '−' : '') + eur(Math.abs(v)) })]);
  $('tRoomBody').replaceChildren(
    el('div', { className: 'room-figs' }, [['Sans toucher à l\'épargne', r.easy], ['Au maximum', r.most]].map(([n, v]) => el('div', {}, [el('small', { textContent: n }), el('b', { textContent: eur(v) })]))),
    el('p', { className: 'room-verdict ' + verdict[0], textContent: verdict[1] }),
    el('div', { className: 'list' }, [
      line('Déjà payé', 'réservations de ce voyage', r.spent),
      line('Dans la tirelire', d.piggy ? `« ${d.piggy.name} »` : 'aucune tirelire liée', r.saved),
      line('Épargne d\'ici le départ', `${r.months} mois à ton rythme actuel`, r.coming),
      ...(r.committed >= 1 ? [line('Autres voyages avant celui-ci', 'ce qu\'il leur reste à financer', -r.committed)] : []),
      line('Épargne libre', `au-delà de la réserve de ${eur(r.reserve)}` + (r.reserved >= 1 ? ` et de ${eur(r.reserved)} en tirelires` : ''), r.free)]),
    ...levers(d, r, cost));
}

/* ways to close the gap when the cost does not fit, each one alone being enough */
function levers(d, r, cost) {
  const gap = cost - r.most;
  if (gap < 1) return [];
  const out = [], way = (name, text) => out.push(el('div', { className: 'item' }, [el('span', { className: 'name' }, [el('b', { textContent: name }), el('small', { textContent: text })])]));
  if (r.months) way(`Épargner ${eur(gap / r.months)} de plus par mois`, `pendant ${r.months} mois, jusqu'au départ`);
  const daily = d.daily_budget - gap / d.days;
  if (daily > 0) way(`Dépenser ${eur(daily)} par jour sur place`, `au lieu de ${eur(d.daily_budget)}`);
  if (gap <= r.reserve && r.month_spend > 0) {
    const n = v => (v / r.month_spend).toFixed(1).replace('.', ',');
    way(`Prendre ${eur(gap)} sur la réserve`, `elle couvrirait ${n(r.reserve - gap)} mois de dépenses au lieu de ${n(r.reserve)}`);
  }
  return out.length ? [el('div', { className: 'sep', textContent: 'Pour combler l\'écart, au choix' }), el('div', { className: 'list' }, out)] : [];
}

/* day by day: where the night is spent and what is planned */
let allDays = false;
function renderProgram(d) {
  const add = date => openItem(d, null, date, reload);
  $('tProgAdd').onclick = () => add(d.start);
  const dates = [];
  for (let t = new Date(d.start + 'T12:00:00Z'); dates.length < d.days; t.setUTCDate(t.getUTCDate() + 1)) dates.push(t.toISOString().slice(0, 10));
  const total = d.program.reduce((a, i) => a + i.price, 0);
  $('tProgNote').textContent = d.program.length ? `${plural(d.program.length, 'activité')}${total ? ` · ${eur(total)} estimés` : ''}` : 'Ce que tu veux faire, jour par jour';
  const place = Object.fromEntries(d.lodging.nights.map(n => [n.date, n.place]));
  const today = new Date().toLocaleDateString('sv-SE');
  const from = d.status === 'during' ? Math.max(dates.indexOf(today), 0) : 0;
  const shown = allDays ? dates : dates.slice(from, from + 5);
  const out = [];
  shown.forEach(date => {
    out.push(el('div', { className: 'prog-day' }, [el('span', { textContent: `${dlabel(date)}${place[date] ? ' · ' + place[date] : ''}` }),
      el('button', { type: 'button', className: 'linkbtn', textContent: '＋', 'aria-label': 'Ajouter le ' + dlabel(date), onclick: () => add(date) })]));
    d.program.filter(i => i.date === date).forEach(i => out.push(el('div', { className: 'item click', tabIndex: 0, onclick: () => openItem(d, i, date, reload), onkeydown: e => { if (e.key === 'Enter') openItem(d, i, date, reload); } },
      [el('span', { className: 'name', textContent: i.title }), el('span', { className: 'amt', textContent: i.price ? eur(i.price) : '' })])));
  });
  if (dates.length > 5) out.push(el('button', { type: 'button', className: 'btn small', textContent: allDays ? 'Réduire' : `Voir les ${dates.length} jours`, onclick: () => { allDays = !allDays; renderProgram(d); } }));
  $('tProgRows').replaceChildren(...out);
}

/* ---------- the top card: one question per phase ---------- */

function renderHero(d) {
  $('tName').textContent = d.name;
  $('tEdit').onclick = () => openTrip(d, reload);
  $('tSave').hidden = !(d.piggy && d.status !== 'after');
  $('tSave').onclick = () => openSave(d, reload);
  $('tDates').textContent = `Du ${longDay(d.start)} au ${longDay(d.end)} · ${plural(d.days, 'jour')}`;
  const [count, under] = d.status === 'before' ? [`J-${d.days_to_go}`, d.days_to_go > 1 ? 'avant le départ' : 'départ demain']
    : d.status === 'during' ? [`Jour ${d.day}`, `sur ${d.days}`] : ['Fini', 'bon retour'];
  $('tCount').replaceChildren(el('b', { textContent: count }), el('small', { textContent: under }));
  const f = d.funding, over = d.remaining < 0;
  let label, big, sub, tone = '';
  if (d.status === 'before') {
    if (f && f.missing !== null) {
      label = 'Reste à financer';
      big = f.missing > 0 ? eur(f.missing) : 'Budget couvert';
      tone = f.missing > 0 ? '' : 'up';
      sub = f.missing > 0
        ? `${eur(f.per_month)} par mois jusqu'au départ (${f.months} mois) sur « ${d.piggy.name} ». `
          + `Reste à payer ${eur(f.to_pay)} (coût prévu ${eur(d.forecast)}), épargné ${eur(f.saved)}.`
        : `« ${d.piggy.name} » : ${eur(f.saved)} épargnés pour ${eur(f.to_pay)} à payer`
          + (f.saved - f.to_pay >= 1 ? ` (marge ${eur(f.saved - f.to_pay)}).` : '.');
    } else {
      label = 'Encore à payer'; big = eur(d.still);
      sub = `${eur(d.spent)} payés, coût prévu ${eur(d.forecast)} pour ${eur(d.budget)} de budget. ` + (d.piggy_name ? `Tirelire « ${d.piggy_name} » introuvable.` : 'Aucune tirelire liée.');
    }
  } else if (d.status === 'during') {
    const left = d.today_allowance - d.today_spent;
    label = "Disponible aujourd'hui"; big = left >= 0 ? eur(left) : '−' + eur(-left); tone = left >= 0 ? '' : 'down';
    sub = `${eur(d.today_spent)} dépensés aujourd'hui sur ${eur(d.today_allowance)} permis. `
      + (Math.abs(d.ahead) < 1 ? 'Pile dans le rythme prévu.' : d.ahead > 0 ? `${eur(d.ahead)} au-dessus du rythme prévu depuis le départ.` : `${eur(-d.ahead)} d'avance sur le rythme prévu.`);
  } else {
    label = 'Coût du voyage'; big = eur(d.spent); tone = !d.budget ? '' : over ? 'down' : 'up';
    sub = !d.budget ? `Tout compris, soit ${eur(d.spent / d.days)} par jour.` : over ? `${eur(-d.remaining)} au-dessus du budget de ${eur(d.budget)}.` : `${eur(d.remaining)} sous le budget de ${eur(d.budget)}, soit ${eur(d.spent / d.days)} par jour.`;
  }
  $('tBigLabel').textContent = label;
  $('tBig').textContent = big; $('tBig').className = 'big' + (tone ? ' ' + tone : '');
  $('tBigSub').textContent = sub;

  // the budget as one bar: what is paid, what is set aside, what is missing (or still free)
  const parts = [];
  if (d.status === 'before' && f && f.missing !== null) {
    const kept = Math.min(f.saved, f.to_pay);
    parts.push(['Payé', d.spent, '--c4'], ['Épargné', kept, '--up'], ['À financer', f.missing, 'todo']);
    // what the budget will not need: margins of settled bookings
    if (d.budget - d.forecast >= 1) parts.push(['Marge', d.budget - d.forecast, 'free']);
  } else {
    parts.push(['Réservations', Math.max(d.booked, 0), '--c4'], ['Sur place', Math.max(d.onsite, 0), '--c2'],
      ...(!d.budget ? [] : [over ? ['Dépassement', -d.remaining, '--down'] : ['Reste', d.remaining, 'free']]));
  }
  const fill = c => (c === 'todo' || c === 'free' ? '' : `background:var(${c})`);
  $('tStack').replaceChildren(...parts.filter(p => p[1] > 0.5).map(([n, v, c]) => {
    const s = el('span', { className: c === 'todo' ? 'todo' : c === 'free' ? 'free' : '', title: `${n} : ${eur(v)}` }); s.style.cssText = `flex:${v};${fill(c)}`; return s;
  }));
  $('tStack').setAttribute('aria-label', parts.map(([n, v]) => `${n} ${eur(v)}`).join(', ') + ` sur ${eur(d.budget)}`);
  $('tStackLeg').replaceChildren(...parts.map(([n, v, c]) => {
    const i = el('i', { className: c === 'todo' ? 'todo' : c === 'free' ? 'free' : '' }); if (fill(c)) i.style.cssText = fill(c);
    return el('span', {}, [i, n, el('b', { textContent: eur(v) })]);
  }), el('span', { className: 'of', textContent: d.budget ? `sur ${eur(d.budget)} · ${Math.round(d.spent / d.budget * 100)} % dépensé` : '' }));
}

/* ---------- three tiles ---------- */

function renderTiles(d) {
  const nBooked = d.rows.filter(r => r.booked).length;
  $('tBooked').textContent = eur(d.booked);
  const toBook = d.status === 'after' ? 0 : d.to_book;
  pill('tBookedN', toBook >= 1 ? `jusqu'à ${eur(toBook)} encore à réserver` : nBooked ? `${plural(nBooked, 'paiement')} avant le départ` : 'rien de réservé', toBook >= 1 ? 'warn' : nBooked ? true : null);
  if (d.status === 'before') {
    $('tOnsiteL').textContent = 'Par jour sur place';
    $('tOnsite').textContent = eur(d.daily_budget);
    pill('tOnsiteN', `${eur(d.daily_pool)} pour ${plural(d.days, 'jour')}`);
  } else {
    $('tOnsiteL').textContent = 'Dépensé sur place';
    $('tOnsite').textContent = eur(d.daily_spent);
    const avg = d.daily_spent / Math.max(d.day, 1);
    pill('tOnsiteN', `${eur(avg)} /jour pour ${eur(d.daily_budget)} prévus`, avg <= d.daily_budget + 0.5);
  }
  $('tLeft').closest('.tile').hidden = !d.budget;
  $('tLeft').textContent = d.remaining < 0 ? '−' + eur(-d.remaining) : eur(d.remaining);
  pill('tLeftN', d.status === 'during' && d.projected ? `à ce rythme, ${eur(d.projected)} au total` : `sur ${eur(d.budget)}`,
    d.remaining < 0 ? false : d.status === 'during' ? (d.projected <= d.budget ? true : 'warn') : null);
}

/* ---------- envelopes ---------- */

function renderEnvelopes(d) {
  $('tEnvAdd').onclick = () => openEnvelope(d, null, reload);
  if (!d.envelopes) {
    $('tEnvNote').textContent = '';
    $('tEnvRows').replaceChildren(el('div', { className: 'empty' }, ['Découpe le budget en enveloppes (vols, hébergement, repas…) : la page saura ce qui reste à réserver et ce que chaque jour sur place peut coûter.',
      el('button', { className: 'btn small', type: 'button', textContent: 'Créer les enveloppes habituelles', onclick: () => starter(d) })]));
    return;
  }
  $('tEnvNote').textContent = d.unplanned >= 1 ? `${eur(d.unplanned)} du budget hors enveloppe, comptés sur place`
    : d.unplanned <= -1 ? `Les enveloppes dépassent le budget de ${eur(-d.unplanned)}` : 'Réservations avant le départ · dépenses sur place';
  $('tEnvRows').replaceChildren(...d.envelopes.map(e => {
    const loose = e.name === UNSORTED, pct = e.budget ? e.spent / e.budget * 100 : 100;
    const col = loose ? css('--c7') : pct > 100 ? css('--down') : pct > 85 ? css('--c5') : e.kind === 'booking' && e.spent ? css('--c4') : css('--up');
    const track = el('div', { className: 'track' }, [el('span')]); track.firstChild.style.cssText = `width:${Math.min(pct, 100)}%;background:${col}`;
    let hint, tone = '';
    if (loose) { hint = 'Hors enveloppe : touche une dépense pour la classer'; tone = 'warn'; }
    else if (e.left < 0) { hint = `Dépassé de ${eur(-e.left)}`; tone = 'down'; }
    else if (e.lodging && d.lodging.stays.length) {
      const L = d.lodging; hint = `${L.covered}/${L.total} nuits · ${L.paid} payées`; tone = L.covered < L.total || L.due ? 'warn' : '';
    }
    else if (e.kind === 'booking') {
      hint = e.state === 'settled' ? `Réglé ✓${e.left >= 1 ? ` · ${eur(e.left)} économisés` : ''}` : e.spent ? `Reste jusqu'à ${eur(e.expected)}` : 'À réserver';
      tone = e.state === 'settled' ? 'up' : 'warn';
    }
    else if (d.status === 'before') hint = `≈ ${eur(e.per_day)} par jour`;
    else if (d.status === 'during') { hint = `Reste ${eur(e.left)}` + (e.projected ? ` · à ce rythme ${eur(e.projected)}` : ''); tone = e.projected > e.budget ? 'warn' : ''; }
    else hint = `${eur(e.left)} non dépensés`;
    return el('div', { className: 'env' + (loose ? '' : ' click'), ...(loose ? {} : { title: 'Modifier l\'enveloppe', onclick: () => openEnvelope(d, e, reload) }) }, [
      el('div', { className: 'env-top' }, [el('small', { className: 'env-kind', textContent: loose ? 'Hors enveloppe' : e.kind === 'booking' ? 'Réservation' : 'Sur place' }), el('b', { textContent: e.name }),
        ...(loose ? [] : [el('span', { className: 'edit-pen', textContent: '✎', 'aria-hidden': 'true' })])]),
      el('div', { className: 'env-amt' }, [el('b', { textContent: eur(e.spent) }), loose ? '' : ` / ${eur(e.budget)}`]),
      track, el('div', { className: 'env-hint' + (tone ? ' ' + tone : ''), textContent: hint }),
      ...(e.kind === 'booking' && !e.lodging && e.spent && d.status !== 'after' ? [el('button', { className: 'linkbtn', type: 'button',
        textContent: e.open ? 'Tout est payé' : 'Il reste des achats', onclick: ev => { ev.stopPropagation(); toggleOpen(e); } })] : [])]);
  }));
}

/* a first set of envelopes from the budget, each one editable afterwards; the "on the spot" ones
   take the matching Firefly III categories */
async function starter(d) {
  try {
    const tax = memo.tax && memo.tax.piggies ? memo.tax : (memo.tax = await json('/api/taxonomy'));
    const pick = re => tax.categories.filter(c => re.test(c));
    const b = d.budget, part = f => Math.round(b * f / 10) * 10;
    const list = [
      ['Transport', part(0.3), 'booking', []], ['Hébergement', part(0.25), 'booking', [], true],
      ['Repas', part(0.2), 'onsite', pick(/restau|fast|aliment|courses|caf[ée]|boulang/i)],
      ['Sur place', part(0.15), 'onsite', pick(/transport|sortie|loisir|culture|activit/i)],
      ['Imprévus', b - part(0.3) - part(0.25) - part(0.2) - part(0.15), 'onsite', pick(/shopping|cadeau|divers|autre/i)]];
    for (const [name, budget, kind, categories, nights] of list)
      await postTrip({ action: 'save_envelope', name, budget, kind, tags: [], categories, nights: !!nights });
    toast('Enveloppes créées : touche-les pour les ajuster');
  } catch (x) { toast(x.message, true); }
  reload();
}

async function toggleOpen(e) {
  try { await postTrip({ action: 'envelope', name: e.name, open: !e.open }); toast(e.open ? `${e.name} : réglé` : `${e.name} : encore des achats prévus`); reload(); }
  catch (x) { toast(x.message, true); }
}

/* ---------- day by day (during and after) ---------- */

function renderPace(d) {
  const show = d.status !== 'before';
  $('tPace').hidden = !show;
  if (!show) { if (charts.cTrip) { charts.cTrip.destroy(); delete charts.cTrip; } return; }
  const s = d.series.filter(x => x.day !== null), over = css('--down'), ok = css('--c2');
  const worst = s.reduce((a, x) => (x.day > (a?.day ?? -1) ? x : a), null);
  $('tPaceNote').textContent = `Budget : ${eur2(d.daily_budget)} par jour` + (worst && worst.day > 0 ? ` · plus gros jour : ${eur(worst.day)} le ${day(worst.date)}` : '');
  mk('cTrip', { type: 'bar', data: { labels: s.map(x => x.date), datasets: [
    { type: 'bar', label: 'Dépensé', data: s.map(x => x.day), backgroundColor: s.map(x => (x.day > d.daily_budget ? over : ok)), borderRadius: 6, borderSkipped: false, maxBarThickness: 26 },
    { type: 'line', label: 'Budget par jour', data: s.map(() => d.daily_budget), borderColor: css('--c7'), borderDash: [5, 4], borderWidth: 2, pointRadius: 0, pointHoverRadius: 0 }] },
  options: { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false },
    plugins: { legend: { display: false }, tooltip: { backgroundColor: css('--fg'), titleColor: css('--bg'), bodyColor: css('--bg'), padding: 10, cornerRadius: 10,
      callbacks: { title: c => dlabel(c[0].label), label: c => ` ${c.dataset.label} : ${eur(c.parsed.y)}` } } },
    scales: { x: { grid: { display: false }, border: { display: false }, ticks: { color: css('--mute'), maxRotation: 0, autoSkip: true, maxTicksLimit: 8, callback: function (v) { return day(this.getLabelForValue(v)); } } },
      y: { beginAtZero: true, grid: { color: css('--line') }, border: { display: false }, ticks: { color: css('--mute'), callback: v => eur(v), maxTicksLimit: 5 } } } } });
}

/* ---------- side card: to-do before leaving, categories after ---------- */

function todo(icon, title, text, tone) {
  return el('div', { className: 'item todo-item' + (tone ? ' ' + tone : '') }, [el('div', { className: 'bubble', innerHTML: glyph(icon) }), el('span', { className: 'name' }, [el('b', { textContent: title }), el('small', { textContent: text })])]);
}

function renderSide(d) {
  if (d.status === 'before') {
    $('tSideTitle').textContent = 'Avant de partir';
    const items = [], f = d.funding;
    (d.envelopes || []).filter(e => e.kind === 'booking' && !e.lodging && e.name !== UNSORTED).forEach(e => items.push(e.state === 'settled'
      ? todo('✅', `${e.name} : payé`, `${eur(e.spent)} sur ${eur(e.budget)} prévus`, 'done')
      : e.spent ? todo('•', `${e.name} : achats restants`, `${eur(e.spent)} payés, jusqu'à ${eur(e.expected)} de plus`, 'warn')
        : todo('•', `À réserver : ${e.name}`, `${eur(e.budget)} prévus`, 'warn')));
    const L = d.lodging, left = L.total - L.covered;
    items.push(left ? todo('•', `${left} nuit${left > 1 ? 's' : ''} à réserver`, L.gaps.map(([a, b]) => a === b ? `le ${day(a)}` : `du ${day(a)} au ${day(b)}`).join(', '), 'warn')
      : todo('✅', 'Nuits réservées', `${L.total} nuits, ${L.paid} payées`, 'done'));
    L.stays.filter(s => s.due >= 0.5).forEach(s => items.push(todo('•', `${s.on_site ? 'À payer sur place' : 'À payer'} : ${s.place}`, `${eur2(s.due)} sur ${eur2(s.price)}, du ${day(s.checkin)} au ${day(s.checkout)}`, '')));
    if (f && f.missing !== null) items.push(f.missing > 0
      ? todo('•', `Épargne : ${eur(f.per_month)} par mois`, `« ${d.piggy.name} », ${eur(f.missing)} manquants`, 'warn')
      : todo('✅', 'Financement complet', `« ${d.piggy.name} » couvre le reste à payer`, 'done'));
    const loose = (d.envelopes || []).find(e => e.name === UNSORTED);
    if (loose) items.push(todo('!', `${eur(loose.spent)} hors enveloppe`, 'À classer dans « Dépenses du voyage »', 'warn'));
    if (!d.envelopes) items.push(todo('•', 'Budget sans enveloppes', 'Ajouter des enveloppes (vols, hébergement, repas) pour suivre le reste à réserver'));
    items.push(todo('•', `${eur(d.daily_budget)} par jour sur place`, d.envelopes ? 'Enveloppes sur place et budget hors enveloppe, par jour' : 'Budget moins réservations, par jour'));
    $('tSideNote').textContent = `Départ le ${longDay(d.start)}`;
    $('tSideRows').replaceChildren(...items);
    return;
  }
  $('tSideTitle').textContent = 'Par catégorie';
  $('tSideNote').textContent = 'Réservations comprises.';
  const cats = d.categories, max = cats.length ? cats[0][1] : 1, rows = [];
  cats.forEach(([n, v], i) => {
    const c = css(['--c1', '--c2', '--c3', '--c4', '--c5', '--c6'][i % 6]), dot = el('span', { className: 'dot' }); dot.style.background = c;
    rows.push(el('div', { className: 'item click', title: 'Voir les transactions', onclick: () => gotoTransactions({ cat: n === '(sans catégorie)' ? '__none__' : n, period: 'custom', from: d.start, to: d.end }) },
      [dot, el('span', { className: 'name', textContent: n }), el('span', { className: 'amt', textContent: eur(v) })]));
    const sub = el('div', { className: 'sub' }, [el('span')]); sub.firstChild.style.cssText = `width:${v / max * 100}%;background:${c}`; rows.push(sub);
  });
  $('tSideRows').replaceChildren(...(rows.length ? rows : [el('div', { className: 'empty', textContent: 'Aucune dépense pour le moment' })]));
}

/* ---------- the expenses, bookings first ---------- */

function renderRows(d) {
  $('tRowsNote').textContent = d.tag ? `Tout ce qui porte l'étiquette « ${d.tag} » (ou celle d'une enveloppe), plus les dépenses faites pendant le voyage.` : 'Les dépenses faites pendant le voyage.';
  $('tRowsAdd').onclick = () => openAddExpense(d, reload);
  $('tRowsAttach').onclick = () => openAttach(d, reload);
  const row = (t, out) => el('div', { className: 'item click' + (out ? ' out' : ''), title: out ? 'Retirée du voyage' : 'Classer, retirer ou voir la dépense', onclick: () => openExpense(d, t, reload, out) }, [
    bubble(t.category || t.description),
    el('span', { className: 'name' }, [clean(t.description), el('small', { textContent: out ? `${day(t.date)} · exclue du voyage` : [t.booked ? day(t.date) : '', d.envelopes ? t.envelope : t.category, t.stay ? '🛏️ ' + t.stay : ''].filter(Boolean).join(' · ') })]),
    el('span', { className: 'amt' + (t.amount < 0 ? ' in' : ''), textContent: t.amount < 0 ? '+' + eur2(-t.amount) : eur2(t.amount) })]);
  const booked = d.rows.filter(r => r.booked), onsite = d.rows.filter(r => !r.booked);
  const out = [], shown = showAll ? onsite : onsite.slice(0, ROWS);
  // on the spot: one heading per day with what the day cost, newest first
  const total = {}; onsite.forEach(t => { total[t.date] = (total[t.date] || 0) + t.amount; });
  let last = null;
  shown.forEach(t => {
    if (t.date !== last) { last = t.date; out.push(el('div', { className: 'sep', textContent: `${dlabel(t.date)} · ${eur(total[t.date])}` })); }
    out.push(row(t));
  });
  if (shown.length < onsite.length) out.push(el('div', { className: 'empty' }, [`${shown.length} dépenses sur ${onsite.length}`,
    el('button', { className: 'btn small', type: 'button', textContent: 'Tout afficher', onclick: () => { showAll = true; renderRows(d); } })]));
  if (booked.length) out.push(el('div', { className: 'sep', textContent: `Avant le départ · ${eur(d.booked)}` }), ...booked.map(t => row(t)));
  if (d.excluded.length) out.push(el('div', { className: 'sep', textContent: `Retirées du voyage · ${d.excluded.length}` }), ...d.excluded.map(t => row(t, true)));
  $('tRows').replaceChildren(...(out.length ? out : [el('div', { className: 'empty', textContent: `Aucune dépense. Étiquette Firefly : « ${d.tag || 'voyage'} ».` })]));
}

