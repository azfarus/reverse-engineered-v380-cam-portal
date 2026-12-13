// Screenshots of the page for visual review (read-only: clicks nothing that changes state).
const { chromium } = require('playwright-core');
(async () => {
  const url = process.argv[2], tag = process.argv[3] || 'new', scheme = process.argv[4] || 'light';
  const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: true,
    args: ['--autoplay-policy=no-user-gesture-required'] });
  const errs = [];
  const shot = async (vp, name, fn) => {
    const p = await b.newPage({ viewport: vp, deviceScaleFactor: 1, colorScheme: scheme });
    p.on('pageerror', e => errs.push(name + ' pageerror: ' + e.message));
    p.on('console', m => { if (m.type() === 'error') errs.push(name + ' console: ' + m.text()); });
    await p.goto(url, { waitUntil: 'domcontentloaded' });
    await p.waitForTimeout(7000);
    if (fn) await fn(p);
    await p.screenshot({ path: `${tag}_${name}.png` });
    if (name === 'desktop') {
      const f = await p.evaluate(() => [...document.fonts].map(x => x.family + ':' + x.status).join(' '));
      console.log('fonts', f);
    }
    await p.close();
  };
  await shot({ width: 1600, height: 1000 }, 'desktop');
  await shot({ width: 1600, height: 1000 }, 'controls', async p => {
    await p.click('#ctl summary'); await p.waitForTimeout(400);
    await p.evaluate(() => window.scrollTo(0, 400)); await p.waitForTimeout(300);
  });
  await shot({ width: 1600, height: 1000 }, 'dialog', async p => {
    await p.evaluate(() => document.querySelector('#clipDlg').showModal()); await p.waitForTimeout(300);
  });
  await shot({ width: 390, height: 844 }, 'mobile');
  console.log('errors', JSON.stringify(errs));
  await b.close();
})();
