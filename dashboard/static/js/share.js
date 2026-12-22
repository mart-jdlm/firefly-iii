/* « Copier pour une IA » : the financial situation as text (/api/summary), with the parts to include
   and an optional question. Nothing is sent from here: the user copies or shares the text. */
import { json } from './api.js';
import { close, dialog } from './dialog.js';
import { $, el } from './dom.js';
import { toast } from './edit.js';

const KEY = 'cairn-ai-parts';
const stored = () => { try { const v = JSON.parse(localStorage.getItem(KEY)); return Array.isArray(v) ? v : null; } catch (e) { return null; } };
const keep = v => { try { localStorage.setItem(KEY, JSON.stringify(v)); } catch (e) { /* private window: not kept */ } };

export async function openShare() {
  const box = dialog('Copier pour une IA', true);
  let picked = stored(), text = '', request = 0;
  const parts = el('div', { className: 'ai-parts' });
  const question = el('textarea', { rows: 2, placeholder: 'Ex. : puis-je me permettre un vélo à 600 € en mars ?' });
  const preview = el('textarea', { className: 'ai-preview', readOnly: true, rows: 9, 'aria-label': 'Texte à copier' });
  const size = el('small', { className: 'ai-size' });
  const full = () => (question.value.trim() ? `${text}\n## Ma question\n${question.value.trim()}\n` : text);
  const show = () => { preview.value = full(); size.textContent = `${Math.max(1, Math.round(preview.value.length / 1000))} k caractères`; };
  question.oninput = show;

  const copy = el('button', { className: 'btn primary', type: 'button', textContent: 'Copier', disabled: true, onclick: async () => {
    try { await navigator.clipboard.writeText(full()); }
    catch (e) { preview.focus(); preview.select(); if (!document.execCommand('copy')) { toast('Copie refusée : sélectionner le texte à la main'); return; } }
    toast('Copié : à coller dans la conversation avec l\'IA');
    close();
  } });
  const share = navigator.share ? el('button', { className: 'btn', type: 'button', textContent: 'Partager…', disabled: true,
    onclick: () => navigator.share({ text: full() }).catch(() => {}) }) : null;
  const ready = ok => { copy.disabled = !ok; if (share) share.disabled = !ok; };

  async function refresh() {
    const mine = ++request;
    ready(false); preview.value = 'Préparation…'; size.textContent = '';
    let data;
    try { data = await json('/api/summary' + (picked ? '?parts=' + picked.join(',') : '')); }
    catch (e) { if (mine === request) preview.value = 'Impossible de préparer le texte : ' + e.message; return; }
    if (mine !== request) return;
    text = data.text;
    picked = picked || data.parts.filter(p => p.default).map(p => p.key);
    if (!parts.children.length) parts.replaceChildren(...data.parts.map(p => el('label', {}, [
      el('input', { type: 'checkbox', checked: picked.includes(p.key), onchange: e => {
        picked = e.target.checked ? [...picked, p.key] : picked.filter(k => k !== p.key);
        keep(picked); refresh();
      } }), el('span', { textContent: p.title })])));
    show(); ready(true);
  }

  box.replaceChildren(box.firstChild,
    el('p', { className: 'note', textContent: 'Résumé de la situation, à coller dans l\'IA de votre choix. Cairn n\'envoie rien.' }),
    parts,
    el('label', { className: 'ai-q' }, [el('span', { textContent: 'Question (facultatif)' }), question]),
    preview, size,
    el('div', { className: 'edit-row ai-actions' }, [copy, ...(share ? [share] : []), el('button', { className: 'btn', type: 'button', textContent: 'Fermer', onclick: close })]));
  refresh();
}

$('aiBtn').onclick = openShare;
