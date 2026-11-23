// Full-page screenshot of a report once the splat viewer has loaded: node screenshot.js <report.html> <out.png>
// Needs Node + playwright (npm i playwright; npx playwright install chromium).
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
(async () => {
  const browser = await chromium.launch({ args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.goto('file://' + process.argv[2]);
  await page.waitForFunction(() => { const el = document.querySelector('.canvas'); return el && el.dataset.loaded === '1' && Number(el.dataset.frames || 0) > 20; }, null, { timeout: 90000 });
  await page.waitForTimeout(1500);
  const h = await page.evaluate(() => document.body.scrollHeight);
  await page.setViewportSize({ width: 1400, height: h });
  await page.waitForTimeout(1500);
  await page.screenshot({ path: process.argv[3], fullPage: true });
  console.log('height', h, 'errors', JSON.stringify(errors.slice(0, 5)));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
