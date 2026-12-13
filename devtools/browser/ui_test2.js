const { chromium } = require('playwright-core');
(async () => {
  const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required'] });
  const p = await b.newPage({ viewport: { width: 1600, height: 1000 } });
  const errs = []; p.on('pageerror', e => errs.push(e.message)); p.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  await p.goto(process.argv[2], { waitUntil: 'domcontentloaded' });
  await p.waitForTimeout(5000);
  // filters
  await p.click('#filters [data-f="human"]'); await p.waitForTimeout(2000);
  const hum = await p.$$eval('.nitem .badges', els => els.map(e => e.textContent.includes('PERSON')));
  console.log('person filter: items', hum.length, 'all person', hum.every(Boolean));
  await p.click('#filters [data-f=""]'); await p.waitForTimeout(2000);
  // night event playback -> wall clock must match event start - 4 s
  const id = await p.evaluate(async () => {
    const r = await fetch('/api/cameras/33c116478d92/notifications?limit=200&before_id=3500').then(r => r.json());
    const n = r.find(x => new Date(x.start_ts * 1000).getHours() === 2);
    return n && [n.id, n.start_ts];
  });
  console.log('night event', id);
  await p.evaluate(ts => playEvent({ start_ts: ts }), id[1]);
  await p.waitForTimeout(9000);
  const w = await p.evaluate(() => [player.wall(), document.querySelector('#when').textContent, document.querySelector('video').readyState]);
  console.log('playhead wall - event start =', (w[0] - id[1]).toFixed(1), 's;', w[1], 'rs', w[2]);
  // false alarm feedback on first item
  const first = await p.$('.nitem');
  const fid = await first.evaluate(e => e.dataset.id);
  await (await first.$('[data-fb="false"]')).click(); await p.waitForTimeout(1500);
  const fb = await p.evaluate(async id => (await fetch('/api/cameras/33c116478d92/notifications?limit=1&before_id=' + (+id + 1)).then(r => r.json()))[0].feedback, fid);
  console.log('feedback stored for', fid, '=', fb);
  await (await (await p.$(`.nitem[data-id="${fid}"]`)).$('[data-fb="false"]')).click(); await p.waitForTimeout(1500);
  const fb2 = await p.evaluate(async id => (await fetch('/api/cameras/33c116478d92/notifications?limit=1&before_id=' + (+id + 1)).then(r => r.json()))[0].feedback, fid);
  console.log('after toggle back =', fb2);
  await p.screenshot({ path: 'shot2.png' });
  console.log('errors', errs);
  await b.close();
})();
