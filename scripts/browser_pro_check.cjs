const assert = require('node:assert/strict');
const fs = require('node:fs');
const puppeteer = require('../.cache/browser/node_modules/puppeteer-core');

(async () => {
  const browser = await puppeteer.launch({executablePath: 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe', headless: true});
  const checks = [];
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.setViewport({width: 1280, height: 900});
    await page.goto('http://127.0.0.1:8765', {waitUntil: 'networkidle0'});
    assert.equal(await page.$eval('#cloud-hint', el => el.textContent), 'Публичная ссылка Dropbox на файл');
    assert.equal(await page.$eval('#cloud-add', el => el.textContent), 'Добавить из облака');
    checks.push('Cloud form and Dropbox hint render');
    if (process.env.DROPBOX_TEST_URL) {
      await page.type('#cloud-url', process.env.DROPBOX_TEST_URL);
      await page.click('#cloud-add');
      await page.waitForFunction(() => document.getElementById('notice').textContent.includes('Эта запись уже обработана'));
      assert.equal(await page.$eval('#notice button', el => el.textContent), 'Открыть результат');
      await page.click('#notice button');
      await page.waitForFunction(() => [...document.querySelectorAll('.meeting[open] .filename')].some(el => el.textContent === 'planning.mp4'));
      checks.push('Real Dropbox link opens cached result through UI');
    }
    await page.screenshot({path: 'reports/pro-desktop.png', fullPage: true});
    await page.setViewport({width: 375, height: 812});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({path: 'reports/pro-mobile.png', fullPage: true});
    checks.push('Cloud controls fit 375px viewport');

    assert.equal(await page.$('#login-panel'), null);
    checks.push('Application opens without login');
    assert.deepEqual(errors, []);
    fs.writeFileSync('reports/browser-pro-check.json', JSON.stringify({checks, errors}, null, 2));
    console.log(JSON.stringify({passed: checks.length, checks}, null, 2));
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
