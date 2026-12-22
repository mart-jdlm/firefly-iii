/* Shared constants: account groups, palette keys, page names, category icons. */

export const GROUPS=[['courant','Comptes courants','--c1'],['epargne','Épargne','--c3'],['investissements','Investissements','--c4'],['dettes','Dettes','--c2']];

export const GCOL=['--c2','--c4','--c5','--c6','--c7','--c3'];

export const CATS=['--c1','--c2','--c3','--c4','--c5','--c6'];

/* The six sections of the menu and the pages (tabs) each one holds. A page keeps its own route (#/invest). */
export const SECTIONS=[
 {id:'overview',label:'Accueil',pages:[['overview','Accueil','Situation de vos finances']]},
 {id:'assets',label:'Patrimoine',pages:[['assets','Comptes','Soldes, répartition et évolution de vos comptes'],['invest','Placements','PEA et assurance vie'],['account','Par compte','Évolution, entrées, sorties et opérations d\'un compte']]},
 {id:'budget',label:'Budget',pages:[['budget','Mois','Revenus, dépenses et plafonds du mois'],['recurring','Abonnements','Prélèvements réguliers et leur coût']]},
 {id:'transactions',label:'Transactions',pages:[['transactions','Transactions','Toutes les opérations, à rechercher et à classer']]},
 {id:'goals',label:'Projets',pages:[['goals','Tirelires','Objectifs d\'épargne et progression'],['future','Stratégie','Répartition de l\'épargne et projection du patrimoine'],['trip','Voyage','Budget, réservations et dépenses du voyage']]},
 {id:'review',label:'Bilans',pages:[['review','Bilans','Synthèse de chaque mois écoulé']]}];
export const sectionOf=page=>SECTIONS.find(s=>s.pages.some(([k])=>k===page));
/** Every page with its full name, e.g. "Patrimoine · Placements". */
export const PAGES=Object.fromEntries(SECTIONS.flatMap(s=>s.pages.map(([k,n])=>[k,s.pages.length>1?`${s.label} · ${n}`:s.label])));

export const SUBTITLE=Object.fromEntries(SECTIONS.flatMap(s=>s.pages.map(([k,,t])=>[k,t])));
