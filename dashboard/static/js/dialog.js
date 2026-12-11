/* Dialogs shared by every editing form (Voyage, transactions, budgets, bills): one open at a time,
   Escape or a click outside closes it, focus goes back to what opened it. */
import { json } from './api.js';
import { el } from './dom.js';
import { memo } from './state.js';
import { toast } from './edit.js';

/* ---------- one dialog at a time ---------- */

let root = null, opener = null;

export const isOpen = () => !!root;

export function close() { root?.remove(); root = null; if (opener && document.contains(opener)) opener.focus(); }

addEventListener('keydown', e => { if (e.key === 'Escape' && root) close(); });

export function dialog(title, wide) {
  if (root) close();
  opener = document.activeElement;
  const box = el('div', { className: 'md-box' + (wide ? ' wide' : ''), role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    [el('h3', { textContent: title }), el('div', { className: 'empty', textContent: 'Chargement…' })]);
  root = el('div', { className: 'md', onmousedown: e => { if (e.target === root) close(); } }, [box]);
  document.body.append(root);
  return box;
}

export const field = (label, control, help) => el('label', { className: 'fld' }, [el('span', { textContent: label }), control, ...(help ? [el('small', { className: 'fld-help', textContent: help })] : [])]);
export const select = (options, value) => {
  const s = el('select', {}, options.map(([v, n]) => el('option', { value: v, textContent: n })));
  s.value = value ?? ''; return s;
};

/* The form of a dialog: its fields, the main button (`submit`, none when null) and other buttons
   [label, action, className, confirmText]. An error stays in the dialog, under the fields. */
export function form(box, fields, submit, label, extra = []) {
  const err = el('div', { className: 'err2', role: 'alert' });
  const run = async (button, action) => {
    err.textContent = ''; button.disabled = true;
    try { await action(); } catch (x) { err.textContent = x.message; button.disabled = false; }
  };
  const save = submit && el('button', { className: 'btn primary', type: 'submit', textContent: label });
  const buttons = [...(save ? [save] : []), el('button', { className: 'btn', type: 'button', textContent: save ? 'Annuler' : 'Fermer', onclick: close }),
    ...extra.map(([text, action, cls, ask]) => {
      const b = el('button', { className: 'btn ' + (cls || ''), type: 'button', textContent: text });
      b.onclick = () => { if (!ask || confirm(ask)) run(b, action); };
      return b;
    })];
  const f = el('form', { noValidate: true, onsubmit: e => { e.preventDefault(); if (save) run(save, submit); } }, [...fields, err, el('div', { className: 'edit-row wrap' }, buttons)]);
  box.replaceChildren(box.firstChild, f);
  f.querySelector('input,select')?.focus();
  return f;
}

export function done(text, reload) { toast(text); close(); reload(); }

export async function taxonomy() {
  if (!memo.tax || !memo.tax.accounts || !memo.tax.piggies) memo.tax = await json('/api/taxonomy');
  return memo.tax;
}

export async function loading(box, load) {
  try { return await load(); } catch (e) { box.replaceChildren(box.firstChild, el('div', { className: 'empty', textContent: 'Impossible de charger : ' + e.message })); return null; }
}

