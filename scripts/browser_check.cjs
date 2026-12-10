/* Optional development check: npm install --prefix .cache/browser puppeteer-core */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const puppeteer = require('../.cache/browser/node_modules/puppeteer-core');

(async () => {
  const browser = await puppeteer.launch({
    executablePath: process.env.CHROME_PATH || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    headless: true,
    userDataDir: path.resolve('.cache/browser-profile'),
  });
  const checks = [];
  const errors = [];
  try {
    const page = await browser.newPage();
    page.on('pageerror', (error) => errors.push(error.message));
    await page.setViewport({width: 1440, height: 1000});
    await page.goto('http://127.0.0.1:8765', {waitUntil: 'networkidle0'});
    await page.waitForSelector('.meeting');
    await page.waitForFunction(() => !document.getElementById('choose').disabled);
    assert.equal(await page.title(), 'AI-анализатор видеовстреч');
    assert.equal(await page.$eval('#choose', el => el.disabled), false);
    checks.push('Page loads with existing server history');

    const openMeeting = async (filename) => {
      await page.evaluate((name) => {
        const row = [...document.querySelectorAll('.meeting')].find(el => el.querySelector('.filename').textContent === name);
        if (!row) throw new Error('Meeting not found: ' + name);
        row.open = true;
      }, filename);
    };
    await openMeeting('planning.mp4');
    await page.waitForFunction(() => document.body.textContent.includes('Подготовить список открытых вопросов'));
    const text = await page.$eval('#meetings', el => el.textContent);
    assert(text.includes('Анна') && text.includes('до пятницы, до 18 часов'));
    assert(text.includes('Исполнитель: Не указан. Срок: Не указан.'));
    await page.evaluate(() => {
      const transcript = document.querySelector('.transcript-toggle');
      transcript.open = true;
      const evidence = document.querySelector('.evidence');
      evidence.open = true;
    });
    assert((await page.$eval('.transcript-toggle p', el => el.textContent)).includes('Борис, привет'));
    checks.push('Summary, evidence, unassigned task and full transcript render');
    await page.screenshot({path: 'reports/ui-desktop.png', fullPage: true});

    await page.reload({waitUntil: 'networkidle0'});
    await page.waitForSelector('.meeting');
    await openMeeting('smalltalk.webm');
    await page.waitForFunction(() => document.body.textContent.includes('Решения не прозвучали'));
    const smalltalk = await page.$eval('#meetings', el => el.textContent);
    for (const phrase of ['Решения не прозвучали', 'Задачи не прозвучали', 'Открытые вопросы не прозвучали']) assert(smalltalk.includes(phrase));
    checks.push('Refresh restores results and absent-block messages');

    await page.setViewport({width: 375, height: 812});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({path: 'reports/ui-mobile.png', fullPage: true});
    checks.push('375px layout has no horizontal overflow');

    // Test a real UI upload error. No OpenAI calls are made for invalid media.
    const invalid = path.resolve('reports/invalid.mp4');
    fs.writeFileSync(invalid, 'not a video');
    await (await page.$('#file')).uploadFile(invalid);
    await page.waitForFunction(() => [...document.querySelectorAll('.meeting .filename')].some(el => el.textContent === 'invalid.mp4'), {timeout: 20000});
    await openMeeting('invalid.mp4');
    await page.waitForFunction(() => document.body.textContent.includes('Формат файла не поддерживается'), {timeout: 20000});
    await page.waitForFunction(() => !document.getElementById('choose').disabled, {timeout: 10000});
    assert.equal(await page.$eval('#choose', el => el.disabled), false);
    checks.push('File picker auto-starts upload, error is readable, retry becomes available');
    assert.deepEqual(errors, []);
    checks.push('No JavaScript page errors');
    fs.writeFileSync('reports/browser-check.json', JSON.stringify({checks, errors}, null, 2));
    console.log(JSON.stringify({passed: checks.length, checks}, null, 2));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
