'use strict';
/* Photo Library UI. Vanilla JS, no external requests. */
const $ = (s, e = document) => e.querySelector(s);
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'dataset') Object.assign(e.dataset, v);
    else if (k === 'value') e.value = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return e;
}
async function api(path, method = 'GET', body) {
  const r = await fetch(path, { method, credentials: 'same-origin', headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) {
    let m = r.statusText;
    try { m = (await r.json()).detail || m; } catch (e) { /* ignore */ }
    throw new Error(m);
  }
  return r.json();
}
const qs = (o) => Object.entries(o).filter(([, v]) => v !== '' && v != null).map(([k, v]) => encodeURIComponent(k) + '=' + encodeURIComponent(v)).join('&');

const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function fmtDate(ts, withTime = true) {
  if (!ts) return 'Date unknown';
  const m = /^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d))?/.exec(ts);
  if (!m) return ts;
  let s = `${+m[3]} ${MON[+m[2] - 1]} ${m[1]}`;
  if (withTime && m[4]) s += `, ${m[4]}:${m[5]}`;
  return s;
}
const fmtDur = (d) => { if (!d) return ''; d = Math.round(d); return Math.floor(d / 60) + ':' + String(d % 60).padStart(2, '0'); };
const fmtBytes = (b) => !b ? '?' : b > 1e6 ? (b / 1e6).toFixed(1) + ' MB' : Math.round(b / 1e3) + ' KB';
const evName = (it) => it.event_label || it.event || 'No event';

/* ------------------------------------------------------------ toast + undo */
let toastTimer;
function toast(msg, opts = {}) {
  const t = $('#toast');
  t.innerHTML = '';
  t.className = opts.err ? 'err' : '';
  t.append(h('span', {}, msg));
  if (opts.undo) t.append(h('button', { class: 'btn pri', onclick: doUndo }, 'Undo'));
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, opts.err ? 6000 : 9000);
}
async function doUndo() {
  try {
    const r = await api('/api/undo', 'POST');
    toast(r.ok ? 'Done: ' + r.message : 'Nothing to undo');
    if (r.ok) { await refreshStats(); show(cur, curArg, true); }
  } catch (e) { toast('Undo failed: ' + e.message, { err: true }); }
}
$('#undoBtn').addEventListener('click', doUndo);
const TRASH_NOTE = 'Deleted files go to the Mac Trash.';

/* ------------------------------------------------------------ stats / tabs */
let stats = null;
const TABS = [['photos', 'Photos'], ['albums', 'Albums'], ['search', 'Search'], ['people', 'People'], ['events', 'Events'], ['questions', 'Questions'], ['review', 'Review']];
async function refreshStats() {
  try { stats = await api('/api/stats'); } catch (e) { stats = null; }
  drawTabs();
}
function drawTabs() {
  const nav = $('#tabs'); nav.innerHTML = '';
  for (const [k, label] of TABS) {
    let n = 0;
    if (stats && k === 'questions') n = Object.values(stats.questions || {}).reduce((a, b) => a + b, 0);
    if (stats && k === 'review') n = Object.entries(stats.review || {}).filter(([r]) => r !== 'dup').reduce((a, b) => a + b[1], 0);
    nav.append(h('button', { class: 'tab' + (k === cur ? ' on' : ''), onclick: () => show(k) }, label, n ? h('span', { class: 'n' }, n) : null));
  }
}

let cur = 'photos', curArg = null;
function show(tab, arg, keepScroll) {
  cur = tab; curArg = arg || null;
  if (!arg) history.replaceState(null, '', '#' + tab + location.search.replace(/^$/, ''));
  drawTabs();
  const main = $('#main');
  const y = keepScroll ? scrollY : 0;
  main.innerHTML = '';
  const fn = { photos: viewPhotos, albums: viewAlbums, search: viewSearch, people: viewPeople, events: viewEvents, questions: viewQuestions, review: viewReview }[tab];
  fn(main, arg);
  if (keepScroll) scrollTo(0, y); else scrollTo(0, 0);
}

/* ------------------------------------------------------------ grid with infinite scroll */
function mountGrid(parent, load, opts = {}) {
  const page = opts.pageSize || 120;
  const grid = h('div', { class: 'grid' });
  const sent = h('div', { class: 'empty' });
  const st = { items: [], offset: 0, done: false, loading: false, lastKey: null, selecting: false, sel: new Set() };
  // select mode: tick several photos, delete them in one go (Mac Trash, one Undo)
  const selBtn = h('button', { class: 'btn' }, 'Select');
  const delBtn = h('button', { class: 'btn bad' }), allBtn = h('button', { class: 'btn' }, 'Select all shown'), noBtn = h('button', { class: 'btn' }, 'Cancel');
  const sbar = h('div', { class: 'sticky', hidden: true }, delBtn, allBtn, noBtn);
  const supd = () => { delBtn.textContent = `Delete selected (${st.sel.size})`; delBtn.disabled = !st.sel.size; };
  const setSel = (on) => { st.selecting = on; st.sel.clear(); grid.classList.toggle('selecting', on); grid.querySelectorAll('.tile.picked').forEach((t) => t.classList.remove('picked')); sbar.hidden = !on; selBtn.textContent = on ? 'Done' : 'Select'; supd(); };
  selBtn.onclick = () => setSel(!st.selecting);
  noBtn.onclick = () => setSel(false);
  allBtn.onclick = () => { for (const it of st.items) st.sel.add(it.id); grid.querySelectorAll('.tile').forEach((t) => t.classList.add('picked')); supd(); };
  delBtn.onclick = async () => {
    const ids = [...st.sel];
    if (ids.length > 20 && !confirm(`Move ${ids.length} photos/videos to the Mac Trash? (Undo can bring them back.)`)) return;
    try {
      await api('/api/items/delete_many', 'POST', { ids });
      for (const id of ids) { const t = grid.querySelector(`[data-id="${id}"]`); if (t) t.remove(); }
      st.items = st.items.filter((i) => !st.sel.has(i.id));
      toast(`${ids.length} moved to Mac Trash`, { undo: true }); setSel(false); refreshStats();
    } catch (e) { toast(e.message, { err: true }); }
  };
  parent.append(h('div', { class: 'bar stick' }, selBtn, h('span', { class: 'dim' }, 'Tap Select, then tap photos to delete several at once')), grid, sent, sbar);
  const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) more(); }, { rootMargin: '900px' });
  async function more() {
    if (st.loading || st.done) return;
    st.loading = true; sent.textContent = 'Loading...';
    try {
      const res = await load(st.offset);
      const its = res.items;
      st.offset += its.length;
      if (its.length < page || res.nomore) st.done = true;
      for (const it of its) {
        if (opts.group) {
          const [key, title, sub] = opts.groupKey ? opts.groupKey(it) : [evName(it) + '|' + (it.taken_at || '').slice(0, 10), evInfo(it).title, fmtDate(it.taken_at, false) + (evInfo(it).kind === 'chat' ? ' · WhatsApp' : '')];
          if (key !== st.lastKey) { grid.append(h('div', { class: 'gh' }, h('b', {}, title), h('span', {}, sub || ''))); st.lastKey = key; }
        }
        st.items.push(it);
        const t = tile(it, () => {
          if (st.selecting) { if (st.sel.has(it.id)) st.sel.delete(it.id); else st.sel.add(it.id); t.classList.toggle('picked', st.sel.has(it.id)); supd(); return; }
          openViewer(st.items, st.items.indexOf(it), (id) => { const x = grid.querySelector(`[data-id="${id}"]`); if (x) x.remove(); });
        });
        if (st.selecting && st.sel.has(it.id)) t.classList.add('picked');
        grid.append(t);
      }
      sent.textContent = st.items.length ? (st.done ? '' : '') : (opts.empty || 'Nothing here yet.');
      if (res.total != null && opts.onTotal) opts.onTotal(res.total);
    } catch (e) { sent.textContent = 'Error: ' + e.message; st.done = true; }
    st.loading = false;
    if (!st.done) { io.unobserve(sent); io.observe(sent); }
  }
  io.observe(sent);
  return st;
}
function tile(it, onclick) {
  const t = h('div', { class: 'tile', dataset: { id: it.id }, onclick }, h('img', { src: it.thumb, loading: 'lazy', alt: '' }));
  if (it.kind === 'video') t.append(h('span', { class: 'badge' }, '▶ ' + fmtDur(it.duration)));
  return t;
}
function backBar(title, extra) {
  return h('div', { class: 'bar' }, h('button', { class: 'btn', onclick: () => show(cur) }, '← Back'), h('h2', { style: 'margin:0 6px' }, title), extra);
}

/* ------------------------------------------------------------ Photos */
let photoOpts = { sort: 'desc', kind: '', source: '', year: '', month: '', event: '', place: '', person: '' };
let facetCache = null;
const SRC_NAMES = { iphone: 'iPhone', whatsapp: 'WhatsApp', telegram: 'Telegram', album: 'Photographer album', edit: 'Edited videos', other: 'Other' };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
async function viewPhotos(main) {
  if (!facetCache) {
    try {
      const [f, evs, pls, ppl] = await Promise.all([api('/api/facets'), evCache ? evCache : api('/api/events'), api('/api/places'), api('/api/people')]);
      evCache = evs; facetCache = { ...f, events: evs, places: pls, people: ppl.filter((p) => p.type === 'person') };
    } catch (e) { main.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
    if (cur !== 'photos') return;
  }
  const F = facetCache, o = photoOpts;
  const set = (k, v) => { o[k] = v; if (k === 'year' && !v) o.month = ''; show('photos'); };
  const sel = (k, first, opts) => { const x = h('select', { class: o[k] ? 'set' : '', onchange: (e) => set(k, e.target.value) }, h('option', { value: '' }, first), opts.map(([v, l]) => h('option', { value: v }, l))); x.value = o[k]; return x; };
  const total = h('span', { class: 'dim' });
  const sortSel = sel('sort', 'Newest first', [['asc', 'Oldest first'], ['event', 'By event / chat'], ['place', 'By place'], ['faces', 'Most people'], ['size', 'Biggest files']]);
  sortSel.querySelector('option').value = 'desc'; sortSel.value = o.sort; sortSel.classList.toggle('set', o.sort !== 'desc');
  const filters = [
    sel('kind', 'Photos + videos', [['photo', 'Photos'], ['video', 'Videos']]),
    sel('source', 'All sources', F.sources.map((x) => [x.source, `${SRC_NAMES[x.source] || x.source} (${x.count.toLocaleString()})`])),
    sel('year', 'Any year', F.years.map((x) => [x.year, `${x.year} (${x.count.toLocaleString()})`])),
    o.year ? sel('month', 'Any month', MONTHS.map((m, i) => [String(i + 1), m])) : null,
    sel('event', 'Any event / chat', F.events.slice().sort((a, b) => evInfo(a).title.localeCompare(evInfo(b).title)).map((e) => [e.event, `${evInfo(e).kind === 'chat' ? '💬 ' : '📁 '}${evInfo(e).title} (${e.count})`])),
    F.places.length ? sel('place', 'Any place', F.places.map((x) => [x.place, `${x.place} (${x.count})`])) : null,
    F.people.length ? sel('person', 'Anyone', F.people.map((x) => [String(x.id), `${x.name} (${x.count})`])) : null,
  ];
  const active = ['kind', 'source', 'year', 'month', 'event', 'place', 'person'].filter((k) => o[k]);
  const clear = active.length ? h('button', { class: 'btn', onclick: () => { for (const k of active) o[k] = ''; show('photos'); } }, `Clear filters (${active.length})`) : null;
  const grid = h('div');
  main.append(h('div', { class: 'filters' }, h('div', { class: 'fl' }, h('span', { class: 'lab' }, 'Sort'), sortSel), h('div', { class: 'fl wrap' }, h('span', { class: 'lab' }, 'Filter'), filters, clear), total), grid);
  const groupKey = o.sort === 'event' ? (it) => [it.event, evInfo(it).title, evInfo(it).kind === 'chat' ? 'WhatsApp chat' : evInfo(it).sub]
    : o.sort === 'place' ? (it) => [it.place || '', it.place || 'Place unknown', '']
    : (o.sort === 'size' || o.sort === 'faces') ? (it) => ['all', o.sort === 'size' ? 'Biggest files first' : 'Most people first', ''] : null;
  const q = { ...o }; delete q.sort;
  mountGrid(grid, (off) => api('/api/items?' + qs({ ...q, sort: o.sort, limit: 120, offset: off })),
    { group: true, groupKey, onTotal: (n) => { total.textContent = n.toLocaleString() + ' items'; }, empty: active.length ? 'Nothing matches these filters.' : 'No photos indexed yet.' });
}

/* ------------------------------------------------------------ Search */
let searchState = { q: '', kind: '', person: '', event: '', place: '' };
async function viewSearch(main) {
  const box = h('input', { type: 'search', placeholder: 'search anything: people, places, things, dates', value: searchState.q, autocomplete: 'off' });
  const kindSel = h('select', {}, h('option', { value: '' }, 'Photos + videos'), h('option', { value: 'photo' }, 'Photos'), h('option', { value: 'video' }, 'Videos'));
  const personSel = h('select', {}, h('option', { value: '' }, 'Anyone'));
  const eventSel = h('select', {}, h('option', { value: '' }, 'Any event'));
  const placeSel = h('select', {}, h('option', { value: '' }, 'Any place'));
  const hint = h('div', { class: 'note' });
  const out = h('div');
  const go = () => {
    searchState = { q: box.value.trim(), kind: kindSel.value, person: personSel.value, event: eventSel.value, place: placeSel.value };
    runSearch(out, hint);
  };
  for (const s of [kindSel, personSel, eventSel, placeSel]) s.addEventListener('change', go);
  box.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
  main.append(h('div', { class: 'bar' }, box, h('button', { class: 'btn pri', onclick: go }, 'Search')),
    h('div', { class: 'bar' }, kindSel, personSel, eventSel, placeSel), hint, out);
  try {
    const [ppl, evs, pls] = await Promise.all([api('/api/people'), api('/api/events'), api('/api/places')]);
    for (const p of ppl.filter((p) => p.type === 'person')) personSel.append(h('option', { value: p.id }, p.name));
    for (const e of evs) eventSel.append(h('option', { value: e.event }, e.label || e.event));
    for (const p of pls) placeSel.append(h('option', { value: p.place }, `${p.place} (${p.count})`));
    kindSel.value = searchState.kind; personSel.value = searchState.person; eventSel.value = searchState.event; placeSel.value = searchState.place;
  } catch (e) { /* filters optional */ }
  if (searchState.q || searchState.person || searchState.event || searchState.place || searchState.kind) runSearch(out, hint);
  else hint.textContent = 'Try: "Bua dancing at sangeet", "sunset beach", "dec 2026", "15 dec", "Jaipur".';
}
async function runSearch(out, hint) {
  out.innerHTML = ''; hint.textContent = 'Searching... (the first visual search loads the model and can take a few seconds)';
  try {
    const s = searchState;
    const res = await api('/api/search?' + qs({ q: s.q, kind: s.kind, person: s.person, event: s.event, place: s.place }));
    const p = res.parsed || {};
    const bits = [];
    if (p.people && p.people.length) bits.push('people: ' + p.people.join(', '));
    const d = p.dates || {};
    if (Object.keys(d).length) bits.push('date: ' + [d.day, d.month ? MON[d.month - 1] : '', d.year].filter(Boolean).join(' '));
    if (p.text) bits.push('looking for: ' + p.text);
    hint.textContent = `${res.total} result${res.total === 1 ? '' : 's'}` + (bits.length ? ' — ' + bits.join(' · ') : '');
    if (p.text && p.clip === false) hint.textContent += '  (visual search unavailable: matching names, places, tags and captions only)';
    const g = h('div', { class: 'grid' });
    out.append(g);
    if (!res.items.length) out.append(h('div', { class: 'empty' }, 'No matches.'));
    for (const it of res.items) g.append(tile(it, () => openViewer(res.items, res.items.indexOf(it), (id) => { const t = g.querySelector(`[data-id="${id}"]`); if (t) t.remove(); })));
  } catch (e) { hint.textContent = 'Search failed: ' + e.message; }
}

/* ------------------------------------------------------------ People */
async function viewPeople(main, arg) {
  if (arg) return viewPerson(main, arg);
  main.append(h('div', { class: 'empty' }, 'Loading...'));
  let ppl;
  try { ppl = await api('/api/people'); } catch (e) { main.innerHTML = ''; main.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
  if (cur !== 'people' || curArg) return;
  main.innerHTML = '';
  const named = ppl.filter((p) => p.type === 'person'), unnamed = ppl.filter((p) => p.type === 'cluster');
  const cardOf = (p) => h('div', { class: 'card', onclick: () => show('people', p) }, p.face ? h('img', { src: p.face, loading: 'lazy', alt: '' }) : h('div', { style: 'aspect-ratio:1' }),
    h('div', { class: 't' }, p.name || 'Unnamed'), h('div', { class: 's' }, p.count + ' photos'));
  main.append(h('h2', {}, `People (${named.length})`), named.length ? h('div', { class: 'cards' }, named.map(cardOf)) : h('div', { class: 'empty' }, 'No one named yet. Answer "who" questions or tap an unnamed face below.'));
  if (unnamed.length) main.append(h('h2', {}, `Unnamed faces (${unnamed.length})`), h('div', { class: 'cards' }, unnamed.map(cardOf)));
}
function viewPerson(main, p) {
  const f = p.type === 'person' ? { person: p.id } : { cluster: p.cluster };
  const title = h('h2', { style: 'margin:0 6px' }, p.name || 'Unnamed face');
  const btn = h('button', { class: 'btn', onclick: async () => {
    const nm = (prompt(p.type === 'person' ? 'Rename ' + p.name + ' to:' : 'Who is this?', p.name || '') || '').trim();
    if (!nm) return;
    try {
      const r = p.type === 'person' ? await api(`/api/people/${p.id}/rename`, 'POST', { name: nm }) : await api(`/api/clusters/${p.cluster}/name`, 'POST', { name: nm });
      toast(`Saved "${nm}"` + (r.merged ? ' (merged with existing person)' : ''), { undo: true });
      await refreshStats(); show('people');
    } catch (e) { toast(e.message, { err: true }); }
  } }, p.type === 'person' ? 'Rename' : 'Name this person');
  main.append(h('div', { class: 'bar' }, h('button', { class: 'btn', onclick: () => show('people') }, '← People'), p.face ? h('img', { src: p.face, style: 'width:48px;height:48px;border-radius:50%;object-fit:cover', alt: '' }) : null, title, btn));
  const g = h('div'); main.append(g);
  mountGrid(g, (off) => api('/api/items?' + qs({ ...f, sort: 'asc', limit: 120, offset: off })), { group: true });
}

/* ------------------------------------------------------------ Albums (smart collections) */
const ALBUM_ICON = { documents: '📄', screenshots: '📱', forwards: '🔁', accidental: '🙈', blurry: '🌫️', selfies: '🤳', groups: '👨‍👩‍👧‍👦', videos: '🎬', nodate: '❓' };
async function viewAlbums(main, arg) {
  if (arg) {
    main.append(h('div', { class: 'bar' }, h('button', { class: 'btn', onclick: () => show('albums') }, '← Albums'),
      h('div', { class: 'ttl' }, h('h2', { style: 'margin:0' }, `${ALBUM_ICON[arg.key] || ''} ${arg.title}`), h('div', { class: 'dim' }, arg.sub || ''))));
    const g = h('div'); main.append(g);
    return mountGrid(g, (off) => api('/api/items?' + qs({ album: arg.key, sort: 'desc', limit: 120, offset: off })),
      { group: true, groupKey: (it) => [it.event, evInfo(it).title, evInfo(it).kind === 'chat' ? 'WhatsApp chat' : evInfo(it).sub], empty: 'Nothing here.' });
  }
  main.append(h('div', { class: 'empty' }, 'Loading...'));
  let al;
  try { al = await api('/api/albums'); } catch (e) { main.innerHTML = ''; main.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
  if (cur !== 'albums' || curArg) return;
  main.innerHTML = '';
  main.append(h('h2', {}, 'Albums'), h('div', { class: 'note dim', style: 'margin:0 4px 12px' }, 'Made automatically. Open one, tap Select, and clear out what you don\'t need.'),
    h('div', { class: 'cards' }, al.map((a) => h('div', { class: 'card' + (a.count ? '' : ' off'), onclick: () => a.count && show('albums', a) },
      h('div', { class: 'cv' }, a.cover ? h('img', { src: a.cover, loading: 'lazy', alt: '' }) : h('div', { class: 'ph' }, ALBUM_ICON[a.key] || ''), h('span', { class: 'cnt' }, a.count.toLocaleString())),
      h('div', { class: 'meta' }, h('div', { class: 't' }, `${ALBUM_ICON[a.key] || ''} ${a.title}`), h('div', { class: 's' }, a.sub || ' '))))));
}

/* ------------------------------------------------------------ Events */
// pretty names: "WhatsApp/91-98765-43210" -> "+91 98765 43210" (chat), "2024-05 Goa trip/Day 1" -> title + parent
function evInfo(e) {
  const full = e.label || e.event || '';
  if (/^WhatsApp\//.test(e.event || '')) {
    let n = full.replace(/^WhatsApp\//, '');
    if (/^\d[\d-]{8,}$/.test(n)) n = '+' + n.replace(/-/g, ' ');
    return { kind: 'chat', title: n.replace(/-/g, ' '), sub: 'WhatsApp chat' };
  }
  const parts = full.split('/');
  return { kind: 'event', title: parts[parts.length - 1], sub: parts.length > 1 ? parts.slice(0, -1).join(' / ') : 'Event' };
}
const plural = (n, w) => `${n.toLocaleString()} ${w}${n === 1 ? '' : 's'}`;
const evDates = (e) => !e.first ? 'Date unknown' : fmtDate(e.first, false) + (e.last && e.last.slice(0, 10) !== e.first.slice(0, 10) ? ' – ' + fmtDate(e.last, false) : '');
let evCache = null, evView = { q: '', kind: 'all', sort: 'date' };
const scrollMem = {};

async function viewEvents(main, arg) {
  if (arg) {
    const inf = evInfo(arg);
    main.append(h('div', { class: 'bar' }, h('button', { class: 'btn', onclick: () => show('events') }, '← Events'),
      h('div', { class: 'ttl' }, h('h2', { style: 'margin:0' }, inf.title), h('div', { class: 'dim' }, `${inf.sub} · ${plural(arg.count || 0, 'item')} · ${evDates(arg)}`))));
    const g = h('div'); main.append(g);
    return mountGrid(g, (off) => api('/api/items?' + qs({ event: arg.event, sort: 'asc', limit: 120, offset: off })), { group: !/^WhatsApp\//.test(arg.event) });
  }
  if (!evCache) {
    main.append(h('div', { class: 'empty' }, 'Loading...'));
    try { evCache = await api('/api/events'); } catch (e) { main.innerHTML = ''; main.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
    if (cur !== 'events' || curArg) return;
    main.innerHTML = '';
  } else api('/api/events').then((x) => { evCache = x; }).catch(() => {});  // refresh quietly for next time
  let evs = evCache;
  const esel = new Set(); let eon = false;
  const eSelBtn = h('button', { class: 'btn' }, 'Select');
  const eDel = h('button', { class: 'btn bad' }), eNo = h('button', { class: 'btn' }, 'Cancel');
  const ebar = h('div', { class: 'sticky', hidden: true }, eDel, eNo);
  const eupd = () => { const n = evs.filter((e) => esel.has(e.event)).reduce((a, e) => a + e.count, 0); eDel.textContent = `Delete ${esel.size} selected (${plural(n, 'item')})`; eDel.disabled = !esel.size; };
  const eset = (on) => { eon = on; esel.clear(); main.querySelectorAll('.card.picked').forEach((c) => c.classList.remove('picked')); main.querySelectorAll('.cards').forEach((x) => x.classList.toggle('selecting', on)); ebar.hidden = !on; eSelBtn.textContent = on ? 'Done' : 'Select'; eSelBtn.classList.toggle('pri', on); eupd(); };
  eSelBtn.onclick = () => eset(!eon); eNo.onclick = () => eset(false);
  eDel.onclick = async () => {
    const list = [...esel];
    const n = evs.filter((e) => esel.has(e.event)).reduce((a, e) => a + e.count, 0);
    if (n > 20 && !confirm(`Move all ${n} photos/videos in ${list.length} selected to the Mac Trash? (Undo can bring them back.)`)) return;
    try {
      const r = await api('/api/events/delete', 'POST', { events: list });
      main.querySelectorAll('.card.picked').forEach((c) => c.remove());
      evs = evCache = evs.filter((e) => !esel.has(e.event));
      toast(`${r.n} items moved to Mac Trash`, { undo: true }); eset(false); refreshStats();
    } catch (e) { toast(e.message, { err: true }); }
  };
  const ecard = (e) => {
    const inf = evInfo(e);
    const c = h('div', { class: 'card', title: e.event, onclick: () => {
      if (!eon) { scrollMem.events = scrollY; return show('events', e); }
      if (esel.has(e.event)) esel.delete(e.event); else esel.add(e.event); c.classList.toggle('picked', esel.has(e.event)); eupd(); } },
      h('div', { class: 'cv' }, e.cover ? h('img', { src: e.cover, loading: 'lazy', alt: '' }) : null, h('span', { class: 'cnt' }, e.count.toLocaleString())),
      h('div', { class: 'meta' }, h('div', { class: 't' }, inf.title), h('div', { class: 's' }, inf.kind === 'chat' ? evDates(e) : inf.sub + ' · ' + evDates(e))));
    if (esel.has(e.event)) c.classList.add('picked');
    return c;
  };
  const list = h('div');
  const draw = () => {
    list.innerHTML = '';
    const q = evView.q.trim().toLowerCase();
    let xs = evs.filter((e) => (!q || (e.label || e.event).toLowerCase().includes(q)) && (evView.kind === 'all' || evInfo(e).kind === evView.kind));
    const by = { date: (a, b) => (b.first || '').localeCompare(a.first || ''), count: (a, b) => b.count - a.count, name: (a, b) => evInfo(a).title.localeCompare(evInfo(b).title) }[evView.sort];
    xs = xs.slice().sort(by);
    const secs = evView.kind === 'all' ? [['event', 'Events'], ['chat', 'WhatsApp chats']] : [[evView.kind, null]];
    for (const [k, label] of secs) {
      const part = xs.filter((e) => evInfo(e).kind === k);
      if (!part.length) continue;
      if (label) list.append(h('h3', { class: 'sec' }, label, h('span', { class: 'dim' }, ' ' + part.length)));
      const cards = h('div', { class: 'cards' + (eon ? ' selecting' : '') });
      // draw in chunks so 800+ cards don't freeze the page
      let i = 0; const step = () => { cards.append(...part.slice(i, i + 150).map(ecard)); i += 150; if (i < part.length) requestAnimationFrame(step); };
      step(); list.append(cards);
    }
    if (!xs.length) list.append(h('div', { class: 'empty' }, 'Nothing matches.'));
  };
  const nEv = evs.filter((e) => evInfo(e).kind === 'event').length;
  const kindSel = h('div', { class: 'seg' }, [['all', `All ${evs.length}`], ['event', `Events ${nEv}`], ['chat', `Chats ${evs.length - nEv}`]].map(([k, l]) =>
    h('button', { class: 'chip' + (evView.kind === k ? ' on' : ''), onclick: (ev) => { evView.kind = k; ev.target.parentNode.querySelectorAll('.chip').forEach((x) => x.classList.toggle('on', x === ev.target)); draw(); } }, l)));
  const search = h('input', { type: 'search', placeholder: 'Find an event or chat…', value: evView.q, oninput: (ev) => { evView.q = ev.target.value; draw(); } });
  const sort = h('select', { onchange: (ev) => { evView.sort = ev.target.value; draw(); } },
    [['date', 'Newest first'], ['count', 'Most photos'], ['name', 'Name A–Z']].map(([v, l]) => h('option', { value: v, ...(evView.sort === v ? { selected: true } : {}) }, l)));
  main.append(h('div', { class: 'bar stick' }, search, sort, eSelBtn), h('div', { class: 'bar' }, kindSel), list, ebar);
  draw();
  if (scrollMem.events) { const y = scrollMem.events; scrollMem.events = 0; requestAnimationFrame(() => setTimeout(() => scrollTo(0, y), 30)); }
}

/* ------------------------------------------------------------ Viewer */
const V = { list: [], i: 0, boxes: false, onremove: null, seq: 0 };
function openViewer(list, i, onremove) {
  V.list = list; V.i = Math.max(0, i); V.onremove = onremove;
  const v = $('#viewer'); v.hidden = false; document.body.style.overflow = 'hidden';
  v.innerHTML = '';
  v.append(
    h('div', { class: 'vbar' }, h('button', { class: 'btn', onclick: closeViewer }, '✕ Close'), h('span', { class: 'sp', id: 'vcount' }),
      h('button', { class: 'btn', id: 'vfaces', onclick: () => { V.boxes = !V.boxes; drawViewer(); } }, 'Faces')),
    h('div', { class: 'vstage', id: 'vstage' }),
    h('div', { class: 'vinfo', id: 'vinfo' }));
  let x0 = null;
  const st = $('#vstage');
  st.addEventListener('touchstart', (e) => { x0 = e.touches.length === 1 ? e.touches[0].clientX : null; }, { passive: true });
  st.addEventListener('touchend', (e) => { if (x0 == null) return; const dx = e.changedTouches[0].clientX - x0; if (Math.abs(dx) > 60) vnav(dx < 0 ? 1 : -1); x0 = null; });
  drawViewer();
}
function closeViewer() { const v = $('#viewer'); v.hidden = true; v.innerHTML = ''; document.body.style.overflow = ''; }
function vnav(d) {
  const n = V.i + d;
  if (n < 0 || n >= V.list.length) return;
  V.i = n; drawViewer();
}
document.addEventListener('keydown', (e) => {
  if ($('#viewer').hidden || /INPUT|TEXTAREA|SELECT/.test((e.target || {}).tagName)) return;
  if (e.key === 'ArrowRight') vnav(1); else if (e.key === 'ArrowLeft') vnav(-1); else if (e.key === 'Escape') closeViewer();
});
async function drawViewer() {
  const it = V.list[V.i];
  if (!it) return closeViewer();
  const seq = ++V.seq;
  $('#vcount').textContent = `${V.i + 1} / ${V.list.length}`;
  $('#vfaces').style.display = it.kind === 'video' ? 'none' : '';
  const st = $('#vstage'); st.innerHTML = '';
  let media, wrap = null;
  if (it.kind === 'video') media = h('video', { src: '/full/' + it.id, controls: true, autoplay: true, playsinline: true, poster: it.thumb });
  else { media = h('img', { src: '/full/' + it.id, alt: '' }); wrap = h('div', { class: 'wrap' }, media); }
  st.append(wrap || media, h('button', { class: 'nav l', onclick: () => vnav(-1) }, '‹'), h('button', { class: 'nav r', onclick: () => vnav(1) }, '›'));
  const info = $('#vinfo'); info.innerHTML = '';
  info.append(h('div', { class: 'meta dim' }, 'Loading...'));
  let d;
  try { d = await api('/api/item/' + it.id); } catch (e) { info.innerHTML = ''; info.append(h('div', { class: 'meta' }, 'Error: ' + e.message)); return; }
  if (seq !== V.seq) return;
  if (wrap && V.boxes) for (const f of d.faces) {
    const b = h('div', { class: 'fbox' + (f.name ? ' named' : ''), style: `left:${f.x * 100}%;top:${f.y * 100}%;width:${f.w * 100}%;height:${f.h * 100}%`, title: f.name || 'unknown',
      onclick: async (e) => {
        e.stopPropagation();
        const nm = (prompt(f.name ? `This face is "${f.name}". Change to (empty = unassign):` : 'Who is this?', f.name || '') || '').trim();
        try {
          if (!nm && f.name) await api(`/api/faces/${f.id}/unassign`, 'POST');
          else if (nm && nm !== f.name) await api(`/api/faces/${f.id}/assign`, 'POST', { name: nm });
          else return;
          toast('Face updated', { undo: true }); drawViewer();
        } catch (er) { toast(er.message, { err: true }); }
      } }, h('span', {}, f.name || '?'));
    wrap.append(b);
  }
  const meta = h('div', { class: 'meta' },
    h('div', {}, h('b', {}, fmtDate(d.taken_at)), d.date_src ? h('span', { class: 'dim' }, ` (${d.date_src})`) : null),
    d.place ? h('div', {}, '📍 ' + d.place + (d.lat != null ? h('span', { class: 'dim' }, ` ${(+d.lat).toFixed(4)}, ${(+d.lon).toFixed(4)}`).textContent : '')) : null,
    d.event ? h('div', {}, '📁 ' + (d.event_label || d.event)) : null,
    d.caption ? h('div', { class: 'dim' }, d.caption) : null,
    d.scene && d.scene.length ? h('div', { class: 'chips', style: 'margin-top:4px' }, d.scene.map((s) => h('span', { class: 'chip' }, s))) : null,
    d.people.length ? h('div', { class: 'chips', style: 'margin-top:4px' }, d.people.map((p) => h('span', { class: 'chip on' }, p))) : (d.n_faces ? h('div', { class: 'dim' }, d.n_faces + ' unnamed face(s) — tap “Faces” to name them') : null),
    d.status !== 'keep' ? h('div', { class: 'dim' }, `status: ${d.status}` + (d.review_reason ? ' (' + d.review_reason + ')' : '')) : null,
    d.siblings && d.siblings.length ? h('div', { class: 'dim' }, `${d.siblings.length} near-duplicate(s) in its group`) : null);
  const acts = h('div', { class: 'acts' },
    h('button', { class: 'btn good', onclick: async () => { try { await api(`/api/items/${it.id}/keep`, 'POST'); toast('Marked Keep', { undo: true }); refreshStats(); } catch (e) { toast(e.message, { err: true }); } } }, 'Keep'),
    h('button', { class: 'btn bad', onclick: async () => {
      try {
        await api(`/api/items/${it.id}/delete`, 'POST');
        toast('Moved to Mac Trash', { undo: true }); refreshStats();
        V.list.splice(V.i, 1);
        if (V.onremove) V.onremove(it.id);
        if (V.i >= V.list.length) V.i = V.list.length - 1;
        drawViewer();
      } catch (e) { toast(e.message, { err: true }); }
    } }, 'Delete'));
  info.innerHTML = '';
  info.append(meta, acts);
}
function openSingle(it) { openViewer([it], 0, null); }

/* ------------------------------------------------------------ Questions */
let qKind = '';
async function refreshNames() {
  try { const n = await api('/api/people/names'); const dl = $('#names'); dl.innerHTML = ''; for (const x of n) dl.append(h('option', { value: x })); } catch (e) { /* ignore */ }
}
async function viewQuestions(main) {
  await refreshStats();
  const kinds = [['', 'All'], ['who', 'Who'], ['same_person', 'Same person?'], ['where', 'Where'], ['what', 'What event']];
  const qc = (stats && stats.questions) || {};
  main.append(h('div', { class: 'chips', style: 'margin:6px 0 10px' }, kinds.map(([k, l]) => {
    const n = k ? (qc[k] || 0) : Object.values(qc).reduce((a, b) => a + b, 0);
    return h('span', { class: 'chip' + (qKind === k ? ' on' : ''), onclick: () => { qKind = k; show('questions'); } }, `${l} (${n})`);
  })));
  const box = h('div', { class: 'q' }); main.append(box);
  refreshNames();
  loadQuestion(box);
}
async function loadQuestion(box) {
  box.innerHTML = ''; box.append(h('div', { class: 'empty' }, 'Loading...'));
  let q;
  try { q = await api('/api/questions/next' + (qKind ? '?kind=' + qKind : '')); } catch (e) { box.innerHTML = ''; box.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
  box.innerHTML = '';
  if (q.done) { box.append(h('div', { class: 'empty' }, 'No questions left. 🎉')); return; }
  const next = async (msg) => { if (msg) toast(msg, { undo: true }); await refreshStats(); const nb = $('#main .q'); if (nb && cur === 'questions') { viewQuestionsChips(); loadQuestion(nb); } };
  const skip = h('button', { class: 'btn', onclick: async () => { try { await api(`/api/questions/${q.id}/skip`, 'POST'); next('Skipped'); } catch (e) { toast(e.message, { err: true }); } } }, 'Skip');
  const answer = async (a, msg) => { try { await api(`/api/questions/${q.id}/answer`, 'POST', { answer: a }); next(msg); } catch (e) { toast(e.message, { err: true }); } };
  const photos = (g8) => h('div', { class: 'qgrid' + (g8 ? ' g8' : '') }, q.items.map((it) => h('img', { src: it.thumb, alt: '', onclick: () => openViewer(q.items, q.items.indexOf(it), null) })));
  const field = (ph, val) => {
    const inp = h('input', { class: 'txt', type: 'text', placeholder: ph, value: val || '', autocomplete: 'off', list: 'names' });
    return inp;
  };
  const left = h('div', { class: 'dim', style: 'text-align:center' }, `${q.remaining} left`);
  const k = q.kind;
  if (k === 'who') {
    const inp = field('Name (e.g. Bua)'); inp.setAttribute('list', 'names');
    const save = () => inp.value.trim() ? answer(inp.value.trim(), `Named ${inp.value.trim()}`) : inp.focus();
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') save(); });
    box.append(left, h('h2', {}, 'Who is this?'), q.faces[0] ? h('img', { class: 'qface', src: q.faces[0].crop, alt: '' }) : null,
      q.count ? h('div', { class: 'dim', style: 'text-align:center' }, `appears in ${q.count} photos`) : null, photos(false),
      h('div', { class: 'qin' }, inp, h('button', { class: 'btn pri', onclick: save }, 'Save')), h('div', { class: 'qact' }, skip));
    setTimeout(() => inp.focus(), 50);
  } else if (k === 'same_person') {
    box.append(left, h('h2', {}, `Is this also ${q.person_name || 'this person'}?`),
      h('div', { class: 'qrow' }, q.person_face ? h('div', { style: 'text-align:center' }, h('img', { class: 'qface', src: q.person_face, alt: '' }), h('div', { class: 'dim' }, q.person_name)) : null,
        q.faces[0] ? h('div', { style: 'text-align:center' }, h('img', { class: 'qface', src: q.faces[0].crop, alt: '' }), h('div', { class: 'dim' }, 'this face')) : null),
      photos(false),
      h('div', { class: 'qact' }, h('button', { class: 'btn good', onclick: () => answer('yes', `Added to ${q.person_name}`) }, 'Yes'), h('button', { class: 'btn bad', onclick: () => answer('no', 'Noted: different person') }, 'No'), skip));
  } else if (k === 'where') {
    const inp = field('Place (e.g. Amer Fort, Jaipur)', q.guess);
    const save = () => inp.value.trim() ? answer(inp.value.trim(), `Place set for ${q.n_items} photos`) : inp.focus();
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') save(); });
    inp.removeAttribute('list');
    box.append(left, h('h2', {}, 'Where were these taken?'), photos(false),
      h('div', { class: 'dim', style: 'text-align:center' }, [q.n_items + ' photos', q.coords ? 'GPS: ' + q.coords : 'no GPS', q.guess ? 'guess: ' + q.guess : ''].filter(Boolean).join(' · ')),
      h('div', { class: 'qin' }, inp, h('button', { class: 'btn pri', onclick: save }, 'Save')), h('div', { class: 'qact' }, skip));
    setTimeout(() => inp.focus(), 50);
  } else if (k === 'what') {
    const inp = field('Event name (e.g. Haldi ceremony)', q.label || q.guess);
    const save = () => inp.value.trim() ? answer(inp.value.trim(), 'Event named') : inp.focus();
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') save(); });
    inp.removeAttribute('list');
    box.append(left, h('h2', {}, 'What event is this?'), photos(true), h('div', { class: 'dim', style: 'text-align:center' }, `folder: ${q.event || ''}` + (q.guess ? ` · guess: ${q.guess}` : '')),
      h('div', { class: 'qin' }, inp, h('button', { class: 'btn pri', onclick: save }, 'Save')),
      h('div', { class: 'qact' }, skip, h('button', { class: 'btn bad', onclick: async () => {
        const isChat = /^WhatsApp\//.test(q.event || '');
        if (!confirm(`Move every photo and video in this ${isChat ? 'chat' : 'folder'} to the Mac Trash? (Undo brings them back.)`)) return;
        try { const r = await api('/api/events/delete', 'POST', { events: [q.event] }); toast(`${r.n} moved to Mac Trash`, { undo: true }); skip.click(); refreshStats(); }
        catch (e) { toast(e.message, { err: true }); }
      } }, /^WhatsApp\//.test(q.event || '') ? 'Delete whole chat' : 'Delete whole folder')));
    setTimeout(() => inp.focus(), 50);
  } else if (k === 'when') {
    const inp = field('Date: 2026-12-15 or 15 Dec 2026', q.guess);
    const save = () => inp.value.trim() ? answer(inp.value.trim(), `Date set for ${q.n_items} item(s)`) : inp.focus();
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') save(); });
    inp.removeAttribute('list');
    box.append(left, h('h2', {}, 'When was this taken?'), photos(false), h('div', { class: 'dim', style: 'text-align:center' }, q.guess ? 'guess: ' + q.guess : 'no date known'),
      h('div', { class: 'qin' }, inp, h('button', { class: 'btn pri', onclick: save }, 'Save')), h('div', { class: 'qact' }, skip));
    setTimeout(() => inp.focus(), 50);
  } else {
    box.append(left, h('h2', {}, 'Question: ' + k), skip);
  }
}
function viewQuestionsChips() {
  // refresh the counts in the chip row without redrawing the card
  const row = $('#main .chips'); if (!row || !stats) return;
  const qc = stats.questions || {};
  [...row.children].forEach((c, i) => {
    const k = ['', 'who', 'same_person', 'where', 'what'][i];
    const n = k ? (qc[k] || 0) : Object.values(qc).reduce((a, b) => a + b, 0);
    c.textContent = c.textContent.replace(/\(\d+\)$/, `(${n})`);
  });
}

/* ------------------------------------------------------------ Review */
let rSub = 'dups', rKind = '';
async function viewReview(main) {
  await refreshStats();
  const rv = (stats && stats.review) || {};
  const subs = [['dups', 'Duplicates', rv.dups], ['blurry_only', 'Blurry', rv.blurry_only], ['no_people', 'No people', rv.no_people], ['junk', 'Junk', rv.junk], ['chats', 'Chats to clear', rv.chats]];
  main.append(h('div', { class: 'chips', style: 'margin:6px 0' }, subs.map(([k, l, n]) =>
    h('span', { class: 'chip' + (rSub === k ? ' on' : ''), onclick: () => { rSub = k; show('review'); } }, `${l} (${n || 0})`))),
    h('div', { class: 'chips', style: 'margin:0 0 6px' }, [['', 'Photos + videos'], ['photo', 'Photos only'], ['video', 'Videos only']].map(([k, l]) =>
      h('span', { class: 'chip' + (rKind === k ? ' on' : ''), onclick: () => { rKind = k; show('review'); } }, l))),
    h('div', { class: 'note' }, TRASH_NOTE + ' Every action can be undone.'));
  const body = h('div'); main.append(body);
  if (rSub === 'chats') reviewChats(body);
  else if (rSub === 'dups') reviewDups(body);
  else reviewPile(body, rSub);
}
function bumpChip(n) { const c = $('#main .chip.on'); if (c) c.textContent = c.textContent.replace(/\(\d+\)$/, `(${Math.max(0, n)})`); }

let dupCards = [], dupBar = null;
// "everyone looks good" note for a duplicate copy, from the eyes check
function eyesNote(i) {
  const e = i.eyes; if (!e || !(e.ok + e.closed + e.away)) return null;
  const bad = [e.closed ? `${e.closed} with eyes closed` : '', e.away ? `${e.away} looking away` : ''].filter(Boolean).join(' · ');
  return h('div', { style: `color:${bad ? 'var(--warn)' : 'var(--good)'}` }, bad ? '⚠ ' + bad : `✓ ${e.ok} ${e.ok > 1 ? "faces" : "face"}, eyes open`);
}
async function reviewDups(body, offset = 0, total) {
  let res;
  try { res = await api('/api/review/dups?' + qs({ limit: 50, offset, kind: rKind })); } catch (e) { body.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
  if (!res.groups.length && !offset) { body.append(h('div', { class: 'empty' }, 'No duplicate groups to review.')); return; }
  let remaining = res.total;
  if (!offset) dupCards = [];
  const pageCards = dupCards;
  for (const g of res.groups) {
    const dec = {};
    const best = g.items.find((i) => i.is_best) || [...g.items].sort((a, b) => (b.sharp || 0) * (b.width * b.height || 1) - (a.sharp || 0) * (a.width * a.height || 1))[0];
    for (const i of g.items) dec[i.id] = i.id === best.id ? 'k' : 'd';
    const card = h('div', { class: 'dgroup' });
    const cols = h('div', { class: 'dcols' });
    const refs = {};
    const paint = () => { for (const i of g.items) { const r = refs[i.id]; r.ph.className = 'dph ' + dec[i.id]; r.k.className = 'btn good' + (dec[i.id] === 'k' ? ' on' : ''); r.d.className = 'btn bad' + (dec[i.id] === 'd' ? ' on' : ''); } ap.disabled = false; };
    const maxS = Math.max(...g.items.map((i) => i.sharp || 0), 0.0001);
    for (const i of g.items) {
      const r = {};
      r.k = h('button', { class: 'btn good', onclick: () => { dec[i.id] = 'k'; paint(); } }, 'Keep');
      r.d = h('button', { class: 'btn bad', onclick: () => { dec[i.id] = 'd'; paint(); } }, 'Delete');
      r.ph = h('div', { class: 'dph' },
        h('img', { src: i.thumb, loading: 'lazy', alt: '', onclick: () => openSingle({ id: i.id, kind: 'photo', thumb: i.thumb }) }),
        h('div', { class: 'm' }, h('div', {}, i.is_best ? h('b', { style: 'color:var(--warn)' }, '★ best  ') : null, h('b', {}, fmtBytes(i.bytes)), ` · ${i.width || '?'}×${i.height || '?'}`),
          h('div', { class: 'sb', title: 'sharpness ' + (i.sharp != null ? i.sharp.toFixed(2) : '?') }, h('i', { style: `width:${Math.round(((i.sharp || 0) / maxS) * 100)}%` })),
          eyesNote(i),
          h('div', {}, fmtDate(i.taken_at) + (i.taken_at && i.taken_at.length > 16 ? ':' + i.taken_at.slice(17, 19) : '') + (['whatsapp', 'telegram'].includes(i.source) ? ' · WhatsApp copy' : ''))),
        h('div', { class: 'kd' }, r.k, r.d));
      refs[i.id] = r; cols.append(r.ph);
    }
    const apply = async (keep, del) => {
      try {
        card.remove(); remaining--; bumpChip(remaining);
        await api(`/api/dups/${g.group}/resolve`, 'POST', { keep, delete: del });
        toast(del.length ? `Kept ${keep.length}, ${del.length} moved to Mac Trash` : `Kept all ${keep.length}`, { undo: true }); refreshStats();
        if (!$('#main .dgroup')) show('review', null, true);
      } catch (e) { toast(e.message, { err: true }); show('review', null, true); }
    };
    const ids = g.items.map((i) => i.id);
    const ap = h('button', { class: 'btn pri', onclick: () => apply(ids.filter((i) => dec[i] === 'k'), ids.filter((i) => dec[i] === 'd')) }, 'Apply');
    card.append(h('div', { class: 'gh' }, h('b', {}, `${g.items.length} photos`), h('span', {}, g.confident ? 'confident match' : 'possible match — check')), cols,
      h('div', { class: 'dact' }, h('button', { class: 'btn', onclick: () => apply([best.id], ids.filter((i) => i !== best.id)) }, 'Keep only ★'),
        h('button', { class: 'btn', onclick: () => apply(ids, []) }, 'Keep all'), ap));
    pageCards.push({ card, get: () => ({ group: g.group, keep: ids.filter((i) => dec[i] === 'k'), delete: ids.filter((i) => dec[i] === 'd') }) });
    body.append(card); paint();
  }
  const bulk = async () => {
    const live = pageCards.filter((p) => p.card.isConnected), groups = live.map((p) => p.get());
    if (groups.some((g) => !g.keep.length)) { toast('Every group must keep at least one photo', { err: true }); return; }
    const nd = groups.reduce((a, g) => a + g.delete.length, 0);
    if (!confirm(`Apply your choices to all ${groups.length} groups shown? ${nd} photos go to the Mac Trash (Undo brings them back).`)) return;
    try { await api('/api/dups/resolve_many', 'POST', { groups }); toast(`${groups.length} groups done, ${nd} moved to Mac Trash`, { undo: true }); refreshStats(); show('review', null, true); }
    catch (e) { toast(e.message, { err: true }); }
  };
  if (!offset) body.prepend(h('div', { class: 'note' }, 'Each group already has the ★ best one set to Keep and the rest to Delete. Change any you like, then press "Apply all groups shown" at the bottom.'));
  if (!offset) dupBar = h('div', { class: 'sticky' }, h('button', { class: 'btn pri', onclick: bulk }, 'Apply all groups shown'));
  body.append(dupBar);
  if (offset + res.groups.length < res.total) {
    const more = h('button', { class: 'btn', onclick: () => { more.parentElement.remove(); reviewDups(body, offset + res.groups.length); } }, 'Load more groups');
    body.append(h('div', { class: 'qact' }, more));
  }
}

const PILE = {
  blurry_only: { label: 'blurry photos', ticked: false },
  no_people: { label: 'photos with no people', ticked: false },
  junk: { label: 'junk items', ticked: true },
};
// One screen for the blurry / no-people / junk piles: tick many, then Delete or Keep them together.
async function reviewPile(body, reason, offset = 0) {
  const cfg = PILE[reason];
  let res;
  try { res = await api(`/api/review/${reason}?` + qs({ limit: 300, offset, kind: rKind })); } catch (e) { body.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
  if (!res.items.length) { body.append(h('div', { class: 'empty' }, 'Nothing left to review here.')); return; }
  const sel = new Set(cfg.ticked ? res.items.map((i) => i.id) : []);
  const boxes = {}; let last = null;
  const grid = h('div', { class: 'rgrid' });
  const delBtn = h('button', { class: 'btn bad' }), keepBtn = h('button', { class: 'btn good' });
  const allBtn = h('button', { class: 'btn', onclick: () => { res.items.forEach((i) => sel.add(i.id)); paint(); } }, 'Tick all');
  const noneBtn = h('button', { class: 'btn', onclick: () => { sel.clear(); paint(); } }, 'Untick all');
  const paint = () => {
    for (const it of res.items) boxes[it.id].classList.toggle('sel', sel.has(it.id));
    delBtn.textContent = `Delete ticked (${sel.size})`; delBtn.disabled = !sel.size;
    const un = res.items.length - sel.size; keepBtn.textContent = sel.size ? `Keep the rest (${un})` : `Keep all ${un} shown`; keepBtn.disabled = !un;
  };
  const toggle = (it, ev) => {
    const idx = res.items.indexOf(it);
    if (ev && ev.shiftKey && last != null) { // shift-click ticks a range
      const on = !sel.has(it.id), [a, b] = [Math.min(last, idx), Math.max(last, idx)];
      for (let k = a; k <= b; k++) on ? sel.add(res.items[k].id) : sel.delete(res.items[k].id);
    } else if (sel.has(it.id)) sel.delete(it.id); else sel.add(it.id);
    last = idx; paint();
  };
  for (const it of res.items) {
    const b = h('div', { class: 'rtile' });
    const t = tile(it, (ev) => toggle(it, ev));
    t.append(h('span', { class: 'chk' }, '✓'), it.junk ? h('span', { class: 'badge l' }, it.junk) : null);
    b.append(t, h('div', { class: 'kd' }, h('button', { class: 'btn', onclick: () => openViewer(res.items, res.items.indexOf(it), null) }, 'View')));
    boxes[it.id] = b; grid.append(b);
  }
  const done = async (ids, path, msg) => {
    if (!ids.length) return;
    if (ids.length > 50 && path === 'delete_many' && !confirm(`Move ${ids.length} items to the Mac Trash? (Undo brings them back.)`)) return;
    try {
      const gone = new Set(ids);
      for (const id of ids) { boxes[id].remove(); sel.delete(id); }
      res.items = res.items.filter((i) => !gone.has(i.id)); paint();
      await api(`/api/items/${path}`, 'POST', { ids }); toast(msg(ids.length), { undo: true }); refreshStats();
      if (!res.items.length) show('review', null, true); // next batch
    } catch (e) { toast(e.message, { err: true }); show('review', null, true); }
  };
  delBtn.onclick = () => done([...sel], 'delete_many', (n) => `${n} moved to Mac Trash`);
  keepBtn.onclick = () => done(res.items.filter((i) => !sel.has(i.id)).map((i) => i.id), 'keep_many', (n) => `${n} kept`);
  const whole = (action) => async () => {
    const verb = action === 'delete' ? 'Move ALL' : 'Keep ALL';
    const label = rKind ? `${rKind === 'video' ? 'videos' : 'photos'} (${cfg.label})` : cfg.label;
    if (!confirm(`${verb} ${res.total} ${label} in this pile${action === 'delete' ? ' to the Mac Trash' : ''}? Undo can reverse it.`)) return;
    try { const r = await api(`/api/review/${reason}/all`, 'POST', { action, kind: rKind }); toast(`${r.n} ${action === 'delete' ? 'moved to Mac Trash' : 'kept'}`, { undo: true }); refreshStats(); show('review', null, true); }
    catch (e) { toast(e.message, { err: true }); }
  };
  body.append(
    h('div', { class: 'bar' }, h('span', { class: 'dim' }, `${res.total} in this pile · showing ${res.items.length}. Tap photos to tick (Shift-click ticks a range).`),
      h('span', { style: 'flex:1' }), h('button', { class: 'btn', onclick: whole('keep') }, `Keep whole pile (${res.total})`),
      h('button', { class: 'btn bad', onclick: whole('delete') }, `Delete whole pile (${res.total})`)),
    grid, h('div', { class: 'sticky' }, delBtn, keepBtn, allBtn, noneBtn));
  paint();
}

// Whole WhatsApp chats that are mostly listings / ads / receipts: tick chats, delete or keep them together.
async function reviewChats(body) {
  let res;
  try { res = await api('/api/review/chats'); } catch (e) { body.append(h('div', { class: 'empty' }, 'Error: ' + e.message)); return; }
  if (!res.chats.length) { body.append(h('div', { class: 'empty' }, 'No chats left to clear.')); return; }
  const sel = new Set(res.chats.filter((c) => !c.saved).map((c) => c.event));
  const cards = {};
  const delBtn = h('button', { class: 'btn bad' }), keepBtn = h('button', { class: 'btn good' });
  const paint = () => {
    for (const c of res.chats) cards[c.event].classList.toggle('sel', sel.has(c.event));
    const n = res.chats.filter((c) => sel.has(c.event)).reduce((a, c) => a + c.n, 0);
    delBtn.textContent = `Delete ticked chats (${sel.size} · ${n} photos)`; delBtn.disabled = !sel.size;
    keepBtn.textContent = `Keep ticked (${sel.size})`; keepBtn.disabled = !sel.size;
  };
  const done = (evs) => { for (const e of evs) { cards[e].remove(); sel.delete(e); } res.chats = res.chats.filter((c) => !evs.includes(c.event)); paint(); refreshStats(); if (!res.chats.length) show('review', null, true); };
  delBtn.onclick = async () => {
    const evs = [...sel], n = res.chats.filter((c) => sel.has(c.event)).reduce((a, c) => a + c.n, 0);
    if (!confirm(`Move ${n} photos from ${evs.length} chats to the Mac Trash? (Undo brings them back.)`)) return;
    try { done(evs); const r = await api('/api/events/delete', 'POST', { events: evs }); toast(`${r.n} moved to Mac Trash`, { undo: true }); }
    catch (e) { toast(e.message, { err: true }); show('review', null, true); }
  };
  keepBtn.onclick = async () => {
    const evs = [...sel];
    try { done(evs); await api('/api/review/chats/keep', 'POST', { events: evs }); toast(`${evs.length} chats kept`); }
    catch (e) { toast(e.message, { err: true }); show('review', null, true); }
  };
  const card = (c) => {
    const el = h('div', { class: 'rtile chatcard', onclick: () => { sel.has(c.event) ? sel.delete(c.event) : sel.add(c.event); paint(); } },
      h('div', { class: 'cthumbs' }, c.thumbs.map((t) => h('img', { src: t, loading: 'lazy', alt: '' }))),
      h('div', { class: 'cinfo' }, h('span', { class: 'chk' }, '✓'), h('b', {}, evInfo(c).title), h('span', { class: 'dim' }, `${c.n} photos · ${c.reason}`),
        h('button', { class: 'btn', onclick: (ev) => { ev.stopPropagation(); show('events', { event: c.event }); } }, 'Open')));
    cards[c.event] = el; return el;
  };
  const nums = res.chats.filter((c) => !c.saved), saved = res.chats.filter((c) => c.saved);
  body.append(h('div', { class: 'note' }, 'Chats that are mostly flat listings, ads, payment screenshots or car-sale photos, with almost no people. Unsaved numbers are ticked; saved contacts are not. Tap a chat to tick or untick it.'));
  if (nums.length) body.append(h('h3', { class: 'sec' }, `Unsaved numbers (${nums.length})`), h('div', { class: 'cgrid' }, nums.map(card)));
  if (saved.length) body.append(h('h3', { class: 'sec' }, `Saved contacts & groups (${saved.length}) — check before deleting`), h('div', { class: 'cgrid' }, saved.map(card)));
  body.append(h('div', { class: 'sticky' }, delBtn, keepBtn,
    h('button', { class: 'btn', onclick: () => { res.chats.forEach((c) => sel.add(c.event)); paint(); } }, 'Tick all'),
    h('button', { class: 'btn', onclick: () => { sel.clear(); paint(); } }, 'Untick all')));
  paint();
}

/* ------------------------------------------------------------ boot */
(async function boot() {
  const setTop = () => document.documentElement.style.setProperty('--toph', $('#top').offsetHeight + 'px');
  setTop(); addEventListener('resize', setTop);
  await refreshStats();
  const t = location.hash.replace('#', '').split('?')[0];
  show(TABS.some(([k]) => k === t) ? t : 'photos');
})();
