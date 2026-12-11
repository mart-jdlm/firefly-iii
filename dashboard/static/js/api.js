/* Fetch helper for the dashboard API. The same URL asked for twice while the first answer is still
   on its way (several cards of a page need the bills, the month's transactions…) makes one request:
   both callers get the same answer. */
import { setOffline } from './state.js';

const pending = new Map();

async function fetchJson(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
  if (r.headers.get('X-From-Cache')) setOffline(true);
  return r.json();
}

export const json = url => {
  if (!pending.has(url)) pending.set(url, fetchJson(url).finally(() => pending.delete(url)));
  return pending.get(url);
};
