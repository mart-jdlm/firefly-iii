import { test } from 'node:test';
import assert from 'node:assert/strict';
import { filterTransactions, txKind, normalizeLayout, cumulativeSpend, dividendOutlook, diversify, lineGain, sortPositions, billCost, buildCsv, computeAlerts, computeInsights, extraAlerts, matches, periodRange, project, simulate, twr, xirr, runway, sortBills, yoyRows, accountStats, accountKey } from '../../static/js/logic.js';

const plain = s => s.replace(/[  ]/g, ' ');
const near = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) < eps, `${a} is not ${b}`);

/* ---------- project ---------- */
test('project without yield adds the savings each month', () => {
  const out = project(100, 0, 0, 0, 1, 1000, 0, -200);
  assert.equal(out.length, 13);
  assert.deepEqual(out[0], { nw: 800, paid: 0 });
  near(out[12].nw, 800 + 1200); assert.equal(out[12].paid, 1200);
});

test('project compounds the yearly yield monthly: 12 % a year on cash gives exactly 12 %', () => {
  const out = project(0, 0, 12, 0, 1, 1000, 0, 0);
  near(out[12].nw, 1120, 1e-6);
});

test('project sends the share to the PEA and the rest to savings', () => {
  const out = project(100, 0.5, 0, 0, 1, 0, 0, 0);
  near(out[12].nw, 1200);                                  // split does not matter without yield
  const pea = project(100, 1, 0, 10, 1, 0, 0, 0)[12].nw, cash = project(100, 0, 10, 0, 1, 0, 0, 0)[12].nw;
  assert.ok(pea > 1200, 'PEA yield applies to the PEA share');
  near(pea, cash, 1e-9);                                   // same yield on the same money
});

test('project in today\'s euros divides by 2 % inflation a year', () => {
  const real = project(0, 0, 0, 0, 1, 1000, 0, 0, true);
  near(real[12].nw, 1000 / 1.02);
  near(project(0, 0, 0, 0, 1, 1000, 0, 0, false)[12].nw, 1000);
});

test('project with a zero horizon is just the starting point', () => {
  assert.deepEqual(project(100, 0.5, 2, 5, 0, 10, 20, -5), [{ nw: 25, paid: 0 }]);
});

/* ---------- runway ---------- */
const month = (m, o = {}) => ({ month: m, earned: 0, spent: 0, saved: 0, expenses: {}, income: {}, net_worth: { courant: 0, epargne: 0, investissements: 0, dettes: 0, total: 0, accounts: [] }, ...o });

test('runway: liquidity over the average spending of the last 3 complete months', () => {
  const months = [month('2026-06', { spent: 9999 }), month('2026-07', { spent: 1000 }), month('2026-08', { spent: 2000 }),
    month('2026-09', { spent: 3000 }), month('2026-10', { spent: 50, net_worth: { courant: 1000, epargne: 5000, investissements: 800, dettes: 0, total: 0, accounts: [] } })];
  const r = runway(months);
  assert.equal(r.spend, 2000); assert.equal(r.liquid, 6000); assert.equal(r.months, 3);
});

test('runway is null without spending', () => {
  assert.equal(runway([month('2026-08'), month('2026-09'), month('2026-10'), month('2026-11')]).months, null);
});

/* ---------- computeAlerts ---------- */
const NOW = new Date(2026, 10, 17, 9, 0);                  // 17 November: day 17 of 30
const richMonths = [month('2026-08', { spent: 1000 }), month('2026-09', { spent: 1000 }), month('2026-10', { spent: 1000 }),
  month('2026-11', { net_worth: { courant: 9000, epargne: 9000, investissements: 0, dettes: 0, total: 0, accounts: [] } })];
const alerts = (budgets, bills = null, months = richMonths) => computeAlerts({ budgets, bills, months, now: NOW });

test('alerts: a budget over its limit', () => {
  const { items, budgetCount } = alerts([{ name: 'Loisirs', limit: 100, spent: 120 }]);
  assert.equal(budgetCount, 1);
  assert.equal(items[0][0], '🚨'); assert.equal(items[0][1], 'down');
  assert.equal(items[0][2], 'Loisirs : budget dépassé');
  assert.match(plain(items[0][3]), /120 € dépensés sur 100 € prévus \(\+20 €\)/);
});

test('alerts: 80 % used says how much is left and for how many days', () => {
  const { items } = alerts([{ name: 'Sorties', limit: 100, spent: 85 }]);
  assert.equal(items[0][0], '⚠️'); assert.equal(items[0][1], 'warn');
  assert.equal(items[0][2], 'Sorties : 85 % du budget consommé');
  assert.match(plain(items[0][3]), /il reste 15 €/);
});

test('alerts: a pace that will break the budget is flagged only with enough history', () => {
  assert.equal(alerts([{ name: 'A', limit: 100, spent: 60 }]).items.length, 0, '60 at day 17 projects 106: under +10 %');
  const hot = alerts([{ name: 'A', limit: 100, spent: 70 }]).items;
  assert.equal(hot[0][0], '📈'); assert.match(plain(hot[0][3]), /dépassement estimé de 24 €/);
  const early = computeAlerts({ budgets: [{ name: 'A', limit: 100, spent: 70 }], bills: null, months: richMonths, now: new Date(2026, 10, 5) });
  assert.equal(early.items.length, 0, 'before day 7 the pace says nothing');
  assert.equal(alerts([{ name: 'A', limit: 100, spent: 40 }]).items.length, 0, 'under 50 % no projection');
});

test('alerts: budgets without a limit are ignored, worst first, count is for budgets only', () => {
  const { items, budgetCount } = alerts([
    { name: 'Sans plafond', limit: null, spent: 999 },
    { name: 'Presque', limit: 100, spent: 90 },
    { name: 'Dépassé', limit: 100, spent: 130 },
  ], { upcoming: [{ name: 'Loyer', amount: 500, date: '2026-11-18' }] });
  assert.equal(budgetCount, 2);
  assert.deepEqual(items.map(i => i[2].split(' :')[0]), ['Dépassé', 'Presque', 'Loyer']);
});

test('alerts: bills due in the next 3 days only', () => {
  const bills = { upcoming: [
    { name: 'Hier', amount: 1, date: '2026-11-16' }, { name: 'Auj', amount: 2, date: '2026-11-17' },
    { name: 'Demain', amount: 3, date: '2026-11-18' }, { name: 'Dans 3', amount: 4, date: '2026-11-20' }, { name: 'Dans 4', amount: 5, date: '2026-11-21' }] };
  const { items } = alerts(null, bills);
  assert.deepEqual(items.map(i => i[2].split(' :')[0]), ['Auj', 'Demain', 'Dans 3']);
  assert.equal(items[0][3], "Aujourd'hui");
  assert.equal(items[1][3], 'Demain');
  assert.equal(items[2][3], 'Dans 3 jours');
});

test('alerts: thin safety margin, warn under 3 months and down under 1', () => {
  const thin = (liquid) => [month('2026-08', { spent: 1000 }), month('2026-09', { spent: 1000 }), month('2026-10', { spent: 1000 }),
    month('2026-11', { net_worth: { courant: liquid, epargne: 0, investissements: 0, dettes: 0, total: 0, accounts: [] } })];
  const warn = alerts(null, null, thin(2000)).items[0];
  assert.equal(warn[0], '🛟'); assert.equal(warn[1], 'warn'); assert.equal(warn[2], 'Autonomie : 2,0 mois');
  assert.equal(alerts(null, null, thin(500)).items[0][1], 'down');
  assert.equal(alerts(null, null, thin(3000)).items.length, 0, 'exactly 3 months is fine');
});

test('alerts: nothing available gives no alerts, and every item has 4 fields', () => {
  assert.deepEqual(alerts(null, null), { items: [], budgetCount: 0 });
  const { items } = alerts([{ name: 'A', limit: 100, spent: 120 }]);
  assert.equal(items[0].length, 4);
});

/* ---------- computeInsights ---------- */
const series = [
  month('2026-05', { spent: 1000, earned: 2000, saved: 500 }),
  month('2026-06', { spent: 1000, earned: 2000, saved: 500 }),
  month('2026-07', { spent: 1000, earned: 2000, saved: 500 }),
  month('2026-08', { spent: 1500, earned: 2000, saved: 400, expenses: { Sorties: 400, Courses: 300 } }),
  month('2026-09', { spent: 10 }),                          // the current month, ignored
];

test('insights: saving, spending against the 3 months before, rising category', () => {
  const prev = series.slice(0, 3).map(m => ({ ...m, expenses: { Sorties: 100, Courses: 290 } }));
  const out = computeInsights([...prev, series[3], series[4]], null).map(([e, h]) => [e, plain(h)]);
  assert.deepEqual(out.map(o => o[0]), ['💰', '⚠️', '🔺']);
  assert.match(out[0][1], /Épargne d'août : <b>400 €<\/b> \(20 % des revenus\)/);
  assert.match(out[1][1], /<b>\+50 %<\/b> par rapport à la moyenne des 3 mois précédents/);
  assert.match(out[2][1], /<b>Sorties<\/b> : 400 € contre 100 € en moyenne/);
});

test('insights: a month spent below average is good news; a negative saving is a drop', () => {
  const m = [month('2026-05', { spent: 1000 }), month('2026-06', { spent: 1000 }), month('2026-07', { spent: 1000 }),
    month('2026-08', { spent: 500, earned: 1000, saved: -80 }), month('2026-09')];
  const out = computeInsights(m, null);
  assert.deepEqual(out.map(o => o[0]), ['📉', '✅']);
  assert.match(plain(out[0][1]), /<b>−80 €<\/b> hors marché/);
});

test('insights: next bill, and never more than 5 lines', () => {
  const out = computeInsights(series, { upcoming: [{ name: 'Netflix', amount: 13.5, date: '2026-11-21' }] });
  const last = out[out.length - 1];
  assert.equal(last[0], '📅'); assert.match(plain(last[1]), /Netflix<\/b>, 13,50 € le 21 novembre/);
  const full = computeInsights(series, { upcoming: [{ name: 'X', amount: 1, date: '2026-11-21' }] });
  assert.ok(full.length <= 5);
});

test('insights: not enough data gives nothing', () => {
  assert.deepEqual(computeInsights([month('2026-08'), month('2026-09')], null), []);
});

/* ---------- yoyRows ---------- */
test('yoy: totals first, then up to 4 categories by size of change (20 € minimum)', () => {
  const now = month('2026-10', { earned: 1000, spent: 500, saved: 500, expenses: { A: 100, B: 300, C: 50, D: 10, E: 0, F: 80 } });
  const then = month('2025-10', { earned: 2000, spent: 900, saved: -100, expenses: { A: 100, B: 100, C: 10, D: 5, E: 400, F: 0, G: 25 } });
  const { rows, cats } = yoyRows(now, then);
  assert.deepEqual(rows, [['Revenus', 1000, 2000, false], ['Dépenses', 500, 900, true], ['Épargne', 500, -100, false]]);
  assert.deepEqual(cats, [['E', 0, 400], ['B', 300, 100], ['F', 80, 0], ['C', 50, 10]]);
});

/* ---------- bills ---------- */
const bills = [
  { name: 'Strava', amount: 60, frequency: 'yearly' },
  { name: 'Claude', amount: 22.5, frequency: 'monthly' },
  { name: 'Assurance', amount: 30, frequency: 'quarterly' },
  { name: 'Abo hebdo', amount: 2, frequency: 'weekly' },
  { name: 'AXA', amount: 10, frequency: 'monthly' },
];

test('billCost is the monthly equivalent', () => {
  near(billCost({ amount: 60, frequency: 'yearly' }), 5);
  near(billCost({ amount: 30, frequency: 'quarterly' }), 10);
  near(billCost({ amount: 2, frequency: 'weekly' }), 2 * 52 / 12);
  assert.equal(billCost({ amount: 7, frequency: 'unknown' }), 7);
});

test('sortBills by cost, name or frequency, without touching the input', () => {
  const copy = JSON.stringify(bills);
  const costs = sortBills(bills, 'cost').map(billCost);
  assert.deepEqual(costs, [...costs].sort((a, b) => b - a));
  assert.deepEqual(sortBills(bills, 'name').map(b => b.name), ['Abo hebdo', 'Assurance', 'AXA', 'Claude', 'Strava']);
  assert.deepEqual(sortBills(bills, 'freq').map(b => b.frequency), ['weekly', 'monthly', 'monthly', 'quarterly', 'yearly']);
  assert.deepEqual(sortBills(bills, 'freq').filter(b => b.frequency === 'monthly').map(b => b.name), ['Claude', 'AXA'], 'cost breaks ties inside a frequency');
  assert.equal(JSON.stringify(bills), copy);
});

/* ---------- buildCsv ---------- */
const tx = (o) => ({ date: '2026-10-05', type: 'withdrawal', description: 'Café', amount: 3.5, category: 'Sorties', budget: 'Loisirs', source: 'Compte', destination: 'Bar', notes: null, ...o });

test('csv: BOM, header, CRLF, oldest first, signed amounts with decimal comma', () => {
  const csv = buildCsv([tx({ date: '2026-10-09', type: 'deposit', description: 'Salaire', amount: 1200 }), tx({}), tx({ date: '2026-10-07', type: 'transfer', amount: 50.25 })]);
  assert.equal(csv[0], '﻿');
  const lines = csv.slice(1).split('\r\n');
  assert.equal(lines[0], 'Date;Type;Libellé;Montant;Catégorie;Budget;Compte source;Compte destination;Notes');
  assert.deepEqual(lines.slice(1).map(l => l.split(';').slice(0, 4)), [
    ['2026-10-05', 'Dépense', '"Café"', '-3,50'], ['2026-10-07', 'Virement', '"Café"', '50,25'], ['2026-10-09', 'Revenu', '"Salaire"', '1200,00']]);
});

test('csv: quotes are doubled and formulas are defused', () => {
  const lines = buildCsv([tx({ description: 'Il dit "oui"; ok' }), tx({ description: '=HYPERLINK("http://x")' }), tx({ description: '+33 1', notes: '@cmd' }), tx({ description: '-1' })]).slice(1).split('\r\n');
  assert.equal(lines[1].split(';')[2], '"Il dit ""oui""', 'a ; inside quotes still splits naive readers, so check the raw field');
  assert.ok(lines[1].includes('"Il dit ""oui""; ok"'));
  assert.ok(lines[2].includes(`"'=HYPERLINK(""http://x"")"`));
  assert.ok(lines[3].includes(`"'+33 1"`) && lines[3].includes(`"'@cmd"`));
  assert.ok(lines[4].includes(`"'-1"`));
});

test('csv: missing fields become empty strings, empty list is just the header', () => {
  const line = buildCsv([tx({ category: null, budget: undefined })]).slice(1).split('\r\n')[1];
  assert.ok(line.includes(';"";"";'));
  assert.equal(buildCsv([]).slice(1).split('\r\n').length, 1);
});

test('csv does not modify its input order', () => {
  const list = [tx({ date: '2026-10-09' }), tx({ date: '2026-10-01' })];
  buildCsv(list);
  assert.deepEqual(list.map(t => t.date), ['2026-10-09', '2026-10-01']);
});

test('extraAlerts: nothing without data, and each kind becomes a clickable item', () => {
  assert.deepEqual(extraAlerts(null), []);
  assert.deepEqual(extraAlerts({ unusual: [], price_changes: [], uncategorised: { count: 0 } }), []);
  const items = extraAlerts({
    unusual: [{ description: 'Garage', date: '2026-11-10', amount: 120, category: 'Voiture', usual: 22 }],
    price_changes: [{ name: 'Netflix', before: 13.49, now: 15.49, date: '2026-11-14' }, { name: 'Free', before: 20, now: 15, date: '2026-11-02' }],
    uncategorised: { count: 2, amount: 31.5, month: '2026-11' } });
  assert.equal(items.length, 4);
  assert.deepEqual(items[0].slice(1, 2).concat(items[0][4]), ['warn', { month: '2026-11', cat: 'Voiture' }]);
  assert.match(items[1][2], /hausse/); assert.equal(items[1][1], 'warn');
  assert.match(items[2][2], /baisse/); assert.equal(items[2][1], '');
  assert.match(items[3][2], /^2 transactions sans catégorie/); assert.deepEqual(items[3][4], { month: '2026-11', cat: 'none' });
});

test('extraAlerts shortens a long description', () => {
  const [item] = extraAlerts({ unusual: [{ description: 'x'.repeat(80), date: '2026-11-10', amount: 99, category: 'C', usual: 10 }] });
  assert.ok(item[3].startsWith('x'.repeat(47) + '…'));
});

test('matches ignores case and accents and needs every word', () => {
  assert.ok(matches('', 'Budget'));
  assert.ok(matches('sante', 'Santé'));
  assert.ok(matches('REST fast', 'Restaurants & Fast Food'));
  assert.ok(!matches('voiture jeux', 'Voiture'));
});

test('periodRange: presets end today and the month presets start on the first of a month', () => {
  const today = new Date(2026, 10, 17);
  assert.deepEqual(periodRange('30d', today), ['2026-10-19', '2026-11-17']);
  assert.deepEqual(periodRange('3m', today), ['2026-09-01', '2026-11-17']);
  assert.deepEqual(periodRange('6m', today), ['2026-06-01', '2026-11-17']);
  assert.deepEqual(periodRange('12m', today), ['2025-12-01', '2026-11-17']);
  assert.deepEqual(periodRange('ytd', today), ['2026-01-01', '2026-11-17']);
  assert.equal(periodRange('month', today), null); assert.equal(periodRange('custom', today), null);
});

test('periodRange crosses year boundaries', () => {
  assert.deepEqual(periodRange('3m', new Date(2026, 0, 5)), ['2025-11-01', '2026-01-05']);
  assert.deepEqual(periodRange('30d', new Date(2026, 0, 5)), ['2025-12-07', '2026-01-05']);
});

test('xirr: one deposit that grows 10 % in a year is 10 %', () => {
  const r = xirr([{ date: '2025-01-01', amount: 1000 }], 1100, '2026-01-01');
  assert.ok(Math.abs(r - 0.10) < 1e-4, String(r));
});

test('xirr: a later deposit is held for less time, and a loss is negative', () => {
  const r = xirr([{ date: '2025-01-01', amount: 1000 }, { date: '2025-07-02', amount: 1000 }], 2100, '2026-01-01');
  assert.ok(r > 0.06 && r < 0.075, String(r)); // 100 earned on money held 1 and 0.5 year: above the plain 5 %
  assert.ok(xirr([{ date: '2025-01-01', amount: 1000 }], 900, '2026-01-01') < 0);
});

test('xirr: under 90 days, no deposits or a null total give null', () => {
  assert.equal(xirr([{ date: '2026-01-01', amount: 1000 }], 1100, '2026-02-15'), null);
  assert.equal(xirr([], 100, '2026-06-01'), null);
  assert.equal(xirr([{ date: '2025-01-01', amount: 100 }, { date: '2025-02-01', amount: -100 }], 5, '2026-06-01'), null);
});

test('twr ignores deposits: money added with no gain is a 0 % return', () => {
  const v = [{ month: '2026-01', value: 1000 }, { month: '2026-02', value: 1500 }, { month: '2026-03', value: 1500 }];
  assert.ok(Math.abs(twr(v, [{ date: '2026-01-10', amount: 1000 }, { date: '2026-02-10', amount: 500 }])) < 1e-9);
});

test('twr chains the monthly returns', () => {
  const v = [{ month: '2026-01', value: 1000 }, { month: '2026-02', value: 1100 }, { month: '2026-03', value: 1210 }];
  assert.ok(Math.abs(twr(v, [{ date: '2026-01-05', amount: 1000 }]) - 0.21) < 1e-9);
  assert.equal(twr([{ month: '2026-01', value: 0 }], []), null);
});

test('simulate buys at the first close on or after the deposit and values at the last close', () => {
  const prices = [['2026-01-02', 100], ['2026-01-05', 110], ['2026-02-02', 120]];
  const at = simulate([{ date: '2026-01-03', amount: 220 }], prices);
  assert.equal(at('2026-01-02'), 0);                    // before the deposit
  assert.ok(Math.abs(at('2026-01-31') - 220) < 1e-9);   // 2 units bought at 110, still 110
  assert.ok(Math.abs(at('2026-02-10') - 240) < 1e-9);   // 2 units at 120
  assert.equal(simulate([], prices)('2026-02-10'), 0);
});

/* ---------- placements ---------- */
const pos = (symbol, value, cost = null, day = null) => ({ symbol, value, cost, day });

test('lineGain needs a cost and a price', () => {
  assert.deepEqual(lineGain(pos('A', 110, 100)), { amount: 10, pct: 0.10000000000000009 });
  assert.equal(lineGain(pos('A', 110)), null);
  assert.equal(lineGain(pos('A', null, 100)), null);
});

test('sortPositions: by value, by return since purchase (no cost last) and by day, input untouched', () => {
  const l = [pos('A', 100, 50, -1), pos('B', 300, null, 2), pos('C', 200, 250, 0.5), pos('D', null)];
  assert.deepEqual(sortPositions(l, 'value').map(p => p.symbol), ['B', 'C', 'A', 'D']);
  assert.deepEqual(sortPositions(l, 'gain').map(p => p.symbol), ['A', 'C', 'B', 'D']);
  assert.deepEqual(sortPositions(l, 'day').map(p => p.symbol), ['B', 'C', 'A', 'D']);
  assert.deepEqual(l.map(p => p.symbol), ['A', 'B', 'C', 'D']);
});

test('diversify by class puts unknown lines in "Non classé" (last) and cash in "Liquidités"', () => {
  const bd = { A: { classe: 'Actions', zones: {}, secteurs: {} } };
  const out = diversify([pos('A', 100), pos('B', 300)], 50, bd, 'classe');
  assert.deepEqual(out.rows, [{ name: 'Actions', value: 100 }, { name: 'Liquidités', value: 50 }, { name: 'Non classé', value: 300 }]);
  assert.equal(out.total, 450);
});

test('diversify by zone splits a line by its weights, leftover goes to "Autres"', () => {
  const bd = { A: { classe: 'Actions', zones: { US: 60, Europe: 30 }, secteurs: {} } };
  const out = diversify([pos('A', 1000)], 0, bd, 'zones');
  assert.deepEqual(out.rows.map(r => r.name), ['US', 'Europe', 'Autres']);
  near(out.rows[0].value, 600); near(out.rows[1].value, 300); near(out.rows[2].value, 100);
});

test('diversify normalises weights above 100 % and skips lines without a price', () => {
  const bd = { A: { classe: null, zones: { US: 150, Europe: 50 }, secteurs: {} } };
  const out = diversify([pos('A', 200), pos('B', null)], 0, bd, 'zones');
  near(out.rows[0].value, 150); near(out.rows[1].value, 50); assert.equal(out.rows.length, 2);
});

test('cumulativeSpend adds withdrawals day by day, ignores other types and months', () => {
  const tx = [{ type: 'withdrawal', date: '2026-10-01', amount: 10 }, { type: 'withdrawal', date: '2026-10-03', amount: 5 },
    { type: 'deposit', date: '2026-10-02', amount: 999 }, { type: 'withdrawal', date: '2026-09-30', amount: 7 }];
  assert.deepEqual(cumulativeSpend(tx, '2026-10', 4), [10, 10, 15, 15]);
  assert.equal(cumulativeSpend(tx, '2026-10').length, 31);
  assert.equal(cumulativeSpend(tx, '2026-02').length, 28);
  assert.deepEqual(cumulativeSpend(tx, '2026-10', 2), [10, 10]);
});

test('dividendOutlook expects last 12 months again a year later', () => {
  const d = [{ date: '2025-01-10', amount: 50 }, { date: '2025-12-01', amount: 4 }, { date: '2026-06-15', amount: 6 }];
  const out = dividendOutlook(d, '2026-11-18');
  assert.equal(out.received, 10);
  assert.deepEqual(out.expected, [{ date: '2026-12-01', amount: 4 }, { date: '2027-06-15', amount: 6 }]);
  assert.deepEqual(dividendOutlook([], '2026-11-18'), { received: 0, expected: [] });
});

test('normalizeLayout keeps a valid saved layout, drops unknown cards and appends new ones', () => {
  const ids = ['a', 'b', 'c'];
  assert.deepEqual(normalizeLayout({ order: ['c', 'x', 'a', 'c'], hidden: ['b', 'zz'] }, ids), { order: ['c', 'a', 'b'], hidden: ['b'] });
  assert.deepEqual(normalizeLayout(null, ids), { order: ids, hidden: [] });
  assert.deepEqual(normalizeLayout({ order: 'nope', hidden: 3 }, ids), { order: ids, hidden: [] });
});

test('insights escape the names they show (category, bill)', () => {
  const prev = series.slice(0, 3).map(m => ({ ...m, expenses: { '<img src=x onerror=alert(1)>': 10 } }));
  const last = month('2026-08', { spent: 1500, earned: 2000, saved: 400, expenses: { '<img src=x onerror=alert(1)>': 400 } });
  const out = computeInsights([...prev, last, series[4]], { upcoming: [{ name: 'A&B <script>', amount: 5, date: '2026-09-03' }] });
  const html = out.map(o => o[1]).join(' ');
  assert.doesNotMatch(html, /<img|<script/);
  assert.match(html, /&lt;img src=x/);
  assert.match(html, /A&amp;B &lt;script&gt;/);
});

test('extraAlerts: piggy banks reserving more than their account lead to the Avenir page', () => {
  const [item] = extraAlerts({ overbooked: [{ account: 'Livret A', missing: 760 }] });
  assert.equal(item[1], 'warn');
  assert.match(item[2], /^Livret A : tirelires supérieures au solde/);
  assert.match(plain(item[3]), /760 € réservés en trop/);
  assert.deepEqual(item[4], { page: 'goals' });
});

/* ---------- transactions filter ---------- */
const TX = [
  { type: 'withdrawal', description: 'CARTE CAFE DE LA GARE', amount: 12.5, category: 'Restaurants', budget: 'Loisirs', source: 'Courant', destination: 'Café de la gare', notes: null },
  { type: 'withdrawal', description: 'Loyer', amount: 650, category: 'Logement', budget: null, source: 'Courant', destination: 'Agence', notes: 'novembre' },
  { type: 'deposit', description: 'Salaire', amount: 2100, category: null, budget: null, source: 'Employeur', destination: 'Courant', notes: null },
  { type: 'transfer', description: 'Vers livret', amount: 200, category: null, budget: null, source: 'Courant', destination: 'Livret A', notes: null },
];
const F = (o = {}) => ({ q: '', cat: '', bud: '', type: 'all', ...o });
const names = l => l.map(t => t.description);

test('txKind names the three kinds', () => {
  assert.deepEqual(TX.map(txKind), ['expense', 'expense', 'income', 'transfer']);
});

test('filterTransactions: text ignores case and accents, needs every word, looks in accounts and notes', () => {
  assert.deepEqual(names(filterTransactions(TX, F({ q: 'cafe gare' }), '__none__')), ['CARTE CAFE DE LA GARE']);
  assert.deepEqual(names(filterTransactions(TX, F({ q: 'Café' }), '__none__')), ['CARTE CAFE DE LA GARE']);
  assert.deepEqual(names(filterTransactions(TX, F({ q: 'livret' }), '__none__')), ['Vers livret']);
  assert.deepEqual(names(filterTransactions(TX, F({ q: 'novembre' }), '__none__')), ['Loyer']);
  assert.deepEqual(filterTransactions(TX, F({ q: 'cafe loyer' }), '__none__'), []);
});

test('filterTransactions: an amount with a comma or a dot finds the transaction', () => {
  assert.deepEqual(names(filterTransactions(TX, F({ q: '12,5' }), '__none__')), ['CARTE CAFE DE LA GARE']);
  assert.deepEqual(names(filterTransactions(TX, F({ q: '650' }), '__none__')), ['Loyer']);
});

test('filterTransactions: type, category and budget, with "none" for the missing ones', () => {
  assert.deepEqual(names(filterTransactions(TX, F({ type: 'income' }), '__none__')), ['Salaire']);
  assert.deepEqual(names(filterTransactions(TX, F({ cat: '__none__' }), '__none__')), ['Salaire', 'Vers livret']);
  assert.deepEqual(names(filterTransactions(TX, F({ bud: '__none__', type: 'expense' }), '__none__')), ['Loyer']);
  assert.deepEqual(names(filterTransactions(TX, F({ cat: 'Logement' }), '__none__')), ['Loyer']);
  assert.equal(filterTransactions(TX, F(), '__none__').length, 4);
});

test('accountStats sums entries and exits from a date, keys transfers by the other account', () => {
  const data = { balance: 100, daily: [['2026-01-31', 50], ['2026-02-01', 50], ['2026-02-02', 150], ['2026-02-03', 100]], transactions: [
    { date: '2026-02-03', type: 'withdrawal', signed: -50, other: '(unknown destination)', description: 'CB SHOP 03/02', category: 'Courses' },
    { date: '2026-02-02', type: 'transfer', signed: 100, other: 'Livret A', description: 'Virement', category: null },
    { date: '2026-01-20', type: 'deposit', signed: 999, other: 'Employeur', description: 'Salaire', category: 'Salaire' }] };
  const s = accountStats(data, '2026-02-01', d => d.replace(/ \d\d\/\d\d$/, ''));
  assert.equal(s.rows.length, 2);
  assert.equal(s.in, 100); assert.equal(s.out, 50);
  assert.equal(s.start, 50); assert.equal(s.change, 50);
  assert.deepEqual(s.inBy, [{ name: 'Depuis Livret A', total: 100 }]);
  assert.deepEqual(s.outBy, [{ name: 'Courses', total: 50 }]);
  assert.equal(s.payees[0].name, 'CB SHOP');
  assert.deepEqual(s.high, ['2026-02-02', 150]);
  assert.equal(s.months.length, 1);
  assert.equal(accountStats(data, '2025-12-15').months.length, 3);
  assert.equal(accountKey({ type: 'transfer', signed: -5, other: 'PEA' }), 'Vers PEA');
});

test('saveGap explains savings that differ from income minus spending', async () => {
  const { saveGap } = await import('../../static/js/logic.js');
  assert.equal(saveGap({ saved: 100, saved_simple: 100.4, debts: 0 }), '');
  assert.match(saveGap({ saved: 591.24, saved_simple: 1090.7, debts: -499.46 }), /argent emprunté/);
  assert.doesNotMatch(saveGap({ saved: 591.24, saved_simple: 1090.7, debts: -499.46 }), /ajustements/);
  assert.match(saveGap({ saved: 101.07, saved_simple: 100, debts: 0 }), /ajustements/);
});

test('txTotals and cumulativeSpend take refunds off the spending', async () => {
  const { txTotals, cumulativeSpend } = await import('../../static/js/logic.js');
  const list = [{ type: 'withdrawal', amount: 100, date: '2026-11-02' }, { type: 'deposit', amount: 30, refund: true, date: '2026-11-03' },
    { type: 'deposit', amount: 500, refund: false, date: '2026-11-04' }, { type: 'transfer', amount: 9, date: '2026-11-04' }];
  assert.deepEqual(txTotals(list), { out: 100, back: 30, income: 500, spent: 70, balance: 430 });
  assert.equal(txTotals(list.slice(1)).spent, 0);
  assert.deepEqual(cumulativeSpend(list, '2026-11', 4), [0, 100, 70, 70]);
});

test('monthLeft: overspending eats into the other budgets, bills of the month are only reported', async () => {
  const { monthLeft } = await import('../../static/js/logic.js');
  const b = [{ name: 'A', limit: 100, spent: 40 }, { name: 'B', limit: 50, spent: 80 }, { name: 'C', limit: null, spent: 9 }];
  const m = monthLeft(b, [{ date: '2026-12-28', amount: 10 }, { date: '2027-01-05', amount: 99 }], new Date(2026, 11, 22, 12));
  assert.deepEqual([m.left, m.days, m.perDay, m.due, m.rows.map(r => r.name)], [30, 10, 3, 10, ['B', 'A']]);
  assert.equal(monthLeft([{ name: 'C', limit: null, spent: 9 }], [], new Date()), null);
});
