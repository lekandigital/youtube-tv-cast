// Shared by the popup and the background worker.

export const DEFAULT_SERVER = 'http://192.168.86.152:8016';

const DEFAULTS = { server: DEFAULT_SERVER, fromCurrentTime: true, pauseHere: true };

export async function getSettings() {
  return chrome.storage.local.get(DEFAULTS);
}

export function isYouTubeVideoUrl(url) {
  let u;
  try { u = new URL(url); } catch { return false; }
  const host = u.hostname.toLowerCase();
  if (host === 'youtu.be') return /^\/[\w-]{11}/.test(u.pathname);
  if (host !== 'youtube.com' && !host.endsWith('.youtube.com')) return false;
  if (u.pathname === '/watch') return u.searchParams.has('v');
  if (u.pathname === '/playlist') return u.searchParams.has('list');
  return /^\/(shorts|live|embed)\/[\w-]{11}/.test(u.pathname);
}

// Same rules as the box (extract_videos in server.py), for the live count.
const YT_LINK = /(?:https?:\/\/)?(?:[a-z0-9-]+\.)*(?:youtube\.com|youtu\.be|youtube-nocookie\.com)\/[^\s<>"'()[\]{}|]+/gi;
const ANY_LINK = /https?:\/\/[^\s<>"'|]+/gi;

function videoIdOf(link) {
  let u;
  try { u = new URL(/^https?:\/\//i.test(link) ? link : `https://${link}`); } catch { return null; }
  const host = u.hostname.toLowerCase().replace(/^www\./, '');
  const parts = u.pathname.split('/').filter(Boolean);
  let id = null;
  if (host === 'youtu.be') id = parts[0];
  else if (parts[0] === 'watch') id = u.searchParams.get('v');
  else if (['shorts', 'live', 'embed', 'v'].includes(parts[0])) id = parts[1];
  return id && /^[\w-]{11}$/.test(id) ? id : null;
}

/** { ids, skipped } from any pasted text. */
export function extractVideoIds(text = '') {
  const ids = [];
  let skipped = 0;
  for (const [link] of text.matchAll(YT_LINK)) {
    const id = videoIdOf(link.replace(/[.,;:!?]+$/, ''));
    if (!id) skipped += 1;
    else if (!ids.includes(id)) ids.push(id);
  }
  for (const [link] of text.matchAll(ANY_LINK)) {
    if (!new RegExp(`^${YT_LINK.source}`, 'i').test(link)) skipped += 1;
  }
  return { ids, skipped };
}

/** Every YouTube video link in the text, in order: a new playlist (replace) or added to Up next (add). */
export async function castList(text, mode = 'replace') {
  return api('/playlist', { text, mode });
}

export function cleanTitle(title = '') {
  return title.replace(/^\(\d+\)\s*/, '').replace(/\s+-\s+YouTube( Music)?$/, '').trim();
}

export function formatTime(total) {
  const s = Math.max(0, Math.floor(total));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
}

/** Calls the bridge on the box. Throws an Error with a readable message. */
export async function api(path, body) {
  const { server } = await getSettings();
  const base = server.replace(/\/+$/, '');
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 60000); // waking the TV + "Who's watching?" can take ~25 s
  let res;
  try {
    res = await fetch(base + path, {
      method: body ? 'POST' : 'GET',
      headers: body ? { 'Content-Type': 'application/json', 'X-Cast-Client': 'chrome-extension' } : {},
      body: body ? JSON.stringify(body) : undefined,
      cache: 'no-store',
      signal: ctrl.signal,
    });
  } catch {
    throw new Error(ctrl.signal.aborted ? 'The box took too long to answer.' : `Can't reach the box at ${base}.`);
  } finally {
    clearTimeout(timer);
  }
  let data = {};
  try { data = await res.json(); } catch { /* not JSON */ }
  if (!res.ok || data.ok === false) throw new Error(data.error || `The box answered ${res.status}.`);
  return data;
}

// Runs inside the YouTube tab. Finds the video you're watching (the active
// Short on /shorts), optionally pauses it, and reports where it is.
function readPlayerInPage(pause) {
  const videos = [...document.querySelectorAll('video')];
  const onShorts = location.pathname.startsWith('/shorts/');
  const video = (onShorts && document.querySelector('ytd-reel-video-renderer[is-active] video, #shorts-player video'))
    || videos.find((v) => !v.paused && v.currentTime > 0)
    || document.querySelector('#movie_player video.html5-main-video, video.html5-main-video')
    || videos[0]
    || null;
  const player = video && video.closest('.html5-video-player');
  const ad = !!(player && player.classList.contains('ad-showing'));
  const wasPlaying = !!(video && !video.paused);
  if (pause && wasPlaying) video.pause();
  return {
    url: location.href,
    time: video && !ad && Number.isFinite(video.currentTime) ? Math.floor(video.currentTime) : null,
    wasPlaying,
    ad,
    title: document.title,
  };
}

function resumeInPage() {
  const video = document.querySelector('#movie_player video.html5-main-video, video.html5-main-video') || document.querySelector('video');
  if (video) video.play().catch(() => {});
}

export async function readPlayer(tabId, pause = false) {
  try {
    const [frame] = await chrome.scripting.executeScript({ target: { tabId }, func: readPlayerInPage, args: [pause] });
    return frame?.result || null;
  } catch {
    return null;
  }
}

/** Casts the video in this tab, from where you are in it. */
export async function castTab(tab, overrides = {}) {
  const { fromCurrentTime, pauseHere } = { ...(await getSettings()), ...overrides };
  if (!tab || !isYouTubeVideoUrl(tab.url)) throw new Error('Open a YouTube video first.');
  const player = await readPlayer(tab.id, pauseHere);
  const url = player && isYouTubeVideoUrl(player.url) ? player.url : tab.url;
  const start = fromCurrentTime && player && player.time >= 3 ? player.time : undefined;
  try {
    const result = await api('/cast', { url, start });
    return { ...result, title: cleanTitle(player?.title || tab.title) };
  } catch (err) {
    if (pauseHere && player?.wasPlaying) {
      chrome.scripting.executeScript({ target: { tabId: tab.id }, func: resumeInPage }).catch(() => {});
    }
    throw err;
  }
}

/** Casts a YouTube link (right-click on a link). The TV resumes from watch history. */
export async function castUrl(url) {
  if (!isYouTubeVideoUrl(url)) throw new Error("That link isn't a YouTube video.");
  return api('/cast', { url });
}
