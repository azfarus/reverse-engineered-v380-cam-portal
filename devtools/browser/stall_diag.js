// Play the notification with the given id and report where recorded playback gets stuck.
const { chromium } = require('playwright-core');
(async () => {
  const [url, id] = [process.argv[2], process.argv[3]];
  const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: true,
    args: ['--autoplay-policy=no-user-gesture-required'] });
  const p = await b.newPage({ viewport: { width: 1400, height: 900 } });
  const errs = []; p.on('console', m => { if (/error|stall|gap/i.test(m.text())) errs.push(m.text().slice(0, 160)); });
  await p.goto(url, { waitUntil: 'domcontentloaded' }); await p.waitForTimeout(5000);
  await p.evaluate(() => { window.__hlsErr = []; window.__ev = []; const v = document.querySelector('video'); ['error','pause','ended','waiting','stalled','emptied','durationchange'].forEach(n => v.addEventListener(n, () => window.__ev.push(n + '@' + v.currentTime.toFixed(2) + ' d' + v.duration.toFixed(1)))); });
  await p.click(`.nitem[data-id="${id}"] .nmeta`);
  await p.waitForTimeout(1500);
  await p.evaluate(() => player.hls && player.hls.on(Hls.Events.ERROR, (e, d) => window.__hlsErr.push(d.details + (d.fatal ? ' fatal' : '') + (d.frag ? ' sn' + d.frag.sn : ''))));
  for (let i = 0; i < 8; i++) {
    await p.waitForTimeout(3000);
    const s = await p.evaluate(() => {
      const v = document.querySelector('video'), r = [];
      for (let k = 0; k < v.buffered.length; k++) r.push(v.buffered.start(k).toFixed(1) + '-' + v.buffered.end(k).toFixed(1));
      const fr = player.hls?.levels?.[0]?.details?.fragments || [];
      const cur = fr.find(f => v.currentTime >= f.start && v.currentTime < f.start + f.duration);
      return { t: v.currentTime.toFixed(2), rs: v.readyState, paused: v.paused, buf: r.join(' '), when: document.querySelector('#when').textContent,
        frag: cur ? cur.sn + ' ' + cur.start.toFixed(1) + '+' + cur.duration.toFixed(1) + ' ' + cur.relurl : null, errs: window.__hlsErr.slice(-4), ev: window.__ev.slice(-5), dur: v.duration.toFixed(1), ended: v.ended, vodEnd: player.vodEnd, mode: player.mode, verr: v.error ? (v.error.code + ' ' + v.error.message) : null };
    });
    console.log(JSON.stringify(s));
  }
  console.log('console', JSON.stringify(errs.slice(-5)));
  await b.close();
})();
