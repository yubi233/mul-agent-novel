const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_CORE || '/Users/yubi/.npm/_npx/af752b90495482d7/node_modules/playwright-core');

(async () => {
  fs.mkdirSync(path.join(__dirname, '..', 'qa'), { recursive: true });
  const browser = await chromium.launch({ headless: true, executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1512, height: 1000 }, deviceScaleFactor: 1 });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', msg => { if (msg.type() === 'error' && !msg.text().includes('favicon')) errors.push(msg.text()); });
    await page.goto('http://127.0.0.1:8765', { waitUntil: 'networkidle' });
    await page.locator('#newRunButton').click();
    await page.waitForFunction(() => document.querySelector('#projectJson').value.includes('actors'));
    await page.locator('#newRunName').fill('串行演示 · 可视化验收');
    await page.locator('#createRunButton').click();
    await page.waitForFunction(() => !document.querySelector('#newRunDialog').open);
    await page.locator('#stepButton').click();
    await page.waitForFunction(() => document.querySelector('#taskSummary').textContent.includes('1') && !document.querySelector('#stepButton').disabled, { timeout: 15000 });
    await page.locator('#startButton').click();
    await page.waitForFunction(() => document.querySelector('#draftContent').textContent.includes('那就在巷口说'), { timeout: 30000 });
    await page.waitForFunction(() => document.querySelector('#runStatus').textContent.includes('完成') || document.querySelector('#runStatus').textContent.includes('结束'), { timeout: 20000 });
    await page.screenshot({ path: path.join(__dirname, '..', 'qa', 'desktop.png'), fullPage: true });
    await page.locator('#activityTab').click();
    assert((await page.locator('#activityContent').innerText()).length > 30);
    await page.locator('#reviewTab').click();
    assert((await page.locator('#reviewContent').innerText()).includes('演示'));
    const exportUrl = await page.locator('#exportJson').getAttribute('href');
    const response = await page.request.get(new URL(exportUrl, page.url()).href);
    assert.equal(response.status(), 200);
    const run = await response.json();
    assert.equal(run.status, 'completed');
    assert.equal(run.tasks.length, 13);
    for (const t of run.tasks.filter(t => t.agent_id === 'zhu')) {
      const serialized = JSON.stringify(t.input);
      assert(!serialized.includes('穿越经历'));
      assert(!serialized.includes('不能解释自己的私密识别来源'));
    }
    assert(run.tasks.filter(t=>t.kind==='actor').every(t=>t.decision.verdict==='accept'));
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#draftTab').click();
    await page.screenshot({ path: path.join(__dirname, '..', 'qa', 'mobile.png'), fullPage: true });
    const overflow = await page.evaluate(() => ({ viewport: window.innerWidth, width: document.documentElement.scrollWidth }));
    assert(overflow.width <= overflow.viewport + 1, JSON.stringify(overflow));
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ result:'PASS',run_id:run.id,tasks:run.tasks.length,events:run.events.length,console_errors:errors,desktop:'qa/desktop.png',mobile:'qa/mobile.png',overflow },null,2));
  } finally {
    await browser.close();
  }
})().catch(error=>{ console.error(error); process.exit(1); });
