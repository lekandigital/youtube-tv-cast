import { castList, castTab, castUrl } from './shared.js';

const VIDEO_PAGES = ['*://*.youtube.com/watch*', '*://*.youtube.com/shorts/*', '*://*.youtube.com/live/*', '*://youtu.be/*'];
const TITLE = 'Cast YouTube to TV';

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: 'cast-link', title: 'Play link on TV', contexts: ['link'], targetUrlPatterns: VIDEO_PAGES });
    chrome.contextMenus.create({ id: 'cast-page', title: 'Play this video on TV', contexts: ['page', 'video'], documentUrlPatterns: VIDEO_PAGES });
    chrome.contextMenus.create({ id: 'cast-selection', title: 'Play links in selection on TV', contexts: ['selection'] });
  });
});

// Runs in the page: the links inside the selection (their real addresses,
// not their text) in page order, then the selected text itself.
function selectedLinksInPage() {
  const sel = window.getSelection();
  const out = [];
  for (let i = 0; i < sel.rangeCount; i += 1) {
    const range = sel.getRangeAt(i);
    const node = range.commonAncestorContainer;
    const root = node.nodeType === 1 ? node : node.parentElement;
    const around = root && root.closest('a[href]');
    if (around) out.push(around.href);
    if (root) root.querySelectorAll('a[href]').forEach((a) => { if (range.intersectsNode(a)) out.push(a.href); });
  }
  out.push(sel.toString());
  return out.join('\n');
}

async function selectedLinks(tab, info) {
  try {
    const [frame] = await chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [info.frameId || 0] }, func: selectedLinksInPage });
    if (frame?.result) return frame.result;
  } catch { /* chrome:// pages and the like: use the plain text */ }
  return info.selectionText || '';
}

// Shortcut and right-click have no popup, so the toolbar badge reports back.
async function withBadge(tabId, work) {
  const at = tabId ? { tabId } : {};
  await chrome.action.setBadgeBackgroundColor({ ...at, color: '#6e7781' });
  await chrome.action.setBadgeText({ ...at, text: '…' });
  try {
    const result = await work();
    await chrome.action.setBadgeBackgroundColor({ ...at, color: '#1a7f37' });
    await chrome.action.setBadgeText({ ...at, text: '✓' });
    await chrome.action.setTitle({ ...at, title: `Playing on ${result.tv || 'the TV'}` });
  } catch (err) {
    await chrome.action.setBadgeBackgroundColor({ ...at, color: '#cf222e' });
    await chrome.action.setBadgeText({ ...at, text: '!' });
    await chrome.action.setTitle({ ...at, title: `Couldn't cast: ${err.message}` });
  }
  setTimeout(() => {
    chrome.action.setBadgeText({ ...at, text: '' });
    chrome.action.setTitle({ ...at, title: TITLE });
  }, 6000);
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === 'cast-link') withBadge(tab?.id, () => castUrl(info.linkUrl));
  if (info.menuItemId === 'cast-page') withBadge(tab?.id, () => castTab(tab));
  if (info.menuItemId === 'cast-selection') withBadge(tab?.id, async () => castList(await selectedLinks(tab, info)));
});

chrome.commands.onCommand.addListener(async (command, tab) => {
  if (command !== 'cast-current') return;
  const target = tab || (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
  withBadge(target?.id, () => castTab(target));
});
