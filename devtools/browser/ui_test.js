const { chromium } = require('playwright-core');
(async () => {
  const url = process.argv[2], kbps = +(process.argv[3] || 0), lat = +(process.argv[4] || 0);
  const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: true,
    args: ['--autoplay-policy=no-user-gesture-required'] });
  const p = await b.newPage({ viewport: { width: 1600, height: 1000 } });
  const errs = [];
  p.on('pageerror', e => errs.push('pageerror: ' + e.message));
  p.on('console', m => { if (m.type() === 'error') errs.push('console: ' + m.text()); });
  p.on('response', r => { if (r.status() >= 400) errs.push('http ' + r.status() + ' ' + r.url()); });
  if (kbps) {
    const cdp = await p.context().newCDPSession(p);
    await cdp.send('Network.enable');
    await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: lat,
      downloadThroughput: kbps * 125, uploadThroughput: 25000 });
  }
  await p.goto(url, { waitUntil: 'domcontentloaded' });
  await p.waitForTimeout(6000);
  await p.screenshot({ path: 'shot_live.png' });
  // notifications infinite scroll
  const counts = [];
  for (let i = 0; i < 6; i++) {
    counts.push(await p.$$eval('.nitem', x => x.length));
    await p.$eval('#nlist', el => el.scrollTop = el.scrollHeight);
    await p.waitForTimeout(1200);
  }
  counts.push(await p.$$eval('.nitem', x => x.length));
  console.log('notif counts while scrolling:', counts.join(' '));
  await p.$eval('#nlist', el => el.scrollTop = 0);
  // click the 3rd notification -> recorded playback of that event
  const items = await p.$$('.nitem .nmeta');
  const target = await p.$eval('.nitem:nth-of-type(3)', e => e.dataset.id).catch(() => null);
  await items[2].click();
  const t0 = Date.now();
  let st;
  for (let i = 0; i < 25; i++) {
    await p.waitForTimeout(1000);
    st = await p.evaluate(() => ({ mode: document.querySelector('#modetext').textContent,
      t: document.querySelector('video').currentTime, when: document.querySelector('#when').textContent,
      rs: document.querySelector('video').readyState, cur: document.querySelector('.nitem.cur')?.dataset.id }));
    if (st.rs >= 3 && i > 6) break;
  }
  console.log('after event click:', JSON.stringify(st), 'secs', ((Date.now() - t0) / 1000).toFixed(1));
  await p.screenshot({ path: 'shot_vod.png' });
  // play 30 s and count stalls
  let last = -1, stalls = 0;
  for (let i = 0; i < 30; i++) {
    await p.waitForTimeout(1000);
    const t = await p.evaluate(() => document.querySelector('video').currentTime);
    if (t === last) stalls++; last = t;
  }
  console.log('vod 30s stalls:', stalls, 'pos', last.toFixed(1));
  // click timeline 40% from the left -> seek
  const box = await (await p.$('#tl')).boundingBox();
  await p.mouse.click(box.x + box.width * 0.4, box.y + box.height * 0.75);
  await p.waitForTimeout(8000);
  st = await p.evaluate(() => ({ mode: document.querySelector('#modetext').textContent,
    when: document.querySelector('#when').textContent, rs: document.querySelector('video').readyState }));
  console.log('after timeline click:', JSON.stringify(st));
  await p.click('#btnLive');
  await p.waitForTimeout(5000);
  st = await p.evaluate(() => ({ mode: document.querySelector('#modetext').textContent,
    when: document.querySelector('#when').textContent, rs: document.querySelector('video').readyState }));
  console.log('after Live:', JSON.stringify(st));
  console.log('errors:', errs.slice(0, 8));
  await b.close();
})();
