const { chromium } = require('playwright-core');
(async () => {
  const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required'] });
  const p = await b.newPage();
  await p.goto(process.argv[2]); await p.waitForTimeout(4000);
  for (const ts of [1796763074.14, 1796797200, 1796805000]) {   // 02:51 night, 12:00 day, 14:10 day
    const r = await p.evaluate(ts => new Promise(res => {
      playEvent({ start_ts: ts });
      const v = document.querySelector('video');
      const h = () => { v.removeEventListener('playing', h); setTimeout(() => res([player.wall(), v.currentTime]), 300); };
      v.addEventListener('playing', h);
      setTimeout(() => res(null), 15000);
    }), ts);
    console.log(new Date(ts * 1000).toISOString(), 'target', ts - 4, 'got', r && r[0].toFixed(2), 'err', r && (r[0] - (ts - 4)).toFixed(2), 's');
  }
  await b.close();
})();
