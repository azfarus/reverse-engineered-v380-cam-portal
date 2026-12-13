// Theme switch: overrides the device setting, persists across reloads, Auto returns to it.
const { chromium } = require('playwright-core');
(async () => {
  const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', headless: true });
  const p = await b.newPage({ viewport: { width: 1280, height: 800 }, colorScheme: 'dark' });
  const errs = []; p.on('pageerror', e => errs.push(e.message));
  const st = () => p.evaluate(() => ({ attr: document.documentElement.dataset.theme || 'none',
    bg: getComputedStyle(document.body).backgroundColor,
    on: document.querySelector('#theme button.on')?.dataset.t,
    meta: document.querySelector('meta[name=theme-color]').content }));
  await p.goto(process.argv[2], { waitUntil: 'domcontentloaded' }); await p.waitForTimeout(2500);
  console.log('device dark, auto :', JSON.stringify(await st()));
  await p.click('#theme button[data-t=light]'); await p.waitForTimeout(300);
  console.log('picked light      :', JSON.stringify(await st()));
  await p.reload({ waitUntil: 'domcontentloaded' }); await p.waitForTimeout(2500);
  console.log('after reload      :', JSON.stringify(await st()));
  await p.click('#theme button[data-t=auto]'); await p.waitForTimeout(300);
  console.log('back to auto      :', JSON.stringify(await st()));
  await p.emulateMedia({ colorScheme: 'light' }); await p.waitForTimeout(300);
  console.log('device turns light:', JSON.stringify(await st()));
  await p.click('#theme button[data-t=dark]'); await p.waitForTimeout(300);
  console.log('picked dark       :', JSON.stringify(await st()));
  await p.click('#theme button[data-t=auto]');
  console.log('errors', JSON.stringify(errs));
  await b.close();
})();
