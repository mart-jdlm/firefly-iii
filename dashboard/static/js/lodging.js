/* Voyage page, accommodation: the trip's nights one by one (paid, booked, not booked yet), the stays,
   and the form that adds or changes one. Stays live in the dashboard's plan file (POST /api/trip),
   their payments are Firefly III transactions of the trip, so what is paid is never typed twice. */
import { memo } from './state.js';
import { $, el } from './dom.js';
import { clean, eur, eur2 } from './format.js';
import { toast } from './edit.js';

const day = s => new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'short' }).format(new Date(s + 'T12:00:00'));
const wday = s => new Intl.DateTimeFormat('fr-FR', { weekday: 'narrow' }).format(new Date(s + 'T12:00:00'));
const plus = (iso, n) => { const t = new Date(iso + 'T12:00:00Z'); t.setUTCDate(t.getUTCDate() + n); return t.toISOString().slice(0, 10); };
const nightsWord = n => `${n} nuit${n > 1 ? 's' : ''}`;
export const STATUS = { paid: 'Payé', partial: 'Acompte versé', unpaid: 'À payer', none: 'Pas réservé' };

export async function postTrip(body) {
  const r = await fetch('/api/trip', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'dashboard' }, body: JSON.stringify({ trip: memo.tripId, ...body }) });
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(out.error || 'erreur ' + r.status);
  return out;
}

/** The "Hébergement" card. `reload` fetches the trip again and redraws the page. */
export function renderLodging(d, reload) {
  const L = d.lodging;
  const head = `${L.covered} nuit${L.covered > 1 ? 's' : ''} réservée${L.covered > 1 ? 's' : ''} sur ${L.total}` + (L.covered ? ` · ${L.paid} payée${L.paid > 1 ? 's' : ''}` : '');
  $('tLodgeNote').textContent = head;
  $('tLodgeAdd').onclick = () => openStay(d, null, reload);

  // one square per night, from the first evening to the eve of the last day
  const strip = $('tNights');
  strip.style.setProperty('--n', L.total);
  strip.replaceChildren(...L.nights.map(n => el('span', { className: 'night click ' + n.status + (n.double ? ' double' : ''),
    title: `Nuit du ${day(n.date)} : ${n.place ? n.place + ' · ' + STATUS[n.status].toLowerCase() : 'rien de réservé'}${n.double ? ' · deux hébergements' : ''}`,
    onclick: () => openStay(d, n.stay ? L.stays.find(s => s.id === n.stay) : null, reload, n.stay ? null : n.date) },
  [el('small', { textContent: wday(n.date) }), el('b', { textContent: n.date.slice(8).replace(/^0/, '') })])));

  const notes = [];
  if (L.gaps.length) {
    const left = L.total - L.covered;
    const env = (d.envelopes || []).find(e => e.lodging);
    // what the accommodation budget still holds for the nights not booked yet
    const per = env ? (env.state === 'stays' ? env.expected - L.due : env.budget - env.spent) : null;
    notes.push(el('div', { className: 'lodge-gap' }, [el('b', { textContent: `${nightsWord(left)} à réserver` }),
      ' : ' + L.gaps.map(([a, b]) => a === b ? `nuit du ${day(a)}` : `du ${day(a)} au ${day(plus(b, 1))}`).join(', ')
      + (per > 0 ? ` · il reste ${eur(per)} au budget, soit ≈ ${eur(per / left)} la nuit` : per !== null && per <= 0 ? ' · le budget hébergement est déjà dépensé' : '')]));
  }
  if (L.doubles.length) notes.push(el('div', { className: 'lodge-gap warn', textContent: `Deux hébergements la nuit du ${L.doubles.map(day).join(', ')} : vérifie les dates.` }));
  if (L.outside) notes.push(el('div', { className: 'lodge-gap', textContent: `${nightsWord(L.outside)} hors des dates du voyage.` }));
  $('tLodgeGaps').replaceChildren(...notes);

  $('tStays').replaceChildren(...(L.stays.length ? L.stays.map(s => {
    const chip = s.status === 'paid' ? ['up', 'Payé'] : s.status === 'partial' ? ['warn', `Reste ${eur2(s.due)}`] : ['warn', s.on_site ? 'À payer sur place' : 'À payer'];
    return el('div', { className: 'item click', title: 'Modifier', onclick: () => openStay(d, s, reload) }, [
      el('div', { className: 'bubble', textContent: 'H' }),
      el('span', { className: 'name' }, [s.place, el('small', { textContent: `${day(s.checkin)} → ${day(s.checkout)} · ${nightsWord(s.nights)}` + (s.per_night ? ` · ${eur(s.per_night)} la nuit` : '') + (s.missing_payments.length ? ' · un paiement lié a disparu' : '') })]),
      el('span', { className: 'chip ' + chip[0], textContent: chip[1] }),
      el('span', { className: 'amt', textContent: eur2(s.price) })]);
  }) : [el('div', { className: 'empty' }, ['Aucun hébergement'])]));
}

/* ---------- the form ---------- */

let root = null, opener = null;

function close() { root?.remove(); root = null; if (opener && document.contains(opener)) opener.focus(); }

addEventListener('keydown', e => { if (e.key === 'Escape' && root) close(); });

function openStay(d, stay, reload, from) {
  if (root) return;
  opener = document.activeElement;
  const L = d.lodging, taken = new Set(L.stays.filter(s => s !== stay).flatMap(s => s.payments));
  const gap = L.gaps[0];
  const checkinDefault = stay ? stay.checkin : from || (gap ? gap[0] : d.start);
  const checkoutDefault = stay ? stay.checkout : from ? plus(from, 1) : gap ? plus(gap[1], 1) : plus(d.start, 1);
  const min = plus(d.start, -7), max = plus(d.end, 7);
  const field = (label, control) => el('label', { className: 'fld' }, [el('span', { textContent: label }), control]);
  const place = el('input', { type: 'text', maxLength: 60, value: stay ? stay.place : '', placeholder: 'Tokyo · Hotel Gracery', autocomplete: 'off' });
  const checkin = el('input', { type: 'date', value: checkinDefault, min, max });
  const checkout = el('input', { type: 'date', value: checkoutDefault, min, max });
  const price = el('input', { type: 'text', inputMode: 'decimal', placeholder: '0,00', value: stay ? String(stay.price).replace('.', ',') : '', autocomplete: 'off' });
  const onSite = el('input', { type: 'checkbox', checked: !!(stay && stay.on_site) });
  const nights = el('span', { className: 'note' });
  const showNights = () => { const n = Math.round((new Date(checkout.value) - new Date(checkin.value)) / 864e5); nights.textContent = n > 0 ? nightsWord(n) : 'Le départ doit être après l\'arrivée'; };
  checkin.oninput = () => { if (checkout.value <= checkin.value) checkout.value = plus(checkin.value, 1); showNights(); };
  checkout.oninput = showNights; showNights();

  // payments: the trip's expenses not linked to another stay, the accommodation envelope first
  const lodgingEnv = L.envelope;
  const candidates = d.rows.filter(r => r.amount > 0 && !taken.has(+r.id))
    .sort((a, b) => (b.envelope === lodgingEnv) - (a.envelope === lodgingEnv) || b.date.localeCompare(a.date));
  const chosen = new Set(stay ? stay.payments : []);
  const sum = () => candidates.filter(r => chosen.has(+r.id)).reduce((a, r) => a + r.amount, 0);
  const pays = el('div', { className: 'pay-list' }, candidates.length ? candidates.map(r => {
    const box = el('input', { type: 'checkbox', checked: chosen.has(+r.id), onchange: () => {
      if (box.checked) chosen.add(+r.id); else chosen.delete(+r.id);
      if (!price.value.trim() || price.dataset.auto) { price.value = sum() ? sum().toFixed(2).replace('.', ',') : ''; price.dataset.auto = '1'; }
    } });
    return el('label', { className: 'pay' }, [box, el('span', {}, [clean(r.description), el('small', { textContent: `${day(r.date)} · ${r.envelope || r.category || ''}` })]), el('b', { textContent: eur2(r.amount) })]);
  }) : [el('p', { className: 'note', textContent: `Aucun paiement étiqueté « ${d.tag || 'voyage'} ».` })]);
  price.oninput = () => { delete price.dataset.auto; };

  const err = el('div', { className: 'err2', role: 'alert' });
  const save = el('button', { className: 'btn primary', type: 'submit', textContent: stay ? 'Enregistrer' : 'Ajouter' });
  const actions = [save, el('button', { className: 'btn', type: 'button', textContent: 'Annuler', onclick: close })];
  if (stay) actions.push(el('button', { className: 'btn danger', type: 'button', textContent: 'Supprimer', onclick: async () => {
    if (!confirm(`Supprimer « ${stay.place} » ? Les paiements restent dans Firefly III.`)) return;
    try { await postTrip({ action: 'delete_stay', id: stay.id }); toast('Hébergement supprimé'); close(); reload(); } catch (x) { err.textContent = x.message; }
  } }));
  const form = el('form', { noValidate: true, onsubmit: async e => {
    e.preventDefault(); err.textContent = ''; save.disabled = true;
    try {
      await postTrip({ action: 'save_stay', id: stay ? stay.id : undefined, place: place.value, checkin: checkin.value, checkout: checkout.value,
        price: price.value || '0', on_site: onSite.checked, payments: [...chosen] });
      toast(stay ? 'Hébergement modifié' : 'Hébergement ajouté'); close(); reload();
    } catch (x) { err.textContent = x.message; save.disabled = false; }
  } }, [field('Lieu', place), el('div', { className: 'edit-row' }, [field('Arrivée', checkin), field('Départ', checkout)]), nights,
    field('Prix total (€)', price), el('label', { className: 'chk2' }, [onSite, el('span', { textContent: 'Se paie sur place' })]),
    el('div', { className: 'fld' }, [el('span', { textContent: 'Paiements déjà faits (Firefly III)' }), pays]), err, el('div', { className: 'edit-row' }, actions)]);
  const box = el('div', { className: 'md-box', role: 'dialog', 'aria-modal': 'true', 'aria-label': stay ? 'Modifier un hébergement' : 'Ajouter un hébergement' },
    [el('h3', { textContent: stay ? 'Modifier un hébergement' : 'Ajouter un hébergement' }), form]);
  root = el('div', { className: 'md', onmousedown: e => { if (e.target === root) close(); } }, [box]);
  document.body.append(root);
  place.focus();
}
