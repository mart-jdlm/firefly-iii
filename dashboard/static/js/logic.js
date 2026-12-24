/* Pure logic of the dashboard: no DOM, no fetch, no shared state. Everything the pages decide
   (projections, alerts, insights, comparisons, sorting, CSV) is computed here from plain data,
   so it can be tested on its own (see dashboard/tests/js). */
import { avg, esc, eur, eur2, mlabel } from './format.js';

export const INFLATION = 0.02;
export const PER_MONTH = { monthly: 1, yearly: 1 / 12, weekly: 52 / 12, quarterly: 1 / 3, 'half-year': 1 / 6 };
export const ORDER = ['weekly', 'monthly', 'quarterly', 'half-year', 'yearly'];
const DAY = 864e5;
const frDay = iso => new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'long' }).format(new Date(iso + 'T12:00:00'));

/** Net worth month by month: savings S per month, `share` of it paid into the PEA, yearly yields
 *  rc (savings accounts) and rp (PEA). Returns [{nw, paid}] for months 0..years*12. */
export function project(S, share, rc, rp, years, cash0, pea0, debts, infl = false) {
  const mc = Math.pow(1 + rc / 100, 1 / 12) - 1, mp = Math.pow(1 + rp / 100, 1 / 12) - 1;
  const out = [{ nw: cash0 + pea0 + debts, paid: 0 }];
  let c = cash0, p = pea0, paid = 0;
  for (let i = 1; i <= years * 12; i++) {
    c = c * (1 + mc) + S * (1 - share); p = p * (1 + mp) + S * share; paid += S;
    let nw = c + p + debts;
    if (infl) nw /= Math.pow(1 + INFLATION, i / 12);
    out.push({ nw, paid });
  }
  return out;
}

/** Cash and savings against the average spending of the last 3 complete months. */
export function runway(months) {
  const spend = avg(months.slice(-4, -1).map(m => m.spent));
  const last = months[months.length - 1].net_worth, liquid = last.courant + last.epargne;
  return { spend, liquid, months: spend > 0 ? liquid / spend : null };
}

export const billCost = b => b.amount * (PER_MONTH[b.frequency] || 1);

/** Subscriptions by cost (default), name, or frequency then cost. */
export function sortBills(bills, mode) {
  const by = mode === 'name' ? (a, b) => a.name.localeCompare(b.name, 'fr')
    : mode === 'freq' ? (a, b) => ORDER.indexOf(a.frequency) - ORDER.indexOf(b.frequency) || billCost(b) - billCost(a)
    : (a, b) => billCost(b) - billCost(a);
  return [...bills].sort(by);
}

/** What is left in the current month's budgets. Only budgets with a limit count; `left` is the
 *  limits minus what was spent in them, so an overspent budget eats into the others. `due` is
 *  what is still to be debited this month (already meant to fit in a budget, so not subtracted
 *  again). Null without any limit. */
export function monthLeft(budgets, upcoming, now) {
  const rows = (budgets || []).filter(b => b.limit).map(b => ({ name: b.name, limit: b.limit, spent: b.spent, left: b.limit - b.spent }));
  if (!rows.length) return null;
  const sum = k => Math.round(rows.reduce((a, r) => a + r[k], 0) * 100) / 100;
  const day = now.getDate(), days = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate() - day + 1;
  const prefix = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-`;
  const today = prefix + String(day).padStart(2, '0');
  const due = (upcoming || []).filter(u => u.date.startsWith(prefix) && u.date >= today).reduce((a, u) => a + u.amount, 0);
  const left = sum('left');
  return { rows: rows.sort((a, b) => a.left - b.left), limit: sum('limit'), spent: sum('spent'), left, days,
    perDay: left > 0 ? left / days : 0, due: Math.round(due * 100) / 100 };
}

/** Alerts of the overview as {items: [[emoji, tone, title, text]], budgetCount}. `budgets` is the
 *  current month's budgets and `bills` the upcoming payments (either may be null when unavailable). */
export function computeAlerts({ budgets, bills, months, now }) {
  const out = [];
  let budgetCount = 0;
  if (budgets) {
    const day = now.getDate(), dim = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate();
    budgets.filter(x => x.limit).forEach(x => {
      const pct = x.spent / x.limit * 100, proj = day >= 7 ? x.spent / day * dim : 0;
      if (pct >= 100) out.push(['🚨', 'down', `${x.name} : budget dépassé`, `${eur(x.spent)} dépensés sur ${eur(x.limit)} prévus (+${eur(x.spent - x.limit)})`, 2]);
      else if (pct >= 80) out.push(['⚠️', 'warn', `${x.name} : ${Math.round(pct)} % du budget consommé`, `${eur(x.spent)} sur ${eur(x.limit)}, il reste ${eur(x.limit - x.spent)}`, 1]);
      else if (pct >= 50 && proj > x.limit * 1.1) out.push(['📈', 'warn', `${x.name} : rythme de dépense élevé`, `Au rythme actuel, dépassement estimé de ${eur(proj - x.limit)} d'ici la fin du mois`, 0]);
    });
    budgetCount = out.length;
    out.sort((p, q) => q[4] - p[4]);
  }
  if (bills) {
    const today = new Date(now); today.setHours(12, 0, 0, 0);
    const inDays = u => Math.round((new Date(u.date + 'T12:00:00') - today) / DAY);
    bills.upcoming.filter(u => inDays(u) >= 0 && inDays(u) <= 3).forEach(u => {
      const n = inDays(u);
      out.push(['📅', '', `${u.name} : ${eur2(u.amount)}`, n === 0 ? "Aujourd'hui" : n === 1 ? 'Demain' : `Dans ${n} jours`, 0]);
    });
  }
  const { spend, months: rw } = runway(months);
  if (rw !== null && rw < 3) {
    const m = rw.toFixed(1).replace('.', ',');
    out.push(['🛟', rw < 1 ? 'down' : 'warn', `Autonomie : ${m} mois`, `Les liquidités couvrent ${m} mois de dépenses (${eur(spend)} par mois). Repère : 3 mois minimum`, 1]);
  }
  return { items: out.map(a => a.slice(0, 4)), budgetCount };
}

/** Alerts computed by the server (/api/alerts): unusual expenses, subscription price changes and
 *  transactions without a category. Items are [emoji, tone, title, text, link], where link says
 *  where a click leads: {month, cat?, q?} for the Transactions page. */
export function extraAlerts(data) {
  if (!data) return [];
  const out = [], m = data.uncategorised;
  (data.unusual || []).forEach(u => out.push(['🔍', 'warn', `Dépense inhabituelle : ${eur2(u.amount)}`,
    `${u.description.length > 48 ? u.description.slice(0, 47) + '…' : u.description} · ${u.category} · montant habituel : ${eur(u.usual)}`,
    { month: u.date.slice(0, 7), cat: u.category }]));
  (data.price_changes || []).forEach(c => out.push(['🏷️', c.now > c.before ? 'warn' : '', `${c.name} : ${c.now > c.before ? 'hausse' : 'baisse'} de prix`,
    `Dernier prélèvement ${eur2(c.now)}, le précédent ${eur2(c.before)}`, { month: c.date.slice(0, 7), q: c.name }]));
  (data.overbooked || []).forEach(o => out.push(['•', 'warn', `${o.account} : tirelires supérieures au solde`,
    `${eur2(o.missing)} réservés en trop par rapport au solde du compte`, { page: 'goals' }]));
  if (m && m.count) out.push(['•', '', `${m.count} transaction${m.count > 1 ? 's' : ''} sans catégorie`,
    `${eur(m.amount)} à classer, ${mlabel(m.month, true)}`, { month: m.month, cat: 'none' }]);
  return out;
}

/** Why a month's savings (net worth growth without the market) differ from income minus spending:
 *  a sentence naming the parts of at least 1 €, or '' when they agree. */
export function saveGap(m) {
  const gap = m.saved - m.saved_simple, debts = m.debts || 0, other = gap - debts;
  if (Math.abs(gap) < 1) return '';
  const signed = v => (v < 0 ? '−' : '+') + eur(Math.abs(v));
  const parts = [[debts, debts < 0 ? 'argent emprunté (dettes)' : 'dettes remboursées'], [other, 'soldes initiaux et ajustements']]
    .filter(([v]) => Math.abs(v) >= 1).map(([v, name]) => `${signed(v)} ${name}`);
  return `Épargne : revenus − dépenses = ${signed(m.saved_simple)}, puis ${parts.join(', ')}.`;
}

/** "À retenir": up to 5 [emoji, html] lines from the last complete month, the 3 before it and the
 *  next bill (`bills` may be null). */
const de = m => (/^[aeiouhéèêô]/i.test(m) ? "d'" : 'de ') + m;

export function computeInsights(months, bills) {
  const out = [], n = months.length, done = months[Math.max(0, n - 2)], prev = months.slice(Math.max(0, n - 5), n - 2);
  const monthName = mlabel(done.month, true).split(' ')[0];
  if (done.earned > 0 || done.saved) {
    const rate = done.earned > 0 ? Math.round(done.saved / done.earned * 100) : null;
    out.push(done.saved >= 0
      ? ['💰', `Épargne ${de(monthName)} : <b>${eur(done.saved)}</b>${rate !== null ? ` (${rate} % des revenus)` : ''}`]
      : ['📉', `Patrimoine ${de(monthName)} : <b>−${eur(-done.saved)}</b> hors marché`]);
  }
  if (prev.length) {
    const a = avg(prev.map(p => p.spent)), d = done.spent - a;
    if (a > 0 && Math.abs(d / a) > .08) out.push([d < 0 ? '✅' : '⚠️', `Dépenses ${de(monthName)} : <b>${d < 0 ? '−' : '+'}${Math.abs(Math.round(d / a * 100))} %</b> par rapport à la moyenne des ${prev.length} mois précédents`]);
    const rises = Object.entries(done.expenses).map(([c, v]) => [c, v, avg(prev.map(p => p.expenses[c] || 0))])
      .filter(([, v, m]) => v - m > 40 && v > m * 1.3).sort((x, y) => (y[1] - y[2]) - (x[1] - x[2]));
    if (rises.length) out.push(['🔺', `<b>${esc(rises[0][0])}</b> : ${eur(rises[0][1])} contre ${eur(rises[0][2])} en moyenne`]);
  }
  if (bills && bills.upcoming.length) {
    const u = bills.upcoming[0];
    out.push(['📅', `Prochain prélèvement : <b>${esc(u.name)}</b>, ${eur2(u.amount)} le ${frDay(u.date)}`]);
  }
  return out.slice(0, 5);
}

/** Month `r` against the same month a year earlier `p`: the three totals, then the (up to 4)
 *  expense categories that moved by at least 20 €. Rows are [name, now, then, lowIsGood]. */
export function yoyRows(r, p) {
  const rows = [['Revenus', r.earned, p.earned, false], ['Dépenses', r.spent, p.spent, true], ['Épargne', r.saved, p.saved, false]];
  const cats = [...new Set([...Object.keys(r.expenses), ...Object.keys(p.expenses)])]
    .map(c => [c, r.expenses[c] || 0, p.expenses[c] || 0])
    .filter(([, a, b]) => Math.abs(a - b) >= 20)
    .sort((x, y) => Math.abs(y[1] - y[2]) - Math.abs(x[1] - x[2])).slice(0, 4);
  return { rows, cats };
}

/** CSV for French spreadsheets: BOM, `;` separator, decimal comma, expenses negative, oldest first.
 *  Text that starts with = + - @ is prefixed so a spreadsheet cannot run it as a formula. */
export function buildCsv(transactions) {
  const q = v => { let t = String(v ?? ''); if (/^[=+\-@\t\r]/.test(t)) t = "'" + t; return '"' + t.replace(/"/g, '""') + '"'; };
  const type = { withdrawal: 'Dépense', deposit: 'Revenu', transfer: 'Virement' };
  const num = t => (t.type === 'withdrawal' ? -t.amount : t.amount).toFixed(2).replace('.', ',');
  const lines = [['Date', 'Type', 'Libellé', 'Montant', 'Catégorie', 'Budget', 'Compte source', 'Compte destination', 'Notes'].join(';'),
    ...[...transactions].sort((a, b) => a.date.localeCompare(b.date)).map(t =>
      [t.date, type[t.type] || t.type, q(t.description), num(t), q(t.category), q(t.budget), q(t.source), q(t.destination), q(t.notes)].join(';'))];
  return '﻿' + lines.join('\r\n');
}

const dayNum = iso => Date.parse(iso + 'T12:00:00Z') / DAY;

/** Money-weighted yearly return (XIRR) of a PEA: `flows` are [{date, amount}] with deposits
 *  positive, and the account is worth `endValue` on `endDate`. Returns a rate (0.05 = 5 %), or null
 *  when the history is under 90 days (a yearly figure would mean nothing), has no deposit or has no
 *  solution. */
export function xirr(flows, endValue, endDate) {
  if (!flows.length || flows.reduce((a, f) => a + f.amount, 0) <= 0) return null;
  const t0 = dayNum(flows[0].date), end = dayNum(endDate) - t0;
  if (end < 90) return null;
  const npv = r => flows.reduce((a, f) => a - f.amount / Math.pow(1 + r, (dayNum(f.date) - t0) / 365), 0) + endValue / Math.pow(1 + r, end / 365);
  let lo = -0.95, hi = 10;
  if (npv(lo) * npv(hi) > 0) return null;
  for (let i = 0; i < 200; i++) { const mid = (lo + hi) / 2; if (npv(lo) * npv(mid) <= 0) hi = mid; else lo = mid; }
  return (lo + hi) / 2;
}

/** Performance of the investments themselves, without the effect of deposits: `values` are the
 *  account's value at each month end, [{month, value}], `flows` as above. Each month is a modified
 *  Dietz return (deposits count half a month; the first month counts them whole), chained. Returns
 *  the cumulative return (0.03 = 3 %) or null when no month can be measured. */
export function twr(values, flows) {
  const net = {};
  flows.forEach(f => { net[f.date.slice(0, 7)] = (net[f.date.slice(0, 7)] || 0) + f.amount; });
  let acc = 1, measured = 0, prev = 0;
  values.forEach(({ month, value }) => {
    const f = net[month] || 0, base = prev > 0 ? prev + f / 2 : f;
    if (base > 0) { acc *= 1 + (value - prev - f) / base; measured++; }
    prev = value;
  });
  return measured ? acc - 1 : null;
}

/** What the same deposits would be worth in an index: `prices` are daily closes [[date, price]]
 *  (oldest first). Each deposit buys at the first close on or after its date. Returns valueAt(date)
 *  = units held that day × the last close up to that day (0 before the first deposit or close). */
export function simulate(flows, prices) {
  const buys = flows.map(f => {
    const p = prices.find(([d]) => d >= f.date) || prices[prices.length - 1];
    return { date: f.date, units: f.amount / p[1] };
  });
  return date => {
    let close = null;
    for (const [d, c] of prices) { if (d > date) break; close = c; }
    return close === null ? 0 : buys.filter(b => b.date <= date).reduce((a, b) => a + b.units, 0) * close;
  };
}

export const PERIODS = [['month', 'Mois choisi'], ['30d', '30 derniers jours'], ['3m', '3 derniers mois'], ['6m', '6 derniers mois'],
  ['ytd', "Depuis janvier"], ['12m', '12 derniers mois'], ['custom', 'Dates précises…']];

/** [start, end] (YYYY-MM-DD) of a preset period ending today: the 3, 6 and 12 month ones start on
 *  the first of the month, so the current month is counted. Null for 'month' and 'custom'. */
export function periodRange(key, today) {
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const y = today.getFullYear(), m = today.getMonth(), end = iso(today);
  switch (key) {
    case '30d': return [iso(new Date(y, m, today.getDate() - 29)), end];
    case '3m': return [iso(new Date(y, m - 2, 1)), end];
    case '6m': return [iso(new Date(y, m - 5, 1)), end];
    case '12m': return [iso(new Date(y, m - 11, 1)), end];
    case 'ytd': return [`${y}-01-01`, end];
    default: return null;
  }
}

/** Accent- and case-insensitive match of every word of `query` in `text` (an empty query matches). */
export function matches(query, text) {
  const norm = s => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  const t = norm(text);
  return norm(query).split(/\s+/).filter(Boolean).every(w => t.includes(w));
}

/** What a transaction is on the page: "expense", "income" or "transfer". */
export const txKind = t => (t.type === 'withdrawal' ? 'expense' : t.type === 'deposit' ? 'income' : 'transfer');

/** Totals of a list as every page words them: `spent` is what went out (`out`) minus what was
 *  given back (`back`), `income` leaves the refunds out. A list with no spending (only the
 *  incomes, say) keeps `spent` at 0 rather than showing it negative. */
export function txTotals(txs) {
  let out = 0, back = 0, income = 0;
  for (const t of txs) {
    if (t.type === 'withdrawal') out += t.amount;
    else if (t.type === 'deposit') { if (t.refund) back += t.amount; else income += t.amount; }
  }
  return { out, back, income, spent: out ? out - back : 0, balance: income + back - out };
}

/**
 * The transactions the Transactions filters keep. `f` is {q, cat, bud, type} where cat / bud are
 * '' (any), `none` (without one) or a name, and type is 'all' or a txKind. The text matches every
 * word, ignoring case and accents, in the label, category, budget, accounts and notes, and an
 * amount typed with a comma or a dot ("12,5" finds 12.50 €).
 */
export function filterTransactions(list, f, none) {
  const words = (f.q || '').trim();
  const amount = /^\d+([.,]\d{1,2})?$/.test(words) ? Number(words.replace(',', '.')) : null;
  return list.filter(t => (f.type === 'all' || txKind(t) === f.type)
    && (!f.cat || (f.cat === none ? !t.category : t.category === f.cat))
    && (!f.bud || (f.bud === none ? !t.budget : t.budget === f.bud))
    && (!words || (amount !== null && Math.abs(t.amount - amount) < 0.005)
      || matches(words, [t.description, t.category, t.budget, t.source, t.destination, t.notes].filter(Boolean).join(' '))));
}

/* ---------- placements: gain per line, sorting, diversification ---------- */

/** What a line gained since it was bought: null without a purchase price or a price today. */
export const lineGain = p => (p.value !== null && p.cost ? { amount: p.value - p.cost, pct: p.value / p.cost - 1 } : null);

/** Positions by "value" (largest first), "gain" (best return since purchase; lines without a purchase price last) or "day". Never modifies the input. */
export function sortPositions(positions, by) {
  const key = { value: p => p.value, day: p => p.day, gain: p => lineGain(p)?.pct ?? null }[by] || (p => p.value);
  return [...positions].sort((a, b) => {
    const x = key(a), y = key(b);
    if (x === null && y === null) return 0;
    if (x === null) return 1;
    if (y === null) return -1;
    return y - x;
  });
}

export const UNCLASSED = 'Non classé';

/**
 * The portfolio cut by an axis: "classe" (asset class), "zones" or "secteurs". `breakdown` is the
 * content of repartition.json ({symbol: {classe, zones: {name: %}, secteurs: {name: %}}}); a line
 * the file does not describe goes to "Non classé", the part of a line its weights leave out (under
 * 100 %) to "Autres", and cash to "Liquidités". Returns rows by size, "Non classé" last, and the total.
 */
export function diversify(positions, cash, breakdown, axis) {
  const acc = new Map(), add = (name, v) => acc.set(name, (acc.get(name) || 0) + v);
  for (const p of positions) {
    if (p.value === null) continue;
    const info = breakdown?.[p.symbol];
    if (axis === 'classe') { add(info?.classe || UNCLASSED, p.value); continue; }
    const w = info?.[axis] || {}, sum = Object.values(w).reduce((a, b) => a + b, 0);
    if (!sum) { add(UNCLASSED, p.value); continue; }
    for (const [name, x] of Object.entries(w)) add(name, p.value * x / Math.max(sum, 100));
    if (sum < 100) add('Autres', p.value * (100 - sum) / 100);
  }
  if (cash > 0) add('Liquidités', cash);
  const rows = [...acc].map(([name, value]) => ({ name, value })).filter(r => r.value > 0.005)
    .sort((a, b) => (a.name === UNCLASSED) - (b.name === UNCLASSED) || b.value - a.value);
  return { rows, total: rows.reduce((a, r) => a + r.value, 0) };
}

/* ---------- pace of spending, expected dividends ---------- */

/**
 * Cumulative spending of a month, day by day: element i is what was spent from day 1 to day i + 1.
 * Withdrawals add up, refunds come off on the day they arrive. `days` is how many days to give (the month's length by default; the
 * current day for a month in progress).
 */
export function cumulativeSpend(txs, month, days) {
  const [y, m] = month.split('-').map(Number), n = days ?? new Date(Date.UTC(y, m, 0)).getUTCDate();
  const perDay = Array(n).fill(0);
  for (const t of txs) {
    const sign = t.type === 'withdrawal' ? 1 : t.refund ? -1 : 0;
    if (!sign || !t.date.startsWith(month)) continue;
    const d = +t.date.slice(8, 10);
    if (d >= 1 && d <= n) perDay[d - 1] += sign * t.amount;
  }
  let total = 0;
  return perDay.map(v => (total += v));
}

/**
 * What the dividends of the last 12 months suggest for the next 12: each one is expected again a
 * year later. Returns what was received over the last 12 months and the expected payments (by date); the expected total is the received one. An estimate from last year only: companies change what they pay.
 */
export function dividendOutlook(dividends, todayIso) {
  const shift = (iso, years) => { const d = new Date(iso + 'T12:00:00Z'); d.setUTCFullYear(d.getUTCFullYear() + years); return d.toISOString().slice(0, 10); };
  const since = shift(todayIso, -1);
  const lastYear = dividends.filter(d => d.date > since && d.date <= todayIso);
  const expected = lastYear.map(d => ({ date: shift(d.date, 1), amount: d.amount })).sort((a, b) => a.date.localeCompare(b.date));
  const received = lastYear.reduce((a, d) => a + d.amount, 0);
  return { received, expected };
}

/**
 * A saved layout of the overview ({order, hidden}) made valid against the cards that exist: unknown
 * ids are dropped, new cards are added at the end, and anything malformed gives the default.
 */
export function normalizeLayout(saved, ids) {
  const order = Array.isArray(saved?.order) ? saved.order.filter((id, i, a) => ids.includes(id) && a.indexOf(id) === i) : [];
  const hidden = Array.isArray(saved?.hidden) ? saved.hidden.filter((id, i, a) => ids.includes(id) && a.indexOf(id) === i) : [];
  return { order: [...order, ...ids.filter(id => !order.includes(id))], hidden };
}

/* Account page: what one account did from `from` (YYYY-MM-DD) on. `data` is /api/account.
   Transfers count as entries or exits of this account; the key of a transfer is the other account.
   `label` tidies a bank wording, to group the payments to a payee Firefly does not know. */
export const UNKNOWN_PARTY = /^\(.*\)$/;
export function accountKey(t) {
  if (t.type === 'transfer') return (t.signed < 0 ? 'Vers ' : 'Depuis ') + t.other;
  if (t.type === 'opening balance') return 'Solde initial';
  return t.category || 'Sans catégorie';
}
export function accountStats(data, from, label = s => s) {
  const rows = data.transactions.filter(t => t.date >= from);
  const daily = data.daily.filter(([d], i, l) => d >= from || (l[i + 1] && l[i + 1][0] >= from));
  const start = daily.length ? daily[0][1] : data.balance;
  let lo = daily[0] || ['', data.balance], hi = lo, sum = 0;
  daily.forEach(p => { if (p[1] < lo[1]) lo = p; if (p[1] > hi[1]) hi = p; sum += p[1]; });
  const months = {}, inBy = {}, outBy = {}, payees = {};
  for (const t of rows) {
    const m = t.date.slice(0, 7), r = (months[m] = months[m] || { month: m, in: 0, out: 0, count: 0 });
    r.count++;
    if (t.signed >= 0) r.in += t.signed; else r.out -= t.signed;
    const by = t.signed >= 0 ? inBy : outBy, k = accountKey(t);
    by[k] = (by[k] || 0) + Math.abs(t.signed);
    if (t.signed < 0 && t.type === 'withdrawal') {
      const p = UNKNOWN_PARTY.test(t.other || '') ? null : t.other;
      const key = p || label(t.description);
      const e = (payees[key] = payees[key] || { name: key, raw: !p, total: 0, count: 0, last: t.date });
      e.total -= t.signed; e.count++; if (t.date > e.last) e.last = t.date;
    }
  }
  // every month of the span, the quiet ones too, so the chart keeps its time scale
  const last = (daily.length ? daily[daily.length - 1][0] : from).slice(0, 7);
  for (let [y, m] = from.slice(0, 7).split('-').map(Number); `${y}-${String(m).padStart(2, '0')}` <= last; m === 12 ? (y++, m = 1) : m++) {
    const k = `${y}-${String(m).padStart(2, '0')}`;
    months[k] = months[k] || { month: k, in: 0, out: 0, count: 0 };
  }
  const sorted = o => Object.entries(o).map(([name, total]) => ({ name, total: Math.round(total * 100) / 100 })).sort((a, b) => b.total - a.total);
  const total = k => Math.round(rows.reduce((a, t) => a + (k === 'in' ? Math.max(t.signed, 0) : Math.max(-t.signed, 0)), 0) * 100) / 100;
  return {
    rows, daily, start, end: data.balance, change: Math.round((data.balance - start) * 100) / 100,
    in: total('in'), out: total('out'), low: lo, high: hi, mean: daily.length ? sum / daily.length : data.balance,
    months: Object.values(months).sort((a, b) => a.month.localeCompare(b.month)),
    inBy: sorted(inBy), outBy: sorted(outBy),
    payees: Object.values(payees).sort((a, b) => b.total - a.total),
    big: [...rows].sort((a, b) => Math.abs(b.signed) - Math.abs(a.signed)).slice(0, 6),
  };
}
