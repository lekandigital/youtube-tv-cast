import json, os, subprocess, sys, time
from playwright.sync_api import sync_playwright
BASE = os.path.expanduser('~/youtube-tv-bridge/ext-test')
EXT, OUT = f'{BASE}/extension', f'{BASE}/out'
os.makedirs(OUT, exist_ok=True)
QFILE = f'{OUT}/queue-test.json'
if os.path.exists(QFILE): os.remove(QFILE)
bridge = subprocess.Popen([sys.executable, '-I', os.path.expanduser('~/youtube-tv-bridge/server.py')],
    env={**os.environ, 'DRY_RUN': '1', 'PORT': '8017', 'HOST': '127.0.0.1', 'QUEUE_FILE': QFILE},
    stdout=open(f'{OUT}/bridge-v12.log', 'w'), stderr=subprocess.STDOUT)
time.sleep(1)
PASTE = """Tonight:
https://www.youtube.com/watch?v=aqz-KE-bpKQ
youtu.be/eRsGyueVLvQ https://www.youtube.com/shorts/R6MlUcmOul8 https://vimeo.com/1
https://youtu.be/WhWc3b3KhnY
https://www.youtube.com/watch?v=SkVqJ1SGeL0"""
res = {}
def ids(pop): return pop.evaluate("() => [...document.querySelectorAll('#queue li')].map(li => li.dataset.id)")
try:
  with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(f'{OUT}/profile-v12-{int(time.time())}', channel='chromium', headless=True,
        viewport={'width': 1280, 'height': 800}, args=[f'--disable-extensions-except={EXT}', f'--load-extension={EXT}'])
    sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event('serviceworker')
    ext_id = sw.url.split('/')[2]
    sw.evaluate("chrome.storage.local.set({server: 'http://127.0.0.1:8017'})")
    yt = ctx.new_page()
    yt.goto('https://www.youtube.com/watch?v=aqz-KE-bpKQ', wait_until='domcontentloaded')
    yt.wait_for_selector('video', state='attached', timeout=30000); yt.wait_for_timeout(4000)
    yt.evaluate("async () => { const v = document.querySelector('video.html5-main-video') || document.querySelector('video'); v.muted = true; try { await v.play(); } catch (e) {} v.currentTime = 95; }")
    yt.wait_for_timeout(2000)
    tab_id = sw.evaluate("async () => (await chrome.tabs.query({url: 'https://www.youtube.com/*'}))[0].id")

    pop = ctx.new_page(); pop.set_viewport_size({'width': 340, 'height': 600})
    pop.goto(f'chrome-extension://{ext_id}/popup.html?tab={tab_id}'); pop.wait_for_timeout(2500)
    q = pop.evaluate
    res['start'] = q("""() => ({panel: [...document.querySelectorAll('[role=tab]')].find(t => t.getAttribute('aria-selected') === 'true').id,
        title: document.getElementById('tv-title').textContent, state: document.getElementById('tv-state').textContent,
        pos: document.getElementById('pos').textContent, dur: document.getElementById('dur').textContent,
        seekDisabled: document.getElementById('seek').disabled, from: document.getElementById('from-time-label').textContent})""")
    pop.screenshot(path=f'{OUT}/v12-video-light.png')
    pop.emulate_media(color_scheme='dark'); pop.screenshot(path=f'{OUT}/v12-video-dark.png'); pop.emulate_media(color_scheme='light')
    pop.click('#cast'); pop.wait_for_function("() => document.getElementById('message').textContent.length > 0", timeout=15000)
    res['cast'] = q("() => document.getElementById('message').textContent")
    res['local_paused'] = yt.evaluate("() => (document.querySelector('video.html5-main-video') || document.querySelector('video')).paused")

    # add links -> play as playlist
    pop.click('#tab-list'); pop.fill('#links', PASTE)
    res['list_count'] = q("() => [document.getElementById('links-count').textContent, document.getElementById('cast-list').textContent, document.getElementById('add-list').hidden]")
    pop.click('#cast-list'); pop.wait_for_selector('#panel-queue:not([hidden])', timeout=30000); pop.wait_for_timeout(2500)
    res['queue_after_play'] = {'ids': ids(pop), 'msg': q("() => document.getElementById('message').textContent"),
        'current': q("() => document.querySelector('#queue li.current')?.dataset.id"), 'titles': q("() => [...document.querySelectorAll('#queue .t')].map(t => t.textContent.slice(0, 25))"),
        'tab': q("() => document.getElementById('tab-queue').textContent.trim()"), 'draft_cleared': q("() => document.getElementById('links').value === ''"), 'page_height': q("() => document.documentElement.scrollHeight")}
    pop.wait_for_timeout(1500)
    pop.screenshot(path=f'{OUT}/v12-queue-light.png')
    pop.emulate_media(color_scheme='dark'); pop.screenshot(path=f'{OUT}/v12-queue-dark.png'); pop.emulate_media(color_scheme='light')

    # drag item 4 above item 1, remove the last, undo, redo, apply
    rows = pop.locator('#queue li')
    rows.nth(3).drag_to(rows.nth(0), target_position={'x': 100, 'y': 4})
    res['after_drag'] = {'ids': ids(pop), 'pending': q("() => !document.getElementById('pending').hidden")}
    pop.locator('#queue li').nth(4).locator('.remove').click()
    res['after_remove'] = {'ids': ids(pop), 'pendingText': q("() => document.getElementById('pending').textContent.replace(/\\s+/g, ' ').trim()")}
    pop.screenshot(path=f'{OUT}/v12-pending-light.png')
    pop.click('#undo')
    res['after_undo'] = {'ids': ids(pop), 'pending': q("() => !document.getElementById('pending').hidden")}
    pop.locator('#queue li').nth(0).focus(); pop.keyboard.press('Alt+ArrowDown')
    res['after_alt_down'] = ids(pop)
    pop.click('#apply'); pop.wait_for_function("() => document.getElementById('pending').hidden", timeout=20000)
    res['after_apply'] = {'ids': ids(pop), 'msg': q("() => document.getElementById('message').textContent")}
    res['saved_order'] = [i['id'] for i in json.load(open(QFILE))['items']]

    # play from a row, controls, scrubber
    pop.locator('#queue li').nth(2).click(); pop.wait_for_timeout(800)
    res['play_row_msg'] = q("() => document.getElementById('message').textContent")
    pop.evaluate("() => { const s = document.getElementById('seek'); s.value = 600; s.dispatchEvent(new Event('input')); s.dispatchEvent(new Event('change')); }")
    pop.wait_for_timeout(800)
    for b in ['#back10', '#fwd10', '#next', '#volume_up', '#mute']:
        pop.click(b); pop.wait_for_timeout(500)
    pop.click('#tv_off'); pop.wait_for_timeout(300)
    res['tv_off_first_click'] = q("() => document.getElementById('message').textContent")

    # add one new video to Up next
    pop.click('#tab-list'); pop.fill('#links', 'https://youtu.be/mN0zPOpADL4 and https://youtu.be/aqz-KE-bpKQ')
    res['add_button'] = q("() => [document.getElementById('add-list').textContent, document.getElementById('add-list').hidden]")
    pop.click('#add-list'); pop.wait_for_selector('#panel-queue:not([hidden])', timeout=30000); pop.wait_for_timeout(500)
    res['after_add'] = {'ids': ids(pop), 'msg': q("() => document.getElementById('message').textContent")}

    # clear needs two clicks
    pop.click('#clear-queue'); pop.wait_for_timeout(200)
    res['clear_first'] = [len(ids(pop)), q("() => document.getElementById('clear-queue').textContent")]
    pop.click('#clear-queue'); pop.wait_for_timeout(800)
    res['clear_second'] = [len(ids(pop)), q("() => document.getElementById('queue-empty').hidden")]
    ctx.close()
finally:
  bridge.terminate(); bridge.wait(5)
print(json.dumps(res, indent=1, ensure_ascii=False))
print('--- bridge log'); print(open(f'{OUT}/bridge-v12.log').read())
