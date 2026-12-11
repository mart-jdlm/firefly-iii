/* Mobile tab bar: the six sections of the menu, as the sidebar shows them. */
import { $ } from './dom.js';

const SHORT = { overview: 'Accueil', assets: 'Patrimoine', budget: 'Budget', transactions: 'Opérations', goals: 'Projets', review: 'Bilans' };
$('tabbar').replaceChildren(...[...document.querySelectorAll('#nav a')].map(a => { const c = a.cloneNode(true); c.querySelector('span').textContent = SHORT[a.dataset.page]; return c; }));
