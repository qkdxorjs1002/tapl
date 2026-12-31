const { test, before, beforeEach, after } = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { mkdtempSync, mkdirSync, rmSync, readFileSync, writeFileSync, realpathSync } = require('node:fs');
const { tmpdir } = require('node:os');
const path = require('node:path');
const { chromium } = require('@playwright/test');

let server, browser, origin, python;
const { fixture, startViewer } = require('../fixtures/viewer.cjs');
const workspace = realpathSync(mkdtempSync(path.join(tmpdir(), 'tapl-workbench-')));
const secondWorkspace = path.join(workspace, 'second');
const startServer = extra => startViewer(python, workspace, extra, workspace);
before(async () => {
  python = process.env.TAPL_PYTHON || path.resolve(__dirname, '../../../tapl/.venv/bin/python');
  const started = await startServer(); server = started.process; origin = started.url;
  const seeded = spawnSync(python, [fixture, '--workspace', secondWorkspace, '--seed-only'], { encoding: 'utf8' });
  assert.equal(seeded.status, 0, seeded.stderr);
  browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' });
});
beforeEach(() => {
  // Display preferences now belong to the shared fixture config, not each page's storage.
  for (const folder of [workspace, secondWorkspace]) {
    const result = spawnSync(python, ['-c', 'import sys; from pathlib import Path; from taplctl.settings import SettingsService; s=SettingsService(Path(sys.argv[1])); d=s.get(); s.save({"viewer.language":"auto","viewer.layout":"auto"}, d["revision"])', folder], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: path.resolve(__dirname, '../../../tapl') } });
    assert.equal(result.status, 0, result.stderr);
  }
});

async function isolatedPage(options) {
  const page = await browser.newPage(options);
  // These suites exercise workspace behavior; keep the public release check deterministic.
  await page.route('https://api.github.com/repos/qkdxorjs1002/tapl/releases/latest', route =>
    route.fulfill({json: {tag_name: require('../../package.json').version, draft: false, prerelease: false}}));
  return page;
}

after(async () => { await browser?.close(); if (server && server.exitCode === null && server.signalCode === null) { const done = new Promise(resolve => server.once('exit', resolve)); server.kill(); await done; } rmSync(workspace, { recursive: true, force: true }); });
async function shot(page, name) {
  const directory = process.env.TAPL_SCREENSHOT_DIR;
  if (directory) { mkdirSync(directory, { recursive: true }); await page.screenshot({ path: path.join(directory, `${name}.png`), animations: 'disabled' }); }
}

async function openPage() {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'ko-KR' });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(origin);
  await page.locator('.wb-run-mindmap').waitFor();
  return { page, errors };
}

async function setLanguage(page, locale) {
  await page.locator('[data-wb-focus="nav:settings"]').click();
  const language = page.locator('[id="setting-viewer.language"]'); await language.waitFor();
  if (await language.inputValue() !== locale) {
    await language.selectOption(locale);
    await page.locator('.wb-settings-savebar button[type=submit]').click();
    await page.waitForFunction(expected => document.documentElement.lang === expected, locale);
  }
  await page.locator('.wb-back-layer .wb-back').click();
}

function readSettings() {
  const result = spawnSync(python, ['-c', 'import json,sys; from pathlib import Path; from taplctl.settings import SettingsService; print(json.dumps(SettingsService(Path(sys.argv[1])).get()))', workspace], {
    encoding: 'utf8', env: { ...process.env, PYTHONPATH: path.resolve(__dirname, '../../../tapl') }
  });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}

async function assertSettingsFields(page) {
  const labels = await page.locator('.wb-settings-field-copy > label, .wb-settings-field-copy > .wb-settings-field-label')
    .evaluateAll(elements => elements.map(element => element.htmlFor || element.id.replace(/-label$/, '')));
  assert.deepEqual(labels.sort(), readSettings().fields.map(field => `setting-${field.key}`).sort());
}

test('RUN tabs keep titles and identifiers on separate lines at every screen size', { timeout: 60000 }, async () => {
  const longSlug = 'long-run-slug-'.repeat(12);
  for (const locale of ['ko', 'en']) {
    const page = await isolatedPage({ viewport: { width: 1440, height: 900 }, locale });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.route('**/api/message', async route => {
      const response = await route.fetch();
      const payload = await response.json();
      const snapshot = payload.view?.status ?? payload.view?.snapshot ?? payload.view?.context;
      const selectedRun = snapshot?.active_run ?? snapshot?.run;
      for (const run of [selectedRun, ...(snapshot?.active_runs ?? [])].filter(Boolean)) {
        run.request_summary = (locale === 'ko' ? '긴 제목의 RUN 탭 배치 검증 ' : 'Long RUN tab layout verification ').repeat(8);
        run.slug = run.session_id === 'second-owner' ? longSlug : 'active';
      }
      await route.fulfill({ response, json: payload });
    });
    try {
      await page.goto(origin);
      await page.waitForLoadState('networkidle');
      await page.locator('.wb-run-mindmap').waitFor();
      await setLanguage(page, locale);
      const identifiers = await page.locator('.wb-run-tab-meta').allTextContents();
      assert.ok(identifiers.includes(longSlug), 'fixture includes an overflowing slug');
      assert.ok(identifiers.some(value => value.length === 8), 'fixture includes a short RUN ID');

      for (const width of [320, 390, 768, 1024, 1440]) {
        await page.setViewportSize({ width, height: 900 });
        await page.waitForFunction(mobile => document.querySelector('.tapl-workbench')?.dataset.mobile === String(mobile), width <= 800);
        const layouts = await page.locator('.wb-run-tab').evaluateAll(tabs => tabs.map(tab => {
          const title = tab.querySelector('.wb-run-tab-title');
          const text = title.querySelector('span:last-of-type');
          const meta = tab.querySelector('.wb-run-tab-meta');
          return {
            tab: tab.getBoundingClientRect().toJSON(),
            title: title.getBoundingClientRect().toJSON(),
            meta: meta.getBoundingClientRect().toJSON(),
            metaText: meta.textContent,
            titleTruncated: text.scrollWidth > text.clientWidth && getComputedStyle(text).textOverflow === 'ellipsis',
            metaTruncated: meta.scrollWidth > meta.clientWidth && getComputedStyle(meta).textOverflow === 'ellipsis'
          };
        }));
        assert.equal(layouts.length, 2);
        for (const layout of layouts) {
          const context = `${locale}, ${width}px`;
          assert.ok(layout.title.bottom <= layout.meta.top, `${context}: identifier stays below the title`);
          for (const line of [layout.title, layout.meta]) {
            assert.ok(line.left >= layout.tab.left && line.right <= layout.tab.right + 1, `${context}: line stays inside tab width`);
            assert.ok(line.top >= layout.tab.top && line.bottom <= layout.tab.bottom, `${context}: line stays inside tab height`);
          }
          assert.ok(layout.titleTruncated, `${context}: long title keeps its ellipsis`);
        }
        assert.ok(layouts.some(layout => layout.metaText === longSlug && layout.metaTruncated), `${locale}, ${width}px: long slug keeps its ellipsis`);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        await shot(page, `run-tabs-${locale}-${width}`);
      }

      await page.setViewportSize({ width: 390, height: 900 });
      await page.locator('.wb-run-tab').first().focus();
      await page.keyboard.press('End');
      await page.waitForFunction(() => document.querySelectorAll('.wb-run-tab')[1]?.getAttribute('aria-selected') === 'true');
      await page.locator('.wb-run-tab').nth(1).focus();
      await page.keyboard.press('Home');
      await page.waitForFunction(() => document.querySelector('.wb-run-tab')?.getAttribute('aria-selected') === 'true');
      assert.deepEqual(errors, []);
    } finally {
      await page.unrouteAll({ behavior: 'wait' });
      await page.close();
    }
  }
});

async function openSettings(page) {
  await page.locator('[data-wb-focus="nav:settings"]').click();
  // Move off the hover rail before using the first column of settings.
  await page.mouse.move(page.viewportSize().width - 20, 30);
  await page.locator('[data-sidebar-expanded="false"]').waitFor({ state: 'attached' });
}

test('settings folds nested groups independently and keeps invalid drafts and profile identity', { timeout: 30000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await openSettings(page);
    const codex = page.locator('[aria-labelledby="settings-section-subagents"]');
    const section = codex.locator(':scope > summary');
    const models = page.locator('[id="setting-subagents.models"]');
    const modelGroup = codex.locator('.wb-settings-field-wide').filter({ has: models });
    const groupTitle = modelGroup.locator(':scope > summary');
    const save = page.locator('.wb-settings-savebar button[type=submit]');
    await models.waitFor();
    assert.equal(await page.locator('.wb-settings-fields details:not([open])').count(), 0);
    await section.press('Enter');
    assert.equal(await models.isVisible(), false);
    assert.equal(await page.locator('[id="setting-clients.claude-code.subagents.models"]').isVisible(), true);
    assert.equal(await save.isDisabled(), true);
    await section.press('Space');

    const addModel = models.getByRole('button', { name: /모델 추가/ });
    await addModel.click();
    const rows = models.locator('.wb-settings-repeater');
    await rows.first().locator('input').first().fill('same-id');
    await addModel.click();
    const second = rows.nth(1);
    await second.locator('input').first().fill('same-id');
    await second.locator('.wb-settings-nested-title').click();
    await second.locator(':scope > summary').click();
    await groupTitle.click();
    await section.click();
    assert.equal(await section.locator('.wb-settings-warning').isVisible(), true);
    assert.equal(await save.isDisabled(), true);
    await section.click();
    assert.equal(await models.isVisible(), false);
    assert.equal(await groupTitle.locator('.wb-settings-warning').isVisible(), true);
    await groupTitle.click();
    assert.equal(await rows.first().locator('input').first().isVisible(), true);
    assert.equal(await second.locator('input').first().isVisible(), false);
    await second.locator(':scope > summary').click();
    assert.equal(await second.locator('input').first().inputValue(), 'same-id');
    assert.equal(await second.locator('.wb-settings-list').isVisible(), false);
    await second.locator('.wb-settings-nested-title').click();
    assert.equal(await second.locator('.wb-settings-list').isVisible(), true);

    const profiles = codex.locator('[id="setting-subagents.profiles"] .wb-settings-repeater');
    assert.match(await profiles.first().locator('.wb-settings-nested-help').innerText(), /허용 모델 중에서 선택/);
    const firstTitle = profiles.first().locator(':scope > summary');
    const firstName = await profiles.first().locator('input').first().inputValue();
    await profiles.first().locator('.wb-settings-nested-title').click();
    await firstTitle.click();
    await profiles.nth(1).getByRole('button', { name: '위로 이동' }).click();
    assert.equal(await profiles.first().locator('input').first().isVisible(), true);
    const moved = profiles.nth(1);
    assert.equal(await moved.locator('input').first().isVisible(), false);
    await moved.locator(':scope > summary').click();
    assert.equal(await moved.locator('input').first().inputValue(), firstName);
    assert.equal(await moved.locator('.wb-settings-add').isVisible(), false);
    await moved.locator('.wb-settings-nested-title').click();
    assert.equal(await moved.locator('.wb-settings-add').isVisible(), true);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('settings explains both update choices and how to re-enable them after clearing profiles', { timeout: 30000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await openSettings(page);
    const follow = page.getByRole('checkbox', { name: '업데이트 시 새 기본 프로필 자동 적용' });
    const help = page.locator(`[id="${await follow.getAttribute('aria-describedby')}"]`);
    assert.match(await help.innerText(), /직접 해제한 프로필은 계속 꺼져/);
    await follow.uncheck();
    assert.match(await help.innerText(), /지금 선택한 프로필만 사용/);
    await page.getByRole('button', { name: '전체 해제', exact: true }).click();
    assert.ok(await follow.isDisabled());
    assert.match(await help.innerText(), /하나 이상 선택/);
    await page.getByRole('checkbox', { name: '모니터링', exact: true }).check();
    await follow.check();
    assert.doesNotMatch(await help.innerText(), /하나 이상 선택/);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('settings edits all CLI sections, saves model/profile changes together, and confirms reset', { timeout: 60000 }, async () => {
  const { page, errors } = await openPage();
  const configPath = path.join(workspace, '.tapl/config.toml');
  try {
    await openSettings(page);
    await page.locator('[id="setting-search.max_results"]').waitFor();
    assert.equal(await page.locator('.wb-topbar .wb-language-menu').count(), 0);
    await assertSettingsFields(page);
    const delivery = page.getByRole('combobox', { name: '행동 지시 상세 수준' });
    assert.equal(await delivery.inputValue(), 'adaptive');
    assert.deepEqual(await delivery.locator('option').allTextContents(), ['자동 조절', '전문']);
    const profile = page.locator('[id="setting-subagents.profiles"] .wb-settings-repeater').first();
    const profileTitle = profile.locator(':scope > summary');
    await profileTitle.click();
    await page.locator('[id="setting-viewer.language"]').selectOption('en');
    await page.locator('.wb-settings-savebar button[type=submit]').click();
    await page.waitForFunction(() => document.documentElement.lang === 'en');
    const follow = page.getByRole('checkbox', { name: 'Automatically enable new default profiles on update' });
    const help = page.locator(`[id="${await follow.getAttribute('aria-describedby')}"]`);
    assert.match(await help.innerText(), /Profiles you turned off stay off/);
    assert.match(await help.innerText(), /only the profiles you selected/);
    assert.equal(await profile.locator('input').first().isVisible(), false);
    await profileTitle.click();
    const field = key => page.locator(`[id="setting-${key}"]`);
    await field('behavior.profiles-verification').uncheck();
    await page.getByRole('combobox', { name: 'Instruction detail' }).selectOption({ label: 'Full' });
    await field('workflow.authoring_detail').selectOption('normal');
    await field('recall.enabled').uncheck();
    await field('search.mode').selectOption('bm25');
    await field('search.max_results').fill('27');
    await field('search.hybrid_semantic_ratio').fill('0.4');
    await field('search.semantic_provider').selectOption('local');
    await field('search.searchd_model_idle_timeout_seconds').fill('0');
    const origins = field('viewer.allowed_origins');
    await origins.getByRole('button', { name: /Add entry/ }).click();
    await origins.locator('input').fill('https://settings.example.invalid');
    await field('subagents.setup_complete').check();
    await field('subagents.preference').fill('Keep independent verification.');
    const models = field('subagents.models');
    await models.getByRole('button', { name: /Add model/ }).click();
    await models.getByLabel('Model ID', { exact: true }).fill('qa-model.with.dot');
    await models.getByRole('button', { name: /Add entry/ }).click();
    await models.locator('.wb-settings-list input').fill('high');
    assert.match(await profile.locator('.wb-settings-nested-help').innerText(), /allowed model supported/);
    await profile.getByRole('button', { name: /Add candidate/ }).click();
    assert.equal(await profile.locator('.wb-settings-nested-help').count(), 0);
    await profile.locator('.wb-settings-candidate input').nth(0).fill('qa-model.with.dot');
    await profile.locator('.wb-settings-candidate input').nth(1).fill('high');
    const claude = field('clients.claude-code.subagents.models');
    await claude.getByRole('button', { name: /Add model/ }).click();
    await claude.getByLabel('Model ID', { exact: true }).fill('inherit');
    await field('clients.claude-code.subagents.setup_complete').check();
    await field('clients.claude-code.subagents.strategy').selectOption('balanced');
    await page.locator('[aria-labelledby="settings-section-subagents"] > summary').click();
    assert.equal(await models.isVisible(), false);
    await page.locator('.wb-settings-savebar button[type=submit]').click();
    await page.getByText('Configuration saved.', { exact: true }).waitFor();
    const saved = readSettings();
    assert.equal(saved.values['behavior.delivery'], 'full');
    assert.deepEqual(saved.values['behavior.profiles'], saved.defaults['behavior.profiles'].filter(id => id !== 'verification'));
    assert.equal(saved.values['search.max_results'], 27);
    assert.equal(saved.values['recall.enabled'], false);
    assert.deepEqual(saved.values['subagents.models'], { 'qa-model.with.dot': ['high'] });
    assert.deepEqual(saved.values['subagents.profiles'][0].candidates, [{ model: 'qa-model.with.dot', reasoning_effort: 'high' }]);
    assert.deepEqual(saved.values['clients.claude-code.subagents.models'], { inherit: [] });
    const prior = readFileSync(configPath, 'utf8');
    await page.getByRole('button', { name: 'Reset all to defaults', exact: true }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Cancel', exact: true }).click();
    assert.equal(readFileSync(configPath, 'utf8'), prior);
    await page.getByRole('button', { name: 'Reset all to defaults', exact: true }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Reset configuration', exact: true }).click();
    await page.waitForFunction(() => document.getElementById('setting-viewer.language').value === 'auto');
    const reset = readSettings(); assert.deepEqual(reset.values, reset.defaults); assert.deepEqual(reset.overrides, []);
    assert.match(readFileSync(configPath, 'utf8'), /# Isolated Viewer fixture/); assert.match(readFileSync(configPath, 'utf8'), /keep = "fixture"/);
    assert.equal(await field('viewer.language').inputValue(), 'auto');
    await page.reload(); await page.locator('.wb-run-mindmap').waitFor();
    assert.equal(await page.locator('html').getAttribute('lang'), 'ko');
    await openSettings(page); await field('search.max_results').waitFor();
    assert.equal(await delivery.inputValue(), 'adaptive');
    assert.equal(await field('behavior.profiles-verification').isChecked(), true);
    assert.equal(await field('search.max_results').inputValue(), '12');
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('floating Back stays outside page scrolling on settings and contained reading pages', { timeout: 30000 }, async () => {
  const { page, errors } = await openPage();
  try {
    const back = page.locator('.wb-back-layer > .wb-back');
    const scroll = page.locator('.wb-page-scroll');
    const assertAnchored = async () => {
      await back.waitFor();
      await page.waitForFunction(() => !document.querySelector('.wb-back-layer > .wb-back')?.getAnimations().some(animation => animation.playState === 'running'));
      const start = await back.boundingBox();
      await scroll.evaluate(el => el.scrollTop = el.scrollHeight);
      assert.ok(await scroll.evaluate(el => el.scrollTop > 0), 'the page actually scrolls');
      const end = await back.boundingBox();
      assert.ok(Math.abs(start.x - end.x) < 1 && Math.abs(start.y - end.y) < 1, 'Back stays at its floating anchor');
      assert.ok(end.x >= 0 && end.x + end.width <= (await page.viewportSize()).width, 'Back stays inside the viewport');
      assert.equal(await scroll.locator('.wb-back').count(), 0, 'scroll containment never captures Back');
      assert.equal(await back.count(), 1, 'hidden settings do not duplicate Back');
    };
    await openSettings(page);
    await page.locator('.wb-settings-savebar').waitFor();
    await page.mouse.move(1200, 900);
    await assertAnchored();
    await shot(page, 'settings-floating-back-light');
    await back.click();
    await page.locator('.wb-run-mindmap').waitFor();
    await page.locator('.wb-mm-node[data-kind=task] button').first().press('Enter');
    await page.locator('.wb-record-page').waitFor();
    await page.setViewportSize({ width: 390, height: 700 });
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.mobile === 'true');
    await assertAnchored();
    await shot(page, 'record-floating-back-mobile');
    await back.focus();
    await page.keyboard.press('Enter');
    await page.locator('.wb-run-mindmap').waitFor();
    assert.equal(await back.count(), 0);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('settings retains invalid and conflicting drafts, restores pages, and keeps controls in short viewports', { timeout: 45000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await openSettings(page);
    const input = page.locator('[id="setting-search.max_results"]'); await input.waitFor();
    await input.fill('0'); assert.equal(await page.locator('.wb-settings-savebar button[type=submit]').isDisabled(), true);
    assert.equal(await input.getAttribute('aria-invalid'), 'true');
    await input.fill('25');
    await page.locator('[data-wb-focus="nav:tasks"]').click(); await page.locator('.wb-tasks-table').waitFor();
    await openSettings(page); assert.equal(await input.inputValue(), '25');
    const configPath = path.join(workspace, '.tapl/config.toml');
    writeFileSync(configPath, readFileSync(configPath, 'utf8')+'\n# changed in another editor\n');
    await page.locator('.wb-settings-savebar button[type=submit]').click();
    await page.locator('.wb-settings-error').waitFor(); assert.equal(await input.inputValue(), '25');
    await page.locator('.wb-settings-error button').click();
    await page.getByRole('dialog').getByRole('button').first().click(); assert.equal(await input.inputValue(), '25');
    await page.locator('.wb-settings-error button').click(); await page.getByRole('dialog').getByRole('button').last().click();
    await page.waitForFunction(() => document.getElementById('setting-search.max_results').value === '12');
    for (const locale of ['en', 'ko']) {
      const language = page.locator('[id="setting-viewer.language"]'); await language.waitFor();
      if (await language.inputValue() !== locale) {
        await language.selectOption(locale);
        await page.locator('.wb-settings-savebar button[type=submit]').click();
        await page.waitForFunction(expected => document.documentElement.lang === expected, locale);
      }
      for (const theme of ['light', 'dark']) {
        if (await page.locator('html').getAttribute('data-tapl-theme') !== theme) await page.locator('[data-wb-focus="theme-toggle"]').click();
        for (const [width, height] of [[1440, 1000], [1100, 420], [390, 740]]) {
          await page.setViewportSize({ width, height }); await page.mouse.move(width-10, 30); await page.waitForTimeout(100);
          await page.locator('.wb-page-scroll').evaluate(el => el.scrollTop=0);
          const bar = await page.locator('.wb-settings-savebar').boundingBox();
          assert.ok(bar.y >= 72 && bar.y+bar.height <= height, `visible Save controls: ${width}x${height}`);
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
          await shot(page, `settings-${locale}-${theme}-${width}x${height}`);
        }
      }
      await page.setViewportSize({ width: 1440, height: 1000 });
    }
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('settings works without an active RUN and keeps unsaved inputs through background hydration', { timeout: 30000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1280, height: 800 }, locale: 'ko-KR' });
  let overview;
  await page.route('**/api/message', async route => {
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'overview') {
      Object.assign(payload.view.status, { active_run: null, active_runs: [], plans: [], tasks: [], findings: [], task_counts: {} });
      overview = structuredClone(payload);
    }
    await route.fulfill({ response, json: payload });
  });
  try {
    await page.goto(origin); await page.waitForLoadState('networkidle');
    await openSettings(page);
    const input = page.locator('[id="setting-search.max_results"]'); await input.waitFor(); await input.fill('19');
    await page.evaluate(payload => window.postMessage({ ...payload, type: 'view:update' }, '*'), overview);
    assert.equal(await input.inputValue(), '19');
    assert.equal(await page.locator('[data-wb-focus="nav:settings"]').getAttribute('aria-current'), 'page');
    await assertSettingsFields(page);
  } finally { await page.close(); }
});

test('glass flow follows executing paths, highlights related tubes without restarting, and stops on status refresh', { timeout: 45000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'ko-KR' });
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  let overview;
  await page.route('**/api/message', async route => {
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'overview') {
      if (!overview) {
        const s = payload.view.status, plan = s.plans[0], task = s.tasks[0];
        s.active_run.status = 'active';
        s.plans = [1, 2].map(i => ({ ...plan, id: 90000+i, stable_id: `PLAN-90${i}`, status: 'Finalized', title: `Flow plan ${i}` }));
        s.tasks = ['In Progress', 'Completed', 'Blocked', 'Pending', 'In Progress'].map((status, i) => ({
          ...task, id: 91001+i, stable_id: `TASK-90${i+1}`, status, title: `Flow task ${i+1}`,
          spec_id: i === 4 ? null : s.plans[i === 3 ? 1 : 0].stable_id
        }));
        s.task_counts = { 'In Progress': 2, Completed: 1, Blocked: 1, Pending: 1 };
        overview = structuredClone(payload);
      } else if (payload.view.status.active_run?.id === overview.view.status.active_run.id) {
        payload.view.status = structuredClone(overview.view.status);
      }
    }
    await route.fulfill({ response, json: payload });
  });
  const publish = async () => page.evaluate(payload => window.postMessage({ ...payload, type: 'view:update' }, '*'), overview);
  try {
    await page.goto(origin); await page.waitForLoadState('networkidle');
    const map = page.locator('.wb-run-mindmap'); await map.waitFor();
    await page.mouse.move(1400, 30);
    await page.waitForFunction(() => document.querySelectorAll('.wb-mm-flow').length === 3);
    const activeKeys = await map.locator('g[data-flow=running]').evaluateAll(groups => groups.map(group =>
      JSON.parse(group.dataset.to).find(value => typeof value === 'string' && /^(PLAN|TASK)-/.test(value))).sort());
    assert.deepEqual(activeKeys, ['PLAN-901', 'TASK-901', 'TASK-905']);
    const follow = map.locator('.wb-mm-follow');
    assert.equal(await follow.getAttribute('aria-pressed'), 'true');
    assert.equal(await map.locator('g[data-flow=running].wb-mm-edge-active').count(), 3, 'following highlights every executing ancestor path');
    assert.equal(await map.locator('[data-kind=task].wb-mm-emphasis').count(), 2);
    assert.equal(await map.locator('[data-kind=task].wb-mm-dim').count(), 3, 'fitted PLAN does not highlight idle siblings');
    const idlePulses = () => map.locator('g[data-to]:not([data-flow]) > .wb-mm-pulse').evaluateAll(nodes => nodes.every(node => +getComputedStyle(node).opacity === 0));
    assert.ok(await idlePulses());
    const flow = map.locator('.wb-mm-flow').first();
    const before = await flow.evaluate(node => node.style.getPropertyValue('--mm-flow-progress'));
    const beforeDash = await flow.locator('.wb-mm-flow-core').evaluate(node => getComputedStyle(node).strokeDashoffset);
    await page.waitForTimeout(100);
    assert.notEqual(await flow.evaluate(node => node.style.getPropertyValue('--mm-flow-progress')), before);
    assert.notEqual(await flow.locator('.wb-mm-flow-core').evaluate(node => getComputedStyle(node).strokeDashoffset), beforeDash, 'the light travels along the tube');
    await map.locator('[data-kind=task] button').filter({ hasText: 'Flow task 2' }).hover();
    await page.waitForTimeout(300);
    assert.equal(await map.locator('g[data-flow=running]').count(), 3, 'hovering a completed task does not start its flow');
    assert.ok((await map.locator('g[data-flow=running][data-to*="TASK-901"]').getAttribute('class')).includes('wb-mm-edge-dim'), 'direct hover takes priority over automatic highlight');
    assert.ok(await idlePulses());
    assert.ok(await map.locator('g[data-flow=running]').evaluateAll(groups => groups.every(group => {
      const d = group.querySelector('.wb-mm-edge').getAttribute('d');
      return [...group.querySelectorAll('.wb-mm-glass-path')].every(path => path.getAttribute('d') === d);
    })), 'tube and light follow the displaced curve together');
    await page.mouse.move(1400, 30); await page.waitForTimeout(700);
    assert.equal(await map.locator('g[data-flow=running].wb-mm-edge-active').count(), 3, 'leaving restores automatic highlight');
    await map.locator('[data-kind=task] button').filter({ hasText: 'Flow task 2' }).focus();
    assert.equal(await map.locator('[data-kind=task].wb-mm-emphasis').count(), 1, 'direct focus takes priority');
    await map.focus();
    assert.equal(await map.locator('g[data-flow=running].wb-mm-edge-active').count(), 3, 'leaving focus restores automatic highlight');
    await follow.click();
    assert.equal(await map.locator('.wb-mm-emphasis, .wb-mm-edge-active, .wb-mm-dim, .wb-mm-edge-dim').count(), 0, 'OFF clears automatic highlight');
    const runningSelector = 'g[data-flow=running][data-to*="TASK-901"]';
    const runningTask = map.locator(runningSelector);
    const waitForTube = active => page.waitForFunction(({ selector, active }) => {
      const group = document.querySelector(`.wb-run-mindmap ${selector}`);
      return group && group.classList.contains('wb-mm-edge-active') === active &&
        !group.classList.contains('wb-mm-edge-dim') &&
        !group.getAnimations({ subtree: true }).some(animation =>
          animation instanceof CSSTransition && (animation.pending || animation.playState === 'running'));
    }, { selector: runningSelector, active }, { timeout: 5000 });
    const taskButton = map.locator('[data-kind=task] button').filter({ hasText: 'Flow task 1' });
    const tubeStyle = () => runningTask.evaluate(group => {
      const style = selector => getComputedStyle(group.querySelector(selector));
      return { stroke: style('.wb-mm-edge').stroke, width: parseFloat(style('.wb-mm-edge').strokeWidth),
        glow: style('.wb-mm-flow-glow').stroke, glowWidth: parseFloat(style('.wb-mm-flow-glow').strokeWidth),
        reflection: +style('.wb-mm-tube-reflection').strokeOpacity };
    });
    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => document.documentElement.dataset.taplTheme = theme, theme);
      await waitForTube(false); await shot(page, `glass-flow-${theme}`);
      const baseline = await tubeStyle();
      const pulse = runningTask.locator('.wb-mm-flow');
      const progress = await pulse.evaluate(node => { node.__retainedFlow = true; return node.style.getPropertyValue('--mm-flow-progress'); });
      await taskButton.hover(); await waitForTube(true);
      const highlighted = await tubeStyle();
      assert.notEqual(highlighted.stroke, baseline.stroke, `${theme} running tube uses related emphasis`);
      assert.ok(highlighted.width > baseline.width && highlighted.glowWidth > baseline.glowWidth);
      assert.notEqual(highlighted.glow, baseline.glow, 'travelling light inherits the same emphasis');
      assert.ok(highlighted.reflection > baseline.reflection);
      assert.ok(await pulse.evaluate(node => node.__retainedFlow), 'emphasis retains the flowing element');
      assert.notEqual(await pulse.evaluate(node => node.style.getPropertyValue('--mm-flow-progress')), progress, 'flow continues while highlighted');
      assert.equal(await map.locator('g[data-flow=running]').count(), 3); assert.ok(await idlePulses());
      assert.ok((await map.locator('g[data-flow=running][data-to*="TASK-905"]').getAttribute('class')).includes('wb-mm-edge-dim'));
      await shot(page, `glass-flow-highlight-${theme}`);
      await page.mouse.move(1400, 30); await waitForTube(false);
      assert.equal((await tubeStyle()).stroke, baseline.stroke, 'leaving restores the ordinary running tube');
    }
    for (const mode of ['vscode-high-contrast', 'vscode-high-contrast-light']) {
      await page.evaluate(mode => {
        delete document.documentElement.dataset.taplTheme; document.body.className = mode;
        document.body.style.setProperty('--vscode-textLink-foreground', '#ffff00');
      }, mode);
      await map.focus(); await waitForTube(false); const baseline = await tubeStyle();
      await taskButton.focus(); await waitForTube(true);
      assert.notEqual((await tubeStyle()).stroke, baseline.stroke, `${mode} keyboard focus highlights the tube`);
      assert.equal(await runningTask.locator('.wb-mm-flow-glow').evaluate(node => getComputedStyle(node).display), 'none');
      await map.focus();
    }
    await page.evaluate(() => { document.body.className = ''; document.body.style.removeProperty('--vscode-textLink-foreground'); document.documentElement.dataset.taplTheme = 'light'; });
    await page.emulateMedia({ reducedMotion: 'reduce' }); await page.waitForTimeout(100);
    assert.ok(await map.locator('.wb-mm-flow, .wb-mm-pulse').evaluateAll(nodes => nodes.every(node => getComputedStyle(node).display === 'none')));
    const stopped = await flow.evaluate(node => node.style.getPropertyValue('--mm-flow-progress'));
    await page.waitForTimeout(150);
    assert.equal(await flow.evaluate(node => node.style.getPropertyValue('--mm-flow-progress')), stopped);
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    overview.view.status.tasks.forEach(task => { task.status = 'Completed'; });
    overview.view.status.task_counts = { Completed: 5 }; await publish();
    await page.waitForFunction(() => document.querySelectorAll('.wb-mm-flow').length === 0);
    assert.ok(await map.locator('.wb-mm-pulse').evaluateAll(nodes => nodes.every(node => +getComputedStyle(node).opacity === 0)), 'completed paths leave no stale light');
    await follow.click();
    assert.equal(await map.locator('[data-kind=run].wb-mm-emphasis').count(), 1, 'planning follows its RUN ancestor');
    assert.equal(await map.locator('[data-kind=plan].wb-mm-emphasis').count(), 2, 'Finalized PLANs follow after executing TASKs finish');
    assert.equal(await map.locator('[data-kind=task].wb-mm-emphasis').count(), 0, 'planning highlights exclude completed descendants');
    overview.view.status.plans.forEach(plan => { plan.status = 'Completed'; }); await publish();
    await page.waitForFunction(() => document.querySelectorAll('.wb-run-mindmap [data-kind=plan].wb-mm-emphasis').length === 0);
    assert.equal(await map.locator('[data-kind=run].wb-mm-emphasis').count(), 1, 'RUN remains the fallback without a matching PLAN or TASK');
    overview.view.status.plans[0].status = 'In Progress'; await publish();
    await page.waitForFunction(() => document.querySelectorAll('.wb-run-mindmap [data-kind=plan].wb-mm-emphasis').length === 1);
    assert.equal(await map.locator('[data-kind=task].wb-mm-emphasis').count(), 0, 'PLAN fallback highlights ancestors without its idle descendants');
    overview.view.status.tasks[0].status = 'In Progress'; await publish();
    await page.waitForFunction(() => document.querySelectorAll('.wb-mm-flow').length === 2);
    assert.equal(await map.locator('[data-kind=task].wb-mm-emphasis').count(), 1, 'new executing TASK refreshes automatic highlight');
    overview.view.status.active_run.status = 'archived'; await publish();
    await page.waitForFunction(() => document.querySelectorAll('.wb-mm-flow').length === 0);
    assert.equal(await map.locator('.wb-mm-emphasis, .wb-mm-edge-active').count(), 0, 'ended RUN has no automatic highlight');
    await page.locator('[data-wb-focus="nav:memories"]').click(); await page.locator('.wb-memory-mindmap').waitFor();
    assert.equal(await page.locator('.wb-memory-mindmap .wb-mm-flow').count(), 0);
    assert.ok(await page.locator('.wb-memory-mindmap .wb-mm-pulse').evaluateAll(nodes => nodes.every(node => +getComputedStyle(node).opacity === 0)), 'active memories are not executing work');
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('large maps bound idle work, retain keyboard targets and refresh current graph geometry', { timeout: 60000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'ko-KR' });
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  let overview, memoryOverview;
  await page.addInitScript(() => {
    window.__mapSetups = 0;
    const Observer = window.ResizeObserver;
    window.ResizeObserver = class extends Observer {
      observe(target, options) { if (target.matches('.wb-mindmap')) window.__mapSetups++; return super.observe(target, options); }
    };
  });
  await page.route('**/api/message', async route => {
    const response = await route.fetch(), payload = await response.json();
    // Background polls must return the same snapshot as the latest simulated update.
    if (payload.view?.type === 'overview' && overview) {
      payload.view.status = structuredClone(overview.view.status);
    } else if (payload.view?.type === 'overview') {
      const s = payload.view.status, plan = s.plans[0], task = s.tasks[0];
      s.plans = Array.from({ length: 40 }, (_, i) => ({ ...plan, id: 100000+i, stable_id: `PLAN-${i+1}`, title: `Large plan ${i+1}`, status: 'Finalized' }));
      s.tasks = Array.from({ length: 1000 }, (_, i) => ({ ...task, id: 200000+i, stable_id: `TASK-${i+1}`, title: `Large task ${i+1}`, spec_id: s.plans[i%40].stable_id, status: 'Pending' }));
      s.task_counts = { Pending: 1000 }; overview = structuredClone(payload);
    }
    if (payload.view?.type === 'memories' && memoryOverview) {
      payload.view = structuredClone(memoryOverview.view);
    } else if (payload.view?.type === 'memories' && payload.view.memories.length) {
      const sample = payload.view.memories[0];
      payload.view.memories = Array.from({ length: 50 }, (_, i) => ({ ...sample, id: `large-memory-${i}`, source: { ...sample.source, run_id: `large-source-${i}`, title: `Large source ${i}` }, source_available: false, cue: Array.from({ length: 16 }, (_, j) => `cue ${i}-${j}`) }));
      payload.view.total = 50; payload.view.limit = 50;
      memoryOverview = structuredClone(payload);
    }
    await route.fulfill({ response, json: payload });
  });
  const idleWrites = () => page.locator('.wb-mindmap').evaluate(async host => {
    const counts = { node: 0, path: 0, pulse: 0, world: 0, light: 0 };
    const selectors = { node: '.wb-mm-node', path: '.wb-mm-edge, .wb-mm-glass-path', pulse: '.wb-mm-pulse, .wb-mm-flow', world: '.wb-mm-world', light: '.wb-mm-pointer-light' };
    const observer = new MutationObserver(records => {
      for (const { target } of records) for (const [key, selector] of Object.entries(selectors)) {
        if (target.matches(selector)) { counts[key]++; break; }
      }
    });
    observer.observe(host, { attributes: true, subtree: true, attributeFilter: ['style', 'd', 'cx', 'cy'] });
    await new Promise(resolve => setTimeout(resolve, 450)); observer.disconnect(); return counts;
  });
  try {
    await page.goto(origin); await page.waitForLoadState('networkidle'); await page.locator('.wb-run-mindmap').waitFor();
    for (const [kind, count] of [['run', 1041], ['memory', 901]]) {
      if (kind === 'memory') { await page.locator('[data-wb-focus="nav:memories"]').click(); await page.locator('.wb-memory-mindmap').waitFor(); }
      await page.mouse.move(1400, 40); await page.waitForTimeout(1000);
      const map = page.locator('.wb-mindmap');
      assert.equal(await map.locator('[data-mindmap-node]').count(), count, 'every keyboard target stays mounted');
      await map.locator('.wb-mm-world').evaluate(async world => {
        if (document.visibilityState !== 'visible') throw new Error('Idle measurement needs a visible page');
        await new Promise((resolve, reject) => {
          let previous = world.style.transform, settled = 0, samples = 0, unchangedSince = performance.now(), frame;
          const timeout = setTimeout(() => {
            cancelAnimationFrame(frame);
            reject(new Error(`Large-map camera did not settle before measuring idle writes (${samples} frames, ${settled} unchanged)`));
          }, 15000);
          const sample = time => {
            samples++;
            const current = world.style.transform;
            if (current === previous) settled++;
            else { settled = 0; unchangedSince = time; }
            previous = current;
            if (settled >= 3 && time - unchangedSince >= 250) { clearTimeout(timeout); resolve(); }
            else frame = requestAnimationFrame(sample);
          };
          frame = requestAnimationFrame(sample);
        });
      });
      const writes = await idleWrites();
      assert.equal(writes.node+writes.path+writes.world+writes.light, 0, `${kind}: settled geometry sleeps ${JSON.stringify(writes)}`);
      assert.equal(writes.pulse, 0, `${kind}: no executing work means no ambient flow writes`);
      const pulses = await map.locator('.wb-mm-pulse').evaluateAll(nodes => nodes.filter(node => +getComputedStyle(node).opacity > 0).length);
      assert.equal(pulses, 0, 'pending work and memories remain static');
      const setups = await page.evaluate(() => window.__mapSetups);
      assert.ok(setups > 0, 'viewport setup instrumentation is active');
      await page.evaluate(async payload => {
        for (let i = 0; i < 3; i++) {
          window.postMessage({ ...structuredClone(payload), type: 'view:update' }, '*');
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }
      }, kind === 'run' ? overview : memoryOverview);
      if (kind === 'run') {
        overview.view.status.tasks[0].body = 'Fresh record body';
        overview.view.status.tasks[0].title = 'Fresh task title';
      } else memoryOverview.view.memories[0].note = 'Fresh memory note';
      await page.evaluate(async payload => {
        window.postMessage({ ...payload, type: 'view:update' }, '*');
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      }, kind === 'run' ? overview : memoryOverview);
      assert.equal(await page.evaluate(() => window.__mapSetups), setups, `${kind}: identical and detail-only updates reuse viewport geometry`);
      assert.ok((await map.textContent()).includes(kind === 'run' ? 'Fresh task title' : 'Fresh memory note'), 'record content stays fresh while geometry is reused');
      await page.emulateMedia({ reducedMotion: 'reduce' }); await page.waitForTimeout(100);
      assert.deepEqual(await idleWrites(), { node: 0, path: 0, pulse: 0, world: 0, light: 0 });
      const last = map.locator('[data-kind=task] button, [data-kind=cue] button').last();
      await last.focus(); await page.waitForTimeout(60);
      const target = await last.boundingBox(), viewport = await map.boundingBox();
      assert.ok(target.x >= viewport.x && target.x+target.width <= viewport.x+viewport.width+1);
      assert.ok(target.y >= viewport.y && target.y+target.height <= viewport.y+viewport.height+1);
      if (kind === 'run') {
        // A polling snapshot moves retained keys; old cleanup must not restore their old coordinates.
        const next = structuredClone(overview), s = next.view.status;
        s.tasks = s.tasks.slice(0, 200); s.task_counts = { Pending: 200 };
        const source = require('esbuild').buildSync({ entryPoints: [path.resolve(__dirname, '../../src/webview/workbench/mindmap.ts')], bundle: true, platform: 'node', format: 'cjs', write: false }).outputFiles[0].text;
        const compiled = { exports: {} }; new Function('module', 'exports', source)(compiled, compiled.exports);
        const graph = compiled.exports.buildRunMindmap({ ...s, run: { ...s.active_run, source_db: s.active_run.source_db ?? s.source_db }, readonly: false });
        overview = next;
        await page.evaluate(payload => window.postMessage({ ...payload, type: 'view:update' }, '*'), overview);
        // React commits the retained nodes before the viewport effect restores their new positions.
        await page.waitForFunction(({ nodes, setups }) => {
          if (window.__mapSetups <= setups) return false;
          const expected = new Map(nodes.map(node => [node.key, node]));
          const elements = [...document.querySelectorAll('.wb-run-mindmap [data-mindmap-node]')];
          return elements.length === nodes.length && elements.every(element => {
            const node = expected.get(element.dataset.mindmapNode);
            const matrix = new DOMMatrix(getComputedStyle(element).transform);
            return node && Math.abs(matrix.e + element.offsetWidth / 2 - node.x) < .01 &&
              Math.abs(matrix.f + element.offsetHeight / 2 - node.y) < .01;
          });
        }, { nodes: graph.nodes.map(({key, x, y}) => ({key, x, y})), setups });
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const actual = await map.locator('[data-mindmap-node]').evaluateAll(nodes => nodes.map(node => {
          const m = new DOMMatrix(getComputedStyle(node).transform);
          return { key: node.dataset.mindmapNode, x: m.e+node.offsetWidth/2, y: m.f+node.offsetHeight/2 };
        }));
        const expected = new Map(graph.nodes.map(node => [node.key, node]));
        assert.equal(actual.length, expected.size);
        for (const node of actual) {
          const target = expected.get(node.key);
          assert.ok(target && Math.abs(node.x-target.x)<.01 && Math.abs(node.y-target.y)<.01,
            `current graph positions survive effect replacement: ${node.key} (${node.x}, ${node.y}) expected (${target?.x}, ${target?.y})`);
        }
      }
      await page.emulateMedia({ reducedMotion: 'no-preference' });
    }
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('icon navigation hides collapsed counts, expands over the map and preserves pinning and Explore focus', { timeout: 60000 }, async () => {
  const { page, errors } = await openPage();
  const shell = page.locator('.tapl-workbench'), sidebar = page.locator('.wb-sidebar');
  const pin = page.locator('[data-wb-focus="sidebar-pin"]');
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    assert.equal(await shell.getAttribute('data-sidebar-expanded'), 'false');
    assert.equal((await sidebar.boundingBox()).width, 64);
    const railBox = await sidebar.boundingBox();
    const aligned = await sidebar.locator('.wb-nav-button > .wb-icon:first-child, .wb-fold-trigger > .wb-icon:first-child, .wb-workspace-heading > button .wb-icon, .wb-management-actions > button .wb-icon').evaluateAll(icons => icons.map(icon => {
      const b = icon.getBoundingClientRect(), hit = icon.closest('button').getBoundingClientRect();
      return { label: icon.closest('button').getAttribute('aria-label'), center: b.x+b.width/2, width: hit.width, height: hit.height };
    }));
    assert.ok(aligned.length >= 9);
    for (const icon of aligned) {
      assert.ok(Math.abs(icon.center-railBox.x-railBox.width/2) <= 1, `collapsed icon ${JSON.stringify(icon)} must center at ${railBox.x+railBox.width/2}`);
      assert.ok(icon.width >= 44 && icon.height >= 44, 'collapsed targets stay operable');
    }
    const navIcon = await page.locator('[data-wb-focus="nav:current"] > .wb-icon').boundingBox();
    assert.equal(await page.locator('.wb-management-actions > button').count(),1);
    assert.equal(await page.locator('.wb-management-actions > button').getAttribute('aria-label'),'디버그');
    for (const selector of ['[data-wb-focus="workspace-picker"] .wb-icon', '.wb-management-actions > button .wb-icon']) {
      const icon = await page.locator(selector).boundingBox();
      assert.ok(Math.abs(icon.x+icon.width/2-navIcon.x-navIcon.width/2)<1, selector);
      assert.equal(icon.width,17); assert.equal(icon.height,17);
    }
    assert.equal(await page.locator('.wb-topbar .wb-language-menu').count(), 0);
    const pinBox = await pin.boundingBox();
    const theme = await page.locator('[data-wb-focus="theme-toggle"]').boundingBox();
    assert.ok(theme.x + theme.width <= pinBox.x, 'pin is the rightmost control after theme');
    assert.equal(await page.locator('.wb-mm-top-controls button[aria-pressed]').count(),1,'active RUN exposes its follow toggle');
    const tasks = page.locator('[data-wb-focus="nav:tasks"]');
    assert.equal(await page.locator('.wb-count-compact').count(),0);
    assert.equal(await tasks.locator('.wb-rail-count').isVisible(),false);
    assert.equal(await tasks.locator('.wb-count-full').textContent(), '24개');
    assert.ok((await tasks.getAttribute('aria-label')).includes('24개'));
    const canvas = await page.locator('.wb-run-mindmap').boundingBox();
    await tasks.hover();
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'true');
    assert.equal((await sidebar.boundingBox()).width, 256);
    assert.equal(await tasks.locator('.wb-rail-count').isVisible(),true);
    assert.equal(await tasks.locator('.wb-count-full').innerText(),'24개');
    assert.deepEqual(await page.locator('.wb-run-mindmap').boundingBox(), canvas, 'hover overlays rather than moves the canvas');
    await page.getByRole('tooltip').waitFor();
    assert.ok((await page.getByRole('tooltip').innerText()).includes('24개'));
    await sidebar.click({position:{x:16,y:4}});
    assert.equal(await shell.getAttribute('data-sidebar-expanded'),'true','inside clicks retain the expanded rail');
    await page.mouse.move(1000, 800);
    await page.waitForTimeout(250);
    assert.equal(await shell.getAttribute('data-sidebar-expanded'),'true','brief pointer departure keeps the panel open');
    await tasks.hover();
    await page.waitForTimeout(400);
    assert.equal(await shell.getAttribute('data-sidebar-expanded'),'true','re-entry cancels the pending collapse');
    await page.mouse.move(1000,800);
    assert.equal(await shell.getAttribute('data-sidebar-expanded'),'true');
    await page.mouse.down();
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'false',undefined,{timeout:250});
    await page.mouse.up();
    await pin.click();
    assert.equal(await shell.getAttribute('data-sidebar-pinned'), 'true');
    assert.equal((await page.locator('.wb-run-mindmap').boundingBox()).x, 256);
    await page.mouse.click(1000,800);
    assert.equal(await shell.getAttribute('data-sidebar-expanded'),'true','outside clicks preserve pinned navigation');
    await page.locator('[data-wb-focus="theme-toggle"]').click();
    await page.reload();
    await page.locator('.wb-run-mindmap').waitFor();
    assert.equal(await shell.getAttribute('data-sidebar-pinned'), 'true', 'theme persistence retains pin state');
    await pin.click();
    await page.mouse.move(1000, 800);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'false');
    await page.locator('[data-wb-focus="explore:TASK"]').hover();
    await page.locator('.wb-fold-list button').first().hover();
    assert.equal(await shell.getAttribute('data-sidebar-expanded'), 'true', 'portal hover keeps navigation expanded');
    const box = await sidebar.boundingBox(), flyout = await page.locator('.wb-explore-panel').boundingBox();
    assert.ok(flyout.x >= box.x + box.width);
    await page.locator('.wb-explore-panel header h2').click();
    assert.equal(await shell.getAttribute('data-sidebar-expanded'),'true','portal clicks are inside navigation');
    await page.mouse.click(1000,800);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'false',undefined,{timeout:250});
    assert.equal(await page.locator('.wb-explore-panel').count(),0);
    await page.locator('[data-wb-focus="explore:TASK"]').hover();
    await page.locator('.wb-fold-list button').first().waitFor();
    await page.locator('.wb-fold-list button').first().focus();
    await page.keyboard.press('Escape');
    await page.locator('.wb-explore-panel').waitFor({ state: 'detached' });
    await page.keyboard.press('Tab');
    await page.locator('[data-wb-focus="nav:current"]').focus();
    assert.equal(await shell.getAttribute('data-sidebar-expanded'), 'true', 'keyboard focus expands labels');
    await page.locator('.wb-run-mindmap').focus();
    await page.mouse.move(1000, 800);
    await page.waitForTimeout(250);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'false');
    await page.setViewportSize({ width: 1280, height: 420 });
    assert.ok(await sidebar.evaluate(el => el.scrollHeight > el.clientHeight));
    await page.locator('.wb-discard-button').scrollIntoViewIfNeeded();
    assert.ok(await page.locator('.wb-discard-button').isVisible());
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForFunction(() => document.querySelector('.wb-sidebar').inert);
    assert.equal(await pin.isVisible(), false);
    await page.locator('.wb-mobile-menu').click();
    await page.locator('[data-wb-focus="explore:PLAN"]').click();
    await page.locator('.wb-explore-panel').waitFor();
    await page.keyboard.press('Escape');
    await page.keyboard.press('Escape');
    assert.equal(await sidebar.evaluate(el => el.inert), true);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('large rail counts retain their full names and captions stay on one line throughout expansion', { timeout: 30000 }, async () => {
  const page = await isolatedPage({ viewport:{width:1440,height:1000},locale:'ko-KR' });
  try {
    await page.route('**/api/message',async route => {
      const response=await route.fetch(), payload=await response.json();
      const status=payload.view?.type==='overview' ? payload.view.status : undefined;
      if(status?.active_run && status.tasks?.length) {
        const item=status.tasks[0];
        status.tasks=Array.from({length:137},(_,i)=>({...item,id:1000+i,stable_id:`TASK-${i+1000}`,status:'Pending'}));
        status.task_counts={Pending:137};
      }
      await route.fulfill({response,json:payload});
    });
    await page.goto(origin);await page.locator('.wb-run-mindmap').waitFor();
    const task=page.locator('[data-wb-focus="nav:tasks"]');
    assert.equal(await page.locator('.wb-count-compact').count(),0);
    assert.ok((await task.getAttribute('aria-label')).includes('137개'));
    assert.equal(await task.locator('.wb-rail-count').isVisible(),false);
    await page.locator('.wb-sidebar').hover({position:{x:20,y:4}});
    const heights=await page.locator('.wb-workspace-heading .wb-nav-caption').evaluate(async el=>{
      const values=[];for(let i=0;i<24;i++){await new Promise(requestAnimationFrame);values.push({height:el.getBoundingClientRect().height,line:parseFloat(getComputedStyle(el).lineHeight),wrap:getComputedStyle(el).whiteSpace});}return values;
    });
    assert.ok(heights.every(value=>value.wrap==='nowrap' && value.height<=value.line+1),'caption never wraps during the width transition');
    assert.equal(await task.locator('.wb-count-full').innerText(),'137개');
    assert.equal(await task.locator('.wb-rail-count').isVisible(),true);
    assert.equal(await page.locator('.wb-mm-world').evaluate(el=>getComputedStyle(el).willChange),'auto');
    assert.equal(await page.locator('.wb-mm-node-button').first().evaluate(el=>getComputedStyle(el).transform),'none');
  } finally {await page.close();}
});

test('closing a temporary read-only RUN restores records and memory without changing the RUN', { timeout: 45000 }, async () => {
  const { page, errors } = await openPage();
  const commands = [], originals = [];
  await page.route('**/api/message', async route => {
    commands.push(route.request().postDataJSON().command);
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'run' && payload.view.snapshot.readonly) originals.push(payload.view.snapshot);
    await route.fulfill({ response, json: payload });
  });
  try {
    assert.equal(await page.locator('.wb-run-tab-close').count(), 0, 'active RUN tabs have no close control');
    await page.locator('[data-wb-focus="nav:records"]').click();
    await page.locator('[data-wb-focus="record-query"]').fill('Archived');
    await page.locator('[data-wb-focus="record-submit"]').click();
    const archive = page.locator('.wb-search-group').filter({ hasText: 'Archived design' });
    await archive.locator('.wb-search-group-header').click();
    const originRun = await page.locator('.wb-run-tab[aria-selected="true"]').getAttribute('title');
    await archive.locator('.wb-source-run-link').click();
    await page.locator('.wb-run-tab-close').waitFor();
    await page.getByRole('button', { name: '전체 맞춤', exact: true }).waitFor();
    await page.locator('[data-wb-focus="explore:FINDING"]').click();
    await page.locator('.wb-fold-list button').first().click();
    await page.locator('.wb-record-page').waitFor();
    await page.getByRole('button', { name: '읽기 전용 RUN 탭 닫기', exact: true }).click();
    await archive.locator('.wb-source-run-link').waitFor();
    assert.equal(await page.locator('.wb-run-tab-temporary').count(), 0);
    assert.equal(await page.locator('.wb-run-tab[aria-selected="true"]').getAttribute('title'), originRun);
    assert.equal(await page.locator('[data-wb-focus="record-query"]').inputValue(), 'Archived');
    assert.equal(await archive.locator('.wb-search-group-header').getAttribute('aria-expanded'), 'true');
    assert.equal(await archive.locator('.wb-source-run-link').evaluate(el => el === document.activeElement), true);
    assert.equal(await page.locator('.wb-back').count(), 0, 'closed RUN details are removed from the return trail');

    const reopened = page.waitForResponse(response => response.url().endsWith('/api/message') && response.request().postDataJSON().command === 'openRun');
    await archive.locator('.wb-source-run-link').click();
    await reopened;
    await page.locator('.wb-run-tab-close').waitFor();
    assert.deepEqual(originals[1], originals[0], 'reopening reads the same unchanged RUN and records');
    await page.locator('[data-wb-focus="nav:tasks"]').click();
    await page.locator('.wb-run-tab-close').click();
    await archive.locator('.wb-source-run-link').waitFor();
    assert.equal(await page.locator('[data-wb-focus="record-query"]').inputValue(), 'Archived', 'origin survives sidebar navigation within the read-only RUN');

    await page.locator('[data-wb-focus="nav:memories"]').click();
    await page.mouse.move(1400, 100);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'false');
    const memory = page.locator('.wb-memory-mindmap [data-kind=memory]').filter({ hasText: 'original contrast finding' }).locator('button');
    await memory.focus(); await page.keyboard.press('Enter');
    await page.locator('.wb-memory-source-preview').waitFor();
    const memoryTitle = await page.locator('.wb-page-heading h1').innerText();
    await page.locator('.wb-memory-origin button').click();
    await page.locator('.wb-record-page').waitFor();
    await page.locator('.wb-run-tab-close').focus();
    await page.keyboard.press('Enter');
    await page.locator('.wb-memory-source-preview').waitFor();
    assert.equal(await page.locator('.wb-page-heading h1').innerText(), memoryTitle);
    assert.equal(await page.locator('.wb-run-tab-temporary').count(), 0);
    assert.ok(commands.every(command => ['records', 'openRun', 'openSearchResult', 'memories', 'openMemory', 'openMemorySource'].includes(command)), `only reading commands are sent: ${commands}`);
    assert.deepEqual(errors, []);
  } finally { await page.unrouteAll({ behavior: 'wait' }); await page.close(); }
});

test('delegated TASK models update without shifting RUN cards and fit at narrow widths', { timeout: 30000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1280, height: 800 }, locale: 'en-US', reducedMotion: 'reduce' });
  page.setDefaultTimeout(6500);
  await page.addInitScript(() => localStorage.setItem('tapl.viewer.product-tour.v1', JSON.stringify({ intro: 'completed' })));
  let overview;
  await page.route('**/api/message', async route => {
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'overview' && payload.view.status.tasks.some(task => task.stable_id === 'TASK-009')) {
      const tasks = payload.view.status.tasks.filter(task => [1, 4, 5, 6, 9, 10].includes(Number(task.stable_id.slice(5))));
      for (const task of tasks) {
        if (task.stable_id === 'TASK-001') Object.assign(task, {
          executor_kind: 'subagent', active_execution: { executor_kind: 'subagent', model: 'gpt-6.2-sol', reasoning_effort: 'high' },
          custom_fields: { 'SubAgent Model': 'old-model (high)' }
        });
        if (task.stable_id === 'TASK-004') Object.assign(task, {
          custom_fields: { 'SubAgent Model': 'claude-sonnet-4-6 (high)' }, executor_kind: 'subagent', status: 'Completed'
        });
        if (task.stable_id === 'TASK-005') Object.assign(task, { custom_fields: { 'SubAgent Model': 'stale-model (high)' }, executor_kind: 'main' });
        if (task.stable_id === 'TASK-006') Object.assign(task, { custom_fields: { 'SubAgent Model': 'planned-model (high)' }, executor_kind: 'subagent', status: 'Pending' });
        if (task.stable_id === 'TASK-009') Object.assign(task, { custom_fields: { 'SubAgent Model': 'inherit (model/effort inherited)' }, executor_kind: 'subagent' });
        if (task.stable_id === 'TASK-010') task.executor_kind = 'subagent';
      }
      payload.view.status.tasks = tasks;
      overview = structuredClone(payload);
    }
    await route.fulfill({ response, json: payload });
  });
  const card = id => page.locator('[data-kind="task"]').filter({ has: page.getByText(id, { exact: true }) });
  const badge = '.wb-mm-agent-model';
  try {
    await page.goto(origin);
    const running = card('TASK-001');
    await running.getByText('gpt-6.2-sol', { exact: true }).waitFor();
    assert.equal(await running.locator(badge).getAttribute('title'), 'Subagent model: gpt-6.2-sol (high)');
    assert.equal(await running.locator(badge + ' svg').getAttribute('aria-hidden'), 'true');
    assert.equal(await card('TASK-004').locator(badge).innerText(), 'claude-sonnet-4-6');
    assert.equal(await card('TASK-009').locator(badge).innerText(), 'Inherited model');
    for (const id of ['TASK-005', 'TASK-006', 'TASK-010']) assert.equal(await card(id).locator(badge).count(), 0);
    const geometry = () => running.evaluate(el => [el.style.transform, el.offsetWidth, el.offsetHeight]);
    const before = await geometry();
    await shot(page, 'run-subagent-model-light');

    const model = 'provider/' + 'long-model-name-'.repeat(5) + 'v2';
    const updated = structuredClone(overview);
    updated.view.status.tasks.find(task => task.stable_id === 'TASK-001').active_execution.model = model;
    await page.evaluate(payload => window.postMessage({ ...payload, type: 'view:update', locale: 'ko' }, '*'), updated);
    await running.getByText(model, { exact: true }).waitFor();
    assert.deepEqual(await geometry(), before);
    assert.equal(await running.locator(badge).getAttribute('title'), `SubAgent 모델: ${model} (high)`);
    assert.equal(await card('TASK-009').locator(badge).innerText(), '모델 상속');
    await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
    await page.setViewportSize({ width: 320, height: 540 });
    const layout = await running.evaluate(el => {
      const button = el.querySelector('button'), model = el.querySelector('.wb-mm-agent-model');
      const text = model.querySelector('span');
      return { ellipsis: text.scrollWidth > text.clientWidth && getComputedStyle(text).textOverflow === 'ellipsis',
        fits: model.getBoundingClientRect().bottom <= button.getBoundingClientRect().bottom &&
              model.getBoundingClientRect().right <= button.getBoundingClientRect().right };
    });
    assert.deepEqual(layout, { ellipsis: true, fits: true });
    await shot(page, 'run-subagent-model-narrow-dark');
  } finally {
    await page.unrouteAll({ behavior: 'wait' });
    await page.close();
  }
});

test('a live archive preserves the final view and the next RUN opens after closing it', { timeout: 60000 }, async () => {
  const folder = path.join(workspace, 'live-archive');
  const started = await startServer(['--workspace', folder]);
  const page = await isolatedPage({ viewport: { width: 1280, height: 800 }, locale: 'en-US' });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const mutate = (source, ...args) => {
    const result = spawnSync(python, ['-c', source, path.join(folder, '.tapl', 'tapl.db'), ...args], {
      encoding: 'utf8', env: { ...process.env, PYTHONPATH: path.resolve(__dirname, '../../../tapl') }
    });
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  };
  const archive = (owner, slug) => mutate(`
import sys
from contextlib import closing
from pathlib import Path
from taplctl import db
with closing(db.connect(Path(sys.argv[1]), session_id=sys.argv[2])) as conn:
    task = db.upsert_task(conn, task_id='TASK-001', title='Final archived task', status='Completed',
                   execution_mode='sequential', executor_kind='main')
    db.archive_active_run(conn, expected_run_id=task["run_id"], slug=sys.argv[3], memory_review_enabled=False)
`, owner, slug);
  const startRun = summary => mutate(`
import sys
from contextlib import closing
from pathlib import Path
from taplctl import db
with closing(db.connect(Path(sys.argv[1]), session_id='')) as conn:
    db.ensure_active_run(conn, request_summary=sys.argv[2])
`, summary);
  const selected = page.locator('.wb-run-tab[aria-selected="true"]');
  const temporary = page.locator('.wb-run-tab-temporary');
  const map = page.locator('.wb-run-mindmap');
  const zoom = () => map.locator('.wb-mm-world').evaluate(world => new DOMMatrix(getComputedStyle(world).transform).a);
  const waitForFullView = (count) => page.waitForFunction(expected => {
    const map = document.querySelector('.wb-run-mindmap');
    const cards = Array.from(map?.querySelectorAll('[data-mindmap-node]') ?? []);
    if (cards.length !== expected) return false;
    const view = map.getBoundingClientRect();
    const bottom = Math.min(view.bottom, ...Array.from(map.querySelectorAll('[data-mm-fit-bottom]'),
      control => control.getBoundingClientRect().top));
    return cards.every(card => {
      const rect = card.getBoundingClientRect();
      return rect.width > 0 && rect.left >= view.left + 2 && rect.right <= view.right - 2 &&
        rect.top >= view.top + 2 && rect.bottom <= bottom - 2;
    });
  }, count);
  try {
    await page.goto(started.url);
    await page.getByRole('tab', { name: /Viewer redesign/ }).click();
    await selected.filter({ hasText: 'Viewer redesign' }).waitFor();
    await map.locator('[data-kind="task"]').filter({ hasText: 'Interface task 24' }).waitFor({ state: 'attached' });
    const cardCount = await map.locator('[data-mindmap-node]').count();
    const source = (await selected.getAttribute('title')).split('\n').at(-1);
    const id = (await selected.getAttribute('title')).split('\n')[1];
    const exact = page.waitForResponse(async response => {
      if (!response.url().endsWith('/api/message')) return false;
      const request = response.request().postDataJSON();
      if (request?.command !== 'refresh' || request.runId !== id) return false;
      const payload = await response.json();
      return payload.view?.status?.active_run?.status === 'archived';
    });
    archive('', 'retained-archive');
    const request = (await exact).request().postDataJSON();
    assert.equal(request.runId, id);
    assert.equal(request.source_db, source);
    const archived = page.locator('.wb-run-tabs [role="tab"]').last();
    await temporary.filter({ hasText: 'Viewer redesign' }).waitFor();
    assert.equal(await archived.getAttribute('aria-selected'), 'true');
    assert.match(await archived.getAttribute('class'), /wb-run-tab-temporary/);
    assert.equal(await page.getByRole('tab', { name: /Second active RUN/ }).getAttribute('aria-selected'), 'false');
    await page.locator('[data-kind="task"]').filter({ hasText: 'Final archived task' }).waitFor({ state: 'attached' });
    assert.equal(await page.locator('[data-wb-focus="mindmap-follow"]').count(), 0);
    assert.equal(await page.locator('.wb-run-tab-close').count(), 1);
    await waitForFullView(cardCount);
    await shot(page, 'run-live-archive-right-tab');
    const desktopZoom = await zoom();
    await page.setViewportSize({ width: 390, height: 640 });
    await waitForFullView(cardCount);
    await shot(page, 'run-live-archive-fit-compact');
    const compactZoom = await zoom();
    assert.ok(compactZoom < desktopZoom);
    await map.getByRole('button', { name: 'Zoom in' }).click();
    await page.waitForFunction(previous => {
      const world = document.querySelector('.wb-run-mindmap .wb-mm-world');
      return new DOMMatrix(getComputedStyle(world).transform).a > previous * 1.15;
    }, compactZoom);
    await map.getByRole('button', { name: 'Fit all' }).click();
    await page.waitForFunction(expected => {
      const world = document.querySelector('.wb-run-mindmap .wb-mm-world');
      return Math.abs(new DOMMatrix(getComputedStyle(world).transform).a - expected) < .0001;
    }, compactZoom);
    await waitForFullView(cardCount);
    await page.setViewportSize({ width: 1280, height: 800 });

    startRun('Same owner next RUN');
    await selected.filter({ hasText: 'Same owner next RUN' }).waitFor();
    assert.equal(await temporary.count(), 0);
    await page.getByRole('tab', { name: /Second active RUN/ }).click();
    await selected.filter({ hasText: 'Second active RUN' }).waitFor();
    archive('second-owner', 'second-retained-archive');
    await temporary.filter({ hasText: 'Second active RUN' }).waitFor();
    await page.getByRole('tab', { name: /Same owner next RUN/ }).click();
    await selected.filter({ hasText: 'Same owner next RUN' }).waitFor();
    assert.equal(await temporary.count(), 0);

    const current = page.locator('[data-wb-focus="nav:current"]');
    const records = page.locator('[data-wb-focus="nav:records"]');
    for (const [slug, nextTitle, throughRecords] of [
      ['closed-live-archive', 'RUN after close', false],
      ['closed-before-records', 'RUN after returning from records', true]
    ]) {
      archive('', slug);
      await temporary.waitFor();
      // Wait for the host to load the final archive before closing it.
      await page.locator('[data-kind="task"]').filter({ hasText: 'Final archived task' }).waitFor({ state: 'attached' });
      await page.locator('.wb-run-tab-close').click();
      await temporary.waitFor({ state: 'detached' });
      assert.equal(await current.getAttribute('aria-current'), 'page');
      assert.equal(await selected.count(), 0);
      if (throughRecords) {
        await records.click();
        await page.locator('.wb-search-group').first().waitFor();
        await current.click();
      }
      startRun(nextTitle);
      await selected.filter({ hasText: nextTitle }).waitFor();
      assert.equal(await current.getAttribute('aria-current'), 'page');
      assert.equal(await temporary.count(), 0);
    }
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
    const exited = new Promise(resolve => started.process.once('exit', resolve));
    started.process.kill();
    await exited;
  }
});

test('temporary RUN close controls remain separate and keyboard reachable at every screen size', { timeout: 60000 }, async () => {
  for (const locale of ['ko', 'en']) {
    const page = await isolatedPage({ viewport: { width: 1440, height: 900 }, locale });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.route('**/api/message', async route => {
      const response = await route.fetch(), payload = await response.json();
      if (payload.view?.type === 'run' && payload.view.snapshot.readonly) {
        payload.view.snapshot.run.request_summary = 'Long archived RUN title '.repeat(12);
        payload.view.snapshot.run.slug = 'long-archive-slug-'.repeat(12);
      }
      await route.fulfill({ response, json: payload });
    });
    try {
      await page.goto(origin);
      await page.locator('.wb-run-mindmap').waitFor();
      await setLanguage(page, locale);
      await page.locator('[data-wb-focus="nav:records"]').click();
      const archive = page.locator('.wb-search-group').filter({ hasText: 'Archived design' });
      await archive.locator('.wb-search-group-header').click();
      for (const width of [320, 390, 768, 1024, 1440]) {
        await page.setViewportSize({ width, height: 900 });
        const opened = page.waitForResponse(response => response.url().endsWith('/api/message') && response.request().postDataJSON().command === 'openRun');
        await archive.locator('.wb-source-run-link').click();
        await opened;
        const tab = page.locator('.wb-run-tab-temporary'), close = page.locator('.wb-run-tab-close');
        await close.waitFor();
        await tab.scrollIntoViewIfNeeded();
        const layout = await close.evaluate(button => {
          const tab = button.previousElementSibling;
          return { button: button.getBoundingClientRect().toJSON(), tab: tab.getBoundingClientRect().toJSON(),
            title: tab.querySelector('.wb-run-tab-title').getBoundingClientRect().toJSON(),
            meta: tab.querySelector('.wb-run-tab-meta').getBoundingClientRect().toJSON(), nested: !!button.closest('[role=tab]') };
        });
        assert.equal(layout.nested, false, 'close button is a sibling of the tab button');
        assert.ok(layout.title.bottom <= layout.meta.top, `${locale} ${width}: two-line layout retained`);
        for (const line of [layout.title, layout.meta]) assert.ok(line.right <= layout.button.left && line.left >= layout.tab.left, `${locale} ${width}: labels do not overlap the X`);
        assert.ok(layout.button.left >= layout.tab.left && layout.button.right <= layout.tab.right, `${locale} ${width}: X stays within the tab`);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        await shot(page, `temporary-run-close-${locale}-${width}`);
        await tab.focus();
        await page.keyboard.press('Tab');
        assert.equal(await close.evaluate(el => el === document.activeElement), true);
        assert.equal(await close.getAttribute('aria-label'), locale === 'ko' ? '읽기 전용 RUN 탭 닫기' : 'Close read-only RUN tab');
        await page.keyboard.press('Enter');
        await archive.locator('.wb-source-run-link').waitFor();
        assert.equal(await page.locator('.wb-run-tab-temporary').count(), 0);
      }
      await archive.locator('.wb-source-run-link').click();
      await page.locator('.wb-run-tab-temporary').focus();
      await page.keyboard.press('Delete');
      await archive.locator('.wb-source-run-link').waitFor();
      assert.equal(await page.locator('.wb-run-tab-temporary').count(), 0);
      assert.deepEqual(errors, []);
    } finally { await page.unrouteAll({ behavior: 'wait' }); await page.close(); }
  }
});

test('closing a directly restored read-only RUN falls back to active RUNs or all records', { timeout: 45000 }, async () => {
  for (const active of [true, false]) {
    const page = await isolatedPage({ viewport: { width: 1280, height: 900 }, locale: 'en' });
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    if (!active) await page.route('**/api/message', async route => {
      const response = await route.fetch(), payload = await response.json();
      const view = payload.view;
      if (view) {
        view.active_runs = [];
        const context = view.status ?? view.snapshot ?? view.context;
        if (context) context.active_runs = [];
        if (view.type === 'overview') Object.assign(view.status, { active_run: null, plans: [], tasks: [], findings: [], task_counts: {} });
      }
      await route.fulfill({ response, json: payload });
    });
    try {
      await page.goto(origin);
      await page.locator('[data-wb-focus="nav:records"]').click();
      const archive = page.locator('.wb-search-group').filter({ hasText: 'Archived design' });
      await archive.locator('.wb-search-group-header').click();
      const opened = page.waitForResponse(response => response.url().endsWith('/api/message') && response.request().postDataJSON().command === 'openRun');
      await archive.locator('.wb-source-run-link').click();
      await opened;
      await page.waitForLoadState('networkidle');
      await page.locator('.wb-run-tab-temporary').waitFor();
      await page.reload();
      await page.waitForLoadState('networkidle');
      await page.locator('.wb-run-tab-close').waitFor();
      assert.equal(await page.locator('.wb-back').count(), 0);
      await page.locator('.wb-run-tab-close').click();
      await page.locator('.wb-run-tab-temporary').waitFor({ state: 'detached' });
      if (active) {
        await page.locator('.wb-run-mindmap').waitFor();
        assert.equal(await page.getByRole('tab').count(), 2);
        assert.equal(await page.locator('.wb-run-tab[aria-selected=true]').count(), 1);
      } else {
        await page.locator('.wb-search-group').first().waitFor();
        assert.equal(await page.getByRole('tab').count(), 0);
        assert.equal(await page.locator('[data-wb-focus="record-scope"]').inputValue(), 'all');
      }
      assert.deepEqual(errors, []);
    } finally { await page.unrouteAll({ behavior: 'wait' }); await page.close(); }
  }
});

test('real Viewer keeps RUN context, record navigation, preferences and fixed shell', { timeout: 90000 }, async () => {
  const { page, errors } = await openPage();
  try {
    assert.equal(await page.getByRole('tab').count(), 2);
    assert.equal(await page.locator('.wb-run-facts').count(), 0);
    assert.equal(await page.locator('.wb-mm-percent').innerText(), '25%');
    assert.equal(await page.locator('[data-wb-focus="nav:current"] .wb-count-full').textContent(), '25%');
    assert.equal(await page.locator('.wb-mm-node').count(), 28);
    const before = await page.locator('.wb-topbar').boundingBox();
    await page.locator('.wb-page-scroll').evaluate(el => el.scrollTop = 400);
    assert.deepEqual(await page.locator('.wb-topbar').boundingBox(), before);
    assert.equal(await page.evaluate(() => scrollY), 0);

    await page.locator('[data-wb-focus="nav:tasks"]').click();
    await page.locator('[data-wb-focus="filter:In Progress"]').click();
    await page.locator('[data-wb-focus="task-query"]').fill('task 1');
    const task = page.locator('.wb-task-title').first();
    const title = await task.innerText();
    await task.click();
    await page.locator('.wb-record-page').waitFor();
    assert.ok((await page.locator('.wb-record-page').innerText()).includes(title.split('\n').pop()));
    const heading = await page.locator('.wb-record-page h1').innerText();
    await page.locator('.wb-run-tab[aria-selected="true"]').click();
    assert.equal(await page.locator('.wb-record-page h1').innerText(), heading);
    assert.equal(await page.locator('.wb-back').count(), 1, 'same selected RUN preserves return trail');
    assert.equal(await page.locator('.wb-record-page .tapl-card').count(), 0);
    await shot(page, 'task-detail-ko-light');

    await page.locator('.wb-back').click();
    await page.locator('.wb-tasks-table').waitFor();
    assert.equal(await page.locator('[data-wb-focus="task-query"]').inputValue(), 'task 1');
    assert.equal(await page.locator('[data-wb-focus="filter:In Progress"]').getAttribute('aria-pressed'), 'true');

    await page.locator('[data-wb-focus="nav:records"]').click();
    await page.locator('.wb-search-group').first().waitFor();
    assert.equal(await page.locator('[data-wb-focus="record-scope"]').inputValue(), 'all');
    assert.equal(await page.locator('.wb-search-group-header[aria-expanded="true"]').count(), 0);
    const archive = page.locator('.wb-search-group').filter({ hasText: 'Archived design' });
    await archive.locator('.wb-search-group-header').click();
    await archive.locator('.wb-source-run-link').click();
    await page.locator('.wb-run-tab-temporary').waitFor();
    assert.equal(await page.getByRole('tab').count(), 3);
    await page.locator('.wb-back').click();
    await page.locator('.wb-search-group').first().waitFor();
    assert.equal(await page.locator('.wb-search-group-header[aria-expanded="true"]').count(), 1);
    await archive.locator('.wb-source-run-link').click();
    await page.locator('.wb-run-tab-temporary').waitFor();
    await page.getByRole('tab', { name: /Second active RUN/ }).click();
    await page.locator('.wb-run-mindmap').waitFor();
    assert.equal(await page.locator('.wb-run-tab-temporary').count(), 0);
    assert.equal(await page.getByRole('tab').count(), 2);
    assert.equal(await page.locator('.wb-mm-node[data-kind=task]').count(), 1);
    assert.equal(await page.locator('.wb-mm-node[data-kind=task]').isVisible(), true);

    await setLanguage(page, 'en');
    await page.getByRole('button', { name: 'Use dark theme', exact: true }).click();
    await page.reload();
    await page.locator('.wb-run-mindmap').waitFor();
    assert.equal(await page.locator('html').getAttribute('lang'), 'en');
    assert.equal(await page.locator('html').getAttribute('data-tapl-theme'), 'dark');
    assert.equal(await page.locator('.wb-back').count(), 0, 'reload clears historical Back');
    const picker = page.locator('.wb-workspace-heading button');
    assert.equal(await picker.count(), 1);
    assert.equal(await page.locator('.wb-workspace-switch').count(), 0, 'browser uses the heading icon');
    await picker.click();
    await page.locator('#tapl-workspace-path').waitFor();
    await page.locator('dialog.wb-workspace-dialog').getByRole('button', { name: 'Cancel', exact: true }).click();
    await page.locator('.wb-run-mindmap').waitFor();
    assert.equal(await page.locator('.wb-mm-node[data-kind=task]').count(), 1);
    assert.equal(await page.locator('.wb-mm-node[data-kind=task]').isVisible(), true);

    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('Explore stays reachable on short screens and closes across responsive navigation', { timeout: 60000 }, async () => {
  const { page, errors } = await openPage();
  try {
    const trigger = page.locator('[data-wb-focus="explore:TASK"]');
    await trigger.hover();
    await page.locator('.wb-explore-panel').waitFor();
    await page.locator('.wb-fold-list button').first().hover();
    assert.equal(await trigger.getAttribute('aria-expanded'), 'true');
    await page.locator('.wb-fold-list button').first().click();
    await page.locator('.wb-record-page').waitFor();
    await page.locator('.wb-explore-panel').waitFor({ state: 'detached' });
    await page.setViewportSize({ width: 1280, height: 420 });
    const sidebar = page.locator('.wb-sidebar');
    assert.ok(await sidebar.evaluate(el => el.scrollHeight > el.clientHeight));
    await page.locator('.wb-discard-button').scrollIntoViewIfNeeded();
    assert.ok(await page.locator('.wb-discard-button').isVisible());
    await trigger.click();
    await page.locator('.wb-explore-panel').waitFor();
    await page.setViewportSize({ width: 600, height: 750 });
    await page.waitForFunction(() => document.querySelector('.wb-sidebar').inert);
    await page.locator('.wb-explore-panel').waitFor({ state: 'detached' });
    await page.locator('.wb-mobile-menu').click();
    await page.locator('[data-wb-focus="explore:PLAN"]').click();
    await page.locator('.wb-explore-panel').waitFor();
    await page.keyboard.press('Escape');
    await page.locator('.wb-explore-panel').waitFor({ state: 'detached' });
    assert.equal(await page.evaluate(() => document.body.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});


test('theme control reflects automatic dark mode and follows system changes until overridden', async () => {
  const page = await isolatedPage({ locale: 'en-US', colorScheme: 'dark', viewport: { width: 1280, height: 900 } });
  page.setDefaultTimeout(6000);
  try {
    await page.goto(origin);
    await page.locator('.wb-run-mindmap').waitFor();
    await page.getByRole('button', { name: 'Use light theme', exact: true }).waitFor();
    await page.emulateMedia({ colorScheme: 'light' });
    await page.getByRole('button', { name: 'Use dark theme', exact: true }).click();
    await page.emulateMedia({ colorScheme: 'light' });
    assert.equal(await page.locator('html').getAttribute('data-tapl-theme'), 'dark');
  } finally { await page.close(); }
});

test('Viewer classification links open an exact RUN in a tab without replacing the remembered workspace', { timeout: 30000 }, async () => {
  const folder = path.join(workspace, '링크 workspace & (review) #1');
  const seed = spawnSync(python, [fixture, '--workspace', folder, '--seed-only'], { encoding: 'utf8' });
  assert.equal(seed.status, 0, seed.stderr);
  const link = spawnSync(python, ['-c', `
import sqlite3, sys
from contextlib import closing
from pathlib import Path
from taplctl.viewer import workspace_run_url
folder = Path(sys.argv[1])
db_path = folder / '.tapl' / 'tapl.db'
with closing(sqlite3.connect(db_path)) as conn:
    run_id, = conn.execute("SELECT id FROM workflow_runs WHERE session_id='second-owner'").fetchone()
print(workspace_run_url(folder, run_id, db_path.name))
`, folder], { encoding: 'utf8', env: { ...process.env, PYTHONPATH: path.resolve(__dirname, '../../../tapl') } });
  assert.equal(link.status, 0, link.stderr);
  const target = new URL(origin);
  target.hash = new URL(link.stdout.trim()).hash;
  const baseline = 'tapl.viewer.workspace.v1';
  const page = await isolatedPage({ viewport: { width: 1280, height: 800 }, locale: 'en-US' });
  page.setDefaultTimeout(8000);
  await page.addInitScript(({ key, workspace }) => {
    if (localStorage.getItem(key) === null) localStorage.setItem(key, JSON.stringify(workspace));
  }, { key: baseline, workspace });
  const send = [];
  const errors = [];
  page.on('request', request => {
    if (request.url().endsWith('/api/message')) send.push(request.postDataJSON());
  });
  page.on('pageerror', error => errors.push(error.message));
  const remembered = () => page.evaluate(key => JSON.parse(localStorage.getItem(key)), baseline);
  const selected = page.locator('.wb-run-tab[aria-selected="true"]');
  const picker = page.locator('[data-wb-focus="workspace-picker"]');
  try {
    await page.goto(target.toString());
    await selected.filter({ hasText: 'Second active RUN' }).waitFor();
    await page.locator('.wb-run-mindmap').waitFor();
    assert.ok((await picker.getAttribute('title')).endsWith(folder));
    const values = new URLSearchParams(target.hash.slice(1));
    const ready = send.find(message => message.command === 'ready');
    assert.equal(ready.workspace, folder);
    assert.equal(ready.runId, values.get('run'));
    assert.equal(ready.source_db, 'tapl.db');
    assert.equal(await remembered(), workspace);
    await page.reload();
    await selected.filter({ hasText: 'Second active RUN' }).waitFor();
    assert.equal(await remembered(), workspace);

    values.set('run', 'missing-run');
    await page.evaluate(search => { window.location.hash = search; }, values.toString());
    await page.waitForFunction(() => document.querySelector('.wb-run-tab[aria-selected="true"]')?.textContent.includes('Viewer redesign'));
    assert.ok((await picker.getAttribute('title')).endsWith(folder));
    assert.equal(await remembered(), workspace);

    values.set('workspace', path.join(workspace, 'missing-linked-folder'));
    await page.evaluate(search => { window.location.hash = search; }, values.toString());
    await page.locator('.wb-workspace-dialog[open]').waitFor();
    assert.equal(await remembered(), workspace);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('workspace browsing recovers from errors and ignores stale replies after cancel and reopen', { timeout: 30000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await setLanguage(page, 'en');
    let delayed;
    await page.route('**/api/message', async route => {
      const request = route.request().postDataJSON();
      if (request.command !== 'browseWorkspace') return route.continue();
      if (!delayed) { delayed = route; return; }
      return route.continue();
    });
    const picker = page.locator('[data-wb-focus="workspace-picker"]');
    await picker.click();
    const modal = page.locator('.wb-workspace-dialog');
    await modal.getByRole('status').waitFor();
    await page.keyboard.press('Escape');
    await modal.waitFor({ state: 'detached' });
    await picker.click();
    await modal.getByRole('region').getByRole('button', { name: 'second', exact: true }).waitFor();
    await delayed.fulfill({ json: { type: 'workspace:directory', requestId: delayed.request().postDataJSON().requestId,
      ok: true, path: '/stale', parent: '/', directories: [] } });
    assert.equal(await modal.locator('input').inputValue(), workspace);
    await modal.locator('input').fill(path.join(workspace, 'missing'));
    await modal.getByRole('button', { name: 'Go to folder', exact: true }).click();
    await modal.getByRole('alert').waitFor();
    await modal.getByRole('button', { name: 'Parent folder', exact: true }).click();
    await modal.getByRole('region').getByRole('button', { name: path.basename(workspace), exact: true }).click();
    await modal.getByRole('region').getByRole('button', { name: 'second', exact: true }).waitFor();
    await page.keyboard.press('Escape');
    await modal.waitFor({ state: 'detached' });
    assert.equal(await picker.evaluate(el => el === document.activeElement), true);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('workspace modal preserves RUN, filters, scroll and focus on cancel, invalid and same-folder selections', { timeout: 45000 }, async () => {
  const { page, errors } = await openPage();
  try {
    const current = await page.locator('.wb-run-tab[aria-selected="true"]').getAttribute('title');
    await page.locator('.wb-page-scroll').evaluate(el => el.scrollTop = 180);
    const scroll = await page.locator('.wb-page-scroll').evaluate(el => el.scrollTop);
    const picker = page.locator('[data-wb-focus="workspace-picker"]');
    await picker.click();
    const modal = page.locator('dialog.wb-workspace-dialog');
    await modal.waitFor();
    assert.equal(await page.locator('.wb-page-scroll').evaluate(el => el.scrollTop), scroll);
    await shot(page, 'workspace-modal-ko-light');
    await page.keyboard.press('Escape');
    await modal.waitFor({ state: 'detached' });
    assert.equal(await picker.evaluate(el => el === document.activeElement), true);
    assert.equal(await page.locator('.wb-run-tab[aria-selected="true"]').getAttribute('title'), current);
    await page.locator('[data-wb-focus="nav:tasks"]').click();
    await page.mouse.move(1400, 30);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'false');
    await page.locator('[data-wb-focus="filter:In Progress"]').click();
    await page.locator('[data-wb-focus="task-query"]').fill('task 1');
    await picker.click();
    await modal.locator('input').fill(path.join(workspace, 'missing'));
    await modal.locator('button[type=submit]').click();
    await modal.getByRole('alert').waitFor();
    assert.equal(await page.locator('[data-wb-focus="task-query"]').inputValue(), 'task 1');
    assert.equal(await page.locator('.wb-tasks-table').count(), 1);
    await modal.getByRole('button', { name: '취소', exact: true }).click();
    assert.equal(await page.locator('[data-wb-focus="filter:In Progress"]').getAttribute('aria-pressed'), 'true');
    await picker.click();
    await modal.locator('input').fill(workspace);
    await modal.locator('button[type=submit]').click();
    await modal.waitFor({ state: 'detached' });
    assert.equal(await page.locator('[data-wb-focus="task-query"]').inputValue(), 'task 1');
    assert.equal(await page.locator('.wb-run-tab[aria-selected="true"]').getAttribute('title'), current);
    await picker.click();
    await modal.locator('input').fill(secondWorkspace);
    await modal.locator('button[type=submit]').click();
    await modal.waitFor({ state: 'detached' });
    await page.locator('.wb-run-mindmap').waitFor();
    assert.ok((await picker.getAttribute('title')).includes(secondWorkspace));
    assert.notEqual(await page.locator('.wb-run-tab[aria-selected="true"]').getAttribute('title'), current);
    await page.locator('[data-wb-focus="nav:tasks"]').click();
    assert.equal(await page.locator('[data-wb-focus="task-query"]').inputValue(), '');
    assert.equal(await page.locator('[data-wb-focus="filter:all"]').getAttribute('aria-pressed'), 'true');
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('Current RUN is a source-safe interactive mindmap with bounded camera and pointer-only focus cleanup', { timeout: 60000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const map = page.locator('.wb-run-mindmap');
    const world = page.locator('.wb-mm-world');
    const camera = () => world.evaluate(el => { const m = new DOMMatrix(getComputedStyle(el).transform); return { x: m.e, y: m.f, z: m.a }; });
    assert.equal(await page.locator('.wb-mm-node').count(), 28);
    assert.equal(await page.locator('.wb-mm-edge').count(), 27);
    assert.equal(await page.locator('.wb-run-information,.wb-plan-section,.wb-active-section,.wb-flow-board').count(), 0);
    assert.equal(new Set(await page.locator('.wb-mm-node[data-kind="task"] button').evaluateAll(els => els.map(el => el.dataset.status))).size, 4);
    assert.deepEqual(await map.boundingBox(), await page.locator('.wb-page-scroll').boundingBox());
    await page.keyboard.press('Tab');
    await map.click({ position: { x: 500, y: 45 } });
    assert.equal(await map.evaluate(el => getComputedStyle(el).outlineStyle), 'none', 'pointer interaction has no canvas focus outline');
    await page.keyboard.press('Tab');
    await map.focus();
    assert.equal(await map.evaluate(el => getComputedStyle(el).outlineStyle), 'solid', 'keyboard focus remains visible');
    await page.keyboard.press('Escape');
    await page.waitForTimeout(30);
    const before = await camera();
    await page.mouse.move(850, 150);
    await page.mouse.wheel(40, 55);
    await page.waitForTimeout(50);
    const panned = await camera();
    assert.equal(panned.z, before.z);
    assert.ok(panned.x < before.x && panned.y < before.y);
    await page.keyboard.down('Control');
    await page.mouse.wheel(0, -20);
    await page.keyboard.up('Control');
    await page.waitForTimeout(50);
    assert.ok((await camera()).z > panned.z);
    for (const direction of [1, -1]) {
      await page.mouse.wheel(direction * 1e6, direction * 1e6);
      await page.waitForTimeout(50);
      const bounded = await camera();
      assert.ok(Math.abs(bounded.x) < 2500 && Math.abs(bounded.y) < 5000, 'camera cannot leave the graph bounds');
    }
    await map.focus(); await page.keyboard.press('Escape');
    const leaf = page.locator('.wb-mm-node[data-kind="task"] button').filter({ hasText: 'TASK-013' });
    await leaf.focus(); await page.waitForTimeout(30);
    const position = await camera();
    await leaf.click({ force: true });
    await page.locator('.wb-record-page').waitFor();
    assert.equal(await page.locator('.wb-record-page h1').innerText(), 'Interface task 13');
    await page.locator('.wb-back').click(); await map.waitFor();
    await page.waitForTimeout(30);
    const returned = await camera();
    assert.ok(Math.abs(position.x-returned.x)<1 && Math.abs(position.y-returned.y)<1, 'return restores the RUN camera');
    for (const locale of ['ko','en']) {
      await page.setViewportSize({ width:1440, height:1000 });
      await setLanguage(page, locale);
      for (const theme of ['light','dark']) {
        if(await page.locator('html').getAttribute('data-tapl-theme')!==theme) await page.locator('[data-wb-focus="theme-toggle"]').click();
        for (const width of [1440,390]) {
          await page.setViewportSize({ width,height:1000 });
          await page.waitForTimeout(50);
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
          assert.deepEqual(await map.boundingBox(),await page.locator('.wb-page-scroll').boundingBox());
          await shot(page,`mindmap-${locale}-${theme}-${width}`);
        }
      }
    }
    assert.deepEqual(errors,[]);
  } finally { await page.close(); }
});

test('associative memories branch around the workspace with shared cues, exact sources and a persistent gesture camera', { timeout: 60000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.locator('[data-wb-focus="nav:memories"]').click();
    const map = page.locator('.wb-memory-mindmap');
    await map.waitFor();
    await page.mouse.move(1300, 100);
    const world = map.locator('.wb-mm-world');
    const camera = () => world.evaluate(el => { const m = new DOMMatrix(getComputedStyle(el).transform); return { x:m.e,y:m.f,z:m.a }; });
    assert.equal(await map.locator('[data-kind=source]').count(),2);
    assert.equal(await map.locator('[data-kind=memory]').count(),2);
    assert.equal(await map.locator('[data-kind=cue]').count(),5);
    assert.equal(await map.locator('[data-kind=workspace]').count(),1);
    assert.equal(await map.locator('g[data-relation]').count(),10);
    assert.equal(await map.locator('g[data-relation=workspace]').count(),2);
    assert.equal(await page.locator('.wb-memory-card').count(),0);
    const positions = await map.locator('[data-mindmap-node]').evaluateAll(nodes=>nodes.map(node=>{
      const matrix=new DOMMatrix(getComputedStyle(node).transform);
      return {kind:node.dataset.kind,x:matrix.e+node.offsetWidth/2,y:matrix.f+node.offsetHeight/2};
    }));
    const hub=positions.find(node=>node.kind==='workspace');
    assert.ok(Math.abs(hub.x)<1 && Math.abs(hub.y)<1,'workspace stays at the camera origin');
    const sources=positions.filter(node=>node.kind==='source');
    assert.ok(sources.some(node=>node.x>0) && sources.some(node=>node.x<0),'sparse sources spread on both sides of the hub');
    const cue = map.locator('[data-kind=cue] button').filter({hasText:'interface evidence'});
    await cue.focus(); await page.waitForTimeout(40);
    await cue.hover();
    assert.equal(await map.locator('[data-kind=memory].wb-mm-emphasis').count(),2,'shared cue highlights both related memories');
    assert.equal(await map.locator('[data-kind=source].wb-mm-emphasis').count(),2);
    await cue.click();
    await page.waitForFunction(()=>document.querySelector('.wb-memory-mindmap')?.dataset.memoryCameraKey.includes('interface evidence'));
    assert.equal(await map.locator('[data-kind=memory]').count(),2);
    await page.mouse.move(850,450); await page.mouse.wheel(45,55); await page.waitForTimeout(50);
    const panned=await camera();
    await page.keyboard.down('Control'); await page.mouse.wheel(0,-25); await page.keyboard.up('Control');
    await page.waitForTimeout(50);
    assert.ok((await camera()).z>panned.z,'pinch zoom is distinct from ordinary pan');
    const memory=map.locator('[data-kind=memory] button').filter({hasText:'original contrast finding'});
    await memory.focus(); await page.waitForTimeout(50);
    const prior=await camera();
    await memory.click({force:true}); await page.locator('.wb-memory-source-preview').waitFor();
    await page.locator('.wb-back').click(); await map.waitFor(); await page.waitForTimeout(50);
    const returned=await camera();
    assert.ok(Math.abs(prior.x-returned.x)<1 && Math.abs(prior.y-returned.y)<1 && Math.abs(prior.z-returned.z)<0.001);
    const source=map.locator('[data-kind=source] button').filter({hasText:'Archived contrast finding'});
    await source.focus(); await source.click({force:true}); await page.locator('.wb-record-page').waitFor();
    assert.equal(await page.locator('.wb-record-page h1').innerText(),'Archived contrast finding');
    assert.equal(await page.locator('.wb-run-tab-temporary').count(),1);
    await page.locator('.wb-back').click(); await map.waitFor();
    for (const locale of ['ko','en']) {
      await page.setViewportSize({width:1440,height:1000});
      await setLanguage(page, locale);
      for (const theme of ['light','dark']) {
        if(await page.locator('html').getAttribute('data-tapl-theme')!==theme) await page.locator('[data-wb-focus="theme-toggle"]').click();
        for (const [width,height] of [[1440,1000],[390,740],[1100,500]]) {
          await page.setViewportSize({width,height}); await page.waitForTimeout(80);
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
          assert.ok((await map.boundingBox()).height>=250,'graph keeps an operable viewport');
          await page.locator('.wb-secondary-pagination').scrollIntoViewIfNeeded();
          const pager=await page.locator('.wb-secondary-pagination').boundingBox();
          assert.ok(pager.y+pager.height<=height+1,'pagination remains reachable on short screens');
          await page.locator('.wb-page-scroll').evaluate(el=>el.scrollTop=0);
          await shot(page,`memory-map-${locale}-${theme}-${width}x${height}`);
        }
      }
    }
    assert.deepEqual(errors,[]);
  } finally {await page.close();}
});

test('memory graph search and pagination retain the query and return to first-page cue results', { timeout: 30000 }, async () => {
  const {page,errors}=await openPage();
  const requests=[];
  await page.route('**/api/message',async route=>{
    const request=route.request().postDataJSON();
    if(request.command!=='memories') return route.continue();
    requests.push(request);
    const response=await route.fetch(); const payload=await response.json();
    const offset=request.offset||0;
    payload.view={...payload.view,offset,limit:1,memories:payload.view.memories.slice(0,1)};
    return route.fulfill({response,json:payload});
  });
  try {
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.locator('[data-wb-focus="nav:memories"]').click();
    const map=page.locator('.wb-memory-mindmap'); await map.waitFor();
    await page.locator('[data-wb-focus="memory-query"]').fill('interface evidence');
    await page.locator('[data-wb-focus="memory-submit"]').click();
    await page.waitForFunction(()=>document.querySelector('.wb-memory-mindmap')?.dataset.memoryCameraKey.includes('interface evidence'));
    await page.locator('.wb-secondary-pagination button').last().click();
    await page.waitForFunction(()=>document.querySelector('.wb-search-context')?.textContent.includes('2–2'));
    assert.equal(requests.at(-1).query,'interface evidence'); assert.equal(requests.at(-1).offset,1);
    assert.equal(await map.locator('[data-kind=memory]').count(),1);
    assert.equal(await map.locator('[data-kind=source]').count(),1,'only this page creates relationships');
    const sharedCue=map.locator('[data-kind=cue] button').filter({hasText:'interface evidence'});
    await sharedCue.focus(); await page.waitForTimeout(40); await sharedCue.click();
    await page.waitForFunction(()=>document.querySelector('.wb-search-context')?.textContent.includes('1–1'));
    assert.equal(requests.at(-1).offset,0);
    assert.equal(requests.at(-1).query,'interface evidence');
    await page.locator('[data-wb-focus="memory-query"]').fill('zzzxqptnoresult980');
    await page.locator('[data-wb-focus="memory-submit"]').click();
    await page.getByRole('button',{name:'검색 초기화',exact:true}).waitFor();
    assert.equal(await map.count(),0);
    assert.deepEqual(errors,[]);
  } finally {await page.close();}
});

test('workspace memory hub distributes four source branches and keeps every rendered card separate', { timeout: 30000 }, async () => {
  const {page,errors}=await openPage();
  await page.route('**/api/message',async route=>{
    const request=route.request().postDataJSON();
    if(request.command!=='memories') return route.continue();
    const response=await route.fetch();const payload=await response.json();
    const originals=payload.view.memories;
    payload.view.memories=[...originals,...originals.map((memory,index)=>({...memory,id:`radial-preview-${index}`,source_available:false,source:{...memory.source,run_id:`radial-preview-run-${index}`,title:`Source branch ${index+3}`}}))];
    payload.view.total=payload.view.memories.length;
    return route.fulfill({response,json:payload});
  });
  try {
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.locator('[data-wb-focus="nav:memories"]').click();
    const map=page.locator('.wb-memory-mindmap');await map.waitFor();
    await page.mouse.move(1400,30);await page.waitForTimeout(650);
    const nodes=await map.locator('[data-mindmap-node]').evaluateAll(elements=>elements.map(element=>{
      const matrix=new DOMMatrix(getComputedStyle(element).transform),r=element.getBoundingClientRect();
      return {kind:element.dataset.kind,x:matrix.e+element.offsetWidth/2,y:matrix.f+element.offsetHeight/2,b:matrix.b,c:matrix.c,left:r.left,right:r.right,top:r.top,bottom:r.bottom};
    }));
    assert.equal(nodes.filter(node=>node.kind==='workspace').length,1);
    const sources=nodes.filter(node=>node.kind==='source');assert.equal(sources.length,4);
    assert.equal(new Set(sources.map(node=>Math.abs(node.x)>=Math.abs(node.y)?node.x>=0?'right':'left':node.y>=0?'bottom':'top')).size,4);
    for(let a=0;a<nodes.length;a++) {
      assert.equal(nodes[a].b,0);assert.equal(nodes[a].c,0,'card text never rotates');
      for(let b=a+1;b<nodes.length;b++) assert.ok(nodes[a].right<=nodes[b].left||nodes[b].right<=nodes[a].left||nodes[a].bottom<=nodes[b].top||nodes[b].bottom<=nodes[a].top,'rendered cards never overlap');
    }
    const hub=map.locator('[data-kind=workspace] button');
    const centerLabel=await hub.getAttribute('aria-label');assert.ok(centerLabel.includes('워크스페이스'));
    await hub.click();assert.equal(await map.count(),1,'the hub centers the view without opening a record');
    await shot(page,'memory-radial-four-way');
    assert.deepEqual(errors,[]);
  } finally {await page.close();}
});

test('native VS Code palettes update maps, chrome, controls and dialogs without overriding explicit themes', { timeout: 60000 }, async () => {
  const {page,errors}=await openPage();
  const palettes=[
    {mode:'vscode-dark',bg:'#101b2b',surface:'#1d2f43',fg:'#e8eff7',muted:'#a4b3c5',border:'#8d9bad',input:'#152337',inputFg:'#eaf2ff',button:'#27618c',buttonFg:'#ffffff',focus:'#f3bd66',link:'#7bbfff',code:'#0b1421',tip:'#283f58',tipFg:'#edf7ff',info:'#74bfff',passed:'#8ad8ac',error:'#f5a28a',warning:'#ffd075',skipped:'#ceafea',secondary:'#304359',secondaryFg:'#eef2f7'},
    {mode:'vscode-light',bg:'#f4f0e8',surface:'#fffcf6',fg:'#2d2434',muted:'#6d606e',border:'#8f798c',input:'#ede5df',inputFg:'#3b2a42',button:'#684386',buttonFg:'#ffffff',focus:'#ae4a2f',link:'#704398',code:'#e6dcd4',tip:'#f9e8d8',tipFg:'#3e2434',info:'#285ead',passed:'#247447',error:'#a63c36',warning:'#9b6b16',skipped:'#7d4892',secondary:'#e5d7e5',secondaryFg:'#4c3152'}
  ];
  // Distinct roles catch using an input/focus/panel color for ordinary separators.
  const borders=[
    {editor:'#454a56',surface:'#515963',sidebar:'#5b6470',group:'#697580',input:'#788493',widget:'#8c99a8',tooltip:'#9eabba'},
    {editor:'#c4c7cc',surface:'#b7bec6',sidebar:'#a8b2bd',group:'#929fae',input:'#7c8c9e',widget:'#687b91',tooltip:'#526b87'}
  ];
  const rgba=(selector,property)=>page.locator(selector).first().evaluate((element,property)=>{
    const canvas=document.createElement('canvas');canvas.width=canvas.height=1;const context=canvas.getContext('2d');
    context.fillStyle=getComputedStyle(element)[property];context.fillRect(0,0,1,1);return [...context.getImageData(0,0,1,1).data];
  },property);
  const hex=value=>[...value.slice(1).match(/../g).map(part=>parseInt(part,16)),255];
  const native=async (p,border=borders[0])=>{
    await page.evaluate(p=>{
      delete document.documentElement.dataset.taplTheme;
      document.body.className=p.mode;
      const values={
        'sideBar-background':p.bg,'panel-background':p.bg,'editor-background':p.bg,'editorWidget-background':p.surface,
        'editor-foreground':p.fg,'descriptionForeground':p.muted,'panel-border':p.border,'input-border':p.borders.input,
        'editor-border':p.borders.editor,'surface-border':p.borders.surface,'sideBar-border':p.borders.sidebar,
        'editorGroup-border':p.borders.group,'editorWidget-border':p.borders.widget,'widget-border':'#ff00ff',
        'input-background':p.input,'input-foreground':p.inputFg,'button-background':p.button,'button-foreground':p.buttonFg,
        'button-hoverBackground':p.button,'button-secondaryBackground':p.secondary,'button-secondaryForeground':p.secondaryFg,
        'focusBorder':p.focus,'textLink-foreground':p.link,'textLink-activeForeground':p.link,'textCodeBlock-background':p.code,
        'editorHoverWidget-background':p.tip,'editorHoverWidget-foreground':p.tipFg,'editorHoverWidget-border':p.borders.tooltip,
        'editorInfo-foreground':p.info,'testing-iconPassed':p.passed,'errorForeground':p.error,'editorWarning-foreground':p.warning,
        'testing-iconSkipped':p.skipped,'list-hoverBackground':p.secondary,'contrastBorder':'#ffe066'
      };
      for(const [key,value] of Object.entries(values)) document.body.style.setProperty(`--vscode-${key}`,value);
    },{...p,borders:border});
    await page.waitForTimeout(350);
  };
  try {
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.locator('.wb-mm-follow').click(); // Compare unhighlighted native palette tokens.
    for(const [index,p] of palettes.entries()) {
      await page.locator('[data-wb-focus="nav:current"]').click();
      await page.locator('.wb-run-mindmap').waitFor();await page.mouse.move(1400,30);
      await native(p,borders[index]);
      assert.deepEqual(await rgba('.wb-run-mindmap','backgroundColor'),hex(p.bg));
      assert.deepEqual(await rgba('.wb-run-mindmap','color'),hex(p.fg));
      assert.deepEqual(await rgba('.wb-run-mindmap [data-kind=task] button','backgroundColor'),hex(p.surface));
      assert.deepEqual(await rgba('.wb-run-mindmap .wb-mm-state[data-status=progress]','color'),hex(p.info));
      assert.deepEqual(await rgba('.wb-run-mindmap .wb-mm-flow-tail','stroke'),hex(p.info));
      assert.deepEqual(await rgba('.wb-topbar','borderBottomColor'),hex(borders[index].editor));
      assert.deepEqual(await rgba('.wb-sidebar','borderRightColor'),hex(borders[index].editor));
      assert.deepEqual(await rgba('.wb-run-mindmap [data-kind=task] button','borderTopColor'),hex(borders[index].editor));
      await page.keyboard.press('Tab');await page.locator('.wb-run-mindmap').focus();
      assert.deepEqual(await rgba('.wb-run-mindmap','outlineColor'),hex(p.focus));
      await shot(page,`native-${index}-run`);
      await page.locator('[data-wb-focus="nav:tasks"]').click();await page.locator('.wb-tasks-table').waitFor();
      assert.deepEqual(await rgba('[data-wb-focus="filter:all"]','backgroundColor'),hex(p.button));
      assert.deepEqual(await rgba('[data-wb-focus="filter:all"]','color'),hex(p.buttonFg));
      assert.deepEqual(await rgba('.wb-pill-tabs','borderTopColor'),hex(borders[index].editor));
      assert.equal(new Set(await page.locator('.wb-tasks-table .wb-status-label').evaluateAll(nodes=>nodes.map(node=>getComputedStyle(node).color))).size,4);
      await page.locator('[data-wb-focus="nav:current"]').click();await page.locator('.wb-run-mindmap').waitFor();
      await page.mouse.move(1400,30);await page.waitForTimeout(650);
      const detailTask=page.locator('.wb-run-mindmap [data-kind=task] button').filter({hasText:'TASK-013'});
      await detailTask.focus();await page.waitForTimeout(60);await detailTask.click();
      await page.locator('.wb-record-page').waitFor();
      assert.deepEqual(await rgba('.wb-record-page h1','color'),hex(p.fg));
      await shot(page,`native-${index}-detail`);
      await page.locator('[data-wb-focus="nav:memories"]').click();await page.locator('.wb-memory-mindmap').waitFor();
      assert.deepEqual(await rgba('.wb-memory-mindmap','backgroundColor'),hex(p.bg));
      assert.deepEqual(await rgba('.wb-memory-mindmap','color'),hex(p.fg));
      assert.deepEqual(await rgba('.wb-memory-mindmap','borderTopColor'),hex(borders[index].editor));
      assert.deepEqual(await rgba('.wb-search-box .input','backgroundColor'),hex(p.input));
      assert.deepEqual(await rgba('.wb-search-box input','color'),hex(p.inputFg));
      await page.mouse.move(1400,30);await page.waitForTimeout(650);await shot(page,`native-${index}-memory`);
      await page.locator('[data-wb-focus="theme-toggle"]').hover();await page.getByRole('tooltip').waitFor();
      assert.deepEqual(await rgba('[role=tooltip]','backgroundColor'),hex(p.tip));
      assert.deepEqual(await rgba('[role=tooltip]','color'),hex(p.tipFg));
      assert.deepEqual(await rgba('[role=tooltip]','borderTopColor'),hex(borders[index].tooltip));
      await page.keyboard.press('Escape');
      await page.locator('[data-wb-focus="workspace-picker"]').click();await page.getByRole('dialog').waitFor();
      assert.deepEqual(await rgba('.wb-dialog','backgroundColor'),hex(p.surface));
      assert.deepEqual(await rgba('.wb-dialog','borderTopColor'),hex(borders[index].widget));
      assert.deepEqual(await rgba('.wb-dialog-input','borderTopColor'),hex(borders[index].input));
      await page.evaluate(()=>document.body.style.removeProperty('--vscode-editorWidget-border'));
      assert.deepEqual(await rgba('.wb-dialog','borderTopColor'),hex('#ff00ff'),'widget fallback stays independent of input borders');
      await page.evaluate(()=>document.body.style.removeProperty('--vscode-widget-border'));
      assert.deepEqual(await rgba('.wb-dialog','borderTopColor'),hex(borders[index].editor));
      await page.evaluate(border=>{
        document.body.style.setProperty('--vscode-editorWidget-border',border.widget);
        document.body.style.setProperty('--vscode-widget-border','#ff00ff');
      },borders[index]);
      assert.deepEqual(await rgba('.wb-dialog-input','backgroundColor'),hex(p.input));
      assert.deepEqual(await rgba('.wb-dialog .btn-primary','backgroundColor'),hex(p.button));
      assert.deepEqual(await rgba('.wb-dialog .btn-primary','color'),hex(p.buttonFg));
      await shot(page,`native-${index}-dialog`);
      await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'detached'});
      await page.locator('[data-wb-focus="nav:settings"]').click();
      const settingInput=page.locator('[id="setting-search.max_results"]'); await settingInput.waitFor();
      assert.deepEqual(await rgba('[id="setting-search.max_results"]','backgroundColor'),hex(p.input));
      assert.deepEqual(await rgba('[id="setting-search.max_results"]','color'),hex(p.inputFg));
      assert.deepEqual(await rgba('[id="setting-search.max_results"]','borderTopColor'),hex(borders[index].input));
      assert.deepEqual(await rgba('.wb-settings-card','borderTopColor'),hex(borders[index].editor));
      assert.deepEqual(await rgba('.wb-settings-section-title','borderBottomColor'),hex(borders[index].editor));
      await settingInput.fill('0');
      assert.deepEqual(await rgba('.wb-settings-input-error','color'),hex(p.error));
      await shot(page,`native-${index}-settings`);
      await settingInput.fill('12');
      await page.locator('[data-wb-focus="nav:memories"]').click(); await page.locator('.wb-memory-mindmap').waitFor();
    }
    // Body-scoped host variables change live without remounting either map.
    await native(palettes[0]);assert.deepEqual(await rgba('.wb-memory-mindmap','backgroundColor'),hex(palettes[0].bg));
    for(const [remove,expected] of [
      ['editor-border',borders[0].surface],['surface-border',borders[0].sidebar],
      ['sideBar-border',palettes[0].border],['panel-border',borders[0].group]
    ]) {
      await page.evaluate(key=>document.body.style.removeProperty(`--vscode-${key}`),remove);
      assert.deepEqual(await rgba('.wb-topbar','borderBottomColor'),hex(expected),`fallback after ${remove}`);
      assert.deepEqual(await rgba('.wb-sidebar','borderRightColor'),hex(expected));
      assert.deepEqual(await rgba('.wb-memory-mindmap','borderTopColor'),hex(expected));
    }
    await page.evaluate(()=>document.body.style.removeProperty('--vscode-editorGroup-border'));
    assert.equal((await rgba('.wb-topbar','borderBottomColor'))[3],255,'missing theme borders retain a neutral opaque fallback');
    assert.notDeepEqual(await rgba('.wb-topbar','borderBottomColor'),hex(palettes[0].focus));
    await page.evaluate(()=>document.body.style.setProperty('--vscode-panel-border','#ffffff80'));
    assert.deepEqual(await rgba('.wb-topbar','borderBottomColor'),[255,255,255,128],'host alpha is preserved without extra mixing');
    await page.evaluate(()=>document.body.style.setProperty('--vscode-editor-border','transparent'));
    assert.equal((await rgba('.wb-topbar','borderBottomColor'))[3],0,'an intentionally transparent host border stays transparent');
    await native(palettes[0]);
    await page.evaluate(()=>document.body.className='vscode-high-contrast');
    assert.deepEqual(await rgba('.wb-topbar','borderBottomColor'),hex('#ffe066'));
    assert.deepEqual(await rgba('.wb-sidebar','borderRightColor'),hex('#ffe066'));
    assert.deepEqual(await rgba('.wb-memory-mindmap','borderTopColor'),hex('#ffe066'));
    await page.locator('[data-wb-focus="nav:current"]').click(); await page.locator('.wb-run-mindmap').waitFor();
    assert.deepEqual(await rgba('.wb-mm-edge-running .wb-mm-edge','stroke'),hex('#ffe066'));
    await page.locator('[data-wb-focus="nav:memories"]').click(); await page.locator('.wb-memory-mindmap').waitFor();
    await page.evaluate(()=>document.body.className='vscode-high-contrast-light');
    assert.deepEqual(await rgba('.wb-topbar','borderBottomColor'),hex('#ffe066'));
    assert.deepEqual(await rgba('.wb-memory-mindmap','borderTopColor'),hex('#ffe066'));
    await page.evaluate(()=>document.documentElement.dataset.taplTheme='light');
    await page.waitForTimeout(350);
    assert.deepEqual(await rgba('.wb-memory-mindmap','backgroundColor'),hex('#f7f8fa'));
    assert.deepEqual(await rgba('.wb-memory-mindmap','color'),hex('#222d3b'));
    assert.deepEqual(await rgba('.wb-topbar','borderBottomColor'),hex('#e9edf2'));
    assert.deepEqual(await rgba('.wb-memory-mindmap','borderTopColor'),hex('#dce2e9'));
    await page.evaluate(()=>document.body.style.setProperty('--vscode-sideBar-background','#ff00ff'));
    assert.deepEqual(await rgba('.wb-memory-mindmap','backgroundColor'),hex('#f7f8fa'),'manual light palette wins over native body values');
    await page.evaluate(()=>document.documentElement.dataset.taplTheme='dark');
    await page.waitForTimeout(350);
    assert.deepEqual(await rgba('.wb-memory-mindmap','backgroundColor'),hex('#151b24'));
    assert.deepEqual(await rgba('.wb-memory-mindmap','color'),hex('#e6edf5'));
    assert.deepEqual(await rgba('.wb-topbar','borderBottomColor'),hex('#293545'));
    assert.deepEqual(await rgba('.wb-memory-mindmap','borderTopColor'),hex('#364354'));
    assert.deepEqual(errors,[]);
  } finally {await page.close();}
});

test('PLAN, FINDING, memories and diagnostics use reading pages and nested vertical fields', { timeout: 45000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await page.locator('.wb-mm-node[data-kind=plan] button').first().click({ force:true });
    await page.locator('.wb-record-page').waitFor();
    assert.equal(await page.locator('.wb-reading-section h2').filter({ hasText: '목적' }).count(), 1);
    assert.equal(await page.locator('.wb-reading-section h2').filter({ hasText: '요구사항' }).count(), 1);
    assert.equal(await page.locator('.wb-reading-section h2').filter({ hasText: /^내용$/ }).count(), 0);
    assert.equal(await page.getByText('Legacy PLAN body repeats the structured fields.', { exact: false }).isVisible(), false);
    const additional = page.locator('.wb-record-disclosures > details').first();
    await additional.locator('summary').first().click();
    await page.getByText('Legacy PLAN body repeats the structured fields.', { exact: false }).waitFor();
    await shot(page, 'plan-detail-ko-light');
    await page.locator('.wb-back').click();
    await page.locator('[data-wb-focus="explore:FINDING"]').click();
    await page.locator('.wb-fold-list button').first().click();
    await page.locator('.wb-record-page').waitFor();
    assert.equal(await page.evaluate(() => window.untrusted), undefined);
    assert.ok((await page.locator('.wb-record-page').innerText()).includes('<script>window.untrusted = true</script>'));
    await shot(page, 'finding-detail-ko-light');
    await page.locator('[data-wb-focus="nav:memories"]').click();
    await page.locator('.wb-memory-mindmap [data-kind=memory]').first().waitFor();
    assert.equal(await page.locator('.wb-memory-mindmap [data-kind=memory]').count(), 2);
    assert.equal(await page.locator('.tapl-memory-list,.tapl-card').count(), 0);
    await page.mouse.move(1400,100);await page.waitForTimeout(650);
    await shot(page, 'memories-ko-light');
    const findingMemory=page.locator('.wb-memory-mindmap [data-kind=memory]').filter({ hasText: 'original contrast finding' }).locator('button');
    await findingMemory.focus();await page.waitForTimeout(60);await findingMemory.click();
    await page.locator('.wb-memory-source-preview').waitFor();
    await shot(page, 'memory-detail-ko-light');
    await page.locator('.wb-memory-origin button').click();
    await page.locator('.wb-record-page').waitFor();
    assert.equal(await page.locator('.wb-record-page h1').innerText(), 'Archived contrast finding');
    assert.equal(await page.locator('.wb-run-tab-temporary').count(), 1);
    await page.locator('.wb-back').click();
    await page.locator('.wb-memory-source-preview').waitFor();
    await page.getByRole('button', { name: '디버그', exact: true }).click();
    await page.locator('.wb-secondary-event').nth(2).waitFor();
    const rows = await page.locator('.wb-secondary-event').evaluateAll(elements => elements.map(el => {
      const row = el.getBoundingClientRect(), line = getComputedStyle(el, '::before');
      return { top: row.top, bottom: row.bottom, lineTop: row.top + parseFloat(line.top), lineBottom: line.bottom === 'auto' ? row.top + parseFloat(line.top) + parseFloat(line.height) : row.bottom - parseFloat(line.bottom) };
    }));
    for (let i = 0; i < rows.length - 1; i++) assert.ok(Math.abs(rows[i].lineBottom - rows[i + 1].lineTop) < 1, 'continuous event connector');
    await shot(page, 'diagnostics-ko-light');
    await page.setViewportSize({ width: 650, height: 700 });
    assert.equal(await page.evaluate(() => document.body.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('icon tooltips work on hover/focus and actual status colors stay distinct in both themes', { timeout: 30000 }, async () => {
  const { page, errors } = await openPage();
  try {
    const picker = page.locator('[data-wb-focus="workspace-picker"]');
    await page.locator('.wb-sidebar').hover({ position: { x: 20, y: 5 } });
    await page.waitForTimeout(350);
    await picker.hover();
    await page.getByRole('tooltip').waitFor();
    assert.equal(await page.getByRole('tooltip').innerText(), await picker.getAttribute('aria-label'));
    const rect = await page.getByRole('tooltip').boundingBox();
    assert.ok(rect.x >= 0 && rect.x + rect.width <= 1440);
    await page.keyboard.press('Escape');
    await page.locator('[data-wb-focus="theme-toggle"]').focus();
    await page.getByRole('tooltip').waitFor();
    assert.equal(await page.getByRole('tooltip').innerText(), await page.locator('[data-wb-focus="theme-toggle"]').getAttribute('aria-label'));
    await page.keyboard.press('Escape');
    await page.locator('[data-wb-focus="nav:tasks"]').click();
    const colors = () => page.locator('.wb-tasks-table .wb-status-label').evaluateAll(elements => elements.map(el => getComputedStyle(el).color));
    assert.equal(new Set(await colors()).size, 4);
    await page.locator('[data-wb-focus="theme-toggle"]').click();
    await page.waitForFunction(() => document.documentElement.dataset.taplTheme === 'dark');
    assert.equal(new Set(await colors()).size, 4);
    await page.locator('[data-wb-focus="nav:current"]').click();
    await page.mouse.move(1000,800);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench').dataset.sidebarExpanded === 'false');
    await shot(page, 'current-ko-dark');
    await page.locator('.wb-mm-node[data-kind=task] button').first().focus();
    await page.locator('.wb-mm-node[data-kind=task] button').first().click();
    await page.locator('.wb-record-page').waitFor();
    await page.locator('.wb-record-disclosures > details').filter({ hasText: 'nested' }).locator('summary').first().click();
    assert.ok(await page.locator('.wb-value-branch').count() > 0);
    assert.equal(await page.locator('.wb-value-tree pre').count(), 0);
    await shot(page, 'task-fields-ko-dark');
    await page.setViewportSize({ width: 650, height: 700 });
    const body = await page.locator('.wb-reading-body').boundingBox(), properties = await page.locator('.wb-record-properties').boundingBox();
    assert.ok(body.y < properties.y, 'reading body precedes properties on narrow screens');
    assert.equal(await page.evaluate(() => document.body.scrollWidth <= innerWidth), true);
    await shot(page, 'task-detail-narrow-dark');
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('automatic following shows the action tooltip on hover and keyboard focus in both languages', { timeout: 30000 }, async () => {
  for (const [locale, on, off] of [
    ['ko', '자동 추적 켜기', '자동 추적 끄기'],
    ['en', 'Turn on automatic following', 'Turn off automatic following']
  ]) {
    const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: locale === 'ko' ? 'ko-KR' : 'en-US' });
    const errors = []; page.on('pageerror', error => errors.push(error.message));
    await page.emulateMedia({ colorScheme: locale === 'ko' ? 'dark' : 'light' });
    const toggle = page.locator('[data-wb-focus="mindmap-follow"]'), tooltip = page.getByRole('tooltip');
    const hide = async () => {
      await page.mouse.move(700, 30);
      await toggle.evaluate(element => element.blur());
      await tooltip.waitFor({ state: 'hidden' });
    };
    const shown = async (label, input) => {
      if (input === 'hover') await toggle.hover();
      else await toggle.focus();
      await tooltip.waitFor();
      assert.equal(await tooltip.innerText(), label, `${locale}: rendered ${input} tooltip`);
      const id = await tooltip.getAttribute('id');
      assert.ok((await toggle.getAttribute('aria-describedby')).split(/\s+/).includes(id));
      assert.equal(await toggle.getAttribute('title'), null, 'the custom layer suppresses duplicate native tooltips');
    };
    try {
      await page.goto(origin); await toggle.waitFor();
      const accessibleName = await toggle.getAttribute('aria-label');
      assert.equal(await toggle.getAttribute('aria-pressed'), 'true');
      await shown(off, 'hover'); await shot(page, `follow-tooltip-${locale}-on`);
      await hide(); assert.equal(await toggle.getAttribute('title'), off, 'native title is restored after hover');
      await toggle.click();
      assert.equal(await toggle.getAttribute('aria-pressed'), 'false');
      await hide(); await shown(on, 'hover'); await shot(page, `follow-tooltip-${locale}-off`);
      await hide(); await shown(on, 'focus');
      await page.keyboard.press('Space');
      assert.equal(await toggle.getAttribute('aria-pressed'), 'true');
      await hide(); await shown(off, 'focus');
      assert.equal(await toggle.getAttribute('aria-label'), accessibleName, 'the toggle keeps its stable accessible name');
      await hide(); assert.equal(await toggle.getAttribute('title'), off);
      assert.deepEqual(errors, []);
    } finally { await page.close(); }
  }
});

test('an unselected initial workspace browses folders and opens a selection without typing a path', { timeout: 30000 }, async () => {
  const extra = await startServer(['--without-default']);
  const page = await isolatedPage({ viewport: { width: 1000, height: 700 }, locale: 'en-US' });
  try {
    await page.goto(extra.url);
    await page.locator('dialog.wb-workspace-dialog').waitFor();
    assert.equal(await page.locator('.tapl-workbench').count(), 1);
    assert.equal(await page.locator('.tapl-workspace-orbit,.tapl-workspace-card').count(), 0);
    const modal = page.locator('.wb-workspace-dialog');
    await modal.getByRole('region', { name: 'Folders', exact: true }).getByRole('button', { name: 'second', exact: true }).click();
    await page.waitForFunction(expected => document.querySelector('#tapl-workspace-path')?.value === expected, secondWorkspace);
    assert.equal(await modal.locator('.wb-folder-list li').first().innerText(), '../');
    assert.equal(await modal.locator('.wb-folder-toolbar').getByRole('button', { name: 'Parent folder', exact: true }).count(), 0);
    await modal.getByRole('button', { name: 'Parent folder', exact: true }).click();
    await page.waitForFunction(expected => document.querySelector('#tapl-workspace-path')?.value === expected, workspace);
    await modal.getByRole('region', { name: 'Folders', exact: true }).getByRole('button', { name: 'second', exact: true }).click();
    await page.locator('.wb-workspace-dialog button[type=submit]').click();
    await page.locator('dialog.wb-workspace-dialog').waitFor({ state: 'detached' });
    await page.locator('.wb-run-mindmap').waitFor();
    assert.ok((await page.locator('[data-wb-focus="workspace-picker"]').getAttribute('title')).includes(secondWorkspace));
    await shot(page, 'workspace-initial-en');
  } finally { await page.close(); extra.process.kill(); }
});

test('archive fallback, events, recoverable errors and unsupported memory share the new surfaces', { timeout: 30000 }, async () => {
  const { page, errors } = await openPage();
  let failDebug = false, unsupportedMemory = false;
  await page.route('**/api/message', async route => {
    const request = route.request().postDataJSON();
    if (request.command === 'debug' && failDebug) {
      failDebug = false;
      return route.fulfill({ json: { type: 'error', message: 'Temporary viewer connection failure', locale: 'ko', layout: 'auto' } });
    }
    if (request.command === 'openArchive' || (request.command === 'memories' && unsupportedMemory)) {
      const response = await route.fetch();
      const payload = await response.json();
      if (request.command === 'openArchive') delete payload.view.context;
      if (request.command === 'memories') payload.capabilities.associativeMemory = false;
      return route.fulfill({ response, json: payload });
    }
    return route.continue();
  });
  try {
    await page.locator('[data-wb-focus="nav:records"]').click();
    const group = page.locator('.wb-search-group').filter({ hasText: 'Archived design' });
    await group.locator('.wb-search-group-header').click();
    await group.locator('.wb-search-result').first().click();
    await page.locator('.wb-record-page').waitFor();
    await page.locator('.wb-reading-archive').click();
    await page.locator('.wb-secondary-record').waitFor();
    assert.ok((await page.locator('.wb-secondary').innerText()).includes('Archived contrast finding'));
    await shot(page, 'archive-fallback-ko-light');
    await page.locator('.wb-secondary-footer > button').click();
    await page.locator('.wb-secondary-section').waitFor();
    await shot(page, 'archive-events-ko-light');
    failDebug = true;
    await page.getByRole('button', { name: '디버그', exact: true }).click();
    await page.getByRole('alert').waitFor();
    assert.ok((await page.getByRole('alert').innerText()).includes('Temporary viewer connection failure'));
    await shot(page, 'error-ko-light');
    await page.locator('.wb-secondary-actions > button').first().click();
    await page.locator('.wb-run-mindmap').waitFor();
    unsupportedMemory = true;
    await page.locator('[data-wb-focus="nav:memories"]').click();
    await page.locator('.wb-empty').waitFor();
    assert.equal(await page.locator('.wb-memory-mindmap').count(), 0);
    await shot(page, 'memory-unsupported-ko-light');
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('initial loading retains the fixed shell', { timeout: 30000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1280, height: 800 }, locale: 'en-US' });
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route('**/api/message', async route => { if (route.request().postDataJSON().command === 'ready') await gate; await route.continue(); });
  try {
    await page.goto(origin);
    await page.locator('.tapl-workbench').waitFor();
    await page.locator('.wb-secondary-loading').waitFor();
    assert.equal(await page.locator('.wb-sidebar').count(), 1);
    await shot(page, 'loading-en-light');
    release();
    await page.locator('.wb-run-mindmap').waitFor();
  } finally { release(); await page.close(); }
});

test('RUN follows executing TASK and PLAN context with resistant gestures, refresh and source-safe preferences', { timeout: 60000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'ko-KR' });
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  let overview;
  await page.route('**/api/message', async route => {
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'overview') {
      if (!overview) {
        payload.view.status.tasks.forEach((task, index, tasks) => { task.status = index === Math.floor(tasks.length / 2) ? 'In Progress' : 'Pending'; });
        overview = structuredClone(payload);
      } else if (payload.view.status.active_run?.id === overview.view.status.active_run.id) {
        payload.view.status = structuredClone(overview.view.status);
      }
    }
    await route.fulfill({ response, json: payload });
  });
  const map = page.locator('.wb-run-mindmap'), toggle = page.locator('[data-wb-focus="mindmap-follow"]');
  const camera = () => map.locator('.wb-mm-world').evaluate(el => { const m = new DOMMatrix(getComputedStyle(el).transform); return { x: m.e, y: m.f, z: m.a }; });
  const projected = async () => {
    const expected = overview.view.status.tasks.filter(task => task.status === 'In Progress').map(task => `task:${task.id}`).sort();
    await page.waitForFunction(expected => {
      const actual = [...document.querySelectorAll('.wb-run-mindmap [data-kind=task] button[data-status="In Progress"]')]
        .map(node => node.dataset.wbFocus).sort();
      return JSON.stringify(actual) === JSON.stringify(expected);
    }, expected);
  };
  const publish = async () => {
    await page.evaluate(payload => window.postMessage({ ...payload, type: 'view:update' }, '*'), overview);
    await projected();
  };
  const centered = () => page.waitForFunction(() => {
    const map = document.querySelector('.wb-run-mindmap'), bounds = map.getBoundingClientRect();
    const tasks = [...map.querySelectorAll('[data-kind=task] button[data-status="In Progress"]')].map(el => el.closest('[data-kind]'));
    const targets = new Set([map.querySelector('[data-kind=run]'), ...tasks].filter(Boolean));
    if (tasks.length) {
      const nodes = [...map.querySelectorAll('[data-mindmap-node]')];
      for (const task of tasks) {
        const edge = [...map.querySelectorAll('[data-from][data-to]')].find(edge => edge.dataset.to === task.dataset.mindmapNode);
        const parent = edge && nodes.find(node => node.dataset.mindmapNode === edge.dataset.from);
        if (parent?.dataset.kind === 'plan') targets.add(parent);
      }
    } else {
      const plans = [...map.querySelectorAll('[data-kind=plan] button')];
      const executing = plans.filter(plan => plan.dataset.status === 'In Progress');
      for (const plan of executing.length ? executing : plans.filter(plan => ['Draft', 'Finalized'].includes(plan.dataset.status)))
        targets.add(plan.closest('[data-kind]'));
    }
    if (!targets.size) return false;
    const rectangles = [...targets].map(node => node.getBoundingClientRect());
    const left = Math.min(...rectangles.map(r => r.left)), right = Math.max(...rectangles.map(r => r.right));
    const top = Math.min(...rectangles.map(r => r.top)), bottom = Math.max(...rectangles.map(r => r.bottom));
    return Math.abs((left + right - bounds.left - bounds.right) / 2) < 1
      && Math.abs((top + bottom - bounds.top - bounds.bottom) / 2) < 1
      && left >= bounds.left && right <= bounds.right && top >= bounds.top && bottom <= bounds.bottom;
  });
  const focusedTask = async () => {
    // Back can briefly show a centered fit of the previous snapshot before tracking resumes.
    await map.waitFor();
    await projected();
    await centered();
    await page.waitForFunction(async () => {
      const world = document.querySelector('.wb-run-mindmap .wb-mm-world');
      if (!world) return false;
      const transform = getComputedStyle(world).transform;
      if (new DOMMatrix(transform).a <= 1) return false;
      await new Promise(resolve => requestAnimationFrame(resolve));
      return world.isConnected && getComputedStyle(world).transform === transform;
    });
  };
  const enable = async () => { if (await toggle.getAttribute('aria-pressed') !== 'true') await toggle.click(); await centered(); };
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(origin); await focusedTask();
    await shot(page, 'run-follow-task-plan');
    assert.ok((await camera()).z > 1, 'focused TASK and parent PLAN enlarge for readability');
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true');
    assert.equal(await toggle.getAttribute('aria-label'), 'RUN과 진행 중인 작업 추적');
    assert.equal(await toggle.getAttribute('title'), '자동 추적 끄기');
    const first = map.locator('[data-kind=task] button[data-status="In Progress"]');
    await first.hover(); assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'hover keeps following');
    await first.click(); await page.locator('.wb-record-page').waitFor();
    await page.locator('.wb-back').click(); await focusedTask();
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'ordinary node navigation retains following');
    const box = await map.boundingBox(), x = box.x + box.width / 2, y = box.y + 40;
    const originCamera = await camera(), direction = originCamera.x > 0 ? -1 : 1;
    await page.mouse.move(x, y); await page.mouse.down(); await page.mouse.move(x + direction * 12, y + 8); await page.waitForTimeout(50);
    const resisted = await camera();
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true');
    assert.ok((resisted.x - originCamera.x) * direction > 4 && (resisted.x - originCamera.x) * direction < 8,
      'small drag visibly bends with soft resistance');
    await page.mouse.up(); await centered();
    await page.mouse.move(x, y); await page.mouse.down(); await page.mouse.move(x + direction * 219, y); await page.waitForTimeout(40);
    const held = await camera(); assert.equal(await toggle.getAttribute('aria-pressed'), 'true');
    await page.mouse.move(x + direction * 221, y); await page.waitForTimeout(40);
    const released = await camera(); assert.equal(await toggle.getAttribute('aria-pressed'), 'false');
    assert.equal(await toggle.getAttribute('title'), '자동 추적 켜기');
    assert.ok(Math.abs(released.x - held.x) < 3, 'crossing the magnet threshold has no jump');
    await page.mouse.move(x + direction * 251, y); await page.waitForTimeout(40);
    assert.ok(((await camera()).x - released.x) * direction > 20, 'same pointer gesture continues free pan');
    await page.mouse.up();
    await page.getByRole('tab', { name: /Second active RUN/ }).click();
    await map.waitFor();
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'another RUN starts following');
    await page.getByRole('tab', { name: /Viewer redesign/ }).click(); await map.waitFor();
    assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'return retains the selected RUN preference');
    await enable();
    await map.evaluate(el => {
      const rect = el.getBoundingClientRect(), init = { bubbles: true, pointerId: 71, pointerType: 'touch', button: 0, clientX: rect.x + rect.width / 2, clientY: rect.y + 40 };
      el.dispatchEvent(new PointerEvent('pointerdown', init));
      window.dispatchEvent(new PointerEvent('pointermove', { ...init, clientX: init.clientX + 14 }));
      window.dispatchEvent(new PointerEvent('pointerup', { ...init, clientX: init.clientX + 14 }));
    });
    await centered(); assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'single touch drag has the same resistance');
    for (const action of [
      () => map.locator('.wb-mm-camera-controls button').last().click(),
      async () => { await map.focus(); await page.keyboard.press('ArrowRight'); },
      () => map.locator('.wb-mm-camera-controls button').nth(1).click()
    ]) {
      await action(); assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'manual camera action releases tracking');
      await map.evaluate(el => el.dispatchEvent(new Event('gestureend', { bubbles: true, cancelable: true })));
      await enable();
    }
    const wheel = (deltaX, deltaY, extra = {}) => map.evaluate((el, input) => {
      const rect = el.getBoundingClientRect();
      el.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: rect.x + rect.width / 2,
        clientY: rect.y + 40, ...input }));
      return new Promise(resolve => requestAnimationFrame(() => {
        const matrix = new DOMMatrix(getComputedStyle(el.querySelector('.wb-mm-world')).transform);
        resolve({ x: matrix.e, y: matrix.f, z: matrix.a });
      }));
    }, { deltaX, deltaY, ...extra });
    await wheel(0, 0); assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'zero wheel input is inert');
    for (let burst = 0; burst < 3; burst++) {
      const bent = await wheel(0, 70);
      assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'small trackpad pan resists');
      const travel = originCamera.y - bent.y;
      assert.ok(travel > 8 && travel < 20, `small trackpad movement bends softly: ${JSON.stringify({ originCamera, bent })}`);
      await centered();
    }
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'separated gestures never accumulate intent');
    const wheelStroke = await map.evaluate(async el => {
      const read = () => new DOMMatrix(getComputedStyle(el.querySelector('.wb-mm-world')).transform).e;
      const following = () => el.querySelector('.wb-mm-follow').getAttribute('aria-pressed') === 'true';
      let held = read(), steps = 0;
      while (following() && steps < 40) {
        held = read(); steps++;
        el.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: 20 }));
        await new Promise(resolve => requestAnimationFrame(resolve));
      }
      return { held, released: read(), steps };
    });
    assert.ok(wheelStroke.steps > 10 && wheelStroke.steps < 40, 'one moderate continuous stroke reaches the corrected release distance');
    assert.ok(Math.abs(wheelStroke.held-originCamera.x) > 30, 'view visibly bends before release');
    assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'continuous net wheel motion releases');
    assert.ok(Math.abs(wheelStroke.released-wheelStroke.held) < 8, `wheel release is continuous: ${JSON.stringify(wheelStroke)}`);
    await enable();
    const softPinch = await wheel(0, -20, { ctrlKey: true });
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'small ctrl-wheel pinch stays magnetic');
    assert.ok(softPinch.z > originCamera.z * 1.05 && softPinch.z < originCamera.z * 1.15,
      `small pinch bends softly: ${JSON.stringify({ originCamera, softPinch })}`);
    await centered();
    await wheel(0, -60, { ctrlKey: true });
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'pinch has a long elastic scale range');
    await wheel(0, -5, { ctrlKey: true });
    assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'sustained ctrl-wheel pinch releases');
    await enable();
    const native = (type, scale) => map.evaluate((el, { type, scale }) => {
      const event = new Event(type, { bubbles: true, cancelable: true });
      Object.defineProperty(event, 'scale', { value: scale }); el.dispatchEvent(event);
    }, { type, scale });
    await native('gesturestart', 1);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'native pinch start alone keeps follow');
    await native('gesturechange', 1.12); await page.waitForTimeout(25);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'small native pinch resists');
    await native('gesturechange', NaN);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'invalid native scale is ignored');
    await native('gesturecancel', 1.12); await centered();
    await native('gesturestart', 1); await native('gesturechange', 1e100); await page.waitForTimeout(25);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'false');
    assert.ok((await camera()).z <= 2.8, 'huge pinch respects the zoom ceiling at release');
    await native('gestureend', 1e100); await enable();
    await native('gesturestart', 1); await native('gesturechange', 1e-100); await page.waitForTimeout(25);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'false');
    assert.ok((await camera()).z >= .08, 'huge contraction respects the manual zoom floor');
    await native('gestureend', 1e-100); await enable();
    const touch = (type, id, offset) => map.evaluate((el, { type, id, offset }) => {
      const rect = el.getBoundingClientRect();
      const event = new PointerEvent(type, { bubbles: true, cancelable: true, pointerId: id, pointerType: 'touch',
        button: 0, clientX: rect.x + rect.width / 2 + offset, clientY: rect.y + 40 });
      (type === 'pointerdown' ? el : window).dispatchEvent(event);
    }, { type, id, offset });
    await touch('pointerdown', 81, -50); await touch('pointerdown', 82, 50);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'second finger alone keeps follow');
    await touch('pointermove', 82, 60); await page.waitForTimeout(25);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'small touch pinch resists');
    await touch('pointercancel', 82, 60); await touch('pointermove', 81, -40);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'cancel rebases remaining finger without release');
    await touch('pointerup', 81, -40); await centered();
    await touch('pointerdown', 81, -50); await touch('pointerdown', 82, 50); await touch('pointermove', 82, 130);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'deliberate touch pinch releases');
    await touch('pointerup', 82, 130); await touch('pointerup', 81, -50); await enable();
    // Snapshot replacement and resize must cancel pending wheel springback timers.
    await page.waitForTimeout(150); await wheel(0, 50);
    overview.view.status.tasks.forEach((task, index, tasks) => { task.status = index === tasks.length - 1 ? 'In Progress' : 'Pending'; });
    await publish(); await centered();
    const moved = await camera(); assert.ok(Math.abs(moved.y - originCamera.y) > 100, 'snapshot follows the new executing TASK');
    overview.view.status.tasks[0].status = 'In Progress'; await publish(); await centered();
    const multiple = await camera(); assert.ok(multiple.z < moved.z, 'concurrent TASKs fit together');
    await page.setViewportSize({ width: 390, height: 360 }); await centered();
    await shot(page, 'run-follow-task-plan-short');
    assert.ok((await camera()).z <= multiple.z, 'resize recomputes the executing boundaries');
    await page.setViewportSize({ width: 1440, height: 1000 }); await centered();
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    overview.view.status.tasks[0].status = 'Pending'; await publish(); await centered();
    overview.view.status.tasks.forEach(task => { task.status = 'Completed'; });
    overview.view.status.plans.forEach((plan, index) => { plan.status = index === 0 ? 'In Progress' : 'Finalized'; });
    await publish(); await centered();
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'PLAN-only execution remains framed');
    overview.view.status.plans.forEach(plan => { plan.status = 'Finalized'; }); await publish(); await centered();
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'Finalized PLANs remain framed before more TASK execution');
    overview.view.status.plans.forEach(plan => { plan.status = 'Completed'; }); await publish();
    await page.waitForFunction(() => { const m = new DOMMatrix(getComputedStyle(document.querySelector('.wb-mm-world')).transform); return Math.abs(m.e) < .1 && Math.abs(m.f) < .1; });
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'no executing TASK returns to RUN view without disabling');
    await toggle.click();
    const status = overview.view.status;
    const originalSnapshot = { run: { ...status.active_run, source_db: status.active_run.source_db ?? status.source_db }, plans: status.plans, tasks: status.tasks, findings: [], task_counts: status.task_counts, active_batches: [], active_executions: [], readonly: false };
    const peerSnapshot = structuredClone(originalSnapshot); peerSnapshot.run.source_db += '.peer';
    for (const item of [...peerSnapshot.tasks, ...peerSnapshot.plans]) item.source_db = peerSnapshot.run.source_db;
    const postSnapshot = snapshot => page.evaluate(snapshot => window.postMessage({ type: 'view:update', view: { type: 'run', snapshot } }, '*'), snapshot);
    await postSnapshot(peerSnapshot);
    await page.waitForFunction(source => JSON.parse(document.querySelector('.wb-run-mindmap').dataset.runKey)[0] === source, peerSnapshot.run.source_db);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'same RUN ID in another DB has a separate preference');
    await postSnapshot(originalSnapshot);
    await page.waitForFunction(source => JSON.parse(document.querySelector('.wb-run-mindmap').dataset.runKey)[0] === source, originalSnapshot.run.source_db);
    assert.equal(await toggle.getAttribute('aria-pressed'), 'false', 'source preference restores independently');
    originalSnapshot.run.status = 'completed'; await postSnapshot(originalSnapshot);
    await toggle.waitFor({ state: 'detached' });
    assert.equal(await map.getAttribute('data-following'), null, 'ended RUN no longer tracks');
    await page.reload(); await map.waitFor();
    assert.equal(await toggle.getAttribute('aria-pressed'), 'true', 'reload resets to following');
    await page.locator('[data-wb-focus="nav:memories"]').click(); await page.locator('.wb-memory-mindmap').waitFor();
    assert.equal(await toggle.count(), 0); assert.equal(await page.locator('.wb-memory-mindmap').getAttribute('data-following'), null);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('trackpad acceleration stays attached, direct input has no extra easing, and momentum cannot stretch or replay the return', { timeout: 30000 }, async () => {
  const { page, errors } = await openPage();
  try {
    await page.mouse.move(1400, 30);
    const traces = await page.locator('.wb-run-mindmap').evaluate(async el => {
      const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
      const frames = async count => { for (let i = 0; i < count; i++) await frame(); };
      const read = () => { const m = new DOMMatrix(getComputedStyle(el.querySelector('.wb-mm-world')).transform); return m.e; };
      const toggle = el.querySelector('.wb-mm-follow');
      const following = () => toggle.getAttribute('aria-pressed') === 'true';
      const wheel = (deltaX, momentum) => {
        const r = el.getBoundingClientRect();
        const event = new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX, clientX: r.x+r.width/2, clientY: r.y+40 });
        Object.defineProperty(event, 'momentum', { value: momentum });
        el.dispatchEvent(event);
      };
      const reset = async () => { if (following()) toggle.click(); toggle.click(); await frames(35); };
      const result = [];
      for (const native of [true, false]) {
        await reset(); const origin = read();
        const direct = native ? false : undefined, momentum = native ? true : undefined;
        wheel(120, direct); await frame(); const immediate = read();
        await frames(4); const later = read();
        await reset();
        for (const delta of [12, 40, 100]) { wheel(delta, direct); await frame(); }
        const peak = Math.abs(read()-origin), attached = following(), tail = [];
        for (const delta of [60, 40, 25, 16, 10, 6, 4, 2, 1, .5, .25, .1, .05]) {
          wheel(delta, momentum); await frame(); tail.push(Math.abs(read()-origin));
        }
        const before = read(); wheel(-120, direct); await frame(); const after = read();
        result.push({ native, immediate: immediate-origin, later: later-origin, peak, attached, tail, regrab: after-before, following: following() });
      }
      return result;
    });
    for (const trace of traces) {
      const detail = JSON.stringify(trace);
      assert.ok(Math.abs(trace.immediate) > 2, `direct input moves on the next frame: ${detail}`);
      assert.ok(Math.abs(trace.later-trace.immediate) < .2, `no second easing stretches direct input: ${detail}`);
      assert.ok(trace.peak > 12 && trace.peak < 55, `accelerated spike is compressed: ${detail}`);
      assert.equal(trace.attached, true, detail);
      assert.ok(trace.tail.at(-1) < trace.peak*.4, `return progresses while momentum is still arriving: ${detail}`);
      assert.ok(trace.regrab > 2 && trace.regrab < 18, `new input starts at the visible return position across frame cadences: ${detail}`);
      assert.equal(trace.following, true, `momentum cannot release following: ${detail}`);
    }
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

test('same RUN refresh preserves sustained pointer, trackpad and native pinch gestures', { timeout: 30000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'en-US' });
  let overview;
  await page.route('**/api/message', async route => {
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'overview') overview = structuredClone(payload);
    await route.fulfill({ response, json: payload });
  });
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(origin); await page.locator('.wb-run-mindmap').waitFor();
    const trace = await page.locator('.wb-run-mindmap').evaluate(async (el, payload) => {
      const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
      const frames = async count => { for (let index = 0; index < count; index++) await frame(); };
      const read = () => { const m = new DOMMatrix(getComputedStyle(el.querySelector('.wb-mm-world')).transform); return { x: m.e, y: m.f, z: m.a }; };
      const toggle = () => el.querySelector('[data-wb-focus="mindmap-follow"]');
      const following = () => toggle().getAttribute('aria-pressed') === 'true';
      const enable = async () => { if (!following()) toggle().click(); await frames(3); };
      const refresh = async () => {
        payload.view.status.tasks[0].title += ' updated';
        window.postMessage({ ...payload, type: 'view:update' }, '*'); await frames(3);
      };
      const rect = el.getBoundingClientRect(), x = rect.x + rect.width / 2, y = rect.y + 100;
      const pointer = (type, clientX) => (type === 'pointerdown' ? el : window).dispatchEvent(new PointerEvent(type,
        { bubbles: true, cancelable: true, pointerId: 111, pointerType: 'touch', button: 0, clientX, clientY: y }));
      const wheel = deltaX => el.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX, clientX: x, clientY: y }));
      const native = (type, scale) => { const event = new Event(type, { bubbles: true, cancelable: true }); Object.defineProperty(event, 'scale', { value: scale }); el.dispatchEvent(event); };
      await frames(3);
      pointer('pointerdown', x); pointer('pointermove', x + 120); await frame(); const held = read();
      await refresh(); const afterRefresh = read();
      pointer('pointermove', x + 180); await frame(); const continued = read();
      pointer('pointermove', x + 250); await frame(); const pointerReleased = !following();
      pointer('pointerup', x + 250); await enable();
      wheel(700); await frame(); const wheelHeld = read();
      await refresh(); const wheelAfterRefresh = read();
      wheel(600); await frame();
      for (let i = 0; i < 80 && following(); i++) { wheel(100); await frame(); }
      const wheelReleased = !following();
      await enable();
      native('gesturestart', 1); native('gesturechange', 1.2); await frame();
      await refresh(); native('gesturechange', 1.7); await frame(); const nativeReleased = !following();
      native('gestureend', 1.7);
      await enable(); await frames(10);
      wheel(50); window.dispatchEvent(new Event('blur'));
      const blurred = read();
      payload.view.status.tasks.forEach((task, index, tasks) => { task.status = index === tasks.length - 1 ? 'In Progress' : 'Pending'; });
      await refresh(); await frames(3);
      const afterBlurRefresh = read();
      el.style.width = `${rect.width / 2}px`;
      await frames(3);
      const afterBlurResize = read(), resizedFraming = framing();
      el.style.width = ''; await frames(3);
      function framing() {
        const nodes = [...el.querySelectorAll('[data-mindmap-node]')], active = nodes.filter(node => node.dataset.kind === 'task'
          && node.querySelector('button[data-status="In Progress"]'));
        const targets = new Set([el.querySelector('[data-kind=run]'), ...active].filter(Boolean));
        for (const task of active) {
          const edge = [...el.querySelectorAll('[data-from][data-to]')].find(edge => edge.dataset.to === task.dataset.mindmapNode);
          const parent = edge && nodes.find(node => node.dataset.mindmapNode === edge.dataset.from);
          if (parent?.dataset.kind === 'plan') targets.add(parent);
        }
        const rectangles = [...targets].map(node => node.getBoundingClientRect()), viewport = el.getBoundingClientRect();
        const left = Math.min(...rectangles.map(r => r.left)), right = Math.max(...rectangles.map(r => r.right));
        const top = Math.min(...rectangles.map(r => r.top)), bottom = Math.max(...rectangles.map(r => r.bottom));
        return { width: viewport.width,
          centerError: Math.abs((left + right - viewport.left - viewport.right) / 2) + Math.abs((top + bottom - viewport.top - viewport.bottom) / 2),
          overflow: Math.max(0, viewport.left - left, right - viewport.right, viewport.top - top, bottom - viewport.bottom) };
      }
      const blurCenterError = framing().centerError;
      return { held, afterRefresh, continued, pointerReleased, wheelHeld, wheelAfterRefresh, wheelReleased, nativeReleased, blurred, afterBlurRefresh, afterBlurResize, resizedFraming, initialWidth: rect.width, blurCenterError };
    }, overview);
    const detail = JSON.stringify(trace);
    assert.ok(Math.abs(trace.afterRefresh.x - trace.held.x) < .05, `refresh retains the held position: ${detail}`);
    assert.ok(trace.continued.x - trace.held.x > 10, `same pointer continues after refresh: ${detail}`);
    assert.equal(trace.pointerReleased, true, detail);
    assert.ok(Math.abs(trace.wheelAfterRefresh.x - trace.wheelHeld.x) < .05, `refresh retains wheel travel: ${detail}`);
    assert.equal(trace.wheelReleased, true, `wheel distance accumulates across refresh: ${detail}`);
    assert.equal(trace.nativeReleased, true, `native pinch keeps its gesture baseline: ${detail}`);
    assert.notDeepEqual(trace.afterBlurRefresh, trace.blurred, `visible blurred maps follow refreshed targets: ${detail}`);
    assert.ok(trace.resizedFraming.width < trace.initialWidth * .6, `the unfocused viewport resizes: ${detail}`);
    assert.ok(trace.resizedFraming.centerError < 1 && trace.resizedFraming.overflow < 1, `visible blurred maps retain their framed targets after resize: ${detail}`);
    assert.ok(trace.blurCenterError < 1, `following reaches the latest target without a window focus event: ${detail}`);
  } finally { await page.close(); }
});

test('follow return settles smoothly and regrabbing or lifting one pinch finger never snaps', { timeout: 30000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'en-US' });
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  try {
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.goto(origin); await page.locator('.wb-run-mindmap').waitFor();
    const trace = await page.locator('.wb-run-mindmap').evaluate(async el => {
      const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
      const frames = async count => { for (let index = 0; index < count; index++) await frame(); };
      const read = () => { const m = new DOMMatrix(getComputedStyle(el.querySelector('.wb-mm-world')).transform); return { x: m.e, y: m.f, z: m.a }; };
      const steady = async () => {
        let previous = read(), stable = 0;
        for (let index = 0; index < 150; index++) {
          await frame(); const next = read();
          stable = Math.abs(next.x - previous.x) < .001 && Math.abs(next.y - previous.y) < .001 && Math.abs(next.z - previous.z) < .00001 ? stable + 1 : 0;
          if (stable >= 3) return next;
          previous = next;
        }
        throw new Error('Return camera never settled');
      };
      const rect = el.getBoundingClientRect(), x = rect.x + rect.width / 2, y = rect.y + 100;
      const pointer = (type, id, clientX) => {
        const event = new PointerEvent(type, { bubbles: true, cancelable: true, pointerId: id, pointerType: 'touch', button: 0, clientX, clientY: y });
        (type === 'pointerdown' ? el : window).dispatchEvent(event);
      };
      const wheel = deltaX => el.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX, clientX: x, clientY: y }));
      const baseline = await steady();
      pointer('pointerdown', 91, x); pointer('pointermove', 91, x + 160); await frames(2);
      const held = read(); pointer('pointerup', 91, x + 160); await frame(); const first = read();
      await frames(5); const interrupted = read();
      pointer('pointerdown', 92, x); await frame(); const restart = read();
      pointer('pointermove', 92, x + 15); await frame(); const continued = read();
      pointer('pointerup', 92, x + 15); const settled = await steady();
      wheel(600); await frame(); wheel(600);
      let wheelReturning = read();
      for (let index = 0; index < 120; index++) {
        await frame(); const next = read();
        const returning = Math.abs(next.x - baseline.x) < Math.abs(wheelReturning.x - baseline.x) - .05;
        wheelReturning = next;
        if (returning && Math.abs(next.x - baseline.x) > 10) break;
        if (index === 119) throw new Error('Wheel did not begin returning');
      }
      wheel(15); await frame(); const wheelRestart = read();
      await new Promise(resolve => setTimeout(resolve, 220)); // The direct packet has no physical end event; wait for idle return.
      const wheelSettled = await steady();
      pointer('pointerdown', 93, x - 50); pointer('pointerdown', 94, x + 50);
      pointer('pointermove', 94, x + 60); await frames(2); const pinchHeld = read();
      pointer('pointerup', 94, x + 60); await frame(); const oneFinger = read();
      pointer('pointerup', 93, x - 50); await frame(); const pinchFirst = read();
      const pinchSettled = await steady();
      return { baseline, held, first, interrupted, restart, continued, settled, wheelReturning, wheelRestart, wheelSettled, pinchHeld, oneFinger, pinchFirst, pinchSettled };
    });
    const detail = JSON.stringify(trace), distance = trace.held.x - trace.baseline.x;
    assert.ok(distance > 40 && distance < 100, detail);
    assert.ok(Math.abs(trace.first.x - trace.held.x) < distance * .12, `return starts gently: ${detail}`);
    assert.ok(Math.abs(trace.restart.x - trace.interrupted.x) < .05, `regrab stays at the visible position: ${detail}`);
    assert.ok(trace.continued.x - trace.restart.x > 3, `regrab continues bending: ${detail}`);
    assert.ok(Math.abs(trace.settled.x - trace.baseline.x) < .1, detail);
    assert.ok(Math.abs(trace.wheelReturning.x - trace.baseline.x) > 10, detail);
    assert.ok(Math.abs(trace.wheelRestart.x - trace.wheelReturning.x) < 5, `wheel reentry never resets to the follow center: ${detail}`);
    assert.ok(Math.abs(trace.wheelSettled.x - trace.baseline.x) < .1, detail);
    assert.ok(Math.abs(trace.oneFinger.x - trace.pinchHeld.x) < .05 && Math.abs(trace.oneFinger.z - trace.pinchHeld.z) < .0001, `remaining finger keeps the view: ${detail}`);
    assert.ok(Math.abs(trace.pinchFirst.z - trace.pinchHeld.z) < Math.abs(trace.pinchHeld.z - trace.baseline.z) * .12, `pinch return starts gently: ${detail}`);
    assert.ok(Math.abs(trace.pinchSettled.z - trace.baseline.z) < .0001, detail);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});

async function observeWorkbenchMotion(page) {
  await page.addInitScript(() => {
    const animate = Element.prototype.animate;
    window.__wbMotion = []; window.__wbHeldExits = []; window.__wbHoldExits = false;
    Element.prototype.animate = function(frames, options) {
      const animation = animate.call(this, frames, options);
      window.__wbMotion.push({ id: this.id, className: this.className, frames });
      if (window.__wbHoldExits && frames.at(-1)?.opacity === 0) {
        animation.pause(); window.__wbHeldExits.push(animation);
      }
      return animation;
    };
  });
}

test('page motion waits for route content, ignores polling/filter/locale updates, and retains settings DOM', { timeout: 45000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'ko-KR' });
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  await observeWorkbenchMotion(page);
  let overview, releaseRecords;
  const recordsGate = new Promise(resolve => { releaseRecords = resolve; });
  await page.route('**/api/message', async route => {
    const command = route.request().postDataJSON().command;
    if (command === 'records') await recordsGate;
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'overview') overview = structuredClone(payload);
    await route.fulfill({ response, json: payload });
  });
  const count = () => page.evaluate(() => window.__wbMotion.filter(entry => entry.id === 'wb-page-content').length);
  try {
    await page.goto(origin); await page.locator('.wb-run-mindmap').waitFor();
    await page.locator('#wb-page-content').evaluate(el => { el.__retained = true; });
    const initial = await count();
    await page.locator('[data-wb-focus="nav:tasks"]').click(); await page.locator('.wb-tasks-table').waitFor();
    // Cached TASK rows can render before selectRun settles and permits page motion.
    await page.waitForFunction(expected => window.__wbMotion.filter(entry => entry.id === 'wb-page-content').length === expected, initial + 1);
    assert.equal(await count(), initial + 1);
    await page.mouse.move(1400, 30);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench')?.dataset.sidebarExpanded === 'false');
    await page.locator('[data-wb-focus="task-query"]').fill('task 1');
    await page.locator('[data-wb-focus="filter:In Progress"]').click();
    const afterFilter = await count();
    await page.evaluate(payload => window.postMessage({ ...payload, locale: 'en', type: 'view:update' }, '*'), overview);
    await page.waitForFunction(() => document.documentElement.lang === 'en');
    assert.equal(await count(), afterFilter, 'background hydration and locale changes do not replay page entry');
    await page.locator('[data-wb-focus="nav:records"]').click();
    await page.waitForTimeout(220);
    assert.equal(await count(), afterFilter, 'pending placeholder does not consume destination entry');
    releaseRecords(); await page.locator('.wb-search-group').first().waitFor();
    await page.waitForFunction(expected => window.__wbMotion.filter(entry => entry.id === 'wb-page-content').length === expected, afterFilter + 1);
    assert.equal(await count(), afterFilter + 1, 'actual response enters once');
    await page.mouse.move(1400, 30);
    await page.waitForFunction(() => document.querySelector('.tapl-workbench')?.dataset.sidebarExpanded === 'false');
    await page.locator('.wb-search-group-header').first().click();
    await page.locator('.wb-search-result').first().click(); await page.locator('.wb-record-page').waitFor();
    await page.waitForFunction(expected => window.__wbMotion.filter(entry => entry.id === 'wb-page-content').length === expected, afterFilter + 2);
    assert.equal(await count(), afterFilter + 2, 'a record detail has its own route entry');
    await page.locator('[data-wb-focus="nav:settings"]').click();
    const input = page.locator('[id="setting-search.max_results"]'); await input.waitFor();
    await input.fill('37'); await input.evaluate(el => { el.__retainedDraft = true; });
    await page.locator('[data-wb-focus="nav:tasks"]').click();
    await page.locator('[data-wb-focus="task-query"]').waitFor();
    await page.locator('[data-wb-focus="nav:settings"]').click();
    assert.equal(await input.inputValue(), '37');
    assert.equal(await input.evaluate(el => el.__retainedDraft), true);
    assert.equal(await page.locator('#wb-page-content').evaluate(el => el.__retained), true);
    assert.deepEqual(errors, []);
  } finally { releaseRecords(); await page.unrouteAll({ behavior: 'wait' }); await page.close(); }
});

test('surface exits are inert, reopen cancels cleanup, and reduced motion clears modal and mobile scrim immediately', { timeout: 45000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'ko-KR' });
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  await observeWorkbenchMotion(page);
  try {
    await page.goto(origin); await page.locator('.wb-run-mindmap').waitFor();
    await page.evaluate(() => { window.__wbHoldExits = true; });
    const trigger = page.locator('[data-wb-focus="explore:TASK"]'), panel = page.locator('.wb-explore-panel');
    await trigger.focus(); await page.keyboard.press('ArrowRight'); await panel.waitFor();
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.querySelector('.wb-explore-panel')?.inert);
    assert.equal(await trigger.getAttribute('aria-expanded'), 'false');
    assert.equal(await trigger.evaluate(el => el === document.activeElement), true);
    await page.keyboard.press('ArrowRight');
    await page.waitForFunction(() => document.querySelector('.wb-explore-panel')?.inert === false);
    await page.evaluate(() => window.__wbHeldExits.forEach(animation => animation.dispatchEvent(new Event('finish'))));
    assert.equal(await panel.count(), 1, 'stale exit cannot remove the reopened panel');
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.querySelector('.wb-explore-panel')?.inert);
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await panel.waitFor({ state: 'detached' });
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    const picker = page.locator('[data-wb-focus="workspace-picker"]'), modal = page.locator('.wb-workspace-dialog');
    await picker.click(); await modal.waitFor();
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.querySelector('.wb-workspace-dialog')?.inert);
    assert.equal(await modal.evaluate(el => el.open), true, 'native top layer lasts through exit');
    await page.emulateMedia({ reducedMotion: 'reduce' }); await modal.waitFor({ state: 'detached' });
    assert.equal(await picker.evaluate(el => el === document.activeElement), true);
    await picker.click(); await modal.waitFor(); await page.keyboard.press('Escape');
    await modal.waitFor({ state: 'detached' });
    await page.setViewportSize({ width: 390, height: 740 });
    await page.locator('.wb-mobile-menu').click(); await page.locator('.wb-sidebar-scrim').waitFor();
    await page.keyboard.press('Escape'); await page.locator('.wb-sidebar-scrim').waitFor({ state: 'detached' });
    assert.equal(await page.locator('.wb-sidebar').evaluate(el => el.inert), true);
    assert.equal(await page.locator('.wb-page-scroll').evaluate(el => el.inert), false);
    assert.deepEqual(errors, []);
  } finally { await page.close(); }
});


test('visible unfocused RUNs follow PLAN preparation and live work while hidden or offscreen maps pause', { timeout: 30000 }, async () => {
  const page = await isolatedPage({ viewport: { width: 1440, height: 1000 }, locale: 'ko-KR' });
  let overview, templates;
  await page.route('**/api/message', async route => {
    const response = await route.fetch(), payload = await response.json();
    if (payload.view?.type === 'overview') {
      if (!overview) {
        templates = { plans: structuredClone(payload.view.status.plans), tasks: structuredClone(payload.view.status.tasks) };
        payload.view.status.plans = [{ ...templates.plans[0], status: 'Draft' }];
        payload.view.status.tasks = [];
        overview = structuredClone(payload);
      } else payload.view.status = structuredClone(overview.view.status);
    }
    await route.fulfill({ response, json: payload });
  });
  const map = page.locator('.wb-run-mindmap'), world = map.locator('.wb-mm-world');
  const toggle = page.locator('[data-wb-focus="mindmap-follow"]');
  const camera = () => world.evaluate(element => element.style.transform);
  const centered = () => page.waitForFunction(() => {
    const map = document.querySelector('.wb-run-mindmap'), bounds = map?.getBoundingClientRect();
    if (!bounds) return false;
    const nodes = [...map.querySelectorAll('[data-mindmap-node]')];
    const tasks = nodes.filter(node => node.dataset.kind === 'task' && node.querySelector('button[data-status="In Progress"]'));
    const plans = nodes.filter(node => node.dataset.kind === 'plan');
    const executing = plans.filter(node => node.querySelector('button[data-status="In Progress"]'));
    const preparing = plans.filter(node => node.querySelector('button[data-status="Draft"],button[data-status="Finalized"]'));
    const targets = new Set([map.querySelector('[data-kind=run]'), ...(tasks.length ? tasks : executing.length ? executing : preparing)].filter(Boolean));
    for (const task of tasks) {
      const edge = [...map.querySelectorAll('[data-from][data-to]')].find(edge => edge.dataset.to === task.dataset.mindmapNode);
      const parent = edge && nodes.find(node => node.dataset.mindmapNode === edge.dataset.from);
      if (parent?.dataset.kind === 'plan') targets.add(parent);
    }
    const rectangles = [...targets].map(node => node.getBoundingClientRect());
    const left = Math.min(...rectangles.map(r => r.left)), right = Math.max(...rectangles.map(r => r.right));
    const top = Math.min(...rectangles.map(r => r.top)), bottom = Math.max(...rectangles.map(r => r.bottom));
    return Math.abs((left + right - bounds.left - bounds.right) / 2) < 1
      && Math.abs((top + bottom - bounds.top - bounds.bottom) / 2) < 1
      && left >= bounds.left && right <= bounds.right && top >= bounds.top && bottom <= bounds.bottom;
  });
  let revision = 0;
  const publish = async () => {
    const title = `Unfocused PLAN revision ${++revision}`;
    overview.view.status.plans[0].title = title;
    await page.evaluate(payload => window.postMessage({ ...payload, type: 'view:update' }, '*'), overview);
    await page.waitForFunction(title => [...document.querySelectorAll('.wb-run-mindmap .wb-mm-title')].some(node => node.textContent === title), title);
  };
  const motionState = () => world.evaluate(element => ({ transform: element.style.transform, writes: window.__taplMindmapWrites }));
  const assertPaused = async message => {
    await page.waitForTimeout(150);
    const paused = await motionState();
    await page.waitForTimeout(180);
    assert.deepEqual(await motionState(), paused, message);
  };
  try {
    await page.addInitScript(() => {
      document.hasFocus = () => false;
      window.__taplDocumentHidden = false;
      Object.defineProperty(document, 'hidden', { get: () => window.__taplDocumentHidden });
      Object.defineProperty(document, 'visibilityState', { get: () => window.__taplDocumentHidden ? 'hidden' : 'visible' });
    });
    await page.goto(origin); await map.waitFor(); await centered();
    assert.equal(await page.evaluate(() => document.hasFocus()), false);
    assert.equal(await map.locator('[data-kind=task]').count(), 0);
    assert.equal(await toggle.getAttribute('title'), '자동 추적 끄기');
    await shot(page, 'run-follow-draft-plan-unfocused');
    overview.view.status.plans[0].status = 'Finalized'; await publish(); await centered();
    assert.ok((await map.locator('[data-kind=plan]').getAttribute('class')).includes('wb-mm-emphasis'));
    await toggle.click();
    assert.equal(await toggle.getAttribute('title'), '자동 추적 켜기');
    await toggle.click(); await centered();
    const firstCamera = await camera();
    overview.view.status.plans.push({ ...templates.plans[1], status: 'Finalized' });
    await publish(); await centered();
    assert.notEqual(await camera(), firstCamera, 'later PLAN creation reframes without window focus');
    overview.view.status.plans[0].status = 'In Progress'; await publish(); await centered();
    assert.equal(await map.locator('[data-kind=plan].wb-mm-dim').count(), 1);
    overview.view.status.tasks = [
      { ...templates.tasks[0], spec_id: templates.plans[1].stable_id, status: 'In Progress' },
      { ...templates.tasks[1], spec_id: templates.plans[1].stable_id, status: 'Pending' }
    ];
    await publish(); await centered();
    assert.equal(await map.locator('[data-kind=task].wb-mm-dim').count(), 1, 'pending TASK siblings stay dim');
    await map.evaluate(element => {
      window.__taplMindmapWrites = 0;
      new MutationObserver(records => { window.__taplMindmapWrites += records.length; })
        .observe(element.querySelector('.wb-mm-world'), { subtree: true, attributes: true, attributeFilter: ['style', 'd'] });
      new IntersectionObserver(([entry]) => { window.__taplMindmapIntersecting = entry.isIntersecting; }).observe(element);
    });
    const animated = await motionState();
    await page.waitForTimeout(180);
    assert.ok((await motionState()).writes > animated.writes, 'visible unfocused execution keeps its flow animation');
    await page.evaluate(() => { window.__taplDocumentHidden = true; document.dispatchEvent(new Event('visibilitychange')); });
    const beforeHiddenUpdate = await camera();
    overview.view.status.tasks[0].spec_id = templates.plans[0].stable_id;
    overview.view.status.tasks[1].status = 'In Progress';
    await publish(); await assertPaused('document-hidden camera and decorations stay idle after graph updates');
    assert.equal(await camera(), beforeHiddenUpdate);
    await page.evaluate(() => { window.__taplDocumentHidden = false; document.dispatchEvent(new Event('visibilitychange')); });
    await centered();
    assert.notEqual(await camera(), beforeHiddenUpdate, 'document exposure catches up without focus');
    await map.evaluate(element => { element.style.transform = 'translateX(200vw)'; });
    await page.waitForFunction(() => window.__taplMindmapIntersecting === false);
    const beforeOffscreenUpdate = await camera();
    overview.view.status.tasks[0].spec_id = templates.plans[1].stable_id;
    overview.view.status.tasks[1].status = 'Pending';
    await publish(); await assertPaused('offscreen camera and decorations stay idle across effect replacements');
    assert.equal(await camera(), beforeOffscreenUpdate);
    await map.evaluate(element => { element.style.transform = ''; });
    await page.waitForFunction(() => window.__taplMindmapIntersecting === true);
    await centered();
    assert.notEqual(await camera(), beforeOffscreenUpdate, 'intersection exposure catches up without focus');
    await shot(page, 'run-follow-live-unfocused-revealed');
  } finally { await page.close(); }
});

test('Ouroboros upgrade banner, pinned choice and per-field inheritance survive reload', { timeout: 45000 }, async () => {
  const file = path.join(workspace, '.tapl/config.toml');
  const original = readFileSync(file, 'utf8');
  writeFileSync(file, '[behavior]\nprofile = "combined"\n[viewer]\nlanguage = "ko"\n[search]\nmax_results = 31\n');
  const { page, errors } = await openPage();
  try {
    await page.locator('.wb-upgrade-link').click();
    await page.getByRole('button', { name: '우로보로스만 추가' }).click();
    await page.locator('.wb-upgrade').waitFor({ state: 'detached' });
    assert.ok(readSettings().overrides.includes('behavior.profiles'));
    await page.reload();
    await page.locator('.wb-run-mindmap').waitFor();
    assert.equal(await page.locator('.wb-upgrade-link').count(), 0);
    await openSettings(page);
    await page.locator('.wb-settings-field').filter({ has: page.locator('[id="setting-behavior.profiles"]') }).locator('.wb-settings-default').click();
    await page.locator('.wb-settings-savebar button[type=submit]').click();
    await page.locator('.wb-settings-message[role=status]').waitFor();
    const doc = readSettings();
    assert.deepEqual(doc.values['behavior.profiles'], doc.defaults['behavior.profiles']);
    assert.deepEqual(doc.overrides.sort(), ['search.max_results', 'viewer.language']);
    assert.equal(doc.values['search.max_results'], 31);
    assert.deepEqual(errors, []);
  } finally { await page.close(); writeFileSync(file, original); }
});
