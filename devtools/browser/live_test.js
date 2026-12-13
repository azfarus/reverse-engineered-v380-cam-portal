// Live playback under a throttled network. Usage: node live_test.js URL kbps latency_ms seconds
const { chromium } = require('playwright-core');
(async () => {
  const [url, kbps, lat, secs] = [process.argv[2], +process.argv[3], +process.argv[4], +process.argv[5]];
  const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: true,
    args: ['--autoplay-policy=no-user-gesture-required'] });
  const p = await b.newPage({ viewport: { width: 1400, height: 900 } });
  const cdp = await p.context().newCDPSession(p);
  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: lat,
    downloadThroughput: kbps * 1000 / 8, uploadThroughput: 200 * 1000 / 8 });
  let s404 = 0, reqs = 0;
  p.on('response', r => { if (r.url().includes('/hls/')) { reqs++; if (r.status() >= 400) s404++; } });
  const logs = [];
  p.on('console', m => logs.push(m.text()));
  await p.goto(url, { waitUntil: 'domcontentloaded' });
  await p.waitForTimeout(2500);
  if (!reqs) { await p.click('.cam'); }
  if (process.argv[6]) { await p.selectOption('#liveq', process.argv[6]); }
  const samples = [];
  let last = -1, stalls = 0;
  for (let i = 0; i < secs; i++) {
    await p.waitForTimeout(1000);
    const st = await p.evaluate(() => { const v = document.querySelector('video');
      return { t: v.currentTime, rs: v.readyState, paused: v.paused, err: v.error && v.error.code,
               buffered: v.buffered.length ? v.buffered.end(v.buffered.length - 1) - v.currentTime : 0 }; });
    if (i > 10 && st.t === last) stalls++;
    last = st.t; samples.push(st);
  }
  const s = samples[samples.length - 1];
  const mode = await p.evaluate(() => (document.querySelector('#modetext')||{}).textContent);
  console.log(JSON.stringify({ mode, url, kbps, lat, played: +s.t.toFixed(1), readyState: s.rs, stalledSeconds: stalls,
    hlsRequests: reqs, hlsErrors: s404, err: s.err, buffer: +s.buffered.toFixed(1),
    firstPlayAt: samples.findIndex(x => x.t > 0.5) }));
  await b.close();
})();
