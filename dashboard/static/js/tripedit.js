/* Voyage page, editing: the trip itself (name, dates, budget, tag, piggy bank), its envelopes, each
   expense (its envelope, or out of the trip), a new expense, and money put aside. Everything goes
   through POST /api/trip (see trip.py) or /api/piggy; Firefly III stays the source of truth. */
import { json } from './api.js';
import { el } from './dom.js';
import { clean, eur, eur2 } from './format.js';
import { gotoTransactions, memo } from './state.js';
import { close, dialog, isOpen, done, field, form, loading, select, taxonomy } from './dialog.js';
import { toast } from './edit.js';
import { postTrip } from './lodging.js';

const UNSORTED = 'Non classé';
const BOOKING = /vol|avion|train|billet|h[ôo]tel|h[ée]berg|logement|location|pass\b|assurance|visa/i;
const day = s => new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'short', year: 'numeric' }).format(new Date(s + 'T12:00:00'));
const today = () => { const t = new Date(); return new Date(t.getTime() - t.getTimezoneOffset() * 6e4).toISOString().slice(0, 10); };
const plus = (iso, n) => { const t = new Date(iso + 'T12:00:00Z'); t.setUTCDate(t.getUTCDate() + n); return t.toISOString().slice(0, 10); };
const comma = v => (v === null || v === undefined || v === '' ? '' : String(v).replace('.', ','));
const money = s => Number(String(s).replace(/\s/g, '').replace(',', '.'));
export const slug = s => s.normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 30);

/* ---------- the trip ---------- */

/** Creates the trip (d is null), changes it, or starts a new one (fresh). */
export async function openTrip(d, reload, fresh = false) {
  const title = !d ? 'Créer un voyage' : fresh ? 'Nouveau voyage' : 'Modifier le voyage';
  const box = dialog(title);
  const tax = await loading(box, taxonomy);
  if (!tax || !isOpen()) return;
  const v = d && !fresh ? d : null;
  const adding = !v;
  const start0 = v ? v.start : plus(today(), 60);
  const name = el('input', { type: 'text', maxLength: 60, value: v ? v.name : '', placeholder: 'Japon', autocomplete: 'off' });
  const start = el('input', { type: 'date', value: start0 });
  const end = el('input', { type: 'date', value: v ? v.end : plus(start0, 13) });
  const budget = el('input', { type: 'text', inputMode: 'decimal', value: v ? comma(v.budget) : '', placeholder: '3 000', autocomplete: 'off' });
  const tag = el('input', { type: 'text', maxLength: 40, value: v ? v.tag : '', autocomplete: 'off' });
  const days = el('p', { className: 'note' });
  const showDays = () => {
    const n = Math.round((new Date(end.value) - new Date(start.value)) / 864e5) + 1;
    days.textContent = n > 0 ? `${n} jour${n > 1 ? 's' : ''}, ${Math.max(n - 1, 0)} nuit${n > 2 ? 's' : ''}` : 'Le retour doit être après le départ';
  };
  start.oninput = () => { if (end.value < start.value) end.value = start.value; showDays(); };
  end.oninput = showDays; showDays();
  const autoTag = () => { tag.placeholder = slug(name.value) || 'voyage'; };
  name.addEventListener('input', autoTag); autoTag();
  // for a new trip: what could go into it, at the date chosen
  const room = el('small', { className: 'fld-help' });
  let asked = '';
  const showRoom = async () => {
    const date = asked = start.value;
    const past = end.value < today();
    budget.placeholder = past ? 'facultatif' : '3 000';
    if (!adding || !date) return;
    if (past) { room.textContent = 'Voyage déjà fait : le budget est facultatif, la page calcule ce qu\'il a coûté.'; return; }
    try {
      const r = await json('/api/trip/room?start=' + date);
      if (date === asked) room.textContent = `À cette date : ${eur(r.easy)} sans toucher à ton épargne, ${eur(r.most)} au maximum (réserve de ${eur(r.reserve)} gardée).`;
    } catch { room.textContent = ''; }
  };
  start.addEventListener('change', showRoom); end.addEventListener('change', showRoom); showRoom();

  // the piggy bank: one of Firefly III's, or a new one
  const current = v ? v.piggy_name : '';
  // a piggy bank serves one trip at a time
  const names = [...new Set([...(tax.piggies || []), ...(current ? [current] : [])])];
  const piggy = select([['', 'Aucune'], ...names.map(n => [n, n]), ['__new__', '＋ Créer une tirelire']], current);
  const newName = el('input', { type: 'text', maxLength: 60, autocomplete: 'off' });
  const account = select(tax.accounts.map(a => [a, a]), tax.accounts[0]);
  const newBox = el('div', { className: 'edit-row', hidden: true }, [field('Nom de la tirelire', newName), field('Sur le compte', account)]);
  piggy.onchange = () => { newBox.hidden = piggy.value !== '__new__'; if (!newName.value) newName.value = `Voyage ${name.value || ''}`.trim(); };

  const extra = v ? [['Supprimer', async () => { await postTrip({ action: 'delete_trip' }); memo.tripId = null; done('Voyage supprimé', reload); }, 'danger',
      `Supprimer « ${v.name} » de la page ? Les transactions et les étiquettes restent dans Firefly III.`]] : [];
  form(box, [
    field('Destination', name),
    el('div', { className: 'edit-row' }, [field('Départ', start), field('Retour', end)]), days,
    field('Budget total (€)', budget), room,
    field('Étiquette Firefly III', tag, v ? 'Les réservations payées avant le départ comptent si elles la portent. La changer la renomme dans Firefly III.'
      : 'Mets-la sur les réservations payées avant le départ (vols, hôtels) : elles compteront dans le voyage.'),
    field('Tirelire', piggy, 'L\'argent mis de côté pour le voyage : la page dit combien il manque et combien épargner par mois.'), newBox,
  ], async () => {
    const isNew = piggy.value === '__new__';
    if (isNew && !newName.value.trim()) throw new Error('Il faut un nom de tirelire');
    const out = await postTrip({ action: 'save_trip', name: name.value, start: start.value, end: end.value, budget: budget.value,
      tag: tag.value.trim(), piggy: isNew ? newName.value.trim() : piggy.value, piggy_account: isNew ? account.value : '', reset: fresh });
    memo.tripId = out.id;
    if (isNew) memo.goals = null;
    memo.tax = null;
    done(!d ? `Voyage créé · étiquette « ${out.tag} »` : fresh ? 'Nouveau voyage prêt' : 'Voyage enregistré', reload);
  }, d && !fresh ? 'Enregistrer' : 'Créer', extra);
}

/* ---------- an envelope ---------- */

export async function openEnvelope(d, e, reload) {
  const box = dialog(e ? `Enveloppe « ${e.name} »` : 'Nouvelle enveloppe', true);
  const tax = await loading(box, taxonomy);
  if (!tax || !isOpen()) return;
  const envs = (d.envelopes || []).filter(x => x.name !== UNSORTED);
  const others = envs.filter(x => !e || x.name !== e.name).reduce((a, x) => a + x.budget, 0);
  const name = el('input', { type: 'text', maxLength: 40, value: e ? e.name : '', placeholder: 'Repas, Vols, Activités…', autocomplete: 'off' });
  const budget = el('input', { type: 'text', inputMode: 'decimal', value: e ? comma(e.budget) : '', placeholder: '0', autocomplete: 'off' });
  const room = el('small', { className: 'fld-help' });
  const showRoom = () => {
    const left = d.budget - others - (money(budget.value) || 0);
    room.textContent = left >= 0 ? `${eur(left)} du budget restent hors enveloppe` : `Les enveloppes dépassent le budget de ${eur(-left)}`;
  };
  budget.oninput = showRoom; showRoom();
  const tags = el('input', { type: 'text', maxLength: 200, value: e ? e.tags.join(', ') : '', autocomplete: 'off' });
  const autoTag = () => { if (!e) tags.placeholder = `${d.tag}-${slug(name.value) || 'enveloppe'}`; };
  name.addEventListener('input', autoTag); autoTag();
  const chosen = new Set(e ? e.categories : []);
  // categories other envelopes already take come later: an expense goes to the first envelope that takes it
  const taken = new Map(envs.filter(x => !e || x.name !== e.name).flatMap(x => x.categories.map(c => [c, x.name])));
  const cats = el('div', { className: 'cat-list' }, tax.categories.map(c => {
    const box2 = el('input', { type: 'checkbox', checked: chosen.has(c), onchange: () => { if (box2.checked) chosen.add(c); else chosen.delete(c); } });
    return el('label', { className: 'pay' }, [box2, el('span', {}, [c, ...(taken.has(c) ? [el('small', { textContent: 'déjà dans ' + taken.get(c) })] : [])])]);
  }));
  const nights = el('input', { type: 'checkbox', checked: !!(e && e.lodging) });
  // booking or spent on the spot: guessed from the name until chosen
  let kind = e ? e.kind : 'onsite', touched = !!e;
  const guess = () => { if (!touched) { kind = BOOKING.test(name.value) ? 'booking' : 'onsite'; showKind(); } };
  const kindNote = el('p', { className: 'note kind' });
  const seg = el('div', { className: 'seg2', role: 'group', 'aria-label': 'Type d\'enveloppe' }, [['booking', 'Réservation'], ['onsite', 'Sur place']].map(([k, n]) =>
    el('button', { type: 'button', textContent: n, onclick: () => { kind = k; touched = true; showKind(); } })));
  const showKind = () => {
    [...seg.children].forEach((b, i) => b.setAttribute('aria-pressed', (i === 0) === (kind === 'booking')));
    kindNote.textContent = kind === 'booking'
      ? 'Payée en une fois avant le départ. Soldée dès un paiement, sauf achats restants.'
      : 'Dépensée au jour le jour (repas, transports, sorties) : compte dans le budget par jour sur place.';
  };
  name.addEventListener('input', guess); showKind(); guess();
  const extra = e ? [
    ['↑', async () => { await postTrip({ action: 'move_envelope', name: e.name, step: -1 }); done('Enveloppe montée', reload); }, 'small-btn'],
    ['↓', async () => { await postTrip({ action: 'move_envelope', name: e.name, step: 1 }); done('Enveloppe descendue', reload); }, 'small-btn'],
    ['Supprimer', async () => { await postTrip({ action: 'delete_envelope', name: e.name }); done('Enveloppe supprimée', reload); }, 'danger',
      `Supprimer l'enveloppe « ${e.name} » ? Ses dépenses iront dans une autre enveloppe ou dans « Non classé ».`]] : [];
  form(box, [
    el('div', { className: 'edit-row' }, [field('Nom', name), field('Budget (€)', budget)]), room,
    seg, kindNote,
    field('Étiquettes Firefly III', tags, e ? 'Séparées par des virgules. Une dépense qui porte l\'une d\'elles va dans cette enveloppe. Remplacer l\'unique étiquette la renomme dans Firefly III.'
      : 'Séparées par des virgules. Vide : étiquette créée automatiquement.'),
    el('div', { className: 'fld' }, [el('span', { textContent: 'Catégories Firefly III' }), cats,
      el('small', { className: 'fld-help', textContent: 'Une dépense de ces catégories, faite pendant le voyage ou étiquetée, va dans cette enveloppe.' })]),
    el('label', { className: 'chk2' }, [nights, el('span', { textContent: 'C\'est l\'hébergement : suivre les nuits du voyage' })]),
  ], async () => {
    const out = await postTrip({ action: 'save_envelope', original: e ? e.name : '', name: name.value, budget: budget.value || '0',
      tags: tags.value.split(',').map(t => t.trim()).filter(Boolean), categories: [...chosen], nights: nights.checked, kind });
    done(e ? 'Enveloppe enregistrée' : `Enveloppe « ${out.name} » ajoutée`, reload);
  }, e ? 'Enregistrer' : 'Ajouter', extra);
}

/* ---------- one expense ---------- */

export function openExpense(d, t, reload, excluded = false) {
  const box = dialog(clean(t.description));
  const facts = el('p', { className: 'note' }, [`${day(t.date)} · `, el('b', { textContent: t.amount < 0 ? '+' + eur2(-t.amount) : eur2(t.amount) }),
    ` · ${t.category || 'sans catégorie'}` + (t.source ? ` · ${t.type === 'deposit' ? t.destination : t.source}` : '')]);
  const view = ['Voir dans Transactions', async () => { close(); gotoTransactions({ q: t.description, period: 'custom', from: t.date, to: t.date }); }];
  if (excluded) {
    form(box, [facts, el('p', { className: 'note', textContent: 'Retirée du voyage : elle reste dans Firefly III mais ne compte pas ici.' })],
      async () => { await postTrip({ action: 'exclude', id: t.id, excluded: false }); done('Remise dans le voyage', reload); }, 'Remettre dans le voyage', [view]);
    return;
  }
  const envs = (d.envelopes || []).filter(x => x.name !== UNSORTED);
  const env = select([...(t.envelope === UNSORTED ? [[UNSORTED, 'Non classé']] : []), ...envs.map(x => [x.name, x.name])], t.envelope);
  const fields = [facts];
  if (t.stay) fields.push(el('p', { className: 'note', textContent: `Paiement de l'hébergement « ${t.stay} »` }));
  if (envs.length) fields.push(field('Enveloppe', env, 'La page met l\'étiquette de l\'enveloppe sur la transaction dans Firefly III (ou sa catégorie pour une enveloppe de dépenses sur place).'));
  else fields.push(el('p', { className: 'note', textContent: 'Crée des enveloppes pour classer les dépenses du voyage.' }));
  form(box, fields, envs.length ? async () => {
    if (env.value === t.envelope) { close(); return; }
    await postTrip({ action: 'assign', id: t.id, envelope: env.value }); done(`Classée dans « ${env.value} »`, reload);
  } : null, 'Enregistrer', [view,
    ['Retirer du voyage', async () => { await postTrip({ action: 'exclude', id: t.id }); done('Retirée du voyage', reload); }, 'danger',
      'Retirer cette dépense du voyage ? Elle reste dans Firefly III, mais ne compte plus dans le budget du voyage.']]);
}

/** A new expense of the trip (cash, anything the bank import will not bring). */
export async function openAddExpense(d, reload) {
  const box = dialog('Ajouter une dépense du voyage');
  const tax = await loading(box, taxonomy);
  if (!tax || !isOpen()) return;
  const envs = (d.envelopes || []).filter(x => x.name !== UNSORTED);
  const amount = el('input', { type: 'text', inputMode: 'decimal', placeholder: '0,00', autocomplete: 'off', 'aria-label': 'Montant en euros' });
  const desc = el('input', { type: 'text', maxLength: 120, placeholder: 'Ramen, billet de train…', autocomplete: 'off' });
  const date = el('input', { type: 'date', value: d.status === 'after' ? d.end : today(), max: today() });
  const account = select(tax.accounts.map(a => [a, a]), tax.accounts[0]);
  const first = envs.find(x => x.kind === 'onsite') || envs[0];
  const env = select([['', 'Aucune'], ...envs.map(x => [x.name, x.name])], d.status === 'before' ? '' : first ? first.name : '');
  const cat = select([['', 'Selon l\'enveloppe ou les règles'], ...tax.categories.map(c => [c, c])], '');
  form(box, [field('Montant (€)', amount), field('Libellé', desc),
    el('div', { className: 'edit-row' }, [field('Date', date), field('Compte', account)]),
    el('div', { className: 'edit-row' }, [field('Enveloppe', env), field('Catégorie', cat)]),
    el('p', { className: 'note', textContent: `Enregistrée dans Firefly III avec l'étiquette « ${d.tag} »${envs.length ? ' et celle de l\'enveloppe' : ''}.` })],
  async () => {
    await postTrip({ action: 'add_expense', amount: amount.value, description: desc.value, date: date.value, account: account.value, envelope: env.value, category: cat.value });
    done('Dépense ajoutée', reload);
  }, 'Ajouter');
  amount.focus();
}

/* ---------- a payment already made: a train booked before, a friend paying back ---------- */

export async function openAttach(d, reload) {
  const box = dialog('Rattacher une dépense');
  const shift = n => plus(d.start, n);
  let list;
  try { list = await json(`/api/transactions?start=${shift(-120)}&end=${plus(d.end, 30)}`); }
  catch (e) { list = []; }
  if (!isOpen()) return;
  const have = new Set(d.rows.map(r => String(r.id)));
  const all = list.filter(t => t.type !== 'transfer' && !have.has(String(t.id)));
  const travel = t => /voyage|transport|voiture/i.test(t.category || '') || /sncf|airbnb|booking|hotel|hôtel|blablacar|ryanair|easyjet|air ?france|flixbus|ouigo|peage|péage/i.test(t.description);
  const q = el('input', { type: 'search', placeholder: 'Chercher : train, airbnb, un montant…', 'aria-label': 'Chercher une dépense' });
  const rows = el('div', { className: 'list' });
  const show = () => {
    const words = q.value.trim().toLowerCase().replace(',', '.');
    const found = all.filter(t => words ? `${t.description} ${t.category || ''} ${t.amount}`.toLowerCase().includes(words) : travel(t)).slice(0, 40);
    rows.replaceChildren(...(found.length ? found.map(t => el('button', { type: 'button', className: 'pick', onclick: async ev => {
      const b = ev.currentTarget; b.disabled = true;
      try { await postTrip({ action: 'attach', id: t.id, group: t.group }); done('Ajoutée au voyage', reload); }
      catch (x) { b.disabled = false; toast(x.message, true); }
    } }, [el('span', {}, [clean(t.description), el('small', { textContent: `${day(t.date)} · ${t.category || 'sans catégorie'}` })]),
      el('b', { textContent: (t.type === 'deposit' ? '+' : '') + eur2(t.amount) })])) : [el('div', { className: 'empty', textContent: words ? 'Rien trouvé' : 'Aucune dépense de transport ou de voyage repérée : cherche par libellé.' })]));
  };
  q.oninput = show;
  form(box, [el('p', { className: 'note', textContent: 'Payée avant ou après les dates (train, hôtel, remboursement d\'un ami) : un toucher l\'ajoute au voyage.' }), q, rows], null, '', []);
  show();
}

/* ---------- the programme ---------- */

export function openItem(d, item, date, reload) {
  const box = dialog(item ? 'Activité' : 'Nouvelle activité');
  const title = el('input', { type: 'text', maxLength: 80, value: item ? item.title : '', placeholder: 'Fushimi Inari, Ghibli Park…', autocomplete: 'off' });
  const day_ = el('input', { type: 'date', value: date, min: d.start, max: d.end });
  const price = el('input', { type: 'text', inputMode: 'decimal', value: item && item.price ? comma(item.price) : '', placeholder: 'facultatif', autocomplete: 'off' });
  form(box, [field('Quoi', title), el('div', { className: 'edit-row' }, [field('Jour', day_), field('Prix estimé (€)', price)])],
    async () => {
      await postTrip({ action: 'save_item', ...(item ? { id: item.id } : {}), title: title.value, date: day_.value, price: price.value });
      done(item ? 'Activité enregistrée' : 'Activité ajoutée', reload);
    }, item ? 'Enregistrer' : 'Ajouter', item ? [['Supprimer', async () => { await postTrip({ action: 'delete_item', id: item.id }); done('Activité supprimée', reload); }, 'danger', `Supprimer « ${item.title} » du programme ?`]] : []);
  title.focus();
}

/* ---------- money put aside ---------- */

export function openSave(d, reload) {
  const f = d.funding, p = d.piggy;
  const box = dialog(`Mettre de côté sur « ${p.name} »`);
  const amount = el('input', { type: 'text', inputMode: 'decimal', value: f.per_month ? comma(Math.ceil(f.per_month)) : '', autocomplete: 'off', 'aria-label': 'Montant en euros' });
  let out = false;
  const seg = el('div', { className: 'seg2', role: 'group', 'aria-label': 'Sens' }, [['in', 'Mettre de côté'], ['out', 'Reprendre']].map(([k, n]) =>
    el('button', { type: 'button', textContent: n, 'aria-pressed': k === 'in', onclick: () => { out = k === 'out'; [...seg.children].forEach((b, i) => b.setAttribute('aria-pressed', (i === 1) === out)); } })));
  form(box, [seg, field('Montant (€)', amount),
    el('p', { className: 'note', textContent: `La tirelire garde ${eur2(p.saved)}` + (f.missing > 0 ? `, il manque ${eur(f.missing)} (${eur(f.per_month)} par mois d'ici le départ).` : ', c\'est assez pour ce qui reste à payer.')
      + ' L\'argent reste sur son compte, il est seulement réservé au voyage.' })],
  async () => {
    const v = money(amount.value);
    if (!(v > 0)) throw new Error('Montant invalide');
    const r = await fetch('/api/piggy', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'dashboard' },
      body: JSON.stringify({ action: 'move', name: p.name, amount: out ? -v : v }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'erreur ' + r.status);
    memo.goals = null;
    done(out ? `${eur2(v)} repris de la tirelire` : `${eur2(v)} mis de côté`, reload);
  }, 'Valider');
}
