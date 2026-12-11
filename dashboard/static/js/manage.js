/* Editing forms outside the Voyage page: one transaction in full (or deleting it), a budget and its
   limits, a bill. Writes go to POST /api/transaction, /api/budget, /api/bill (see manage.py), then
   the whole page reloads so every total follows. */
import { el } from './dom.js';
import { mlabel } from './format.js';
import { hooks } from './state.js';
import { dialog, done, isOpen, field, form, loading, select, taxonomy } from './dialog.js';

const FREQ = [['monthly', 'Mensuel'], ['yearly', 'Annuel'], ['quarterly', 'Trimestriel'], ['half-year', 'Semestriel'], ['weekly', 'Hebdomadaire']];
const comma = v => (v === null || v === undefined || v === '' ? '' : String(v).replace('.', ','));
const today = () => { const t = new Date(); return new Date(t.getTime() - t.getTimezoneOffset() * 6e4).toISOString().slice(0, 10); };
const reload = () => hooks.reload();
const money = (value, placeholder = '0,00') => el('input', { type: 'text', inputMode: 'decimal', value: comma(value), placeholder, autocomplete: 'off' });

async function post(path, body) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'dashboard' }, body: JSON.stringify(body) });
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(out.error || 'erreur ' + r.status);
  return out;
}

/** Every field of transaction t (a row of /api/transactions), and deleting it. */
export async function openTransaction(t) {
  const box = dialog('Modifier la transaction');
  const tax = await loading(box, taxonomy);
  if (!tax || !isOpen()) return;
  const spend = t.type === 'withdrawal';
  const description = el('input', { type: 'text', maxLength: 120, value: t.description, autocomplete: 'off' });
  const amount = money(t.amount);
  const date = el('input', { type: 'date', value: t.date, max: today() });
  const pick = (names, none, value) => select([['', none], ...names.map(n => [n, n]), ...(value && !names.includes(value) ? [[value, value]] : [])], value || '');
  const category = pick(tax.categories, 'Aucune', t.category);
  const budget = spend ? pick(tax.budgets, 'Aucun', t.budget) : null;
  const notes = el('textarea', { rows: 2, maxLength: 1000, value: t.notes || '' });
  const accounts = el('p', { className: 'note', textContent: `${t.source} → ${t.destination}` + (t.tags?.length ? ` · étiquettes : ${t.tags.join(', ')}` : '') });
  form(box, [accounts, field('Libellé', description), el('div', { className: 'edit-row' }, [field('Montant (€)', amount), field('Date', date)]),
    el('div', { className: 'edit-row' }, [field('Catégorie', category), ...(budget ? [field('Budget', budget)] : [])]), field('Notes', notes)],
  async () => {
    const body = { action: 'update', id: t.id };
    if (description.value.trim() !== t.description) body.description = description.value;
    if (Number(amount.value.replace(/\s/g, '').replace(',', '.')) !== t.amount) body.amount = amount.value;
    if (date.value !== t.date) body.date = date.value;
    if (category.value !== (t.category || '')) body.category = category.value;
    if (budget && budget.value !== (t.budget || '')) body.budget = budget.value;
    if (notes.value.trim() !== (t.notes || '').trim()) body.notes = notes.value;
    if (Object.keys(body).length === 2) throw new Error('Rien à modifier');
    await post('/api/transaction', body);
    done('Transaction modifiée', reload);
  }, 'Enregistrer', [['Supprimer', async () => { await post('/api/transaction', { action: 'delete', id: t.id }); done('Transaction supprimée', reload); },
    'danger', `Supprimer « ${t.description} » de Firefly III ? C'est définitif.`]]);
}

/** A budget (b is a row of /api/budgets, null for a new one) for the month shown ("YYYY-MM"). */
export function openBudget(b, month) {
  const box = dialog(b ? `Budget « ${b.name} »` : 'Nouveau budget');
  const name = el('input', { type: 'text', maxLength: 40, value: b ? b.name : '', placeholder: 'Courses', autocomplete: 'off' });
  const fallback = b ? b.default : null;
  const byDefault = money(fallback, 'aucun');
  const limit = money(b ? b.limit : '', fallback ? comma(fallback) : 'aucun');
  const when = mlabel(month, true);
  form(box, [field('Nom', name),
    field('Plafond chaque mois (€)', byDefault, 'Firefly III le remet en place au début de chaque mois. Vide : pas de plafond automatique.'),
    field(`Plafond pour ${when} seulement (€)`, limit, b ? 'Pour un mois exceptionnel. Vide : aucun plafond ce mois-ci.' : 'Vide : le plafond de chaque mois.')],
  async () => {
    const body = { action: 'save', name: name.value, default: byDefault.value.trim() || '0', month };
    if (b) body.original = b.name;
    body.limit = limit.value.trim() || (b ? '' : byDefault.value.trim());
    if (b && body.limit === comma(b.limit ?? '')) delete body.month;
    await post('/api/budget', body);
    done(b ? 'Budget enregistré' : 'Budget créé', reload);
  }, b ? 'Enregistrer' : 'Créer', b ? [['Archiver', async () => { await post('/api/budget', { action: 'archive', name: b.name }); done('Budget archivé', reload); },
    'danger', `Archiver « ${b.name} » ? Il disparaît de la page ; ses dépenses passées restent dans Firefly III.`]] : []);
}

/** A bill (b is a row of /api/bills, null for a new one). */
export function openBill(b) {
  const box = dialog(b ? `Abonnement « ${b.name} »` : 'Nouvel abonnement');
  const name = el('input', { type: 'text', maxLength: 60, value: b ? b.name : '', placeholder: 'Netflix', autocomplete: 'off' });
  const min = money(b ? b.min : '');
  const max = money(b && b.max !== b.min ? b.max : '', 'pareil');
  const freq = select(FREQ, b ? b.frequency : 'monthly');
  const date = el('input', { type: 'date', value: b ? b.date : today() });
  form(box, [field('Nom', name), el('div', { className: 'edit-row' }, [field('Montant (€)', min), field('Montant maximum (€)', max, 'Si le prix varie.')]),
    el('div', { className: 'edit-row' }, [field('Fréquence', freq), field('Date d\'un prélèvement', date, 'Les suivants en découlent.')])],
  async () => {
    await post('/api/bill', { action: 'save', id: b ? b.id : undefined, name: name.value, min: min.value, max: max.value.trim() || min.value, frequency: freq.value, date: date.value });
    done(b ? 'Abonnement modifié' : 'Abonnement ajouté', reload);
  }, b ? 'Enregistrer' : 'Ajouter', b ? [['Supprimer', async () => { await post('/api/bill', { action: 'delete', id: b.id }); done('Abonnement supprimé', reload); },
    'danger', `Supprimer « ${b.name} » ? Les paiements déjà faits restent dans Firefly III.`]] : []);
}

export function openValue(a) {
  const box = dialog(a.name);
  const value = money(a.balance);
  form(box, [field('Valeur du contrat aujourd\'hui (€)', value, 'L\'écart avec la valeur actuelle est compté comme plus ou moins-value.')], async () => {
    await post('/api/value', { action: 'save', name: a.name, value: value.value });
    done('Valeur mise à jour', reload);
  }, 'Enregistrer');
}
