import {
  DEFAULT_SERVER, api, castList, castTab, cleanTitle, extractVideoIds, formatTime, getSettings, isYouTubeVideoUrl, readPlayer,
} from './shared.js';

const $ = (id) => document.getElementById(id);
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const PLAY_ICON = 'M8 5v14l11-7z';
const PAUSE_ICON = 'M6 5h4v14H6zM14 5h4v14h-4z';
const HANDLE_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="6" r="1.7"/><circle cx="15" cy="6" r="1.7"/><circle cx="9" cy="12" r="1.7"/><circle cx="15" cy="12" r="1.7"/><circle cx="9" cy="18" r="1.7"/><circle cx="15" cy="18" r="1.7"/></svg>';
const REMOVE_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.4 5 12 10.6 17.6 5 19 6.4 13.4 12 19 17.6 17.6 19 12 13.4 6.4 19 5 17.6 10.6 12 5 6.4z"/></svg>';
const TRANSPORT = ['previous', 'back10', 'playpause', 'fwd10', 'next', 'stop'];
const ANYTIME = ['volume_down', 'mute', 'volume_up', 'tv_off'];
const PANELS = ['queue', 'video', 'list'];

let tab = null;
let tv = null;          // last /status answer
let tvAt = 0;           // performance.now() when it arrived
let scrubbing = false;  // the scrubber is being dragged
let polling = false;
let busy = false;       // a TV command is in flight
let queue = { items: [], current: null, listId: null };
let pending = null;     // reordered / trimmed ids, not applied yet
let dragId = null;

function say(text, kind = '') {
  $('message').textContent = text;
  $('message').className = `message ${kind}`;
}

/** A button that needs a second click within 3 s. */
function confirmTwice(button, prompt, action) {
  let armedAt = 0;
  const label = button.textContent;
  const title = button.title;
  button.addEventListener('click', () => {
    if (Date.now() - armedAt > 3000) {
      armedAt = Date.now();
      if (label.trim()) button.textContent = prompt; else say(prompt);
      button.title = prompt;
      setTimeout(() => { if (label.trim()) button.textContent = label; button.title = title; }, 3000);
      return;
    }
    armedAt = 0;
    if (label.trim()) button.textContent = label;
    button.title = title;
    action();
  });
}

// ---------------------------------------------------------------- tabs

function showPanel(name) {
  for (const p of PANELS) {
    $(`tab-${p}`).setAttribute('aria-selected', String(p === name));
    $(`panel-${p}`).hidden = p !== name;
  }
}

for (const p of PANELS) {
  $(`tab-${p}`).addEventListener('click', () => {
    showPanel(p);
    chrome.storage.local.set({ panel: p });
    say('');
    if (p === 'list') $('links').focus();
  });
}

// ---------------------------------------------------------------- now playing

function livePosition() {
  const yt = tv?.youtube;
  if (!yt) return 0;
  let pos = yt.position || 0;
  if (yt.state === 'playing') pos += (performance.now() - tvAt) / 1000;
  return yt.duration ? Math.min(pos, yt.duration) : pos;
}

function paintScrubber(pos) {
  const dur = tv?.screen === 'youtube' ? tv.youtube?.duration || 0 : 0;
  const seek = $('seek');
  seek.max = String(Math.max(1, Math.floor(dur)));
  if (!scrubbing) seek.value = String(Math.floor(pos));
  const shown = scrubbing ? Number(seek.value) : pos;
  seek.style.setProperty('--pct', dur ? `${Math.min(100, (shown / dur) * 100)}%` : '0%');
  $('pos').textContent = formatTime(shown);
  $('dur').textContent = dur ? formatTime(dur) : '–:––';
}

function renderTv() {
  if (!tv) return;
  const on = tv.screen === 'youtube';
  const yt = on ? tv.youtube || {} : null;
  const playing = !!yt && (yt.state === 'playing' || yt.state === 'buffering');
  $('tv-pill').textContent = tv.tv;
  $('tv-pill').className = 'pill ok';
  if (on) {
    const idx = tv.queue?.current;
    $('tv-title').textContent = yt.title || 'YouTube';
    $('tv-title').classList.toggle('muted', !yt.title);
    $('tv-sub').textContent = [yt.channel, idx != null && tv.queue.count > 1 ? `${idx + 1} of ${tv.queue.count} in Up next` : null].filter(Boolean).join(' · ');
    $('tv-state').textContent = { playing: 'Playing', paused: 'Paused', buffering: 'Loading', connecting: 'Loading' }[yt.state] || '';
    $('tv-state').className = `state${playing ? ' live' : ''}`;
  } else {
    $('tv-title').textContent = 'Nothing from YouTube right now.';
    $('tv-title').classList.add('muted');
    $('tv-sub').textContent = '';
    $('tv-state').textContent = { home: 'Home screen', screensaver: 'Screensaver', off: 'Off' }[tv.screen] || 'Another app';
    $('tv-state').className = 'state';
  }
  $('pp-icon').setAttribute('d', playing ? PAUSE_ICON : PLAY_ICON);
  $('playpause').setAttribute('aria-label', playing ? 'Pause' : 'Play');
  for (const id of TRANSPORT) $(id).disabled = !on || busy;
  for (const id of ANYTIME) $(id).disabled = busy;
  $('seek').disabled = !on || !yt.duration || busy;
  paintScrubber(on ? livePosition() : 0);

  // Keep the playlist's "now playing" mark in step with the TV.
  const current = on ? tv.queue?.current ?? null : null;
  if (on && tv.queue && !pending && tv.queue.count !== queue.items.length) {
    loadQueue();
  } else if (current !== queue.current) {
    queue.current = current;
    renderQueue();
  }
}

let settingsShownForOffline = false;
function showSettings(open) {
  $('settings').hidden = !open;
  $('settings-toggle').setAttribute('aria-expanded', String(open));
}

function showOffline(err) {
  // The first time the box can't be reached, open the address box so it can be fixed.
  if (!settingsShownForOffline) { settingsShownForOffline = true; showSettings(true); }
  tv = null;
  $('tv-pill').textContent = 'Offline';
  $('tv-pill').className = 'pill bad';
  $('tv-title').textContent = err.message;
  $('tv-title').classList.add('muted');
  $('tv-sub').textContent = '';
  $('tv-state').textContent = '';
  for (const id of [...TRANSPORT, ...ANYTIME]) $(id).disabled = true;
  $('seek').disabled = true;
  paintScrubber(0);
}

function useStatus(s) {
  tv = s;
  tvAt = performance.now();
  renderTv();
}

async function refreshTv() {
  if (polling) return;
  polling = true;
  try {
    useStatus(await api('/status'));
  } catch (err) {
    showOffline(err);
  } finally {
    polling = false;
  }
}

async function command(body, refreshAfter = 0) {
  busy = true;
  renderTv();
  try {
    const r = await api('/control', body);
    busy = false;
    if (r.status) useStatus(r.status);
    say('');
  } catch (err) {
    say(err.message, 'bad');
  } finally {
    busy = false;
    renderTv();
  }
  if (refreshAfter) setTimeout(refreshTv, refreshAfter);
}

$('seek').addEventListener('input', () => {
  scrubbing = true;
  paintScrubber(Number($('seek').value));
});
$('seek').addEventListener('change', () => {
  const position = Number($('seek').value);
  scrubbing = false;
  if (tv?.youtube) {
    tv.youtube.position = position;
    tvAt = performance.now();
  }
  paintScrubber(position);
  command({ action: 'seek', position });
});

$('playpause').addEventListener('click', () => {
  const playing = tv?.youtube && (tv.youtube.state === 'playing' || tv.youtube.state === 'buffering');
  command({ action: playing ? 'pause' : 'play' });
});
$('back10').addEventListener('click', () => command({ action: 'seek', delta: -10 }));
$('fwd10').addEventListener('click', () => command({ action: 'seek', delta: 10 }));
$('previous').addEventListener('click', () => command({ action: 'previous' }, 2000));
$('next').addEventListener('click', () => command({ action: 'next' }, 2000));
for (const id of ['volume_down', 'mute', 'volume_up']) $(id).addEventListener('click', () => command({ action: id }));
$('stop').addEventListener('click', async () => {
  await command({ action: 'stop' });
  say('Stopped. The TV is back on its home screen.');
});
confirmTwice($('tv_off'), 'Click again to turn the TV off.', async () => {
  await command({ action: 'tv_off' }, 1500);
  say('Turning the TV off.');
});

setInterval(() => {
  if (tv?.screen === 'youtube' && tv.youtube?.state === 'playing') paintScrubber(livePosition());
}, 250);
setInterval(refreshTv, 2000);

// ---------------------------------------------------------------- up next (the playlist)

async function loadQueue() {
  try {
    const q = await api('/queue');
    queue = { items: q.items || [], current: q.current ?? null, listId: q.listId ?? null };
  } catch { /* the status card shows connection errors */ }
  renderQueue();
  updateCount();
}

const order = () => pending || queue.items.map((it) => it.id);
const itemFor = (id) => queue.items.find((it) => it.id === id) || { id, title: null, channel: null };
const playingId = () => (queue.current != null ? queue.items[queue.current]?.id : null);

function setOrder(ids, focusId) {
  const original = queue.items.map((it) => it.id);
  const same = ids.length === original.length && ids.every((id, i) => id === original[i]);
  pending = same ? null : ids;
  renderQueue();
  if (focusId) document.querySelector(`#queue li[data-id="${focusId}"]`)?.focus();
}

function move(id, targetId, after) {
  const ids = order().filter((x) => x !== id);
  ids.splice(ids.indexOf(targetId) + (after ? 1 : 0), 0, id);
  setOrder(ids, id);
}

function clearDropMarks() {
  document.querySelectorAll('#queue li').forEach((li) => li.classList.remove('drop-before', 'drop-after'));
}

function row(id, index, isCurrent) {
  const it = itemFor(id);
  const li = document.createElement('li');
  li.draggable = true;
  li.tabIndex = 0;
  li.dataset.id = id;
  li.className = isCurrent ? 'current' : '';
  li.title = 'Click to play from here. Drag to reorder.';
  li.innerHTML = `<span class="handle">${HANDLE_SVG}</span><span class="thumb"><img alt="" loading="lazy"></span>`
    + `<span class="meta"><div class="t"></div><div class="c"></div></span><button class="remove" type="button">${REMOVE_SVG}</button>`;
  li.querySelector('img').src = `https://i.ytimg.com/vi/${id}/mqdefault.jpg`;
  if (isCurrent) li.querySelector('.thumb').insertAdjacentHTML('beforeend', '<span class="playing">NOW</span>');
  li.querySelector('.t').textContent = it.title || id;
  li.querySelector('.c').textContent = it.channel || '';
  li.setAttribute('aria-label', `${index + 1}. ${it.title || id}${isCurrent ? ', playing now' : ''}`);

  const remove = li.querySelector('.remove');
  remove.title = 'Remove from the list';
  remove.setAttribute('aria-label', `Remove ${it.title || id}`);
  remove.addEventListener('click', (e) => {
    e.stopPropagation();
    setOrder(order().filter((x) => x !== id));
  });
  li.addEventListener('click', () => playFrom(id));
  li.addEventListener('keydown', (e) => {
    const ids = order();
    const at = ids.indexOf(id);
    if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
      e.preventDefault();
      const to = at + (e.key === 'ArrowUp' ? -1 : 1);
      if (to < 0 || to >= ids.length) return;
      ids.splice(at, 1);
      ids.splice(to, 0, id);
      setOrder(ids, id);
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      e.preventDefault();
      (e.key === 'ArrowUp' ? li.previousElementSibling : li.nextElementSibling)?.focus();
    } else if (e.key === 'Enter') {
      playFrom(id);
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      const nextId = ids[at + 1] || ids[at - 1];
      setOrder(ids.filter((x) => x !== id), nextId);
    }
  });

  li.addEventListener('dragstart', (e) => {
    dragId = id;
    li.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', id);
  });
  li.addEventListener('dragend', () => {
    dragId = null;
    li.classList.remove('dragging');
    clearDropMarks();
  });
  const below = (e) => e.clientY - li.getBoundingClientRect().top > li.offsetHeight / 2;
  li.addEventListener('dragover', (e) => {
    if (!dragId || dragId === id) return;
    e.preventDefault();
    clearDropMarks();
    li.classList.add(below(e) ? 'drop-after' : 'drop-before');
  });
  li.addEventListener('drop', (e) => {
    e.preventDefault();
    const moving = dragId;
    clearDropMarks();
    if (moving && moving !== id) move(moving, id, below(e));
  });
  return li;
}

function renderQueue() {
  const ids = order();
  const now = playingId();
  $('queue-count').textContent = queue.items.length ? `· ${queue.items.length}` : '';
  $('queue-empty').hidden = ids.length > 0;
  $('clear-queue').hidden = !queue.items.length;
  $('pending').hidden = !pending;
  if (pending) {
    const removed = queue.items.length - pending.length;
    $('pending').firstElementChild.textContent = removed > 0 ? `${plural(removed, 'video')} removed` : 'Order changed';
  }
  $('queue-note').textContent = !queue.items.length ? ''
    : now ? `Playing ${queue.current + 1} of ${queue.items.length}`
      : tv?.screen === 'youtube' ? 'The TV is playing something else' : plural(queue.items.length, 'video');
  const list = $('queue');
  const scroll = list.scrollTop;
  list.replaceChildren(...ids.map((id, i) => row(id, i, id === now)));
  list.scrollTop = scroll;
}

async function playFrom(id) {
  if (pending) return say('Apply or undo the changes first.', 'bad');
  const index = queue.items.findIndex((it) => it.id === id);
  if (index < 0) return;
  say('Starting on the TV…');
  try {
    await api('/queue/play', { index });
    queue.current = index;
    renderQueue();
    say(`Playing ${index + 1} of ${queue.items.length}.`, 'ok');
    setTimeout(refreshTv, 1500);
  } catch (err) {
    say(err.message, 'bad');
  }
}

$('undo').addEventListener('click', () => {
  pending = null;
  renderQueue();
  say('');
});

$('apply').addEventListener('click', async () => {
  const button = $('apply');
  button.disabled = true;
  button.textContent = 'Applying…';
  try {
    const r = await api('/queue/apply', { ids: pending });
    queue = { items: r.items || [], current: r.current ?? null, listId: r.listId ?? null };
    pending = null;
    say({
      reloaded: 'Applied. The current video picked up where it was.',
      play: 'Applied. The removed video was playing, so the next one is on.',
      saved: 'Saved. Click a video to play the list from there.',
      cleared: 'Playlist cleared. The TV keeps playing.',
    }[r.action] || 'Applied.', 'ok');
    renderQueue();
    updateCount();
    setTimeout(refreshTv, 1000);
  } catch (err) {
    say(err.message, 'bad');
  } finally {
    button.disabled = false;
    button.textContent = 'Apply';
  }
});

confirmTwice($('clear-queue'), 'Click again to clear', async () => {
  try {
    await api('/queue/clear', {});
    queue = { items: [], current: null, listId: null };
    pending = null;
    renderQueue();
    updateCount();
    say('Playlist cleared. The TV keeps playing.', 'ok');
  } catch (err) {
    say(err.message, 'bad');
  }
});

// ---------------------------------------------------------------- this video

async function loadVideo(settings) {
  $('from-time').checked = settings.fromCurrentTime;
  $('pause-here').checked = settings.pauseHere;
  tab = await currentTab();
  if (!tab || !isYouTubeVideoUrl(tab.url)) {
    $('video-title').textContent = 'Open a YouTube video, then click Play on TV.';
    $('video-title').classList.add('muted');
    $('from-time-row').hidden = true;
    $('pause-here-row').hidden = true;
    return false;
  }
  $('video-title').textContent = cleanTitle(tab.title) || 'This video';
  $('cast').disabled = false;
  const player = await readPlayer(tab.id);
  if (player && player.time >= 3) {
    $('from-time-label').textContent = `Start at ${formatTime(player.time)}`;
  } else {
    $('from-time-row').hidden = true; // nothing watched yet
  }
  return true;
}

async function currentTab() {
  // ?tab=<id> lets the popup be tested in an ordinary tab.
  const override = new URLSearchParams(location.search).get('tab');
  if (override) return chrome.tabs.get(Number(override));
  const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
  return active;
}

$('cast').addEventListener('click', async () => {
  const button = $('cast');
  button.disabled = true;
  button.textContent = 'Starting on the TV…';
  say('');
  try {
    const result = await castTab(tab, {
      fromCurrentTime: $('from-time').checked && !$('from-time-row').hidden,
      pauseHere: $('pause-here').checked,
    });
    const at = result.start ? ` at ${formatTime(result.start)}` : '';
    say(result.woke ? `Woke the ${result.tv} and started it${at}.` : `Playing on the ${result.tv}${at}.`, 'ok');
    setTimeout(refreshTv, 1500);
  } catch (err) {
    say(err.message, 'bad');
  } finally {
    button.textContent = 'Play on TV';
    button.disabled = false;
  }
});

$('from-time').addEventListener('change', (e) => chrome.storage.local.set({ fromCurrentTime: e.target.checked }));
$('pause-here').addEventListener('change', (e) => chrome.storage.local.set({ pauseHere: e.target.checked }));

// ---------------------------------------------------------------- add links

function updateCount() {
  const text = $('links').value;
  const { ids, skipped } = extractVideoIds(text);
  const parts = [];
  if (ids.length) parts.push(plural(ids.length, 'video'));
  if (skipped) parts.push(`${plural(skipped, 'link')} skipped`);
  if (ids.length > 50) parts.push('first 50 play');
  $('links-count').textContent = parts.join(' · ') || (text.trim() ? 'No YouTube video links' : 'No links yet');
  $('cast-list').disabled = !ids.length;
  $('cast-list').textContent = ids.length > 1 ? `Play ${Math.min(ids.length, 50)} videos on TV` : (ids.length ? 'Play on TV' : 'Play as a playlist');
  const fresh = ids.filter((id) => !queue.items.some((it) => it.id === id)).length;
  $('add-list').hidden = !queue.items.length;
  $('add-list').disabled = !fresh;
  $('add-list').textContent = fresh ? `Add ${plural(fresh, 'video')} to Up next` : 'Add to Up next';
  $('clear').hidden = !text;
  chrome.storage.local.set({ draft: text });
}

$('links').addEventListener('input', updateCount);

$('paste').addEventListener('click', async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (!text.trim()) return say('The clipboard is empty.', 'bad');
    const box = $('links');
    box.value = box.value.trim() ? `${box.value.trimEnd()}\n${text}` : text;
    updateCount();
    say('');
  } catch {
    say('Chrome blocked reading the clipboard. Click in the box and press ⌘V.', 'bad');
  }
});

$('clear').addEventListener('click', () => {
  $('links').value = '';
  updateCount();
  $('links').focus();
});

async function sendLinks(mode) {
  const button = $(mode === 'add' ? 'add-list' : 'cast-list');
  const label = button.textContent;
  button.disabled = true;
  button.textContent = mode === 'add' ? 'Adding…' : 'Starting on the TV…';
  say('');
  try {
    const r = await castList($('links').value, mode);
    queue = { items: r.items || [], current: r.current ?? (mode === 'add' ? queue.current : 0), listId: r.listId ?? null };
    pending = null;
    $('links').value = '';
    const extra = [];
    if (r.total > r.count) extra.push(`only the first ${r.count} fit`);
    if (r.skipped) extra.push(`${plural(r.skipped, 'link')} skipped`);
    const note = extra.length ? ` (${extra.join(', ')})` : '';
    if (mode === 'add') {
      say(`Added ${plural(r.added, 'video')} to Up next${note}.${r.action === 'reloaded' ? ' The current video picked up where it was.' : ''}`, 'ok');
    } else {
      say(`Playing ${plural(r.count, 'video')} on the ${r.tv}${note}.`, 'ok');
    }
    updateCount();
    renderQueue();
    showPanel('queue');
    chrome.storage.local.set({ panel: 'queue' });
    setTimeout(refreshTv, 1500);
  } catch (err) {
    say(err.message, 'bad');
    button.textContent = label;
    button.disabled = false;
  }
}

$('cast-list').addEventListener('click', () => sendLinks('replace'));
$('add-list').addEventListener('click', () => sendLinks('add'));

// ---------------------------------------------------------------- settings

$('settings-toggle').addEventListener('click', () => {
  const open = $('settings').hidden;
  showSettings(open);
  if (open) $('server').focus();
});

$('server-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const value = $('server').value.trim().replace(/\/+$/, '') || DEFAULT_SERVER;
  let origin;
  try { origin = new URL(value).origin; } catch { return say('Enter an address like http://192.168.86.152:8016', 'bad'); }
  // Save first: Chrome's permission prompt can close the popup before it resolves.
  await chrome.storage.local.set({ server: value });
  const origins = [`${origin.replace(/:\d+$/, '')}/*`];
  const granted = (await chrome.permissions.contains({ origins })) || (await chrome.permissions.request({ origins }).catch(() => false));
  if (!granted) return say('Saved, but Chrome needs permission to reach that address.', 'bad');
  say('Saved.', 'ok');
  refreshTv();
  loadQueue();
});

// ---------------------------------------------------------------- start

(async () => {
  const settings = await getSettings();
  const { panel, draft } = await chrome.storage.local.get({ panel: null, draft: '' });
  $('server').value = settings.server;
  $('links').value = draft;
  const [onVideo] = await Promise.all([loadVideo(settings), loadQueue()]);
  updateCount();
  let start = panel;
  if (start === 'video' && !onVideo) start = null;
  if (start === 'queue' && !queue.items.length) start = null;
  showPanel(start || (onVideo ? 'video' : queue.items.length ? 'queue' : 'list'));
})();
refreshTv();
