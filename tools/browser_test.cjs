const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const nodeModules = process.env.LISTEN_USER_NODE_MODULES;
const bundledPlaywright = path.resolve(path.dirname(process.execPath), '../node_modules/playwright');
const {chromium} = require(nodeModules ? path.join(nodeModules, 'playwright') :
  fs.existsSync(bundledPlaywright) ? bundledPlaywright : 'playwright');
const baseUrl = process.env.LISTEN_USER_TEST_URL || 'http://127.0.0.1:5051';
const artifacts = path.resolve(process.env.LISTEN_USER_TEST_ARTIFACTS || path.join(root, 'build', 'browser-qa'));
const reviewNote = '浏览器验收：已回查原文，并人工修改影响程度。';
const priorityNote = '演示判断：核心观看任务受阻，实际排序仍需进一步验证。';

async function run() {
  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1080}, deviceScaleFactor: 1});
    const page = await context.newPage();
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const response = await page.goto(baseUrl);
    assert.equal(response.headers()['x-listen-user-preview'], '1', '验收仅可运行在 tools/serve_preview.py 启动的实例。');
    const config = await (await page.request.get(new URL('/api/config', baseUrl).href)).json();
    await page.waitForFunction(expected =>
      document.querySelector('#analysis-mode [value=llm]').textContent.includes(expected),
    config.configured ? '已配置' : '未配置');
    assert.match(await page.locator('#analysis-mode [value=llm]').textContent(), /DeepSeek/);
    fs.mkdirSync(artifacts, {recursive: true});

    await page.screenshot({path: path.join(artifacts, '01-工作台首页.png'), fullPage: true});
    await page.locator('#file').setInputFiles(path.join(root, 'sample_data', 'demo_comments.csv'));
    await page.locator('#provenance').selectOption('synthetic');
    await page.locator('#import-button').click();
    await page.locator('#analysis-section').waitFor({state: 'visible'});
    assert.equal(await page.locator('#accounting').textContent(), '导入 39 = 有效 36 + 空白 1 + 重复 2 + 无效 0');
    await page.locator('#analysis-mode').selectOption('rule');
    await page.locator('#analyze').click();
    await page.waitForFunction(() => document.querySelector('#progress-text').textContent.includes('完成 36/36'));
    const firstIssue = page.locator('#issues .issue').first();
    const topic = await firstIssue.locator('h3').textContent();
    await firstIssue.scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(artifacts, '02-问题看板.png')});

    await firstIssue.locator('.evidence-btn').click();
    assert.equal(await page.locator('#topic-filter').inputValue(), topic);
    assert.equal(await page.locator('#sentiment-filter').inputValue(), '负面');
    const firstFeedback = page.locator('#comments .feedback').first();
    const original = await firstFeedback.locator('.feedback-content').textContent();
    const reviewButton = firstFeedback.locator('.review-btn');
    const reviewedId = await reviewButton.getAttribute('data-id');
    await reviewButton.click();
    assert.equal(await page.locator('#review-content').textContent(), original);
    assert(original.includes(await page.locator('#review-evidence').inputValue()));
    const severity = (await page.locator('#review-severity').inputValue()) === '1' ? '2' : '1';
    await page.locator('#review-severity').selectOption(severity);
    await page.locator('#review-note').fill(reviewNote);
    await page.screenshot({path: path.join(artifacts, '03-原文核实.png')});
    await page.locator('#review-form button[type=submit]').click();
    await page.locator('#notice').filter({hasText:'核实结果已保存，统计和导出已更新。'}).waitFor();
    await page.locator('#tab-issues').click();

    const issue = page.locator('#issues .issue').filter({has: page.getByRole('heading', {name: topic, exact: true})});
    await issue.locator('.priority-btn').click();
    await page.locator('#priority-value').selectOption('P0');
    await page.locator('#priority-note').fill(priorityNote);
    await page.locator('#priority-form button[type=submit]').click();
    await issue.getByText('已人工确认排序').waitFor();
    const [download] = await Promise.all([page.waitForEvent('download'), page.locator('#export-report').click()]);
    const reportPath = path.join(artifacts, '模拟数据分析简报.html');
    await download.saveAs(reportPath);
    const report = fs.readFileSync(reportPath, 'utf8');
    assert(report.includes('模拟数据'));
    assert(report.includes(priorityNote));
    const batchId = await page.locator('#batch-select').inputValue();
    const batchExport = new URL('/api/batches/' + batchId + '/export/', baseUrl);
    const data = await (await page.request.get(new URL('json', batchExport).href)).json();
    const reviewed = data.comments.find(comment => comment.id === reviewedId);
    assert.equal(data.comments.length, 36);
    assert.equal(reviewed.severity, Number(severity));
    assert.equal(reviewed.reviewer_note, reviewNote);
    assert.equal(data.calls.length, 0);
    const csv = await page.request.get(new URL('csv', batchExport).href);
    assert(csv.ok());
    assert((await csv.text()).includes(reviewNote));
    fs.writeFileSync(path.join(artifacts, 'browser-export.json'), JSON.stringify(data, null, 2));

    await page.reload();
    await page.waitForFunction(() => document.querySelector('#progress-text').textContent.includes('完成 36/36'));
    assert.equal(await page.locator('#batch-select').inputValue(), batchId);
    await issue.getByText('已人工确认排序').waitFor();
    await issue.getByText(priorityNote).waitFor();
    await page.setViewportSize({width: 390, height: 844});
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({path: path.join(artifacts, '04-手机布局.png'), fullPage: true});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth), false, '手机页面不应横向溢出');
    assert.deepEqual(pageErrors, []);
    const checks = ['CSV 模拟导入39=36+2+1', '完成规则分析36条', '原文回查与人工修改', '优先级人工确认',
      'HTML/CSV/JSON 导出', '刷新后保留状态', '390px 无横向溢出', 'DeepSeek 入口与配置状态', '无前端脚本异常'];
    const result = {browser: 'Microsoft Edge, headless Playwright', checks, passed: true,
      model_configured: config.configured, real_model_tested: false};
    fs.writeFileSync(path.join(artifacts, 'browser-test.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
  } finally {
    await browser.close();
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
