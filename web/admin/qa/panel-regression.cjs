// Regression tests by Codex. Original frontend by Gemini; day/night additions by Codex.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const localRequire = createRequire(path.join(__dirname, '../package.json'));
const ts = localRequire('typescript');
require.extensions['.ts'] = (mod, filename) => mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, filename);
const F = require('../src/mock/fixtures.ts');
const playwrightPath = process.env.PLAYWRIGHT_MODULE || 'playwright';
const { chromium } = require(playwrightPath);
const base = process.env.PANEL_URL || 'http://127.0.0.1:5178';
assert(['127.0.0.1', 'localhost', '[::1]'].includes(new URL(base).hostname), 'QA only runs against a local server');
const output = path.join(__dirname, 'results');
fs.mkdirSync(output, { recursive: true });
const results = [];
let browser;
const tabs = ['workbench', 'tasks', 'conversations', 'devices', 'models', 'knowledge', 'system'];
const clone = x => JSON.parse(JSON.stringify(x));
const monitoringFixture = () => ({ available: true, workerState: 'running', total: 2, hasMore: false, observedAt: new Date().toISOString(), watches: [
  { id: 'qa-watch-active', title: 'QA desktop development', state: 'watching', autoResume: true, expiresAt: new Date(Date.now() + 3600000).toISOString(), connectionUnconfirmed: false, resumeConfirmed: 2, resumeUnconfirmed: 1, noticeUnconfirmed: 1, lastNoticeAt: new Date().toISOString() },
  { id: 'qa-watch-ended', title: 'QA completed work', state: 'completed', autoResume: false, expiresAt: new Date(Date.now() + 3600000).toISOString(), connectionUnconfirmed: false, resumeConfirmed: 0, resumeUnconfirmed: 0, noticeUnconfirmed: 0, lastNoticeAt: null },
] });

async function run(name, fn) {
  if (process.env.QA_FILTER && !new RegExp(process.env.QA_FILTER).test(name)) return;
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(4500);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  try { await fn(page, context); assert.deepEqual(errors, [], 'uncaught browser errors'); results.push({ name, passed: true }); }
  catch (e) { results.push({ name, passed: false, error: e.message }); await page.screenshot({ path: path.join(output, `${name.replace(/[^a-z0-9-]/gi, '-')}-failed.png`), fullPage: true }).catch(() => {}); }
  finally { await context.close(); }
  console.log(JSON.stringify(results.at(-1)));
}

async function liveApi(page, { viewer = false, actionResponse = 'pending', failValidation = false, capabilityFailure = false } = {}) {
  const state = { calls: [], profiles: clone(F.MOCK_PROFILES), providers: clone(F.MOCK_PROVIDERS), tasks: clone(F.MOCK_TASKS), failTasks: false };
  await page.route('**/admin/api/v1/**', async route => {
    const req = route.request(); const url = new URL(req.url()); const p = url.pathname.replace('/admin/api/v1', '');
    const body = req.postDataJSON(); state.calls.push({ method: req.method(), path: p, body, headers: req.headers() });
    const ok = data => route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) });
    if (p === '/bootstrap') { const boot = clone(F.MOCK_BOOTSTRAP); boot.mode = 'live'; boot.role = viewer ? 'viewer' : 'admin'; if (viewer) Object.keys(boot.capabilities).forEach(k => boot.capabilities[k] = false); return ok(boot); }
    if (p === '/overview') return ok(F.MOCK_OVERVIEW);
    if (p === '/tasks' || p.match(/^\/tasks\/[^/]+$/)) {
      if (state.failTasks) return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'TEMPORARY', message: 'QA temporary failure' } }) });
      return ok(p === '/tasks' ? { items: state.tasks } : state.tasks.find(t => t.id === p.split('/')[2]));
    }
    if (p.endsWith('/actions')) { if (actionResponse === 'lost') return route.abort('connectionfailed'); return ok({ id: 'test-op-1', status: actionResponse, actionType: body.action, message: 'TEST awaiting receipt', resourceId: p.split('/')[2], createdAt: new Date().toISOString() }); }
    if (p.startsWith('/operations/')) return ok({ id: 'test-op-1', status: 'unknown', actionType: 'stop', message: 'TEST receipt unknown', createdAt: new Date().toISOString() });
    if (p === '/conversations') return ok({ items: F.MOCK_CONVERSATIONS });
    if (p.startsWith('/conversations/')) return ok({ conversation: F.MOCK_CONVERSATIONS.find(c => c.id === p.split('/')[2]), messages: [] });
    if (p === '/devices') return ok(F.MOCK_DEVICE_STATE);
    if (p === '/providers' && req.method() === 'GET') return ok({ items: state.providers });
    if (p === '/providers' && req.method() === 'POST') { const provider = { ...body, id: 'qa-provider', version: 1 }; delete provider.apiKey; state.providers.push(provider); return ok(provider); }
    if (p.match(/^\/providers\/[^/]+$/) && req.method() === 'PUT') { const provider = { ...state.providers.find(x => x.id === p.split('/')[2]), ...body }; delete provider.apiKey; return ok(provider); }
    if (p === '/providers/discover') return ok({ source: 'remote', models: [{ id: 'qa-fetched-model', name: 'QA Fetched Model', providerId: body.providerId || 'qa-provider', capabilities: ['tools', 'vision'] }], requestId: 'qa-discovery', observedAt: new Date().toISOString() });
    if (p === '/harnesses') return ok({ items: F.MOCK_HARNESSES });
    if (p === '/profiles') return ok({ items: state.profiles });
    if (p === '/model-validations' || p.startsWith('/model-validations/')) return ok({ id: 'qa-validation', status: capabilityFailure ? 'failed' : 'passed', level: 'provider_endpoint', executorStatus: 'not_verified', checks: ['text', 'tools', 'images'].map(capability => ({ capability, status: capabilityFailure && capability === 'tools' ? 'failed' : 'passed', durationMs: 600, message: 'Synthetic validation result' })) });
    if (p.endsWith('/history')) return ok({ items: [{ ...state.profiles[0], version: 1, modelId: 'previous-model' }] });
    if (p.endsWith('/restore')) { state.profiles[0] = { ...state.profiles[0], version: body.expectedVersion + 1, restoredFromVersion: body.historyVersion, modelId: 'previous-model', applicationStatus: 'future_only' }; return ok(state.profiles[0]); }
    if (p.startsWith('/profile-saves/')) return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'SAVE_UNKNOWN', message: 'No saved request in this fixture' } }) });
    if (p === '/profiles/validate') { if (failValidation) return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'UNAVAILABLE', message: 'QA validation unavailable' } }) }); return ok({ compatible: true, warnings: [], fieldErrors: {} }); }
    if (p.startsWith('/profiles/') && req.method() === 'PUT') { const i = state.profiles.findIndex(x => x.id === p.split('/')[2]); state.profiles[i] = { ...state.profiles[i], ...body, version: body.expectedVersion + 1, applicationStatus: 'future_only' }; return ok(state.profiles[i]); }
    if (p === '/behavior/policy') return ok(F.MOCK_BEHAVIOR_POLICY);
    if (p === '/knowledge') return ok({ items: F.MOCK_KNOWLEDGE });
    if (p === '/resources') return ok({kind:'memory',items:[],total:0,offset:0,hasMore:false,scopes:[],summary:{memories:0,blocks:0,files:0,totalBytes:0,chatFailures:0,diskFreeBytes:5000000000,maxFileBytes:104857600,minFreeBytes:1073741824}});
    if (p === '/system') return ok(F.MOCK_SYSTEM_INFO);
    if (p === '/qq/login') return ok({ configured: true, isLogin: true, isOffline: false, accountMatches: true, expectedAccount: 'QA account', observedAt: new Date().toISOString() });
    if (p === '/system/diagnostics') return ok({ items: F.MOCK_SYSTEM_DIAGNOSTICS });
    if (p === '/system/audit-logs') return ok({ items: F.MOCK_AUDIT_LOGS });
    return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'TEST_UNKNOWN_ROUTE', message: p } }) });
  });
  return state;
}

function knowledgeReceipt(request) {
  const body = request.postDataJSON();
  const operation = { POST: 'create', PUT: 'update', DELETE: 'delete' }[request.method()];
  const id = operation === 'create' ? 'qa-saved-knowledge' : new URL(request.url()).pathname.split('/').pop();
  const version = operation === 'create' ? 1 : body.expectedVersion + (operation === 'delete' ? 0 : 1);
  const entry = operation === 'delete' ? null : { ...clone(F.MOCK_KNOWLEDGE[0]), ...body, id, version };
  if (entry) { delete entry.requestId; delete entry.expectedVersion; }
  return { requestId: body.requestId, operation, id, version, deleted: operation === 'delete', entry, currentVersion: entry ? version : null };
}

async function startKnowledgeWrite(page, operation) {
  await page.goto(base + '/?tab=knowledge');
  const entry = F.MOCK_KNOWLEDGE[0];
  if (operation === 'delete') {
    await page.locator('table').getByRole('button', { name: '删除条目 ' + entry.title, exact: true }).click();
    await page.locator('#delete-confirm-input').fill(entry.id);
    await page.getByRole('button', { name: '彻底执行删除', exact: true }).click();
  } else {
    if (operation === 'create') await page.getByRole('button', { name: '新增资料条目', exact: true }).click();
    else await page.locator('table').getByRole('button', { name: '编辑条目 ' + entry.title, exact: true }).click();
    await page.locator('#knowledge-title').fill('Knowledge recovery fixture');
    await page.locator('#knowledge-content').fill('PRIVATE_QA_KNOWLEDGE_BODY');
    await page.getByRole('button', { name: '保存资料版本', exact: true }).click();
  }
}

async function startProfileSaveFlow(page, state, flow) {
  await page.goto(base + '/?tab=models');
  if (flow === 'binding') {
    await page.getByRole('button', { name: '添加服务商' }).click(); const dialog = page.getByRole('dialog');
    await dialog.getByLabel('服务商名称', { exact: true }).fill('Save Recovery Provider');
    await dialog.getByLabel(/API Base URL/).fill('https://recovery.qa.invalid/v1');
    await dialog.locator('input[type=password]').fill('fake-recovery-key');
    await dialog.getByRole('button', { name: '获取可用模型', exact: true }).click();
    await dialog.getByText('QA Fetched Model', { exact: true }).click();
    await dialog.locator('#provider-target-profile').selectOption(state.profiles[0].id);
    await dialog.getByRole('button', { name: '保存服务商', exact: true }).click();
  } else if (flow === 'harness') {
    await page.getByRole('button', { name: 'Harness 注册表', exact: true }).click();
    await page.getByRole('button', { name: '设为默认执行器', exact: true }).nth(1).click();
    await page.getByRole('button', { name: '校验并保存配置', exact: true }).click();
  } else {
    await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: flow === 'restore' ? '历史配置' : '调整配置', exact: true }).first().click();
    await page.getByRole('button', { name: flow === 'restore' ? '恢复 v1' : '验证并保存策略', exact: true }).click();
  }
}

(async () => {
  browser = await chromium.launch({ headless: true });
  await run('conversation-timeline-evidence-mobile-and-themes', async page => {
    const state=await liveApi(page);const conversation={...F.MOCK_CONVERSATIONS[0],historyTruncated:true};
    const common={conversationId:conversation.id,isNotice:false,timestamp:new Date().toISOString(),associatedTaskId:F.MOCK_TASKS[0].id,goalTitle:'核对项目',goalStatus:'running'};
    const messages=[
      {...common,id:'input',messageId:'501',senderId:'alice',senderName:'Alice',isBot:false,content:'补充要求',ingressState:'running',readAt:new Date().toISOString(),executorAcceptedAt:null},
      {...common,id:'insert',messageId:'502',senderId:'alice',senderName:'Alice',isBot:false,content:'先告诉我进展',ingressState:'running',executorAcceptedAt:new Date().toISOString()},
      {...common,id:'answer',senderId:'bot',senderName:'机器人',isBot:true,content:'已经完成第一步，正在检查下一项。',replyKind:'progress',deliveryStatus:'delivered',replyToMessageId:'502',replyToSenderName:'Alice'},
      {...common,id:'uncertain',senderId:'bot',senderName:'机器人',isBot:true,content:'LONG_'+('a'.repeat(320)),replyKind:'final',deliveryStatus:'unknown',replyToMessageId:'501',replyToSenderName:'Alice'},
    ];
    await page.route('**/admin/api/v1/conversations/*',route=>route.fulfill({contentType:'application/json',body:JSON.stringify({conversation,messages})}));
    await page.goto(base+'/?tab=conversations');
    const timeline=page.getByTestId('conversation-timeline');await timeline.getByText('已确认插入',{exact:true}).waitFor();
    assert.equal(await timeline.getByTestId('conversation-message-input').getByText('已确认插入',{exact:true}).count(),0);
    await timeline.getByTestId('conversation-message-input').getByText('已读取',{exact:true}).waitFor();
    await timeline.getByTestId('conversation-message-answer').getByText('QQ 已确认送达',{exact:true}).waitFor();
    await timeline.getByTestId('conversation-message-answer').getByText('工作仍在进行',{exact:true}).waitFor();
    await timeline.getByTestId('conversation-message-uncertain').getByText('送达待核对',{exact:true}).waitFor();
    assert.equal(await timeline.getByTestId('conversation-message-uncertain').getByText('QQ 已确认送达',{exact:true}).count(),0);
    await timeline.getByText('回复 Alice · 原消息 502',{exact:true}).waitFor();
    for (const theme of ['light','dark']) {
      await page.evaluate(t=>document.documentElement.setAttribute('data-theme',t),theme);
      await page.setViewportSize({width:390,height:844});
      await timeline.scrollIntoViewIfNeeded();
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),'no page horizontal overflow');
      assert(await timeline.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'long content stays inside timeline');
      await timeline.getByText('送达待核对',{exact:true}).scrollIntoViewIfNeeded();
      assert(await timeline.evaluate(el=>el.scrollTop>0),'timeline is scrollable on phones');
      await page.screenshot({path:path.join(output,`conversation-timeline-${theme}.png`)});
    }
    assert.equal(state.calls.filter(c=>c.method!=='GET').length,0,'viewing timeline must not send messages or mutate work');
  });
  await run('resource-inventory-scopes-pages-errors-and-mobile-themes', async page => {
    await liveApi(page); let failed = false;
    await page.route('**/admin/api/v1/resources?*', route => {
      if (failed) return route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:{message:'QA resource unavailable'}})});
      const q = new URL(route.request().url()).searchParams; const kind=q.get('kind'), scope=q.get('umo') || 'a', offset=Number(q.get('offset'));
      return route.fulfill({contentType:'application/json',body:JSON.stringify({kind,offset,total:51,hasMore:offset===0,scopes:[{id:'a',title:'私聊 A'},{id:'b',title:'群聊 B'}],
        items:[{id:'item',umo:scope,title:`${kind}-${scope}-${offset}`,content:'可核对的内容',status:kind==='attachments'?'已保存':'可检索',time:new Date().toISOString(),downloadPath:kind==='attachments'?'/admin/api/v1/attachments/item':null}],
        summary:{memories:51,blocks:4,files:1,totalBytes:104857600,chatFailures:2,diskFreeBytes:5000000000,maxFileBytes:104857600,minFreeBytes:1073741824}})});
    });
    await page.goto(base+'/?mode=live&tab=knowledge');
    const panel=page.getByTestId('resource-inspector');
    await panel.getByText('memory-a-0',{exact:true}).waitFor();
    await panel.getByRole('button',{name:'下一页',exact:true}).click();
    await panel.getByText('memory-a-50',{exact:true}).waitFor();
    await panel.getByLabel('资源所属窗口').selectOption('b');
    await panel.getByText('memory-b-0',{exact:true}).waitFor();
    assert.equal(await panel.getByText('memory-a-50',{exact:true}).count(),0);
    await panel.getByRole('tab',{name:'附件管理',exact:true}).click();
    await panel.getByText('attachments-b-0',{exact:true}).waitFor();
    assert.equal(await panel.getByRole('link',{name:'下载原文件'}).getAttribute('href'),'/admin/api/v1/attachments/item');
    await page.setViewportSize({width:390,height:844});
    for(const theme of ['light','dark']) {
      if(await page.locator('html').getAttribute('data-theme')!==theme)await page.getByTestId('theme-toggle').click();
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      await page.screenshot({path:path.join(output,`resources-mobile-${theme}.png`),fullPage:true});
    }
    failed=true;await panel.getByRole('button',{name:'刷新资源',exact:true}).click();
    await panel.getByRole('alert').waitFor();assert.equal(await panel.getByText('attachments-b-0',{exact:true}).count(),0);
    failed=false;await panel.getByRole('button',{name:'刷新资源',exact:true}).click();await panel.getByText('attachments-b-0',{exact:true}).waitFor();
  });
  for (const operation of ['create', 'update', 'delete']) await run(`knowledge-recovery-lost-${operation}`, async page => {
    await liveApi(page); let writes = 0, reads = 0, receipt;
    await page.route(/\/admin\/api\/v1\/knowledge(?:\/[^/?]+)?$/, route => {
      if (route.request().method() === 'GET') return route.fallback();
      writes++; receipt = knowledgeReceipt(route.request()); return route.abort('connectionfailed');
    });
    await page.route('**/admin/api/v1/knowledge-saves/*', route => {
      reads++; assert.equal(new URL(route.request().url()).pathname.split('/').pop(), receipt.requestId);
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(receipt) });
    });
    await startKnowledgeWrite(page, operation);
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(writes, 1); assert.equal(reads, 1);
    assert.equal(await page.getByTestId('knowledge-save-recovery').count(), 0);
    await page.getByText(operation === 'delete' ? '资料删除已确认，版本历史仍然保留' : `资料保存已确认（v${receipt.version}）`, { exact: true }).waitFor();
  });
  await run('knowledge-recovery-refresh-is-read-only-without-body-storage', async page => {
    await liveApi(page); let writes = 0, reads = 0, visible = false, receipt;
    await page.route('**/admin/api/v1/knowledge', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      writes++; receipt = knowledgeReceipt(route.request()); return route.abort();
    });
    await page.route('**/admin/api/v1/knowledge-saves/*', route => {
      reads++;
      return route.fulfill({ status: visible ? 200 : 404, contentType: 'application/json', body: JSON.stringify(visible ? receipt : { error: { code: 'SAVE_UNKNOWN', message: 'Unconfirmed' } }) });
    });
    await startKnowledgeWrite(page, 'create');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByTestId('knowledge-save-recovery').getByText(/资料操作结果尚未确认/).waitFor();
    assert(await page.getByRole('button', { name: '新增资料条目', exact: true }).isDisabled());
    const persisted = await page.evaluate(() => Object.entries(sessionStorage).filter(([key]) => key.startsWith('qq-knowledge-save:')));
    assert.equal(persisted.length, 1); assert(!persisted[0][1].includes('PRIVATE_QA_KNOWLEDGE_BODY'));
    await page.reload();
    await page.getByTestId('knowledge-save-recovery').waitFor();
    await page.getByText(/已显示 3 条/).waitFor();
    assert.equal(writes, 1); assert.equal(reads, 1);
    assert(await page.getByRole('button', { name: '重试原资料操作', exact: true }).isDisabled());
    await page.setViewportSize({ width: 390, height: 740 });
    await page.screenshot({ path: path.join(output, 'knowledge-save-recovery-day.png'), fullPage: true });
    visible = true; receipt.currentVersion = 3;
    await page.getByRole('button', { name: '核对资料操作结果', exact: true }).click();
    await page.getByText('原资料操作已确认；此后记录有变更，请以刷新后的列表为准', { exact: true }).waitFor();
    assert.equal(writes, 1); assert.equal(reads, 2);
    assert.equal(await page.getByTestId('knowledge-save-recovery').count(), 0);
  });
  await run('knowledge-recovery-retry-preserves-id-and-draft', async page => {
    await liveApi(page); const bodies = []; let receipt;
    await page.route('**/admin/api/v1/knowledge', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      bodies.push(route.request().postDataJSON()); receipt = knowledgeReceipt(route.request());
      return bodies.length === 1 ? route.abort() : route.fulfill({ contentType: 'application/json', body: JSON.stringify(receipt) });
    });
    await page.route('**/admin/api/v1/knowledge-saves/*', route => route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'SAVE_UNKNOWN', message: 'Unconfirmed' } }) }));
    await startKnowledgeWrite(page, 'create');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByRole('button', { name: '重试原资料操作', exact: true }).click();
    await page.getByText('资料保存已确认（v1）', { exact: true }).waitFor();
    assert.equal(bodies.length, 2); assert.deepEqual(bodies[0], bodies[1]);
    assert.equal(await page.getByTestId('knowledge-save-recovery').count(), 0);
  });
  await run('knowledge-recovery-validation-rejection-unlocks-draft', async page => {
    await liveApi(page); const bodies = [];
    await page.route('**/admin/api/v1/knowledge', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      bodies.push(route.request().postDataJSON());
      return route.fulfill({ status: bodies.length === 1 ? 422 : 200, contentType: 'application/json', body: JSON.stringify(bodies.length === 1 ? { error: { code: 'INVALID_FIELD', message: 'QA_TITLE_REJECTED' } } : knowledgeReceipt(route.request())) });
    });
    await page.route('**/admin/api/v1/knowledge-saves/*', route => route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'SAVE_UNKNOWN', message: 'Unconfirmed' } }) }));
    await startKnowledgeWrite(page, 'create');
    await page.getByText('QA_TITLE_REJECTED', { exact: true }).waitFor();
    assert.equal(await page.getByTestId('knowledge-save-recovery').count(), 0);
    await page.locator('#knowledge-title').fill('Corrected title');
    await page.getByRole('button', { name: '保存资料版本', exact: true }).click();
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(bodies.length, 2); assert.notEqual(bodies[0].requestId, bodies[1].requestId);
  });
  await run('knowledge-recovery-mismatched-receipt-never-confirms', async page => {
    await liveApi(page); let writes = 0, receipt;
    await page.route('**/admin/api/v1/knowledge', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      writes++; receipt = knowledgeReceipt(route.request()); receipt.requestId = 'different-request'; return route.abort();
    });
    await page.route('**/admin/api/v1/knowledge-saves/*', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify(receipt) }));
    await startKnowledgeWrite(page, 'create');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByTestId('knowledge-save-recovery').getByText(/资料操作结果尚未确认/).waitFor();
    await page.getByRole('button', { name: '重试原资料操作', exact: true }).click();
    await page.getByTestId('knowledge-save-recovery').getByText(/资料操作结果尚未确认/).waitFor();
    assert.equal(writes, 1);
    await page.setViewportSize({ width: 390, height: 740 });
    await page.getByRole('button', { name: '切换到夜间模式', exact: true }).click();
    await page.getByRole('button', { name: '切换到日间模式', exact: true }).waitFor();
    await page.waitForFunction(() => getComputedStyle(document.querySelector('header')).backgroundColor === 'rgb(11, 17, 30)');
    await page.waitForFunction(() => getComputedStyle(document.querySelector('[data-testid="knowledge-container"] [class*="md:hidden"] > div')).backgroundColor === 'rgb(11, 17, 30)');
    await page.screenshot({ path: path.join(output, 'knowledge-save-recovery-night.png'), fullPage: true });
  });
  await run('workspace-knowledge-typing-coalesces-reads', async page => {
    const state = await liveApi(page);
    await page.goto(base + '/?tab=knowledge');
    await page.locator('table tbody tr').first().waitFor();
    const before = state.calls.filter(call => call.path === '/knowledge').length;
    await page.getByLabel('搜索知识库', { exact: true }).pressSequentially('routing', { delay: 25 });
    await page.waitForTimeout(500);
    assert.equal(state.calls.filter(call => call.path === '/knowledge').length - before, 1, 'rapid typing should perform one filtered read');
  });
  await run('workspace-knowledge-live-fields-and-double-delete', async page => {
    await liveApi(page); const [entry] = F.MOCK_KNOWLEDGE; const deletes = [];
    await page.route('**/admin/api/v1/knowledge/*', route => { deletes.push(route); });
    await page.goto(base + '/?tab=knowledge');
    await page.locator('table').getByRole('button', { name: '编辑条目 ' + entry.title, exact: true }).click();
    assert(await page.locator('#knowledge-scope').isDisabled(), 'existing scope must not advertise unsupported moves');
    assert(await page.locator('#knowledge-owner').getAttribute('readonly') !== null);
    assert.equal(await page.locator('#knowledge-conflict-simulate').count(), 0, 'test controls stay in demo');
    await page.keyboard.press('Escape');
    await page.locator('table').getByRole('button', { name: '删除条目 ' + entry.title, exact: true }).click();
    await page.locator('#delete-confirm-input').fill(entry.id);
    await page.getByRole('button', { name: '彻底执行删除', exact: true }).evaluate(button => { button.click(); button.click(); });
    await page.waitForTimeout(100);
    assert.equal(deletes.length, 1);
    assert.equal(deletes[0].request().method(), 'DELETE');
    await page.keyboard.press('Escape'); assert(await page.getByRole('dialog').isVisible());
    await deletes[0].fulfill({ contentType: 'application/json', body: JSON.stringify(knowledgeReceipt(deletes[0].request())) });
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
  });
  await run('workspace-knowledge-counts-and-mobile-themes', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/knowledge', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: F.MOCK_KNOWLEDGE, total: 510, limit: 500, hasMore: true }) }));
    await page.setViewportSize({ width: 390, height: 640 });
    await page.goto(base + '/?tab=knowledge');
    await page.getByText(/已显示 3 条，匹配 510 条/).waitFor();
    await page.getByText(/还有更早的匹配资料未显示/).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.screenshot({ path: path.join(output, 'workspace-knowledge-mobile-day.png'), fullPage: true });
    await page.getByTestId('theme-toggle').click();
    await page.waitForFunction(() => getComputedStyle(document.querySelector('header')).backgroundColor === 'rgb(11, 17, 30)');
    await page.waitForFunction(() => getComputedStyle(document.querySelector('[data-testid="knowledge-container"] [class*="md:hidden"] > div')).backgroundColor === 'rgb(11, 17, 30)');
    await page.screenshot({ path: path.join(output, 'workspace-knowledge-mobile-night.png'), fullPage: true });
  });
  for (const outcome of ['success', 'error']) await run(`workspace-conversation-late-refresh-${outcome}`, async page => {
    await liveApi(page); const [a, b] = F.MOCK_CONVERSATIONS; let aReads = 0, held;
    let ready; const heldReady = new Promise(resolve => { ready = resolve; });
    const payload = conversation => ({ conversation, messages: [{ id: 'qa-' + conversation.id, conversationId: conversation.id, senderId: 'qa', senderName: 'QA', isBot: false, content: 'BODY_' + conversation.id, timestamp: new Date().toISOString() }] });
    await page.route('**/admin/api/v1/conversations/*', route => {
      const id = new URL(route.request().url()).pathname.split('/').pop();
      if (id === a.id && ++aReads === 2) { held = route; ready(); return; }
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(payload(id === a.id ? a : b)) });
    });
    await page.goto(base + '/?tab=conversations');
    await page.getByText('BODY_' + a.id, { exact: true }).waitFor();
    await page.getByRole('button', { name: '刷新会话', exact: true }).click();
    await heldReady;
    await page.getByText(b.title, { exact: true }).click();
    await page.getByText('BODY_' + b.id, { exact: true }).waitFor();
    await held.fulfill(outcome === 'success'
      ? { contentType: 'application/json', body: JSON.stringify(payload(a)) }
      : { status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'STALE', message: 'OLD_CHAT_REFRESH_FAILED' } }) });
    await page.waitForTimeout(100);
    assert.equal(await page.getByText('BODY_' + b.id, { exact: true }).count(), 1);
    assert.equal(await page.getByText('BODY_' + a.id, { exact: true }).count(), 0);
    assert.equal(await page.getByText(/OLD_CHAT_REFRESH_FAILED/).count(), 0);
  });
  await run('workspace-conversation-refresh-failure-keeps-known-data', async page => {
    await liveApi(page); const conversation = F.MOCK_CONVERSATIONS[0]; let fail = false, empty = false;
    await page.route('**/admin/api/v1/conversations', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: empty ? [] : F.MOCK_CONVERSATIONS }) }));
    await page.route('**/admin/api/v1/conversations/*', route => fail
      ? route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'TEMPORARY', message: 'DETAIL_REFRESH_FAILED' } }) })
      : route.fulfill({ contentType: 'application/json', body: JSON.stringify({ conversation, messages: [{ id: 'known-data', conversationId: conversation.id, senderId: 'qa', senderName: 'QA', isBot: false, content: 'KNOWN_CHAT_BODY', timestamp: new Date().toISOString() }] }) }));
    await page.goto(base + '/?tab=conversations');
    await page.getByText('KNOWN_CHAT_BODY', { exact: true }).waitFor(); fail = true;
    await page.getByRole('button', { name: '刷新会话', exact: true }).click();
    await page.getByText(/会话详情刷新失败，当前显示上次读取结果/).waitFor();
    assert.equal(await page.getByText('KNOWN_CHAT_BODY', { exact: true }).count(), 1);
    fail = false;
    await page.getByRole('button', { name: '重试会话详情', exact: true }).click();
    await page.getByText(/会话详情刷新失败/).waitFor({ state: 'hidden' });
    empty = true;
    await page.getByRole('button', { name: '刷新会话', exact: true }).click();
    await page.getByText('请选择左侧会话', { exact: true }).waitFor();
    assert.equal(await page.getByText('KNOWN_CHAT_BODY', { exact: true }).count(), 0);
  });
  for (const olderOutcome of ['success', 'error']) await run(`workspace-knowledge-stale-${olderOutcome}`, async page => {
    await liveApi(page); let olderRoute;
    let captured; const capturedRequest = new Promise(resolve => { captured = resolve; });
    const latest = { ...F.MOCK_KNOWLEDGE[0], id: 'latest-note', title: 'LATEST_NOTE', tags: [] };
    await page.route('**/admin/api/v1/knowledge?**', route => {
      if (new URL(route.request().url()).searchParams.get('query') === 'older') { olderRoute = route; captured(); return; }
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: [latest], total: 1, limit: 500, hasMore: false }) });
    });
    await page.goto(base + '/?tab=knowledge');
    const olderRequest = page.waitForRequest(req => req.url().includes('/knowledge?query=older'));
    await page.getByLabel('搜索知识库', { exact: true }).fill('older');
    await olderRequest;
    await capturedRequest;
    assert(olderRoute, 'old request captured');
    await page.getByLabel('搜索知识库', { exact: true }).fill('latest');
    await page.locator('table tbody tr').filter({ hasText: 'LATEST_NOTE' }).waitFor();
    await olderRoute.fulfill(olderOutcome === 'error'
      ? { status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'STALE', message: 'OLD_QUERY_FAILURE' } }) }
      : { contentType: 'application/json', body: JSON.stringify({ items: [{ ...latest, id: 'old-note', title: 'OLD_NOTE' }] }) });
    await page.waitForTimeout(150);
    assert.equal(await page.locator('table tbody tr').filter({ hasText: 'LATEST_NOTE' }).count(), 1, 'late results must not replace latest filter');
    assert.equal(await page.getByText('OLD_QUERY_FAILURE', { exact: true }).count(), 0);
  });
  await run('workspace-knowledge-filter-prunes-export-selection', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/knowledge?**', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: [F.MOCK_KNOWLEDGE[1]], total: 1, limit: 500, hasMore: false }) }));
    await page.goto(base + '/?tab=knowledge');
    await page.locator('table').getByLabel(`选择条目 ${F.MOCK_KNOWLEDGE[0].title}`, { exact: true }).check();
    await page.getByRole('button', { name: '导出所选 (1)', exact: true }).waitFor();
    await page.getByLabel('搜索知识库', { exact: true }).fill('new-filter');
    await page.locator('table tbody tr').filter({ hasText: F.MOCK_KNOWLEDGE[1].title }).waitFor();
    assert.equal(await page.getByRole('button', { name: /导出所选/ }).count(), 0, 'hidden records cannot produce an empty export');
    await page.locator('table').getByLabel('全选所有条目', { exact: true }).check();
    const downloaded = page.waitForEvent('download');
    await page.getByRole('button', { name: '导出所选 (1)', exact: true }).click();
    const download = await downloaded;
    assert.deepEqual(JSON.parse(fs.readFileSync(await download.path(), 'utf8')).map(note => note.id), [F.MOCK_KNOWLEDGE[1].id]);
  });
  await run('workspace-knowledge-double-submit-is-single-write', async page => {
    await liveApi(page); const requests = [];
    await page.route('**/admin/api/v1/knowledge', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      requests.push(route);
    });
    await page.goto(base + '/?tab=knowledge');
    await page.getByRole('button', { name: '新增资料条目', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.locator('#knowledge-title').fill('Single write');
    await dialog.locator('#knowledge-content').fill('Local simulated fixture');
    await dialog.getByRole('button', { name: '保存资料版本', exact: true }).evaluate(button => { button.click(); button.click(); });
    await page.waitForTimeout(150);
    assert.equal(requests.length, 1, 'double click must produce one write');
    await page.keyboard.press('Escape');
    assert(await dialog.isVisible(), 'in-flight write keeps its own dialog');
    await requests[0].fulfill({ contentType: 'application/json', body: JSON.stringify(knowledgeReceipt(requests[0].request())) });
    await dialog.waitFor({ state: 'hidden' });
  });
  await run('workspace-conversation-switch-failure-does-not-show-other-chat', async page => {
    await liveApi(page); const [a, b] = F.MOCK_CONVERSATIONS; let fail = true;
    await page.route('**/admin/api/v1/conversations/*', route => {
      const id = new URL(route.request().url()).pathname.split('/').pop();
      if (id === b.id && fail) return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'TEMPORARY', message: 'CHAT_B_UNAVAILABLE' } }) });
      const conversation = id === a.id ? a : b;
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ conversation, messages: [{ id: 'test-message-' + id, conversationId: id, senderId: 'synthetic', senderName: 'QA', isBot: false, content: id === a.id ? 'CHAT_A_PRIVATE_BODY' : 'CHAT_B_BODY', timestamp: new Date().toISOString() }] }) });
    });
    await page.goto(base + '/?tab=conversations');
    await page.getByText('CHAT_A_PRIVATE_BODY', { exact: true }).waitFor();
    await page.getByText(b.title, { exact: true }).click();
    await page.getByText('CHAT_B_UNAVAILABLE', { exact: true }).first().waitFor();
    assert.equal(await page.getByText('CHAT_A_PRIVATE_BODY', { exact: true }).count(), 0, 'failed selection must not display previous chat');
    fail = false;
    await page.getByRole('button', { name: '重试会话详情', exact: true }).click();
    await page.getByText('CHAT_B_BODY', { exact: true }).waitFor();
  });
  await run('workspace-conversation-refreshes-new-messages', async page => {
    await liveApi(page); let reads = 0; const conversation = F.MOCK_CONVERSATIONS[0];
    await page.route('**/admin/api/v1/conversations/*', route => {
      reads++;
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ conversation, messages: [{ id: 'synthetic-message', conversationId: conversation.id, senderId: 'qa', senderName: 'QA', isBot: false, content: reads === 1 ? 'ORIGINAL_BODY' : 'NEW_MESSAGE_BODY', timestamp: new Date().toISOString() }] }) });
    });
    await page.goto(base + '/?tab=conversations');
    await page.getByText('ORIGINAL_BODY', { exact: true }).waitFor();
    await page.getByText('NEW_MESSAGE_BODY', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await page.getByText('ORIGINAL_BODY', { exact: true }).count(), 0);
  });
  await run('profile-save-dismiss-only-clears-local-record', async page => {
    const state = await liveApi(page); let writes = 0;
    await page.route('**/admin/api/v1/profiles/*', route => {
      if (route.request().method() !== 'PUT') return route.fallback();
      writes++; return route.abort('connectionfailed');
    });
    await page.setViewportSize({ width: 390, height: 500 });
    await startProfileSaveFlow(page, state, 'profile');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    const recovery = page.getByTestId('profile-save-recovery');
    await recovery.getByText('配置保存结果尚未确认', { exact: true }).waitFor();
    await recovery.scrollIntoViewIfNeeded();
    await recovery.getByRole('button', { name: '核对配置保存' }).click({ trial: true });
    await recovery.getByRole('button', { name: '重试原保存' }).click({ trial: true });
    await page.screenshot({ path: path.join(output, 'profile-save-recovery-mobile-day.png'), fullPage: true });
    await page.getByTestId('theme-toggle').click();
    await page.waitForFunction(() => getComputedStyle(document.querySelector('header')).backgroundColor === 'rgb(11, 17, 30)');
    await page.screenshot({ path: path.join(output, 'profile-save-recovery-mobile-night.png'), fullPage: true });
    await recovery.getByRole('button', { name: '结束本地核对' }).click();
    await recovery.waitFor({ state: 'hidden' });
    assert.equal(writes, 1); assert.equal(state.calls.filter(c => c.path === '/model-validations').length, 1);
    assert.equal(await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith('qq-profile-save:')).length), 0);
  });
  await run('profile-save-retry-rejection-cannot-discard-unknown-original', async page => {
    const state = await liveApi(page); let original, committed = false, writes = 0;
    await page.route('**/admin/api/v1/profiles/*', route => {
      if (route.request().method() !== 'PUT') return route.fallback();
      writes++; original ||= route.request().postDataJSON();
      return writes === 1 ? route.abort('connectionfailed') : route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ error: { code: 'CSRF_REJECTED', message: 'Retry rejected; original still pending' } }) });
    });
    await page.route('**/admin/api/v1/profile-saves/*', route => committed
      ? route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...state.profiles[0], ...original, version: original.expectedVersion + 1, publicationStatus: 'published' }) })
      : route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'SAVE_UNKNOWN', message: 'Not committed yet' } }) }));
    await startProfileSaveFlow(page, state, 'profile');
    const recovery = page.getByTestId('profile-save-recovery');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await recovery.getByRole('button', { name: '重试原保存' }).click();
    await recovery.getByText('配置保存结果尚未确认', { exact: true }).waitFor();
    committed = true;
    await recovery.getByRole('button', { name: '核对配置保存' }).click();
    await recovery.waitFor({ state: 'hidden' });
    assert.equal(writes, 2); assert.equal(state.calls.filter(c => c.path === '/model-validations').length, 1);
  });
  for (const flow of ['harness', 'restore', 'binding']) await run(`profile-save-not-received-retry-${flow}`, async page => {
    const state = await liveApi(page); const writes = [];
    const save = route => {
      const body = route.request().postDataJSON(); writes.push(body);
      if (writes.length === 1) return route.abort('connectionfailed');
      state.profiles[0] = { ...state.profiles[0], ...body, version: body.expectedVersion + 1, restoredFromVersion: body.historyVersion, publicationStatus: 'published', applicationStatus: 'future_only' };
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(state.profiles[0]) });
    };
    await page.route('**/admin/api/v1/profiles/*', route => route.request().method() === 'PUT' ? save(route) : route.fallback());
    await page.route('**/admin/api/v1/profiles/*/restore', save);
    await startProfileSaveFlow(page, state, flow);
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    const recovery = page.getByTestId('profile-save-recovery');
    await recovery.getByRole('button', { name: '重试原保存' }).click();
    await recovery.waitFor({ state: 'hidden' });
    assert.equal(writes.length, 2); assert.deepEqual(writes[0], writes[1]);
    assert.equal(state.calls.filter(c => c.path === '/model-validations').length, flow === 'restore' ? 0 : 1);
    assert.equal(state.calls.filter(c => c.path === '/providers' && c.method === 'POST').length, flow === 'binding' ? 1 : 0);
  });
  for (const scenario of ['committed', 'not-received', 'superseded', 'wrong-receipt']) await run(`profile-save-recovery-reload-${scenario}`, async page => {
    const state = await liveApi(page); const writes = []; let receipt, lookupReady = false, lookups = 0;
    const originalVersion = state.profiles[0].version;
    await page.route('**/admin/api/v1/profiles/*', route => {
      if (route.request().method() !== 'PUT') return route.fallback();
      const draft = route.request().postDataJSON(); writes.push(draft);
      if (scenario !== 'not-received' || writes.length > 1) {
        receipt = { ...state.profiles[0], ...draft, version: originalVersion + 1, publicationStatus: 'published', applicationStatus: 'future_only' };
        state.profiles[0] = clone(receipt);
      }
      return writes.length === 1 ? route.abort('connectionfailed') : route.fulfill({ contentType: 'application/json', body: JSON.stringify(receipt) });
    });
    await page.route('**/admin/api/v1/profile-saves/*', route => {
      lookups++;
      assert.equal(new URL(route.request().url()).pathname.split('/').pop(), writes[0].requestId);
      if (!lookupReady && scenario === 'wrong-receipt') return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...receipt, id: 'wrong-profile' }) });
      if (!lookupReady) return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'UNAVAILABLE', message: 'Lookup temporarily unavailable' } }) });
      if (!receipt) return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'SAVE_UNKNOWN', message: 'Unknown' } }) });
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...receipt, currentProfileVersion: state.profiles[0].version }) });
    });
    await page.setViewportSize({ width: 390, height: 700 });
    await startProfileSaveFlow(page, state, 'profile');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    const recovery = page.getByTestId('profile-save-recovery');
    await recovery.getByText('配置保存结果尚未确认', { exact: true }).waitFor();
    assert.equal(writes.length, 1);
    const probes = state.calls.filter(c => c.path === '/model-validations').length;
    const stored = await page.evaluate(() => Object.entries(sessionStorage).filter(([key]) => key.startsWith('qq-profile-save:')));
    assert.equal(stored.length, 1); assert.equal(JSON.parse(stored[0][1]).requestId, writes[0].requestId);
    assert(!stored[0][1].includes('apiKey'));
    await page.reload(); await recovery.getByRole('button', { name: '核对配置保存' }).waitFor();
    assert.equal(writes.length, 1, 'reload must not replay a save');
    await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    assert(await page.getByRole('button', { name: '调整配置', exact: true }).first().isDisabled());
    if (scenario === 'wrong-receipt') {
      await recovery.getByRole('button', { name: '重试原保存' }).click();
      await recovery.getByRole('button', { name: '重试原保存' }).waitFor({ state: 'visible' });
      assert.equal(writes.length, 1, 'mismatched receipt cannot authorize retry');
    }
    lookupReady = true;
    if (scenario === 'superseded') state.profiles[0] = { ...state.profiles[0], version: originalVersion + 2, modelId: 'later-editor-model' };
    if (scenario === 'not-received') {
      await recovery.getByRole('button', { name: '核对配置保存' }).click();
      await recovery.getByText('配置保存结果尚未确认', { exact: true }).waitFor();
      assert.equal(writes.length, 1);
      await recovery.getByRole('button', { name: '重试原保存' }).click();
    } else await recovery.getByRole('button', { name: '核对配置保存' }).click();
    await recovery.waitFor({ state: 'hidden' });
    if (scenario === 'superseded') { await page.getByText(/当前已有 v.*未覆盖新版本/).waitFor(); assert.equal(state.profiles[0].modelId, 'later-editor-model'); }
    assert.equal(state.calls.filter(c => c.path === '/model-validations').length, probes);
    assert.equal(writes.length, scenario === 'not-received' ? 2 : 1);
    if (writes.length === 2) assert.deepEqual(writes[1], writes[0]);
    assert(lookups >= 2);
    assert.equal(await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith('qq-profile-save:')).length), 0);
  });
  for (const status of [422, 503, 200]) await run(`profile-save-error-reconcile-${status}`, async page => {
    const state = await liveApi(page); let receipt, writes = 0;
    await page.route('**/admin/api/v1/profiles/*', route => {
      if (route.request().method() !== 'PUT') return route.fallback();
      writes++;
      if (status !== 422) { receipt = { ...state.profiles[0], ...route.request().postDataJSON(), version: state.profiles[0].version + 1, publicationStatus: 'unpublished', applicationStatus: 'failed', publicationMessage: '配置已保存，但尚未发布' }; state.profiles[0] = receipt; }
      return route.fulfill({ status, contentType: 'application/json', body: status === 200 ? '{}' : JSON.stringify({ error: { code: 'SAVE_REJECTED', message: 'QA save rejected' } }) });
    });
    await page.route('**/admin/api/v1/profile-saves/*', route => receipt
      ? route.fulfill({ contentType: 'application/json', body: JSON.stringify(receipt) })
      : route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'SAVE_UNKNOWN', message: 'Unknown' } }) }));
    await startProfileSaveFlow(page, state, 'profile');
    if (status === 422) { await page.getByText('QA save rejected', { exact: true }).waitFor(); assert(await page.getByRole('dialog').locator('#profile-model-input').isEnabled()); }
    else { await page.getByRole('dialog').waitFor({ state: 'hidden' }); await page.getByText('配置已保存，但尚未发布', { exact: true }).first().waitFor(); }
    assert.equal(await page.getByTestId('profile-save-recovery').count(), 0); assert.equal(writes, 1);
  });
  await run('profile-save-hanging-response-timeout-reconciles', async page => {
    const state = await liveApi(page); let receipt, writes = 0, held;
    await page.clock.install();
    await page.route('**/admin/api/v1/profiles/*', route => {
      if (route.request().method() !== 'PUT') return route.fallback();
      writes++; held = route;
      receipt = { ...state.profiles[0], ...route.request().postDataJSON(), version: state.profiles[0].version + 1, publicationStatus: 'published', applicationStatus: 'future_only' };
      state.profiles[0] = receipt;
    });
    await page.route('**/admin/api/v1/profile-saves/*', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify(receipt) }));
    await startProfileSaveFlow(page, state, 'profile');
    await page.waitForFunction(() => document.querySelector('[data-testid="profile-save-recovery"]'));
    await page.clock.fastForward(31000);
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(writes, 1); assert.equal(await page.getByTestId('profile-save-recovery').count(), 0);
    await held.abort().catch(() => {});
  });
  for (const flow of ['profile', 'harness', 'restore', 'binding']) await run(`profile-save-receipt-lost-${flow}`, async page => {
    const state = await liveApi(page); let saves = 0, lookups = 0, receipt, request;
    const originalVersion = state.profiles[0].version;
    const save = route => {
      saves++; request = route.request().postDataJSON();
      receipt = { ...state.profiles[0], ...request, version: originalVersion + 1, currentProfileVersion: originalVersion + 1, publicationStatus: 'published', applicationStatus: 'future_only' };
      if (flow === 'restore') receipt.restoredFromVersion = request.historyVersion;
      state.profiles[0] = receipt;
      return route.abort('connectionfailed');
    };
    await page.route('**/admin/api/v1/profiles/*', route => route.request().method() === 'PUT' ? save(route) : route.fallback());
    await page.route('**/admin/api/v1/profiles/*/restore', save);
    await page.route('**/admin/api/v1/profile-saves/*', route => {
      lookups++;
      assert.equal(new URL(route.request().url()).pathname.split('/').pop(), request.requestId);
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(receipt) });
    });
    await startProfileSaveFlow(page, state, flow);
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(saves, 1); assert.equal(lookups, 1); assert(request.requestId);
    assert.equal(state.calls.filter(c => c.path === '/model-validations').length, flow === 'restore' ? 0 : 1);
    assert.equal(state.calls.filter(c => c.path === '/providers' && c.method === 'POST').length, flow === 'binding' ? 1 : 0);
    assert.equal(await page.getByTestId('profile-save-recovery').count(), 0);
  });
  for (const outcome of ['published', 'unknown', 'conflict']) await run(`fourhour-profile-republish-${outcome}`, async page => {
    const state = await liveApi(page); let publishes = 0;
    state.profiles[0] = { ...state.profiles[0], publicationStatus: 'unpublished', publicationMessage: '配置已保存，尚未发布。', applicationStatus: 'failed' };
    await page.route('**/admin/api/v1/profiles/*/publish', route => {
      publishes++;
      if (outcome === 'conflict') return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: { code: 'VERSION_CONFLICT', message: '配置已有新版本，请刷新后核对再发布' } }) });
      if (outcome === 'published') state.profiles[0] = { ...state.profiles[0], publicationStatus: 'published', applicationStatus: 'future_only', publicationMessage: null };
      return route.abort('connectionfailed');
    });
    await page.setViewportSize({ width: 390, height: 700 });
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    const card = page.getByTestId(`model-profile-${state.profiles[0].id}`);
    await card.getByRole('button', { name: '重试发布', exact: true }).click();
    await page.getByText(outcome === 'published' ? /已核对：此版本配置已经发布/ : outcome === 'unknown' ? /发布结果尚未确认/ : /配置已有新版本/).first().waitFor();
    assert.equal(publishes, 1);
    assert.equal(state.calls.filter(c => c.path === '/model-validations' || c.method === 'PUT').length, 0);
    if (outcome === 'published') await card.getByText('已保存，等待新轮次', { exact: true }).waitFor();
    else assert.equal(state.profiles[0].publicationStatus, 'unpublished');
    assert(await page.locator('body').evaluate(el => el.scrollWidth <= window.innerWidth + 1));
    if (outcome === 'unknown') {
      await card.getByRole('button', { name: '重试发布', exact: true }).scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(output, 'profile-publication-mobile-day.png'), fullPage: true });
      await page.getByTestId('theme-toggle').click();
      assert.equal(await page.locator('html').getAttribute('data-theme'), 'dark');
      await page.waitForFunction(id => getComputedStyle(document.querySelector(`[data-testid="model-profile-${id}"]`)).backgroundColor === 'rgb(11, 17, 30)', state.profiles[0].id);
      await page.screenshot({ path: path.join(output, 'profile-publication-mobile-night.png'), fullPage: true });
    }
  });
  for (const flow of ['profile', 'harness', 'restore', 'binding']) await run(`fourhour-profile-publication-${flow}`, async page => {
    const state = await liveApi(page); let saves = 0, publishes = 0;
    const originalVersion = state.profiles[0].version;
    const failPublication = route => {
      saves++;
      state.profiles[0] = { ...state.profiles[0], ...route.request().postDataJSON(), version: originalVersion + 1,
        applicationStatus: 'failed', publicationStatus: 'unpublished', publishedVersion: originalVersion,
        publicationMessage: '配置已保存，但运行时尚未收到此版本；后续任务不能保证使用该配置。请重试发布。' };
      if (flow === 'restore') state.profiles[0].restoredFromVersion = route.request().postDataJSON().historyVersion;
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(state.profiles[0]) });
    };
    await page.route('**/admin/api/v1/profiles/*', route => route.request().method() === 'PUT' ? failPublication(route) : route.fallback());
    await page.route('**/admin/api/v1/profiles/*/restore', failPublication);
    await page.route('**/admin/api/v1/profiles/*/publish', route => {
      publishes++;
      assert.equal(route.request().postDataJSON().expectedVersion, originalVersion + 1);
      state.profiles[0] = { ...state.profiles[0], applicationStatus: 'future_only', publicationStatus: 'published', publishedVersion: originalVersion + 1, publicationMessage: null };
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(state.profiles[0]) });
    });
    await page.goto(base + '/?tab=models');
    if (flow === 'binding') {
      await page.getByRole('button', { name: '添加服务商' }).click(); const dialog = page.getByRole('dialog');
      await dialog.getByLabel('服务商名称', { exact: true }).fill('Publication Provider');
      await dialog.getByLabel(/API Base URL/).fill('https://publication.qa.invalid/v1');
      await dialog.locator('input[type=password]').fill('fake-publication-key');
      await dialog.getByRole('button', { name: '获取可用模型', exact: true }).click();
      await dialog.getByText('QA Fetched Model', { exact: true }).click();
      await dialog.locator('#provider-target-profile').selectOption(state.profiles[0].id);
      await dialog.getByRole('button', { name: '保存服务商', exact: true }).click();
    } else if (flow === 'harness') {
      await page.getByRole('button', { name: 'Harness 注册表', exact: true }).click();
      await page.getByRole('button', { name: '设为默认执行器', exact: true }).nth(1).click();
      await page.getByRole('button', { name: '校验并保存配置', exact: true }).click();
    } else {
      await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
      await page.getByRole('button', { name: flow === 'restore' ? '历史配置' : '调整配置', exact: true }).first().click();
      await page.getByRole('button', { name: flow === 'restore' ? '恢复 v1' : '验证并保存策略', exact: true }).click();
    }
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByText(/配置已保存，但运行时尚未收到此版本/).first().waitFor();
    await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    const card = page.getByTestId(`model-profile-${state.profiles[0].id}`);
    await card.getByText('已保存，尚未发布', { exact: true }).waitFor();
    const probes = state.calls.filter(c => c.path === '/model-validations').length;
    await card.getByRole('button', { name: '重试发布', exact: true }).click();
    await card.getByText('已保存，等待新轮次', { exact: true }).waitFor();
    assert.equal(saves, 1); assert.equal(publishes, 1);
    assert.equal(state.calls.filter(c => c.path === '/model-validations').length, probes);
    assert.equal(state.profiles[0].version, originalVersion + 1);
  });
  await run('fourhour-validation-draft-change-does-not-reuse-old-admission', async page => {
    const state = await liveApi(page); const requests = [];
    await page.route('**/admin/api/v1/model-validations', route => {
      requests.push(route.request().postDataJSON());
      if (requests.length === 1) return route.abort('connectionfailed');
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ id: 'new-draft-validation', status: 'passed', level: 'provider_endpoint', executorStatus: 'not_verified', checks: [] }) });
    });
    await page.route('**/admin/api/v1/model-validations/by-request/*', route => route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'VALIDATION_UNKNOWN', message: 'unknown' } }) }));
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await page.getByText(/验证提交结果尚未确认/).waitFor();
    await dialog.locator('#profile-model-input').fill('different-model-after-disconnect');
    await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(requests.length, 2); assert.notEqual(requests[0].requestId, requests[1].requestId);
    assert.equal(requests[1].modelId, 'different-model-after-disconnect');
    assert.equal(state.calls.find(c => c.path.startsWith('/profiles/') && c.method === 'PUT').body.modelId, requests[1].modelId);
  });
  await run('fourhour-validation-poll-disconnect-resumes-original-record', async page => {
    const state = await liveApi(page);
    let starts = 0, lookup = 0, requestId;
    const result = { id: 'validation-with-disconnected-poll', status: 'running', level: 'provider_endpoint', executorStatus: 'not_verified', checks: [] };
    await page.route('**/admin/api/v1/model-validations', route => {
      starts++; requestId = route.request().postDataJSON().requestId;
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(result) });
    });
    await page.route('**/admin/api/v1/model-validations/validation-with-disconnected-poll', route => route.abort('connectionfailed'));
    await page.route('**/admin/api/v1/model-validations/by-request/*', route => {
      lookup++; assert.equal(new URL(route.request().url()).pathname.split('/').at(-1), requestId);
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...result, status: 'passed' }) });
    });
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await page.getByText(/验证结果暂时无法读取/).waitFor();
    assert.equal(state.calls.filter(c => c.path.startsWith('/profiles/') && c.method === 'PUT').length, 0);
    await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(starts, 1); assert.equal(lookup, 1);
    assert.equal(state.calls.filter(c => c.path.startsWith('/profiles/') && c.method === 'PUT').length, 1);
  });
  await run('fourhour-validation-terminal-failure-allows-fresh-probe', async page => {
    const state = await liveApi(page);
    const ids = [];
    await page.route('**/admin/api/v1/model-validations', route => {
      ids.push(route.request().postDataJSON().requestId);
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ id: ids.at(-1), status: ids.length === 1 ? 'failed' : 'passed', level: 'provider_endpoint', executorStatus: 'not_verified', checks: [] }) });
    });
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await page.getByText('文字或工具调用验证未通过，配置尚未保存。', { exact: true }).waitFor();
    assert.equal(state.calls.filter(c => c.path.startsWith('/profiles/') && c.method === 'PUT').length, 0);
    await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(ids.length, 2); assert.notEqual(ids[0], ids[1]);
  });
  for (const received of [true, false]) await run(`fourhour-validation-lost-response-${received ? 'admitted' : 'not-received'}`, async page => {
    const state = await liveApi(page);
    const submissions = []; let validation, readCount = 0;
    await page.route('**/admin/api/v1/model-validations', async route => {
      const body = route.request().postDataJSON(); submissions.push(body);
      if (received || submissions.length > 1) validation = { id: 'durable-validation', requestId: body.requestId, status: 'passed', level: 'provider_endpoint', executorStatus: 'not_verified', checks: [] };
      if (submissions.length === 1) return route.abort('connectionfailed');
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(validation) });
    });
    await page.route('**/admin/api/v1/model-validations/by-request/*', async route => {
      readCount++;
      assert.equal(new URL(route.request().url()).pathname.split('/').at(-1), submissions[0].requestId);
      return route.fulfill({ status: validation ? 200 : 404, contentType: 'application/json', body: JSON.stringify(validation || { error: { code: 'VALIDATION_UNKNOWN', message: '尚未查到验证凭据' } }) });
    });
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    if (!received) {
      await page.getByText(/验证提交结果尚未确认/).waitFor();
      assert.equal(state.calls.filter(c => c.path.startsWith('/profiles/') && c.method === 'PUT').length, 0);
      await dialog.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    }
    await dialog.waitFor({ state: 'hidden' });
    assert(readCount >= 1, 'check admission receipt before retrying');
    assert.equal(submissions.length, received ? 1 : 2);
    assert(submissions.every(s => s.requestId === submissions[0].requestId), 'retry must retain the original admission ID');
    assert.equal(state.calls.filter(c => c.path.startsWith('/profiles/') && c.method === 'PUT').length, 1);
  });
  await run('fourhour-provider-save-retry-keeps-original-draft-and-id', async page => {
    const state = await liveApi(page);
    let applied, requests = [];
    await page.route('**/admin/api/v1/providers', async route => {
      if (route.request().method() !== 'POST') return route.fallback();
      const payload = route.request().postDataJSON(); requests.push(payload);
      if (requests.length === 1) return route.abort('connectionfailed');
      applied = { ...payload, id: 'retry-once-provider', version: 1 };
      delete applied.apiKey; delete applied.requestId;
      state.providers.push(applied);
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(applied) });
    });
    await page.route('**/admin/api/v1/provider-saves/*', route => route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: { code: 'SAVE_UNKNOWN', message: 'Not received' } }) }));
    await page.goto(base + '/?tab=models');
    await page.getByRole('button', { name: '添加服务商', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('服务商名称', { exact: true }).fill('Retry original');
    await dialog.locator('#provider-api-key').fill('qa-secret-never-stored');
    await dialog.getByRole('button', { name: '保存服务商', exact: true }).click();
    await dialog.getByText(/保存结果尚未确认/).waitFor();
    await page.keyboard.press('Escape'); await dialog.waitFor({ state: 'hidden' });
    await page.getByRole('button', { name: '继续核对保存', exact: true }).click();
    assert(await dialog.getByLabel('服务商名称', { exact: true }).isDisabled());
    await dialog.getByRole('button', { name: '重试同一保存', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(requests.length, 2); assert.deepEqual(requests[1], requests[0]);
    assert.equal(state.providers.filter(p => p.id === applied.id).length, 1);
    assert(!JSON.stringify(await page.evaluate(() => ({ ...sessionStorage, ...localStorage }))).includes('qa-secret'));
  });
  await run('fourhour-provider-save-validation-rejection-allows-edit', async page => {
    await liveApi(page);
    let writes = 0, reads = 0;
    await page.route('**/admin/api/v1/providers', route => {
      if (route.request().method() !== 'POST') return route.fallback();
      writes++;
      return route.fulfill({ status: 400, contentType: 'application/json', body: JSON.stringify({ error: { code: 'INVALID_FIELD', message: 'QA invalid endpoint' } }) });
    });
    await page.route('**/admin/api/v1/provider-saves/*', route => { reads++; return route.abort(); });
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: '添加服务商', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: '保存服务商', exact: true }).click();
    await page.getByText('QA invalid endpoint', { exact: true }).waitFor();
    assert(await dialog.getByLabel('服务商名称', { exact: true }).isEnabled());
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    assert.equal(writes, 1); assert.equal(reads, 0);
  });
  for (const initiallyUnknown of [false, true]) await run(`fourhour-provider-save-lost-response-${initiallyUnknown ? 'unknown' : 'confirmed'}`, async page => {
    if (initiallyUnknown) await page.setViewportSize({ width: 390, height: 500 });
    const state = await liveApi(page);
    let saved, payload, writes = 0, reads = 0, visible = !initiallyUnknown;
    await page.route('**/admin/api/v1/providers', async route => {
      if (route.request().method() !== 'POST') return route.fallback();
      writes++;
      payload = route.request().postDataJSON();
      saved = { ...payload, id: 'saved-before-disconnect', version: 1 };
      delete saved.apiKey; delete saved.requestId;
      state.providers.push(saved);
      await route.abort('connectionfailed');
    });
    await page.route('**/admin/api/v1/provider-saves/*', async route => {
      reads++;
      assert.equal(decodeURIComponent(new URL(route.request().url()).pathname.split('/').at(-1)), payload.requestId);
      return route.fulfill({ status: visible ? 200 : 404, contentType: 'application/json', body: JSON.stringify(visible ? saved : { error: { code: 'SAVE_UNKNOWN', message: '结果尚未确认' } }) });
    });
    await page.goto(base + '/?tab=models');
    await page.getByRole('button', { name: '添加服务商', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('服务商名称', { exact: true }).fill('Recovered provider');
    await dialog.getByRole('button', { name: '保存服务商', exact: true }).click();
    if (initiallyUnknown) {
      await dialog.getByText(/保存结果尚未确认/).waitFor();
      assert(await dialog.getByLabel('服务商名称', { exact: true }).isDisabled());
      for (const name of ['核对保存结果', '重试同一保存']) {
        const bounds = await dialog.getByRole('button', { name, exact: true }).boundingBox();
        assert(bounds.x >= 0 && bounds.x + bounds.width <= 390 && bounds.y + bounds.height <= 500, 'recovery action must fit mobile viewport');
      }
      await page.screenshot({ path: path.join(output, 'provider-save-mobile-unknown.png'), fullPage: true });
      visible = true;
      await dialog.getByRole('button', { name: '核对保存结果', exact: true }).click();
    }
    await dialog.waitFor({ state: 'hidden' });
    assert.equal(writes, 1, 'receipt recovery never repeats the POST');
    assert(reads >= 1, 'lost response must reconcile durable receipt');
    assert.equal(state.providers.filter(p => p.id === saved.id).length, 1);
    assert.equal(typeof payload.requestId, 'string');
    assert(!JSON.stringify(await page.evaluate(() => ({ ...sessionStorage, ...localStorage }))).includes('apiKey'));
  });
  await run('fourhour-workbench-cards-use-complete-task-groups', async page => {
    const state = await liveApi(page);
    const tasks = ['running', 'waiting', 'blocked', 'completed'].map((executionStatus, i) => ({ ...state.tasks[0], id: `group-task-${i}`, executionStatus, deliveryStatus: i === 3 ? 'failed' : 'pending' }));
    await page.route('**/admin/api/v1/tasks*', route => {
      const group = new URL(route.request().url()).searchParams.get('taskGroup');
      const items = group === 'active' ? tasks.slice(0, 3) : group === 'action_required' ? tasks.slice(2) : tasks;
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items, hasMore: false }) });
    });
    for (const [label, group, count] of [['未结束任务', 'active', 3], ['待人工介入', 'action_required', 2]]) {
      await page.goto(base + '/?tab=workbench');
      const read = page.waitForRequest(req => new URL(req.url()).pathname.endsWith('/tasks'));
      await page.getByText(label, { exact: true }).click();
      const url = new URL((await read).url());
      assert.equal(url.searchParams.get('taskGroup'), group);
      assert.equal(url.searchParams.get('executionStatus'), null);
      await page.getByText(`共找到 ${count} 条记录`, { exact: true }).waitFor();
      await page.getByTestId('task-group-filter').waitFor();
      assert.equal(new URL(page.url()).searchParams.get('taskGroup'), group);
      await page.reload();
      await page.getByText(`共找到 ${count} 条记录`, { exact: true }).waitFor();
      const narrowed = page.waitForRequest(req => new URL(req.url()).pathname.endsWith('/tasks') && new URL(req.url()).searchParams.get('query') === 'group-task');
      await page.getByLabel('搜索任务', { exact: true }).fill('group-task');
      assert.equal(new URL((await narrowed).url()).searchParams.get('taskGroup'), group);
      await page.getByRole('button', { name: '清除任务分组', exact: true }).click();
      await page.getByText('共找到 4 条记录', { exact: true }).waitFor();
      assert.equal(new URL(page.url()).searchParams.get('taskGroup'), null);
    }
    assert.equal(state.calls.filter(call => call.method !== 'GET').length, 0);
  });
  await run('sixhour-workbench-unfinished-sample-is-explicit', async page => {
    const state = await liveApi(page);
    const tasks = ['running', 'waiting', 'blocked'].map((executionStatus, i) => ({ ...state.tasks[0], id: `unfinished-${i}`, executionStatus }));
    await page.route('**/admin/api/v1/overview', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...F.MOCK_OVERVIEW, counts: { ...F.MOCK_OVERVIEW.counts, activeTasks: 34 }, activeTasks: tasks }) }));
    await page.goto(base + '/?tab=workbench');
    await page.getByText('未结束任务', { exact: true }).waitFor();
    await page.getByText('包含执行、等待补充及受阻', { exact: true }).waitFor();
    await page.getByText('共 34 项未结束任务，当前显示 3 项', { exact: true }).waitFor();
    for (const theme of ['day', 'night']) {
      await page.setViewportSize({ width: 390, height: 844 });
      if (await page.locator('html').getAttribute('data-theme') !== (theme === 'day' ? 'light' : 'dark')) await page.getByTestId('theme-toggle').click();
      await page.waitForTimeout(250);
      await page.getByTestId('workbench-task-sample').scrollIntoViewIfNeeded();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
      await page.screenshot({ path: path.join(output, `workbench-unfinished-mobile-${theme}.png`), fullPage: true });
    }
    const read = page.waitForRequest(req => new URL(req.url()).pathname.endsWith('/tasks'));
    await page.getByRole('button', { name: '查看全部未结束任务', exact: true }).click();
    assert.equal(new URL((await read).url()).searchParams.get('taskGroup'), 'active');
    assert.equal(state.calls.filter(call => call.method !== 'GET').length, 0);
  });
  await run('sixhour-workbench-visible-refresh-pauses-away', async page => {
    const state = await liveApi(page); await page.clock.install(); let reads = 0;
    const overview = clone(F.MOCK_OVERVIEW);
    await page.route('**/admin/api/v1/overview', route => { reads++; return route.fulfill({ json: overview }); });
    await page.goto(base + '/?tab=workbench'); await page.getByTestId('workbench-container').waitFor();
    await page.locator('form input').fill('QA retained query');
    overview.counts.activeTasks = 41;
    await page.clock.fastForward(15500);
    await page.getByText('41', { exact: true }).waitFor();
    assert.equal(await page.locator('form input').inputValue(), 'QA retained query');
    assert(reads >= 2);
    await page.evaluate(() => { Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' }); document.dispatchEvent(new Event('visibilitychange')); });
    const hiddenReads = reads; await page.clock.fastForward(45000); assert.equal(reads, hiddenReads);
    const next = page.waitForResponse(r => r.url().endsWith('/overview'));
    await page.evaluate(() => { Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' }); document.dispatchEvent(new Event('visibilitychange')); });
    await next; assert.equal(reads, hiddenReads + 1);
    await page.getByTestId('nav-item-tasks').click(); const left = reads;
    await page.clock.fastForward(45000); assert.equal(reads, left);
    assert.equal(state.calls.filter(call => call.method !== 'GET').length, 0);
  });
  await run('sixhour-workbench-refresh-error-keeps-records-marks-stale', async page => {
    await liveApi(page); await page.clock.install(); let fail = false;
    await page.route('**/admin/api/v1/overview', route => fail
      ? route.fulfill({ status: 503, json: { error: { code: 'TEMPORARY', message: 'QA temporary overview failure' } } })
      : route.fulfill({ json: F.MOCK_OVERVIEW }));
    await page.goto(base + '/?tab=workbench'); await page.getByTestId('workbench-container').waitFor();
    fail = true; await page.clock.fastForward(15500);
    await page.getByTestId('workbench-refresh-status').filter({ hasText: '刷新失败' }).waitFor();
    assert((await page.getByTestId('workbench-refresh-status').innerText()).includes('上次数据'));
    assert(await page.getByText(F.MOCK_OVERVIEW.activeTasks[0].title, { exact: true }).count());
    assert.equal(await page.locator('[data-health-status="healthy"]').count(), 0);
    assert.equal(await page.locator('[data-health-status="stale"]').count(), F.MOCK_OVERVIEW.componentHealth.length);
    await page.setViewportSize({ width: 390, height: 844 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    await page.screenshot({ path: path.join(output, 'workbench-refresh-failure-mobile-day.png'), fullPage: true });
    fail = false; await page.getByRole('button', { name: '刷新工作台', exact: true }).click();
    await page.getByTestId('workbench-refresh-status').filter({ hasText: '自动更新' }).waitFor();
    assert.equal(await page.locator('[data-health-status="stale"]').count(), 0);
  });
  await run('sixhour-workbench-manual-refresh-lock-timeout-and-retry', async page => {
    const state = await liveApi(page); await page.clock.install(); let reads = 0;
    await page.goto(base + '/?tab=workbench'); await page.getByTestId('workbench-container').waitFor();
    await page.route('**/admin/api/v1/overview', () => { reads++; });
    const read = page.waitForRequest(r => r.url().endsWith('/overview'));
    await page.getByRole('button', { name: '刷新工作台', exact: true }).click(); await read;
    assert(await page.getByTestId('workbench-container').isVisible());
    assert(await page.getByRole('button', { name: '刷新工作台', exact: true }).isDisabled());
    await page.clock.fastForward(15500); assert.equal(reads, 1);
    await page.clock.fastForward(16000);
    await page.getByTestId('workbench-refresh-status').filter({ hasText: '读取后端数据超时' }).waitFor();
    await page.route('**/admin/api/v1/overview', route => route.fulfill({ json: F.MOCK_OVERVIEW }));
    await page.getByRole('button', { name: '刷新工作台', exact: true }).click();
    await page.getByTestId('workbench-refresh-status').filter({ hasText: '自动更新' }).waitFor();
    assert.equal(state.calls.filter(call => call.method !== 'GET').length, 0);
  });
  await run('sixhour-workbench-old-live-response-cannot-overwrite-demo', async page => {
    await liveApi(page);
    await page.goto(base + '/?tab=workbench'); await page.getByTestId('workbench-container').waitFor();
    let release; const gate = new Promise(resolve => { release = resolve; });
    await page.route('**/admin/api/v1/overview', async route => { await gate; return route.fulfill({ json: { ...F.MOCK_OVERVIEW, counts: { ...F.MOCK_OVERVIEW.counts, activeTasks: 9876 } } }); });
    const read = page.waitForRequest(r => r.url().endsWith('/overview'));
    await page.getByRole('button', { name: '刷新工作台', exact: true }).click(); await read;
    await page.getByRole('button', { name: '切换回演示环境', exact: true }).click();
    await page.getByTestId('workbench-refresh-status').filter({ hasText: '演示数据' }).waitFor();
    const response = page.waitForResponse(r => r.url().endsWith('/overview')); release(); await response;
    await page.waitForTimeout(100); assert.equal(await page.getByText('9876', { exact: true }).count(), 0);
  });
  await run('fourhour-workbench-failed-delivery-is-explicit', async page => {
    await liveApi(page);
    const item = { ...F.MOCK_OVERVIEW.actionItems[0], type: 'delivery_failed', title: 'QA failed delivery', description: '执行已结束，最终答复发送失败。', actionLabel: '查看任务', taskId: 'qa-failed' };
    await page.route('**/admin/api/v1/overview', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...F.MOCK_OVERVIEW, actionItems: [item], actionItemsTotal: 1, counts: { ...F.MOCK_OVERVIEW.counts, actionRequired: 1, componentActionRequired: 2 } }) }));
    await page.goto(base + '/?tab=workbench');
    await page.getByText('QQ 发送失败', { exact: true }).waitFor();
    await page.getByText('另有 2 项组件异常', { exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    await page.screenshot({ path: path.join(output, 'workbench-task-groups-mobile-day.png'), fullPage: true });
  });
  await run('fourhour-history-list-limit-is-visible', async page => {
    const state = await liveApi(page);
    await page.route('**/admin/api/v1/tasks*', async route => {
      const filtered = new URL(route.request().url()).searchParams.has('query');
      await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: filtered ? state.tasks.slice(0, 1) : state.tasks.slice(0, 3), hasMore: !filtered, limit: 3 }) });
    });
    await page.goto(base + '/?tab=tasks');
    await page.getByTestId('task-list-limit').waitFor();
    assert((await page.getByTestId('task-list-limit').innerText()).includes('3'));
    await page.getByText('已显示 3 条记录', { exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
    await page.screenshot({ path: path.join(output, 'history-limit-mobile-day.png'), fullPage: true });
    await page.getByLabel('搜索任务', { exact: true }).fill(state.tasks[0].id);
    await page.getByTestId('task-list-limit').waitFor({ state: 'hidden' });
    assert.equal(state.calls.filter(call => call.method !== 'GET').length, 0);
  });
  await run('fourhour-workbench-action-total-is-not-visible-sample', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/overview', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...F.MOCK_OVERVIEW, actionItems: F.MOCK_OVERVIEW.actionItems.slice(0, 2), actionItemsTotal: 52 }) }));
    await page.goto(base + '/?tab=workbench');
    await page.getByText('共 52 项任务需处理，当前显示 2 项', { exact: true }).waitFor();
  });
  await run('fourhour-model-history-keeps-selected-profile', async page => {
    const state = await liveApi(page);
    const [first, second] = state.profiles;
    let resolveOld;
    const pending = new Promise(resolve => { resolveOld = resolve; });
    await page.route('**/admin/api/v1/profiles/*/history', async route => {
      if (route.request().url().includes('/' + first.id + '/')) return resolveOld(route);
      await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: [{ ...second, modelId: 'second-history-model', version: 2 }] }) });
    });
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    const buttons = page.getByRole('button', { name: '历史配置', exact: true });
    await buttons.nth(0).click(); const oldRead = await pending;
    await page.keyboard.press('Escape'); await buttons.nth(1).click();
    await page.getByRole('dialog').getByText(/second-history-model/).waitFor();
    await oldRead.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: [{ ...first, modelId: 'first-history-model', version: 1 }] }) });
    await page.waitForTimeout(100);
    assert((await page.getByRole('dialog').innerText()).includes('second-history-model'));
    assert(!(await page.getByRole('dialog').innerText()).includes('first-history-model'));
    assert.equal(state.calls.filter(call => call.method !== 'GET').length, 0);
  });
  await run('fourhour-model-history-error-is-not-empty-history', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/profiles/*/history', route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'TEMPORARY', message: 'QA history unavailable' } }) }));
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '历史配置', exact: true }).first().click();
    await page.getByRole('dialog').getByText(/QA history unavailable/).waitFor();
    assert(!(await page.getByRole('dialog').innerText()).includes('尚无历史配置'));
    assert.equal(await page.getByRole('dialog').getByRole('button', { name: /恢复 v/ }).count(), 0);
  });
  await run('fourhour-model-validation-clears-after-draft-change', async page => {
    const state = await liveApi(page);
    await page.route('**/admin/api/v1/profiles/*', async route => {
      if (route.request().method() === 'PUT') return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: { code: 'VERSION_CONFLICT', message: 'QA configuration changed elsewhere' } }) });
      await route.fallback();
    });
    await page.goto(base + '/?tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    await page.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await page.getByText('QA configuration changed elsewhere', { exact: true }).waitFor();
    await page.getByRole('dialog').getByTestId('model-validation-result').getByText('文字与工具通过', { exact: true }).waitFor();
    await page.getByLabel('目标模型 ID', { exact: true }).fill('different-unverified-model');
    await page.getByRole('dialog').getByTestId('model-validation-result').getByText('尚未验证', { exact: true }).waitFor();
    assert.equal(state.calls.filter(call => call.path === '/model-validations' && call.method === 'POST').length, 1);
  });
  await run('fourhour-task-back-forward-does-not-duplicate-history', async page => {
    await page.goto(base + '/?mode=demo&tab=tasks');
    await page.getByRole('button', { name: '查看任务 task-20260920-001 详情', exact: true }).click();
    await page.getByRole('dialog').waitFor();
    await page.goBack(); await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.goForward(); await page.getByRole('dialog').waitFor();
    await page.goBack(); await page.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(new URL(page.url()).searchParams.get('taskId'), null);
  });
  await run('fourhour-stalled-read-times-out-and-recovers', async page => {
    const state = await liveApi(page);
    await page.clock.install();
    await page.goto(base + '/?tab=tasks');
    const button = page.getByRole('button', { name: '查看任务 ' + state.tasks[0].id + ' 详情' });
    await button.waitFor();
    let stuck = true;
    await page.route('**/admin/api/v1/tasks', async route => {
      if (stuck) return;
      await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: state.tasks }) });
    });
    const nextRead = page.waitForRequest(r => new URL(r.url()).pathname.endsWith('/tasks'));
    await page.clock.fastForward(5500); await nextRead;
    await page.clock.fastForward(31000);
    await page.getByTestId('task-refresh-status').filter({ hasText: '保留上次数据' }).waitFor();
    assert(await button.isVisible());
    stuck = false;
    await page.clock.fastForward(5500);
    await page.getByTestId('task-refresh-status').filter({ hasText: '自动更新' }).waitFor();
    assert.equal(state.calls.filter(x => x.method !== 'GET').length, 0);
  });
  await run('fourhour-old-detail-refresh-cannot-reopen-closed-task', async page => {
    const state = await liveApi(page);
    const [first, second] = state.tasks;
    await page.clock.install();
    await page.goto(base + '/?tab=tasks&taskId=' + first.id);
    await page.getByRole('dialog').waitFor();
    let held;
    const captured = new Promise(resolve => { held = resolve; });
    await page.route('**/admin/api/v1/tasks/' + first.id, route => { held(route); });
    await page.clock.fastForward(5500);
    const oldRead = await captured;
    await page.keyboard.press('Escape');
    await page.getByRole('button', { name: '查看任务 ' + second.id + ' 详情' }).click();
    await page.getByRole('dialog').filter({ hasText: second.id }).waitFor();
    await oldRead.fulfill({ contentType: 'application/json', body: JSON.stringify(first) });
    await page.waitForTimeout(150);
    assert((await page.getByRole('dialog').innerText()).includes(second.id));
    assert.equal(new URL(page.url()).searchParams.get('taskId'), second.id);
    assert.equal(state.calls.filter(x => x.method !== 'GET').length, 0);
  });
  await run('iteration-task-live-refresh-and-receipt', async page => {
    const state = await liveApi(page);
    const task = state.tasks[0]; task.executionStatus = 'running'; task.deliveryStatus = 'pending';
    await page.goto(base + '/?tab=tasks&taskId=' + task.id);
    await page.getByRole('dialog').waitFor();
    task.executionStatus = 'blocked'; task.deliveryStatus = 'pending';
    task.diagnostic = { code: 'UPSTREAM_READ_TIMEOUT', summary: '模型连接中断，未取得完整结束确认。', action: '先核对已有结果和工具记录。' };
    await page.getByTestId('task-diagnostic').waitFor({ timeout: 12000 });
    assert((await page.getByTestId('task-diagnostic').innerText()).includes('完整结束确认'));
    assert.equal(state.calls.filter(x => x.method !== 'GET').length, 0, 'refresh must never send or replay');
    await page.screenshot({ path: path.join(output, 'iteration-task-diagnostic-day.png'), fullPage: true });
  });
  await run('iteration-refresh-failure-preserves-data', async page => {
    const state = await liveApi(page);
    await page.goto(base + '/?tab=tasks');
    await page.getByRole('button', { name: '查看任务 ' + state.tasks[0].id + ' 详情' }).waitFor();
    state.failTasks = true;
    await page.getByTestId('task-refresh-status').filter({ hasText: '保留上次数据' }).waitFor({ timeout: 12000 });
    assert(await page.getByRole('button', { name: '查看任务 ' + state.tasks[0].id + ' 详情' }).isVisible());
    state.failTasks = false;
    await page.getByTestId('task-refresh-status').filter({ hasText: '自动更新' }).waitFor({ timeout: 12000 });
    assert.equal(state.calls.filter(x => x.method !== 'GET').length, 0);
  });
  await run('iteration-model-ack-refresh', async page => {
    const state = await liveApi(page);
    state.profiles[0].applicationStatus = 'future_only';
    state.profiles[0].effectiveSessionProfileVersion = 1;
    await page.goto(base + '/?tab=models');
    await page.getByRole('button', { name: '模型配置 (Profiles)', exact: true }).click();
    const card = page.getByTestId('model-profile-' + state.profiles[0].id);
    await card.waitFor();
    assert((await card.innerText()).includes('最近一次执行确认'));
    state.profiles[0].applicationStatus = 'effective';
    state.profiles[0].effectiveSessionModelId = 'ack-updated-model';
    await card.getByText('服务商:', { exact: false }).filter({ hasText: 'ack-updated-model' }).waitFor({ timeout: 15000 });
    assert((await card.innerText()).includes('执行器已确认'));
    assert.equal(state.calls.filter(x => x.method !== 'GET').length, 0);
  });
  await run('iteration-hidden-tab-pauses-and-resumes', async page => {
    const state = await liveApi(page);
    await page.goto(base + '/?tab=tasks');
    await page.getByTestId('task-refresh-status').waitFor();
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    const count = () => state.calls.filter(x => x.path === '/tasks').length;
    const before = count();
    await page.waitForTimeout(5600);
    assert.equal(count(), before, 'hidden pages must not poll');
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/tasks'));
    assert.equal(count(), before + 1);
    assert.equal(state.calls.filter(x => x.method !== 'GET').length, 0);
  });
  await run('iteration-slow-refresh-does-not-overlap', async page => {
    await liveApi(page);
    await page.goto(base + '/?tab=tasks');
    await page.getByTestId('task-refresh-status').waitFor();
    let requests = 0, pending = 0, maxPending = 0;
    await page.route('**/admin/api/v1/tasks', async route => {
      requests++; pending++; maxPending = Math.max(maxPending, pending);
      await new Promise(r => setTimeout(r, 5600));
      await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ items: F.MOCK_TASKS }) }).catch(() => {});
      pending--;
    });
    await page.waitForTimeout(11200);
    assert.equal(requests, 1, 'schedule next refresh after the previous request settles');
    assert.equal(maxPending, 1);
  });
  await run('iteration-model-draft-survives-refresh', async page => {
    const state = await liveApi(page);
    await page.goto(base + '/?tab=models');
    await page.getByRole('button', { name: '模型配置 (Profiles)', exact: true }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    await page.locator('#profile-model-input').fill('my-unsaved-draft');
    const refreshed = page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/profiles'), { timeout: 12000 });
    state.profiles[0].modelId = 'new-server-default';
    await refreshed;
    assert.equal(await page.locator('#profile-model-input').inputValue(), 'my-unsaved-draft');
    assert.equal(state.calls.filter(x => x.method !== 'GET').length, 0);
  });
  await run('seven-pages-desktop', async page => {
    await page.goto(base + '/?mode=demo');
    for (const tab of tabs) {
      await page.getByTestId('nav-item-' + tab).click();
      await page.locator('main h2').first().waitFor();
      assert((await page.locator('main').innerText()).length > 100);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `${tab} overflow`);
      await page.screenshot({ path: path.join(output, `desktop-${tab}.png`), fullPage: true });
    }
  });
  await run('four-images-and-nested-dialog', async page => {
    await page.goto(base + '/?mode=demo&tab=tasks&taskId=task-20260920-001');
    const dialog = page.getByRole('dialog'); await dialog.waitFor();
    assert.equal(await dialog.locator('img').count(), 4);
    await page.waitForFunction(() => [...document.querySelectorAll('[role="dialog"] img')].every(x => x.complete && x.naturalWidth > 0));
    const text = await dialog.innerText(); for (const term of ['运行状态', '执行结果', 'QQ 送达']) assert(text.includes(term));
    await dialog.locator('img').first().click(); assert.equal(await page.getByRole('dialog').count(), 2);
    await page.keyboard.press('Escape'); assert.equal(await page.getByRole('dialog').count(), 1);
    await page.keyboard.press('Escape'); assert.equal(await page.getByRole('dialog').count(), 0);
    assert(!page.url().includes('taskId'));
  });
  await run('navigation-back-and-refresh', async page => {
    await page.goto(base + '/?mode=demo'); await page.getByTestId('nav-item-models').click(); await page.getByTestId('nav-item-system').click();
    await page.goBack(); assert(new URL(page.url()).searchParams.get('tab') === 'models');
    await page.reload(); await page.getByTestId('models-container').waitFor();
  });
  await run('modal-keyboard-and-secret', async page => {
    await page.goto(base + '/?mode=demo&tab=models');
    const opener = page.getByRole('button', { name: '添加服务商' }); await opener.click();
    const dialog = page.getByRole('dialog'); const title = dialog.getByLabel('服务商名称', { exact: true });
    await title.fill(''); await title.pressSequentially('keyboard-test', { delay: 50 });
    assert.equal(await title.inputValue(), 'keyboard-test', 'normal typing must retain focus');
    const key = dialog.locator('input[type=password]'); await key.fill('qa-secret-never-persist');
    const storage = await page.evaluate(() => JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage } }));
    assert(!storage.includes('qa-secret-never-persist')); assert(!page.url().includes('qa-secret'));
    await page.keyboard.press('Escape'); assert.equal(await page.getByRole('dialog').count(), 0);
    assert(await opener.evaluate(el => document.activeElement === el), 'restore original opener focus');
    await opener.click(); assert.equal(await page.getByRole('dialog').locator('input[type=password]').inputValue(), '');
  });
  for (const scenario of ['error-401', 'error-429', 'error-timeout', 'empty']) await run('discovery-' + scenario, async page => {
    await page.goto(base + '/?mode=demo&tab=models'); await page.getByRole('button', { name: '添加服务商' }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel(/API Base URL/).fill('https://' + scenario + '.invalid/v1');
    await dialog.getByRole('button', { name: /拉取模型|获取可用模型/ }).click();
    const text = await dialog.innerText();
    assert(scenario === 'empty' ? /没有|未返回|为空|未检索|0 个/.test(text) : scenario === 'error-timeout' ? /超时/.test(text) : text.includes(scenario.slice(6)));
    const manual = dialog.getByRole('button', { name: /手动/ }).first(); assert(await manual.isVisible(), 'manual model fallback available after failed/empty discovery');
  });
  await run('planned-harness-unavailable', async page => {
    await page.goto(base + '/?mode=demo&tab=models'); await page.getByRole('button', { name: 'Harness 注册表', exact: true }).click();
    assert((await page.locator('main').innerText()).includes('DeepSeek'));
    assert(await page.getByRole('button', { name: /尚未接入.*不可用/ }).isDisabled());
  });
  await run('manual-model-save-after-discovery-error', async page => {
    await page.goto(base + '/?mode=demo&tab=models'); await page.getByRole('button', { name: '添加服务商' }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('协议类型', { exact: true }).selectOption('custom');
    await dialog.getByRole('button', { name: '获取可用模型', exact: true }).click();
    assert(/未适配|不支持|未实现|不提供/.test(await dialog.innerText()), 'custom protocol discovery must be explicit');
    await dialog.getByLabel('协议类型', { exact: true }).selectOption('openai_compatible');
    await dialog.getByLabel(/API Base URL/).fill('https://error-401.invalid/v1');
    await dialog.getByRole('button', { name: '获取可用模型', exact: true }).click();
    await dialog.getByRole('button', { name: '手动指定模型 ID', exact: true }).click();
    await dialog.locator('#provider-manual-model').fill('qa-manual-model'); await dialog.getByRole('button', { name: '确认选用', exact: true }).click();
    assert((await dialog.innerText()).includes('unverified'));
    await dialog.locator('#provider-target-profile').selectOption('profile-default-admin'); await dialog.getByRole('button', { name: '保存服务商', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' }); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    assert((await page.locator('main').innerText()).includes('qa-manual-model'));
  });
  await run('profile-validation-503-visible', async page => {
    const state = await liveApi(page, { failValidation: true });
    await page.goto(base + '/?mode=live&tab=models');
    await page.getByRole('button', { name: /模型配置.*Profiles/ }).click(); await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    await page.getByRole('button', { name: /验证并保存/ }).click();
    await page.getByText('QA validation unavailable', { exact: true }).waitFor();
    assert.equal(state.calls.filter(c => c.method === 'PUT').length, 0); assert.equal(await page.getByRole('dialog').count(), 1);
  });
  await run('live-discover-select-save-profile', async page => {
    const state = await liveApi(page);
    await page.goto(base + '/?mode=live&tab=models'); await page.getByRole('button', { name: '添加服务商' }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('服务商名称', { exact: true }).fill('QA Provider');
    await dialog.getByLabel(/API Base URL/).fill('https://api.qa.invalid/v1');
    await dialog.locator('#provider-website-url').fill('https://www.qa.invalid');
    await dialog.locator('input[type=password]').fill('qa-test-key-not-real');
    await dialog.getByRole('button', { name: '获取可用模型', exact: true }).click();
    await dialog.getByLabel('按模型名称或 ID 实时过滤', { exact: true }).fill('qa-fetched');
    await dialog.getByText('QA Fetched Model', { exact: true }).click();
    await dialog.locator('#provider-target-profile').selectOption('profile-default-admin');
    await dialog.getByRole('button', { name: '保存服务商', exact: true }).click(); await dialog.waitFor({ state: 'hidden' });
    const discover = state.calls.find(c => c.path === '/providers/discover'); assert.equal(discover.method, 'POST');
    assert.equal(discover.body.baseUrl, 'https://api.qa.invalid/v1'); assert.equal(discover.body.websiteUrl, 'https://www.qa.invalid');
    assert.equal(discover.headers['x-csrf-token'], F.MOCK_BOOTSTRAP.csrfToken);
    const saved = state.calls.find(c => c.method === 'PUT' && c.path === '/profiles/profile-default-admin');
    assert(saved, 'selected model must reach profile update'); assert.equal(saved.body.modelId, 'qa-fetched-model'); assert.equal(saved.body.providerId, 'qa-provider');
    assert.equal(state.profiles[0].effectiveSessionModelId, F.MOCK_PROFILES[0].effectiveSessionModelId);
    await page.getByRole('button', { name: /模型配置.*Profiles/ }).click(); assert((await page.locator('main').innerText()).includes('qa-fetched-model'));
    await page.screenshot({ path: path.join(output, 'model-saved-profile.png'), fullPage: true });
  });
  await run('harness-switch-saves-default', async page => {
    const state = await liveApi(page); await page.goto(base + '/?mode=live&tab=models');
    await page.getByRole('button', { name: 'Harness 注册表', exact: true }).click();
    await page.getByRole('button', { name: '设为默认执行器', exact: true }).nth(1).click();
    await page.getByRole('dialog').locator('#migration-target-profile').selectOption('profile-default-admin');
    await page.getByRole('button', { name: '校验并保存配置', exact: true }).click();
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    const update = state.calls.find(c => c.method === 'PUT' && c.path === '/profiles/profile-default-admin');
    assert(update); assert.equal(update.body.harnessId, 'claude_code');
    assert.equal(state.profiles[0].effectiveSessionHarnessId, F.MOCK_PROFILES[0].effectiveSessionHarnessId);
    assert.equal(state.profiles[0].applicationStatus, 'future_only');
  });
  await run('stale-discovery-response-discarded', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/providers/discover', async route => {
      await new Promise(r => setTimeout(r, 600));
      await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ source: 'remote', models: [{ id: 'STALE-MODEL', name: 'STALE-MODEL', capabilities: [] }], observedAt: new Date().toISOString() }) }).catch(() => {});
    });
    await page.goto(base + '/?mode=live&tab=models'); await page.getByRole('button', { name: '添加服务商' }).click();
    const dialog = page.getByRole('dialog'); await dialog.getByRole('button', { name: '获取可用模型', exact: true }).click();
    await dialog.getByLabel(/API Base URL/).fill('https://changed.qa.invalid/v1'); await page.waitForTimeout(850);
    assert(!(await dialog.innerText()).includes('STALE-MODEL'));
  });
  await run('live-profile-no-fixture-model-list', async page => {
    await liveApi(page); await page.goto(base + '/?mode=live&tab=models');
    await page.getByRole('button', { name: /模型配置.*Profiles/ }).click(); await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    assert.equal(await page.getByRole('dialog').locator('#profile-model-select').count(), 0, 'undiscovered Live provider cannot receive demo choices');
  });
  await run('knowledge-create-conflict-edit-delete', async page => {
    await page.goto(base + '/?mode=demo&tab=knowledge'); await page.getByRole('button', { name: '新增资料条目', exact: true }).click();
    await page.getByRole('dialog').locator('#knowledge-title').fill('QA transient note');
    await page.getByRole('dialog').locator('#knowledge-content').fill('Synthetic local browser test only.');
    await page.getByRole('button', { name: '保存资料版本', exact: true }).click(); await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByLabel('搜索知识库', { exact: true }).fill('QA transient note');
    const row = page.locator('table tbody tr').filter({ hasText: 'QA transient note' }); await row.waitFor();
    const id = (await row.innerText()).match(/ID:\s*(\S+)/)[1];
    await row.getByRole('button', { name: '编辑条目 QA transient note', exact: true }).click();
    await page.locator('#knowledge-title').fill('QA transient note edited'); await page.locator('#knowledge-conflict-simulate').check();
    await page.getByRole('button', { name: '保存资料版本', exact: true }).click();
    await page.getByRole('dialog').getByText(/409 版本并发冲突警告/).waitFor();
    assert((await row.innerText()).includes('QA transient note')); assert(!(await row.innerText()).includes('note edited'));
    await page.keyboard.press('Escape'); await row.getByRole('button', { name: '编辑条目 QA transient note', exact: true }).click();
    await page.locator('#knowledge-title').fill('QA transient note edited'); await page.getByRole('button', { name: '保存资料版本', exact: true }).click();
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await row.getByRole('button', { name: '删除条目 QA transient note edited', exact: true }).click();
    const remove = page.getByRole('button', { name: '彻底执行删除', exact: true }); assert(await remove.isDisabled());
    await page.locator('#delete-confirm-input').fill('wrong-id'); assert(await remove.isDisabled());
    await page.locator('#delete-confirm-input').fill(id); await remove.click(); await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByText('未查询到相关资料条目', { exact: true }).waitFor();
  });
  await run('mobile-navigation-and-task-cards', async page => {
    await page.setViewportSize({ width: 390, height: 844 }); await page.goto(base + '/?mode=demo');
    await page.getByRole('button', { name: '打开侧边导航菜单', exact: true }).click();
    const nav = page.getByRole('dialog', { name: '手机端导航抽屉' }); await nav.getByTestId('nav-item-tasks').click();
    await nav.waitFor({ state: 'hidden' });
    await page.getByText('task-20260920-001', { exact: true }).filter({ visible: true }).click();
    await page.getByRole('dialog').waitFor(); assert.equal(await page.getByRole('dialog').locator('img').count(), 4);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
  });
  await run('task-filter-refresh-and-search', async page => {
    await page.goto(base + '/?mode=demo&tab=tasks');
    await page.getByLabel('搜索任务', { exact: true }).fill('task-20260920-003');
    await page.waitForTimeout(100); assert.equal(await page.locator('table tbody tr').count(), 1);
    await page.reload(); await page.locator('table tbody tr').waitFor();
    assert.equal(await page.locator('table tbody tr').count(), 1); assert((await page.locator('table tbody tr').innerText()).includes('task-20260920-003'));
  });
  await run('live-disconnected-no-demo', async page => {
    await page.route('**/admin/api/v1/**', route => route.abort('connectionfailed'));
    await page.goto(base + '/?mode=demo'); await page.getByRole('button', { name: /切换至生产/ }).click();
    await page.getByRole('button', { name: '登录控制台', exact: true }).waitFor();
    await page.waitForTimeout(500);
    const text = await page.locator('body').innerText();
    assert(!text.includes('管理员 (admin)')); assert(!text.includes('Remote Harness\nActive'));
    assert(!text.includes('task-20260920-002'));
    assert(/未连接|无法连接|断开|连接失败|未连通/.test(text));
  });
  await run('desktop-monitor-records-show-receipts-without-actions', async page => {
    const state = await liveApi(page);
    await page.route('**/admin/api/v1/devices', route => route.fulfill({ json: { ...F.MOCK_DEVICE_STATE, desktopMonitoring: monitoringFixture() } }));
    await page.goto(base + '/?mode=live&tab=devices');
    const card = page.getByTestId('desktop-monitoring'); await card.waitFor();
    assert((await card.innerText()).includes('后台运行中'));
    const active = page.getByTestId('desktop-watch-qa-watch-active');
    assert((await active.innerText()).includes('继续请求已确认 2 次'));
    assert((await active.innerText()).includes('续接待核对 1 次'));
    assert((await active.innerText()).includes('通知待核对 1 条'));
    assert((await page.getByTestId('desktop-watch-qa-watch-ended').innerText()).includes('本轮已结束'));
    assert.equal(await card.getByRole('button').count(), 0);
    assert.equal(state.calls.filter(c => c.method !== 'GET').length, 0);
  });
  await run('desktop-monitor-stopped-worker-cannot-claim-watching', async page => {
    await liveApi(page); const monitor = monitoringFixture(); monitor.workerState = 'stopped';
    await page.route('**/admin/api/v1/devices', route => route.fulfill({ json: { ...F.MOCK_DEVICE_STATE, desktopMonitoring: monitor } }));
    await page.goto(base + '/?mode=live&tab=devices');
    await page.getByTestId('desktop-monitoring').getByText('后台未运行', { exact: true }).waitFor();
    const row = page.getByTestId('desktop-watch-qa-watch-active');
    assert((await row.innerText()).includes('等待后台恢复'));
    assert(!/监控中/.test(await row.innerText()));
  });
  await run('desktop-monitor-unavailable-is-not-empty-or-healthy', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/devices', route => route.fulfill({ json: { ...F.MOCK_DEVICE_STATE, desktopMonitoring: { available: false, workerState: 'unknown', watches: [], message: '暂时无法读取监控状态' } } }));
    await page.goto(base + '/?mode=live&tab=devices');
    const card = page.getByTestId('desktop-monitoring'); await card.getByText('状态未核对', { exact: true }).waitFor();
    assert(!(await card.innerText()).includes('暂无已登记'));
    assert(await page.getByRole('heading', { name: F.MOCK_DEVICE_STATE.nodes[0].name, exact: true }).isVisible());
  });
  await run('desktop-monitor-poll-updates-without-replaying', async page => {
    const state = await liveApi(page); await page.clock.install(); const monitor = monitoringFixture();
    await page.route('**/admin/api/v1/devices', route => route.fulfill({ json: { ...F.MOCK_DEVICE_STATE, desktopMonitoring: monitor } }));
    await page.goto(base + '/?mode=live&tab=devices'); await page.getByTestId('desktop-monitoring').waitFor();
    monitor.watches[0].resumeUnconfirmed = 0; monitor.watches[0].resumeConfirmed = 3; monitor.watches[0].connectionUnconfirmed = true;
    await page.clock.fastForward(15500);
    const row = page.getByTestId('desktop-watch-qa-watch-active');
    await row.getByText('等待连接恢复', { exact: true }).waitFor();
    assert((await row.innerText()).includes('继续请求已确认 3 次'));
    assert(!(await row.innerText()).includes('续接待核对 1 次'));
    assert.equal(state.calls.filter(c => c.method !== 'GET').length, 0);
  });
  await run('desktop-monitor-refresh-failure-keeps-records-but-clears-live-badge', async page => {
    await liveApi(page); await page.clock.install(); let fail = false;
    await page.route('**/admin/api/v1/devices', route => fail ? route.abort('connectionfailed')
      : route.fulfill({ json: { ...F.MOCK_DEVICE_STATE, desktopMonitoring: monitoringFixture() } }));
    await page.goto(base + '/?mode=live&tab=devices'); await page.getByTestId('desktop-monitoring').waitFor();
    fail = true; await page.clock.fastForward(15500);
    const card = page.getByTestId('desktop-monitoring'); await card.getByText('状态未核对', { exact: true }).waitFor();
    assert((await page.getByTestId('desktop-watch-qa-watch-active').innerText()).includes('状态待核对'));
    assert(!(await card.innerText()).includes('后台运行中'));
  });
  await run('desktop-monitor-mobile-long-title-and-themes', async page => {
    await liveApi(page); await page.setViewportSize({ width: 390, height: 844 }); const monitor = monitoringFixture();
    monitor.watches[0].title = 'long-thread-title-'.repeat(6);
    await page.route('**/admin/api/v1/devices', route => route.fulfill({ json: { ...F.MOCK_DEVICE_STATE, desktopMonitoring: monitor } }));
    await page.goto(base + '/?mode=live&tab=devices');
    const card = page.getByTestId('desktop-monitoring'); await card.waitFor();
    for (const theme of ['light', 'dark']) {
      if (await page.locator('html').getAttribute('data-theme') !== theme) await page.getByTestId('theme-toggle').click();
      await page.waitForTimeout(250); await card.scrollIntoViewIfNeeded();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      await card.screenshot({ path: path.join(output, `desktop-monitors-mobile-${theme}.png`) });
    }
  });
  await run('devices-visible-auto-refresh-read-only', async page => {
    const state = await liveApi(page);
    await page.clock.install();
    const devices = clone(F.MOCK_DEVICE_STATE);
    let reads = 0;
    await page.route('**/admin/api/v1/devices', route => {
      reads++; return route.fulfill({ json: devices });
    });
    await page.goto(base + '/?mode=live&tab=devices');
    await page.getByTestId('devices-container').waitFor();
    devices.nodes[0].name = 'QA refreshed executor'; devices.nodes[0].status = 'offline';
    await page.clock.fastForward(15500);
    await page.getByRole('heading', { name: 'QA refreshed executor', exact: true }).waitFor();
    assert(reads >= 2);
    assert((await page.getByTestId('device-refresh-status').innerText()).includes('自动更新'));
    assert.equal(state.calls.filter(c => c.method !== 'GET').length, 0);
  });
  await run('devices-refresh-error-keeps-data-and-recovers', async page => {
    await liveApi(page); await page.clock.install();
    let fail = false;
    await page.route('**/admin/api/v1/devices', route => fail
      ? route.fulfill({ status: 503, json: { error: { code: 'TEMPORARY', message: 'QA temporary device failure' } } })
      : route.fulfill({ json: F.MOCK_DEVICE_STATE }));
    await page.goto(base + '/?mode=live&tab=devices');
    await page.getByTestId('devices-container').waitFor();
    fail = true; await page.clock.fastForward(15500);
    await page.getByTestId('device-refresh-status').filter({ hasText: '刷新失败' }).waitFor();
    assert(await page.getByRole('heading', { name: F.MOCK_DEVICE_STATE.nodes[0].name, exact: true }).isVisible());
    assert((await page.getByTestId('device-refresh-status').innerText()).includes('上次数据'));
    await page.screenshot({ path: path.join(output, 'devices-refresh-error-day.png'), fullPage: true });
    fail = false; await page.getByRole('button', { name: '探活刷新', exact: true }).click();
    await page.getByTestId('device-refresh-status').filter({ hasText: '自动更新' }).waitFor();
  });
  await run('devices-slow-refresh-keeps-cards-and-does-not-overlap', async page => {
    await liveApi(page); await page.clock.install();
    await page.goto(base + '/?mode=live&tab=devices'); await page.getByTestId('devices-container').waitFor();
    let reads = 0, release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route('**/admin/api/v1/devices', async route => {
      reads++; await gate; await route.fulfill({ json: F.MOCK_DEVICE_STATE });
    });
    const pendingRead = page.waitForRequest(r => r.url().endsWith('/devices'));
    await page.getByRole('button', { name: '探活刷新', exact: true }).click();
    await pendingRead;
    assert(await page.getByTestId('devices-container').isVisible(), 'manual refresh must retain known cards');
    assert(await page.getByRole('button', { name: '探活刷新', exact: true }).isDisabled());
    await page.clock.fastForward(15500); assert.equal(reads, 1, 'poll must not overlap a manual refresh');
    release();
    await page.getByRole('button', { name: '探活刷新', exact: true }).waitFor();
  });
  await run('devices-hidden-tab-pauses-and-resumes', async page => {
    await liveApi(page); await page.clock.install(); let reads = 0;
    await page.route('**/admin/api/v1/devices', route => { reads++; return route.fulfill({ json: F.MOCK_DEVICE_STATE }); });
    await page.goto(base + '/?mode=live&tab=devices'); await page.getByTestId('devices-container').waitFor();
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    const before = reads; await page.clock.fastForward(45000); assert.equal(reads, before);
    const next = page.waitForResponse(r => r.url().endsWith('/devices'));
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await next; assert.equal(reads, before + 1);
    await page.getByTestId('nav-item-tasks').click(); const left = reads;
    await page.clock.fastForward(45000); assert.equal(reads, left, 'leaving Devices stops polling');
  });
  await run('devices-warning-is-not-healthy-and-lease-unknown-is-not-zero', async page => {
    await liveApi(page); const devices = clone(F.MOCK_DEVICE_STATE);
    devices.nodes[0].status = 'warning';
    devices.keepAwakeLease = { ...devices.keepAwakeLease, known: false, active: false, remainingMinutes: 0 };
    await page.route('**/admin/api/v1/devices', route => route.fulfill({ json: devices }));
    await page.goto(base + '/?mode=live&tab=devices'); await page.getByTestId('devices-container').waitFor();
    await page.getByText('需要关注 (warning)', { exact: true }).waitFor();
    await page.getByTestId('lease-remaining').getByText('未知', { exact: true }).waitFor();
    assert(await page.getByRole('button', { name: /续订租约/ }).isDisabled());
  });
  await run('devices-read-timeout-recovers-without-mutation', async page => {
    const state = await liveApi(page); await page.clock.install();
    await page.goto(base + '/?mode=live&tab=devices'); await page.getByTestId('devices-container').waitFor();
    await page.route('**/admin/api/v1/devices', () => {});
    const read = page.waitForRequest(r => r.url().endsWith('/devices'));
    await page.getByRole('button', { name: '探活刷新', exact: true }).click(); await read;
    await page.clock.fastForward(15500);
    await page.clock.fastForward(16000);
    await page.getByTestId('device-refresh-status').filter({ hasText: '读取后端数据超时' }).waitFor();
    assert(await page.getByTestId('devices-container').isVisible());
    await page.route('**/admin/api/v1/devices', route => route.fulfill({ json: F.MOCK_DEVICE_STATE }));
    await page.getByRole('button', { name: '探活刷新', exact: true }).click();
    await page.getByTestId('device-refresh-status').filter({ hasText: '自动更新' }).waitFor();
    assert.equal(state.calls.filter(c => c.method !== 'GET').length, 0);
  });
  await run('devices-old-live-response-cannot-overwrite-demo', async page => {
    await liveApi(page);
    await page.goto(base + '/?mode=live&tab=devices'); await page.getByTestId('devices-container').waitFor();
    let release; const gate = new Promise(resolve => { release = resolve; });
    await page.route('**/admin/api/v1/devices', async route => {
      await gate; const late = clone(F.MOCK_DEVICE_STATE); late.nodes[0].name = 'STALE_LIVE_NODE';
      await route.fulfill({ json: late });
    });
    const read = page.waitForRequest(r => r.url().endsWith('/devices'));
    await page.getByRole('button', { name: '探活刷新', exact: true }).click(); await read;
    await page.getByRole('button', { name: '切换回演示环境', exact: true }).click();
    await page.getByTestId('device-refresh-status').filter({ hasText: '演示数据' }).waitFor();
    const reply = page.waitForResponse(r => r.url().endsWith('/devices')); release(); await reply;
    await page.waitForTimeout(100);
    assert.equal(await page.getByRole('heading', { name: 'STALE_LIVE_NODE', exact: true }).count(), 0);
  });
  await run('devices-initial-failure-manual-retry', async page => {
    await liveApi(page); let fail = true;
    await page.route('**/admin/api/v1/devices', route => fail
      ? route.abort('connectionfailed') : route.fulfill({ json: F.MOCK_DEVICE_STATE }));
    await page.goto(base + '/?mode=live&tab=devices');
    await page.getByRole('button', { name: '重试连接', exact: true }).waitFor();
    fail = false; await page.getByRole('button', { name: '重试连接', exact: true }).click();
    await page.getByTestId('devices-container').waitFor();
  });
  await run('viewer-cannot-mutate', async page => {
    const state = await liveApi(page, { viewer: true });
    await page.goto(base + '/?mode=live&tab=devices');
    await page.getByRole('button', { name: /续订租约/ }).waitFor();
    assert(await page.getByRole('button', { name: /续订租约/ }).isDisabled());
    await page.getByTestId('nav-item-conversations').click(); await page.getByRole('button', { name: '发送消息' }).waitFor();
    assert(await page.getByRole('button', { name: '发送消息' }).isDisabled());
    const stop = page.getByRole('button', { name: '提前结束观察' }); if (await stop.count()) assert(await stop.isDisabled());
    assert.equal(state.calls.filter(c => c.method !== 'GET').length, 0);
  });
  await run('optional-live-controls-disabled-until-integrated', async page => {
    const state = await liveApi(page);
    await page.goto(base + '/?mode=live&tab=devices');
    await page.getByRole('button', { name: /续订租约/ }).waitFor(); assert(await page.getByRole('button', { name: /续订租约/ }).isDisabled());
    await page.getByTestId('nav-item-conversations').click(); await page.getByRole('button', { name: '发送消息' }).waitFor();
    assert(await page.getByRole('button', { name: '发送消息' }).isDisabled());
    const stop = page.getByRole('button', { name: '提前结束观察' }); if (await stop.count()) assert(await stop.isDisabled());
    assert.equal(state.calls.filter(c => c.method !== 'GET').length, 0);
  });
  for (const outcome of ['pending', 'lost']) await run('operation-' + outcome + '-no-repeat', async page => {
    const state = await liveApi(page, { actionResponse: outcome });
    await page.goto(base + '/?mode=live&tab=tasks&taskId=task-20260920-003');
    const stop = page.getByRole('button', { name: /终止任务/ }); await stop.waitFor(); await stop.click();
    await page.waitForTimeout(1800);
    assert(await stop.isDisabled(), 'unknown receipt must keep mutation disabled');
    const posts = state.calls.filter(c => c.path.endsWith('/actions'));
    assert.equal(posts.length, 1); assert(posts[0].body.requestId);
    assert(!String(posts[0].body.turnId || '').startsWith('msg-'), 'QQ message ID is not a harness turn ID');
    await page.keyboard.press('Escape'); await page.getByTestId('nav-item-system').click(); await page.getByTestId('nav-item-tasks').click();
    await page.getByText('task-20260920-003', { exact: true }).filter({ visible: true }).first().click();
    assert(await page.getByRole('button', { name: /终止任务/ }).isDisabled(), 'uncertainty survives navigation');
    assert.equal(state.calls.filter(c => c.path.endsWith('/actions')).length, 1);
  });
  await run('mobile-pages-fit', async page => {
    await page.setViewportSize({ width: 390, height: 844 });
    for (const tab of tabs) {
      await page.goto(base + '/?mode=demo&tab=' + tab); await page.locator('main h2').first().waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `${tab} overflow`);
      await page.screenshot({ path: path.join(output, `mobile-${tab}.png`), fullPage: true });
    }
  });
  await run('theme-default-and-persistence', async (page, context) => {
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.goto(base + '/?mode=demo&tab=models');
    const toggle = page.getByTestId('theme-toggle');
    await toggle.waitFor();
    assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
    await page.waitForFunction(() => getComputedStyle(document.querySelector('header')).backgroundColor === 'rgb(255, 255, 255)');
    assert.equal(await page.locator('header').evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(255, 255, 255)');
    assert.equal(await page.locator('html').evaluate(el => getComputedStyle(el).colorScheme), 'light');
    await toggle.focus(); await page.keyboard.press('Enter');
    await page.getByRole('button', { name: '切换到日间模式', exact: true }).waitFor();
    assert.equal(await page.locator('html').getAttribute('data-theme'), 'dark');
    assert.equal(new URL(page.url()).searchParams.get('tab'), 'models');
    await page.reload();
    await page.getByRole('button', { name: '切换到日间模式', exact: true }).waitFor();
    assert.equal(await page.locator('header').evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(11, 17, 30)');
    const other = await context.newPage(); await other.goto(base + '/?mode=demo');
    await other.getByRole('button', { name: '切换到日间模式', exact: true }).click();
    await page.getByRole('button', { name: '切换到夜间模式', exact: true }).waitFor();
    assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
    await other.close();
  });
  await run('theme-storage-unavailable', async page => {
    await page.addInitScript(() => {
      Storage.prototype.getItem = () => { throw new DOMException('Storage disabled', 'SecurityError'); };
      Storage.prototype.setItem = () => { throw new DOMException('Storage disabled', 'SecurityError'); };
    });
    await page.goto(base + '/?mode=demo'); await page.getByTestId('theme-toggle').waitFor();
    assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
    await page.getByTestId('theme-toggle').click();
    await page.getByRole('button', { name: '切换到日间模式', exact: true }).waitFor();
    await page.reload(); await page.getByTestId('theme-toggle').waitFor();
    assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
  });
  await run('theme-invalid-preference', async page => {
    await page.addInitScript(() => localStorage.setItem('qq-agent-theme', 'invalid'));
    await page.goto(base + '/?mode=demo'); await page.getByTestId('theme-toggle').waitFor();
    assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
  });
  await run('theme-seven-pages-desktop-mobile', async page => {
    for (const theme of ['light', 'dark']) {
      await page.goto(base + '/?mode=demo'); await page.getByTestId('theme-toggle').waitFor();
      if (await page.locator('html').getAttribute('data-theme') !== theme) await page.getByTestId('theme-toggle').click();
      for (const [label, width, height] of [['desktop',1440,1000], ['mobile',390,844]]) {
        await page.setViewportSize({ width, height });
        for (const tab of tabs) {
          await page.goto(base + '/?mode=demo&tab=' + tab); await page.locator('main h2').first().waitFor();
          assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `${theme} ${tab} ${width}px overflow`);
          await page.screenshot({ path: path.join(output, `${theme}-${label}-${tab}.png`), fullPage: true });
        }
      }
    }
  });

  await run('viewport-owned-scrollbar-and-fixed-header', async page => {
    for (const size of [{ width: 1280, height: 720 }, { width: 390, height: 844 }, { width: 768, height: 600 }]) {
      await page.setViewportSize(size);
      await page.goto(base + '/?mode=demo'); await page.getByTestId('workbench-container').waitFor();
      const before = await page.evaluate(() => {
        const main = document.querySelector('main'); return { headerTop: document.querySelector('header').getBoundingClientRect().top, height: main.clientHeight, content: main.scrollHeight, documentHeight: document.documentElement.scrollHeight, viewport: innerHeight };
      });
      assert(before.content > before.height, 'workbench must overflow inside main, not stretch main');
      assert(before.documentHeight <= before.viewport + 1, 'body must not steal main scrolling');
      await page.locator('main').hover(); await page.mouse.wheel(0, 700);
      await page.waitForFunction(() => document.querySelector('main').scrollTop > 0);
      const after = await page.evaluate(() => ({ body: scrollY, headerTop: document.querySelector('header').getBoundingClientRect().top, gutter: getComputedStyle(document.querySelector('main')).scrollbarGutter }));
      assert.equal(after.body, 0); assert.equal(after.headerTop, before.headerTop); assert.equal(after.gutter, 'stable');
      await page.screenshot({ path: path.join(output, `scroll-${size.width}.png`) });
    }
  });
  await run('short-viewport-modal-and-mobile-navigation', async page => {
    await page.setViewportSize({ width: 390, height: 500 });
    await page.goto(base + '/?mode=demo&tab=models');
    await page.getByRole('button', { name: '打开侧边导航菜单' }).click();
    await page.getByRole('dialog', { name: '手机端导航抽屉' }).waitFor();
    await page.keyboard.press('Escape'); assert.equal(await page.getByRole('dialog').count(), 0);
    await page.getByRole('button', { name: '添加服务商', exact: true }).click();
    const dialog = page.getByRole('dialog');
    const scroll = dialog.locator('.console-scroll');
    assert(await scroll.evaluate(el => el.scrollHeight > el.clientHeight), 'long modal must have an inner scroll area');
    await scroll.evaluate(el => { el.scrollTop = el.scrollHeight; });
    const save = dialog.getByRole('button', { name: '保存服务商', exact: true });
    assert(await save.isVisible());
    const bounds = await save.boundingBox(); assert(bounds.y + bounds.height < 500, 'footer is reachable without scrolling the document');
    await page.screenshot({ path: path.join(output, 'mobile-short-modal.png') });
  });
  await run('task-history-navigation-and-clear-filter', async page => {
    await page.goto(base + '/?mode=demo&tab=tasks');
    await page.getByRole('button', { name: '查看任务 task-20260920-001 详情', exact: true }).click();
    await page.getByRole('dialog').waitFor();
    await page.goBack(); await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByLabel('搜索任务', { exact: true }).fill('no-such-task-qa');
    await page.getByRole('button', { name: '清除过滤', exact: true }).click();
    assert(!new URL(page.url()).searchParams.has('q'), 'clear must remove URL filter too');
    await page.reload(); await page.getByLabel('搜索任务', { exact: true }).waitFor();
    assert.equal(await page.getByLabel('搜索任务', { exact: true }).inputValue(), '');
  });
  await run('offline-and-degraded-never-green', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/overview', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...F.MOCK_OVERVIEW, componentHealth: ['offline', 'degraded', 'unknown'].map(status => ({ name: status, status, summary: 'QA transport state', lastCheckTime: new Date().toISOString() })) }) }));
    await page.goto(base + '/?mode=live'); await page.getByTestId('workbench-container').waitFor();
    for (const status of ['offline', 'degraded', 'unknown']) {
      const row = page.locator(`[data-health-status="${status}"]`); assert(!(await row.innerText()).includes('正常')); assert.equal(await row.locator('.text-emerald-400').count(), 0);
    }
  });
  await run('capability-failure-blocks-profile-save', async page => {
    const state = await liveApi(page, { capabilityFailure: true });
    await page.goto(base + '/?mode=live&tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    await page.getByRole('button', { name: '验证并保存策略', exact: true }).click();
    await page.getByRole('dialog').getByText('验证失败', { exact: true }).waitFor();
    assert.equal(state.calls.filter(call => call.method === 'PUT').length, 0);
    assert((await page.getByRole('dialog').innerText()).includes('工具调用'));
  });
  await run('profile-history-restore-versioned', async page => {
    const state = await liveApi(page);
    await page.goto(base + '/?mode=live&tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '历史配置', exact: true }).first().click();
    await page.getByRole('button', { name: '恢复 v1', exact: true }).click(); await page.getByRole('dialog').waitFor({ state: 'hidden' });
    const restore = state.calls.find(call => call.path.endsWith('/restore'));
    assert.equal(restore.body.historyVersion, 1); assert.equal(restore.body.expectedVersion, F.MOCK_PROFILES[0].version);
  });
  await run('qr-expired-displays-recovery-action', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/qq/login', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ configured: true, isLogin: false, isOffline: false, accountMatches: null, expectedAccount: 'QA', qrImageUrl: '/admin/api/v1/qq/login/qr', observedAt: new Date().toISOString() }) }));
    await page.route('**/admin/api/v1/qq/login/qr?*', route => route.fulfill({ status: 410, body: '' }));
    await page.goto(base + '/?mode=live&tab=system');
    await page.getByText('二维码已失效或暂时无法读取，请刷新后重试。', { exact: true }).waitFor();
    assert(await page.getByRole('button', { name: '刷新登录二维码', exact: true }).isEnabled());
    assert.equal(await page.getByAltText('机器人 QQ 登录二维码').count(), 0, 'broken QR image removed');
  });

  await run('workbench-quick-search-survives-reload', async page => {
    await page.goto(base + '/?mode=demo');
    await page.getByPlaceholder('快速检索任务 ID / 发送人 / 标题...').fill('task-20260920-001');
    await page.getByRole('button', { name: '检索', exact: true }).click();
    assert.equal(new URL(page.url()).searchParams.get('q'), 'task-20260920-001');
    await page.reload(); await page.getByLabel('搜索任务', { exact: true }).waitFor();
    assert.equal(await page.getByLabel('搜索任务', { exact: true }).inputValue(), 'task-20260920-001');
  });
  await run('task-timing-observed-and-missing', async page => {
    await liveApi(page);
    await page.route('**/admin/api/v1/tasks/task-20260920-001', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...F.MOCK_TASKS[0], executionProfile: { providerId: 'qa-provider', modelId: 'qa-model', harnessId: 'codex', profileVersion: 4 }, timing: { phase: 'completed', totalMs: 65000, queueMs: 0, preparationMs: null, executionMs: 62000, deliveryMs: 1000, timeToFirstOutputMs: null, toolCallCount: 2, runtimeSubmissionCount: 1, sharedRun: true } }) }));
    await page.goto(base + '/?mode=live&tab=tasks&taskId=task-20260920-001');
    const timing = page.getByTestId('task-timing'); await timing.waitFor();
    const text = await timing.innerText(); assert(text.includes('1 分 5 秒')); assert(text.includes('0 ms')); assert(text.includes('尚无记录')); assert(text.includes('共享执行轮次')); assert(text.includes('实际配置 v4'));
  });

  await run('qq-offline-and-unconfigured-no-misleading-actions', async page => {
    await liveApi(page);
    let login = { configured: true, isLogin: false, isOffline: true, accountMatches: false, expectedAccount: 'QA', observedAt: new Date().toISOString() };
    await page.route('**/admin/api/v1/qq/login', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify(login) }));
    await page.goto(base + '/?mode=live&tab=system'); await page.getByTestId('qq-login-card').waitFor();
    await page.getByText('已有离线登录会话，请先检查 QQ 连接；不会重新登录或切换账号。', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '刷新登录二维码', exact: true }).count(), 0);
    assert(!(await page.getByTestId('qq-login-card').innerText()).includes('当前登录账号与配置账号不一致'));
    login = { ...login, configured: false };
    await page.getByRole('button', { name: '检查登录状态', exact: true }).click();
    await page.getByTestId('qq-login-card').getByText('未配置', { exact: true }).waitFor();
    assert(!(await page.getByTestId('qq-login-card').innerText()).includes('当前登录账号与配置账号不一致'));
  });
  await run('profile-inputs-match-harness-contract', async page => {
    await liveApi(page);
    await page.goto(base + '/?mode=live&tab=models'); await page.getByRole('button', { name: /模型配置.*Profiles/ }).click();
    await page.getByRole('button', { name: '调整配置', exact: true }).first().click();
    assert(await page.locator('#profile-label').isDisabled()); assert(await page.locator('#profile-scope').isDisabled());
    assert(await page.locator('#profile-reasoning').isDisabled()); assert.equal(await page.locator('#profile-reasoning-effort option[value="off"]').count(), 0);
  });
  fs.writeFileSync(path.join(output, 'regression.json'), JSON.stringify({ testedAt: new Date().toISOString(), base, results }, null, 2));
  await browser.close();
  process.exitCode = results.some(x => !x.passed) ? 1 : 0;
})().catch(e => { console.error(e); process.exitCode = 1; browser?.close(); });
