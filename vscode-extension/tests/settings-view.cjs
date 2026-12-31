const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const Module = require('node:module');
const fs = require('node:fs');
const { buildSync } = require('esbuild');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const filename = path.join(__dirname, 'settings-render.cjs');
const output = buildSync({ loader: { '.css': 'empty' }, stdin: { loader: 'tsx',
  contents: fs.readFileSync(path.resolve(__dirname, '../src/webview/workbench/SettingsView.tsx'), 'utf8') + "\nexport { ModelsEditor, SettingEditor, SettingsConfirmation }; export { I18nProvider } from '../i18n'; export * as model from './model';",
  resolveDir: path.resolve(__dirname, '../src/webview/workbench')
}, bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic', external: ['react', 'react-dom'] }).outputFiles[0].text;
function load(react = React) {
  const compiled = new Module(filename, module); compiled.filename = filename; compiled.paths = module.paths;
  compiled.require = name => name === 'react' ? react : module.require(name);
  compiled._compile(output, filename); return compiled.exports;
}
const defaultSearchModel = 'koen-e5-tiny-int8';
const multilingualSearchModel = 'multilingual-e5-small-int8';
const behaviorProfileField = { key: 'behavior.profile', section: 'behavior', type: 'select', description: 'Additional behavior instructions.', allowed: ['combined', 'codex61', 'claude-code', 'off'] };
const behaviorProfileIds = ['intent-continuity', 'clarification', 'completion', 'verification', 'exploration', 'initiative', 'recovery', 'monitoring', 'communication', 'ouroboros'];
const currentDefaults = ['intent-continuity', 'clarification', 'verification', 'recovery', 'monitoring', 'ouroboros'];
const behaviorProfilesField = { key: 'behavior.profiles', section: 'behavior', type: 'multi-select', description: 'Independent behavior instructions.', allowed: behaviorProfileIds };
const searchModelField = { key: 'search.model', section: 'search', type: 'select', description: 'Search embedding model.', allowed: [defaultSearchModel, multilingualSearchModel] };
const fields = [
  { key: 'recall.enabled', section: 'recall', type: 'boolean', description: 'Automatic memory.' },
  { key: 'search.max_results', section: 'search', type: 'integer', min: 1, description: 'Maximum results.' },
  { key: 'viewer.allowed_origins', section: 'viewer', type: 'string-list', description: 'Origins.' },
  { key: 'subagents.models', section: 'subagents', type: 'models', description: 'Models.' },
  { key: 'subagents.profiles', section: 'subagents', type: 'profiles', description: 'Profiles.' },
  { key: 'viewer.language', section: 'viewer', type: 'select', description: 'Language.', allowed: ['auto', 'ko', 'en'] },
  { key: 'viewer.layout', section: 'viewer', type: 'select', description: 'Layout.', allowed: ['auto', 'small', 'medium', 'large'] },
  { key: 'viewer.mcp_path', section: 'viewer', type: 'string', description: 'Server path.' },
  behaviorProfilesField
];
const settings = { path: '/workspace/.tapl/config.toml', exists: true, revision: 'one', fields,
  values: { 'recall.enabled': true, 'search.max_results': 12, 'viewer.allowed_origins': [], 'subagents.models': { 'model.with.dots': ['high'], second: ['low'] }, 'subagents.profiles': [], 'viewer.language': 'auto', 'viewer.layout': 'auto', 'viewer.mcp_path': '' },
  defaults: { 'recall.enabled': true, 'search.max_results': 12, 'viewer.allowed_origins': [], 'subagents.models': {}, 'subagents.profiles': [], 'viewer.language': 'auto', 'viewer.layout': 'auto', 'viewer.mcp_path': '' }, overrides: ['subagents.models'], restart_required: ['viewer.allowed_origins'] };
settings.values['behavior.profiles'] = [...behaviorProfileIds];
settings.defaults['behavior.profiles'] = [...behaviorProfileIds];
function nodes(node) {
  if (!node || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(nodes);
  return [node, ...nodes(node.props?.children)];
}
function harness(overrides = {}, getComponent = api => api.SettingsView) {
  const slots = []; let cursor = 0, dirty = false, effects = [], tree;
  const commands = [];
  const props = { active: true, workspace: '/workspace', send: value => commands.push(value), ...overrides };
  const react = { ...React, useContext: context => context._currentValue,
    useRef: value => { const i = cursor++; return slots[i] ??= { current: value }; },
    useState: initial => { const i = cursor++; if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial; return [slots[i], value => { const next = typeof value === 'function' ? value(slots[i]) : value; if (!Object.is(next, slots[i])) { slots[i] = next; dirty = true; } }]; },
    useEffect: (effect, deps) => { const i = cursor++, previous = slots[i]; if (previous && deps?.every((value, n) => Object.is(value, previous.deps?.[n]))) return; effects.push(() => { previous?.cleanup?.(); slots[i] = { deps, cleanup: effect() }; }); }
  };
  const api = load(react), Component = getComponent(api);
  function render(update = {}) {
    Object.assign(props, update); let passes = 0;
    do { dirty = false; cursor = 0; effects = []; tree = Component(props); for (const effect of effects) effect(); assert.ok(++passes < 15, 'effects settle'); } while (dirty);
  }
  const find = predicate => nodes(tree).find(predicate);
  const field = key => find(node => node.props?.field?.key === key);
  function respond(result = {}) { render({ result: { type: 'settings:result', requestId: commands.at(-1).requestId, workspace: props.workspace, ok: true, settings, ...result } }); }
  render();
  return { api, props, commands, render, respond, find, field, nodes: () => nodes(tree), cleanup() { for (const slot of slots) slot?.cleanup?.(); } };
}
function withHarness(overrides, action, component) { const h = harness(overrides, component); try { action(h); } finally { h.cleanup(); } }
const submit = h => h.find(node => node.type === 'form').props.onSubmit({ preventDefault() {} });

test('save payload includes only changed registry fields and excludes locale or metadata', () => {
  assert.deepEqual(load().changedSettings(settings, { ...settings.values, 'search.max_results': 30, locale: 'ko', path: '/evil' }), { 'search.max_results': 30 });
});
test('validation checks ranges, profiles and client-specific model semantics', () => {
  const { settingsValueError: validate } = load();
  for (const value of ['', 0, 1.2, Infinity]) assert.ok(validate(fields[1], value));
  assert.equal(validate(fields[1], 1), undefined); assert.ok(validate(fields[3], { any: [] }));
  const claude = { ...fields[3], key: 'clients.claude-code.subagents.models' };
  assert.equal(validate(claude, { inherit: [], sonnet: [] }), undefined); assert.ok(validate(claude, { inherit: ['high'] }));
  assert.equal(validate(fields[3], { 'vendor.model.v2': ['high', 'low'] }), undefined);
  assert.ok(validate(fields[3], { any: ['high', ' high '] }));
  const profile = { name: 'routine', characteristics: '', delegation_bias: 'prefer', candidates: [{ model: 'sonnet' }] };
  assert.ok(validate(fields[4], [profile]));
  assert.equal(validate({ ...fields[4], key: 'clients.claude-code.subagents.profiles' }, [profile]), undefined);
  assert.ok(validate(fields[4], [{ ...profile, candidates: [] }, { ...profile, candidates: [] }]));
});
test('loading is lazy and Viewer preferences use the shared draft and save flow', () => withHarness({ active: false }, h => {
  assert.deepEqual(h.commands, []); assert.equal(h.find(node => node.props?.id === 'settings-language'), undefined);
  h.render({ active: true }); assert.equal(h.commands[0].command, 'getSettings'); h.respond();
  for (const [key, value] of [['viewer.language', 'ko'], ['viewer.layout', 'large'], ['viewer.mcp_path', '/custom/tapl-mcp']]) h.field(key).props.onChange(value);
  h.render(); assert.equal(h.commands.length, 1); assert.equal(h.field('viewer.language').props.value, 'ko');
  h.render({ active: false }); h.render({ active: true }); assert.equal(h.commands.length, 1);
  submit(h); h.render(); assert.deepEqual(h.commands.at(-1).values, { 'viewer.language': 'ko', 'viewer.layout': 'large', 'viewer.mcp_path': '/custom/tapl-mcp' });
}));
test('search model uses the workspace settings save and default controls', () => withHarness({}, h => {
  const key = searchModelField.key;
  const modelSettings = { ...settings, fields: [...settings.fields, searchModelField],
    values: { ...settings.values, [key]: defaultSearchModel }, defaults: { ...settings.defaults, [key]: defaultSearchModel } };
  h.respond({ settings: modelSettings });
  assert.equal(h.field(key).props.value, defaultSearchModel);
  const row = () => nodes(h.find(node => node.key === key));
  assert.ok(row().some(node => node.type === 'p' && node.props.children.includes('taplctl reindex in this workspace')));
  assert.ok(row().some(node => node.props?.className === 'wb-settings-default-hint' && node.props.children === 'Default: KoEn-E5-Tiny INT8'));
  h.field(key).props.onChange(multilingualSearchModel); h.render(); submit(h); h.render();
  assert.deepEqual({ ...h.commands.at(-1), requestId: 'request' }, { command: 'saveSettings', requestId: 'request', workspace: '/workspace', revision: 'one', values: { [key]: multilingualSearchModel } });
  h.respond({ settings: { ...modelSettings, revision: 'two', values: { ...modelSettings.values, [key]: multilingualSearchModel } } });
  row().find(node => node.props?.className === 'wb-settings-default').props.onClick(); h.render();
  assert.equal(h.field(key).props.value, defaultSearchModel);
  submit(h); h.render();
  assert.equal(h.commands.at(-1).revision, 'two');
  assert.deepEqual(h.commands.at(-1).values, { [key]: defaultSearchModel });
}));
test('save locks synchronously, preserves failures and ignores unrelated results', () => withHarness({}, h => {
  h.respond(); h.field('search.max_results').props.onChange(30); h.render();
  const handler = h.find(node => node.type === 'form').props.onSubmit;
  handler({ preventDefault() {} }); handler({ preventDefault() {} }); h.render();
  assert.equal(h.commands.length, 2); assert.deepEqual(h.commands[1].values, { 'search.max_results': 30 });
  assert.equal(h.find(node => node.type === 'fieldset').props.disabled, true);
  h.render({ result: { type: 'settings:result', requestId: 'another', workspace: '/workspace', ok: true, settings } });
  assert.equal(h.find(node => node.type === 'fieldset').props.disabled, true);
  h.respond({ ok: false, settings: undefined, code: 'invalid_settings', message: 'Database unavailable' });
  assert.equal(h.field('search.max_results').props.value, 30); assert.equal(h.find(node => node.type === 'fieldset').props.disabled, false);
  assert.ok(h.find(node => node.props?.role === 'alert')); h.render({ active: false }); h.render({ active: true });
  assert.equal(h.field('search.max_results').props.value, 30); submit(h); h.render(); assert.equal(h.commands.length, 3);
}));
test('stale revision retains draft and reload needs explicit replacement', () => withHarness({}, h => {
  h.respond(); h.field('search.max_results').props.onChange(24); h.render(); submit(h); h.render();
  h.respond({ ok: false, settings: undefined, code: 'settings_conflict', message: 'Configuration changed' });
  assert.equal(h.field('search.max_results').props.value, 24);
  assert.equal(h.find(node => node.type === 'button' && node.props.type === 'submit').props.disabled, true);
  const open = () => h.find(node => node.type === 'button' && node.props.children === 'Reload configuration').props.onClick();
  open(); h.render(); let confirmation = h.find(node => node.type?.name === 'SettingsConfirmation');
  assert.ok(confirmation); assert.equal(h.commands.length, 2); confirmation.props.close(); h.render();
  assert.equal(h.field('search.max_results').props.value, 24); open(); h.render();
  h.find(node => node.type?.name === 'SettingsConfirmation').props.accept(); h.render();
  assert.equal(h.commands.at(-1).command, 'getSettings'); h.respond({ settings: { ...settings, revision: 'two' } });
  assert.equal(h.field('search.max_results').props.value, 12);
}));
test('reset cancellation sends nothing; confirm uses captured workspace and revision once', () => withHarness({}, h => {
  h.respond(); const open = () => h.find(node => node.type === 'button' && node.props.children === 'Reset all to defaults').props.onClick();
  open(); h.render(); h.find(node => node.type?.name === 'SettingsConfirmation').props.close(); h.render(); assert.equal(h.commands.length, 1);
  open(); h.render(); const confirm = h.find(node => node.type?.name === 'SettingsConfirmation').props.accept; confirm(); confirm(); h.render();
  assert.equal(h.commands.length, 2);
  assert.deepEqual({ ...h.commands[1], requestId: 'request' }, { command: 'resetSettings', requestId: 'request', workspace: '/workspace', revision: 'one', confirmed: true });
}));
test('workspace switch rejects prior results and fetches the current configuration', () => withHarness({}, h => {
  const oldRequest = h.commands[0].requestId;
  h.render({ workspace: '/workspace/new' }); assert.equal(h.commands.length, 2); assert.equal(h.commands.at(-1).workspace, '/workspace/new');
  h.render({ result: { type: 'settings:result', requestId: oldRequest, workspace: '/workspace', ok: true, settings } });
  assert.equal(h.field('search.max_results'), undefined);
  h.respond({ settings: { ...settings, path: '/workspace/new/.tapl/config.toml' } }); assert.ok(h.field('search.max_results'));
}));
test('unsupported runtime offers retry without separate local preferences', () => withHarness({}, h => {
  h.respond({ ok: false, settings: undefined, code: 'unsupported_settings', message: 'Older server' });
  assert.equal(h.find(node => node.props?.id === 'settings-language'), undefined); assert.equal(h.field('viewer.language'), undefined);
  h.find(node => node.type === 'button' && node.props.children === 'Retry loading').props.onClick(); h.render(); assert.equal(h.commands.at(-1).command, 'getSettings');
}));
test('duplicate model rows remain visible and never collapse into saved dictionary', () => {
  let invalid, change;
  // Resolve the actual nested editor with the same instrumented React instance.
  withHarness({ value: settings.values['subagents.models'], onChange: value => { change = value; }, onInvalid: value => { invalid = value; } }, h => {
    const inputs = () => h.nodes().filter(node => node.type === 'input');
    inputs()[1].props.onChange({ currentTarget: { value: 'model.with.dots' } }); h.render();
    assert.equal(invalid, true); assert.equal(change, undefined); assert.equal(inputs().length, 2);
    inputs()[1].props.onChange({ currentTarget: { value: 'custom.model.v3' } }); h.render();
    assert.equal(invalid, false); assert.deepEqual(change, { 'model.with.dots': ['high'], 'custom.model.v3': ['low'] });
  }, api => api.ModelsEditor);
});
test('settings remains selected through background RUN updates and retains Back', () => {
  const { model } = load();
  const initial = { type: 'overview', status: { active_run: null, task_counts: {}, plans: [], tasks: [], findings: [] }, archives: [], searchQuery: '' };
  const state = model.navigate(model.createNavigation(initial), { page: 'settings', runKey: '' }, true);
  const next = model.receiveView(state, { type: 'run', snapshot: { run: { id: 'new-run' } } });
  assert.equal(next.route.page, 'settings'); assert.deepEqual(next.trail, state.trail); assert.equal(model.back(next).route.page, 'current');
});
test('registry Viewer controls localize options and use a single executable path input', () => {
  const { SettingEditor, I18nProvider } = load();
  for (const locale of ['en', 'ko']) {
    const editor = field => renderToStaticMarkup(React.createElement(I18nProvider, { locale }, React.createElement(SettingEditor, { field, id: field.key, value: 'auto', onChange() {}, onInvalid() {} })));
    const language = editor(fields[5]); assert.match(language, /한국어/); assert.match(language, /English/); assert.match(language, locale === 'ko' ? /자동/ : /Automatic/);
    const layout = editor(fields[6]); assert.match(layout, locale === 'ko' ? /작게/ : /Small/);
    assert.match(editor(fields[7]), /type="text"/); assert.doesNotMatch(editor(fields[7]), /textarea/);
  }
});

test('search model labels remain identifiable in English and Korean', () => {
  const { SettingEditor, I18nProvider } = load();
  for (const locale of ['en', 'ko']) {
    const markup = renderToStaticMarkup(React.createElement(I18nProvider, { locale }, React.createElement(SettingEditor,
      { field: searchModelField, id: searchModelField.key, value: defaultSearchModel, onChange() {}, onInvalid() {} })));
    assert.match(markup, /<option value="koen-e5-tiny-int8" selected="">KoEn-E5-Tiny INT8<\/option>/);
    assert.match(markup, /<option value="multilingual-e5-small-int8">multilingual-e5-small INT8<\/option>/);
  }
});

test('legacy behavior profile select remains compatible with older servers', () => {
  const { SettingEditor, I18nProvider, settingsValueError } = load();
  for (const locale of ['en', 'ko']) {
    const markup = renderToStaticMarkup(React.createElement(I18nProvider, { locale }, React.createElement(SettingEditor,
      { field: behaviorProfileField, id: behaviorProfileField.key, value: 'combined', onChange() {}, onInvalid() {} })));
    assert.match(markup, locale === 'ko' ? /<option value="combined" selected="">통합<\/option>/ : /<option value="combined" selected="">Combined<\/option>/);
    assert.match(markup, /Codex 6\.1/); assert.match(markup, /Claude Code/);
    assert.match(markup, locale === 'ko' ? /미적용/ : /Off/);
  }
  for (const value of behaviorProfileField.allowed) assert.equal(settingsValueError(behaviorProfileField, value), undefined);
  assert.equal(settingsValueError(behaviorProfileField, 'unknown'), 'settingsInvalidValue');
  withHarness({}, h => {
    h.respond({ settings: { ...settings, fields: [...fields.filter(field => field !== behaviorProfilesField), behaviorProfileField],
      values: { ...settings.values, 'behavior.profile': 'combined' }, defaults: { ...settings.defaults, 'behavior.profile': 'combined' } } });
    assert.equal(h.field('behavior.profile').props.value, 'combined');
    h.field('behavior.profile').props.onChange('off'); h.render(); submit(h);
    assert.deepEqual(h.commands.at(-1).values, { 'behavior.profile': 'off' });
  });
});

test('behavior profiles render ten independent described native checkboxes in both languages', () => {
  const { SettingEditor, I18nProvider } = load();
  for (const locale of ['en', 'ko']) {
    const markup = renderToStaticMarkup(React.createElement(I18nProvider, { locale }, React.createElement(SettingEditor,
      { field: behaviorProfilesField, id: 'setting-behavior.profiles', value: behaviorProfileIds, invalid: false, onChange() {}, onInvalid() {} })));
    assert.match(markup, /<fieldset[^>]+aria-describedby="setting-behavior.profiles-help"/);
    assert.match(markup, /<legend class="wb-sr-only">/);
    assert.equal((markup.match(/type="checkbox"/g) ?? []).length, 10);
    assert.equal((markup.match(/checked=""/g) ?? []).length, 10);
    assert.doesNotMatch(markup, /<select|<textarea|Add profile/);
    for (const id of behaviorProfileIds) {
      assert.ok(markup.includes(`id="setting-behavior.profiles-${id}"`));
      assert.ok(markup.includes(`aria-labelledby="setting-behavior.profiles-${id}-label"`));
      assert.ok(markup.includes(`aria-describedby="setting-behavior.profiles-${id}-help"`));
      assert.ok(markup.includes(`id="setting-behavior.profiles-${id}-help"`));
    }
    assert.match(markup, locale === 'ko' ? /전체 선택/ : /Select all/);
    assert.match(markup, locale === 'ko' ? /전체 해제/ : /Clear all/);
    assert.match(markup, locale === 'ko' ? /계획의 빈틈과 후속 영향/ : /close plan gaps, and inspect second-order impacts/);
  }
});

test('behavior multi-select accepts empty and canonical arrays and rejects invalid values', () => {
  const validate = load().settingsValueError;
  for (const value of [[], behaviorProfileIds, ['ouroboros'], ['clarification', 'verification']]) assert.equal(validate(behaviorProfilesField, value), undefined);
  for (const value of ['combined', 'ouroboros', null, {}, ['unknown'], ['verification', 'verification'], [1], ['completion', null]]) {
    assert.equal(validate(behaviorProfilesField, value), 'settingsInvalidValue');
  }
});

test('behavior checkboxes toggle every profile independently and bulk controls preserve canonical order', () => {
  let changed;
  withHarness({ field: behaviorProfilesField, id: 'behavior-profiles', value: behaviorProfileIds, invalid: false, onChange: value => { changed = value; } }, h => {
    const checkboxes = () => h.nodes().filter(node => node.type === 'input' && node.props.type === 'checkbox');
    const button = label => h.find(node => node.type === 'button' && node.props.children === label);
    assert.equal(checkboxes().length, 10);
    assert.equal(button('Select all').props.disabled, true);
    for (const id of behaviorProfileIds) {
      checkboxes().find(node => node.props.value === id).props.onChange({ currentTarget: { checked: false } });
      assert.deepEqual(changed, behaviorProfileIds.filter(option => option !== id));
      h.render({ value: changed });
      assert.equal(checkboxes().find(node => node.props.value === id).props.checked, false);
      checkboxes().find(node => node.props.value === id).props.onChange({ currentTarget: { checked: true } });
      assert.deepEqual(changed, behaviorProfileIds); h.render({ value: changed });
    }
    button('Clear all').props.onClick(); assert.deepEqual(changed, []); h.render({ value: changed });
    assert.ok(checkboxes().every(node => node.props.checked === false)); assert.equal(button('Clear all').props.disabled, true);
    button('Select all').props.onClick(); assert.deepEqual(changed, behaviorProfileIds); h.render({ value: changed });
    assert.ok(checkboxes().every(node => node.props.checked === true));
    for (const label of ['Select all', 'Clear all']) assert.equal(button(label).props.type, 'button');
  }, api => api.MultiSelectEditor);
});

test('legacy servers without inheritance restore all ten defaults and retain drafts after errors', () => withHarness({}, h => {
  const key = 'behavior.profiles';
  h.respond(); assert.deepEqual(h.field(key).props.value, behaviorProfileIds);
  h.field(key).props.onChange(['verification', 'ouroboros']); h.render();
  assert.equal(h.commands.length, 1, 'checkbox changes wait for Save');
  submit(h); h.render(); assert.deepEqual(h.commands.at(-1).values, { [key]: ['verification', 'ouroboros'] });
  h.respond({ ok: false, settings: undefined, code: 'invalid_settings', message: 'Please retry' });
  assert.deepEqual(h.field(key).props.value, ['verification', 'ouroboros']);
  h.render({ active: false }); h.render({ active: true }); assert.deepEqual(h.field(key).props.value, ['verification', 'ouroboros']);
  h.field(key).props.onChange([]); h.render(); submit(h); h.render(); assert.deepEqual(h.commands.at(-1).values, { [key]: [] });
  h.respond({ settings: { ...settings, revision: 'two', values: { ...settings.values, [key]: [] }, overrides: [key] } });
  const row = nodes(h.find(node => node.key === key));
  row.find(node => node.props?.className === 'wb-settings-default').props.onClick(); h.render();
  assert.deepEqual(h.field(key).props.value, behaviorProfileIds); submit(h); h.render();
  assert.equal(h.commands.at(-1).revision, 'two'); assert.deepEqual(h.commands.at(-1).values, { [key]: behaviorProfileIds });
}));

test('invalid behavior profile drafts stay visible and cannot be saved', () => withHarness({}, h => {
  h.respond(); const value = ['verification', 'verification', 'unknown'];
  h.field('behavior.profiles').props.onChange(value); h.render();
  assert.deepEqual(h.field('behavior.profiles').props.value, value);
  assert.equal(h.field('behavior.profiles').props.invalid, true);
  assert.equal(h.find(node => node.type === 'button' && node.props.type === 'submit').props.disabled, true);
  submit(h); assert.equal(h.commands.length, 1);
}));

test('behavior profile tour follows independent release channels and explains older servers', () => {
  const compiled = new Module(path.join(__dirname, 'settings-tour.cjs'), module);
  compiled.filename = path.join(__dirname, 'settings-tour.cjs'); compiled.paths = module.paths;
  compiled._compile(buildSync({ entryPoints: [path.resolve(__dirname, '../src/webview/tour/content.ts')],
    bundle: true, write: false, platform: 'node', format: 'cjs' }).outputFiles[0].text, compiled.filename);
  const { releaseSteps } = compiled.exports;
  for (const locale of ['en', 'ko']) {
    const latest = releaseSteps('10.0.0', { browser: true }, locale, '3.0.0');
    assert.equal(latest.version, '10.0.0');
    assert.equal(latest.steps.length, 1);
    assert.equal(latest.steps[0].target, 'behavior-defaults');
    assert.match(latest.steps[0].description, locale === 'ko' ? /10개 중 6개/ : /6 of 10/);
    assert.deepEqual(releaseSteps('10.0.0', { browser: false }, locale, '3.0.0').steps, []);
    assert.equal(releaseSteps('10.0.0', { browser: true }, locale, '2.30.1').steps.length, 1);
    for (const [browser, version, before] of [[true, '2.31.0', '2.30.1'], [false, '2.27.0', '2.26.3']]) {
      const context = { browser, connected: true, memorySupported: true };
      const current = releaseSteps(version, context, locale, before);
      assert.equal(current.version, version); assert.equal(current.steps.length, 1);
      assert.equal(current.steps[0].id, 'behavior-profiles');
      assert.equal(current.steps[0].page, 'settings'); assert.equal(current.steps[0].target, 'behavior-profiles');
      assert.match(current.steps[0].description, /2\.31\.0/);
      assert.match(current.steps[0].description, locale === 'ko' ? /이전 서버에서는 기존 선택 메뉴/ : /Older servers keep their existing selection menu/);
      assert.match(current.steps[0].description, locale === 'ko' ? /전체 해제도 가능/ : /clearing all is also valid/);
      assert.equal(releaseSteps(before, context, locale).steps.some(step => step.id === 'behavior-profiles'), false);
    }
  }
});

test('App applies saved/reset metadata immediately, ignores device overrides and preserves the settings route', () => {
  const vm = require('node:vm');
  const appOutput = buildSync({ entryPoints: [path.resolve(__dirname, '../src/webview/App.tsx')],
    loader: { '.css': 'empty' }, bundle: true, write: false, platform: 'node', format: 'cjs', jsx: 'automatic',
    external: ['react', 'react-dom'] }).outputFiles[0].text;
  const slots = []; let cursor = 0, dirty = false, effects = [], tree, listener;
  let state = { workspace: '/workspace', locale: 'en', userLocale: 'en', layout: 'large',
    view: { type: 'overview', status: { active_run: null }, archives: [], searchQuery: '' },
    workbench: { version: 1, theme: 'dark', route: { page: 'settings' } }, workbenchWorkspace: '/workspace' };
  const api = { getState: () => state, setState: value => { state = value; }, postMessage() {} };
  const react = { ...React,
    useCallback: (callback, deps) => {
      const i = cursor++, previous = slots[i];
      if (!previous || deps.some((value, n) => !Object.is(value, previous.deps[n]))) slots[i] = { callback, deps };
      return slots[i].callback;
    },
    useRef: value => { const i = cursor++; return slots[i] ??= { current: value }; },
    useState: initial => { const i = cursor++; if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial;
      return [slots[i], value => { const next = typeof value === 'function' ? value(slots[i]) : value;
        if (!Object.is(next, slots[i])) { slots[i] = next; dirty = true; } }]; },
    useEffect: (effect, deps) => { const i = cursor++, previous = slots[i];
      if (previous && deps?.every((value, n) => Object.is(value, previous.deps?.[n]))) return;
      effects.push(() => { previous?.cleanup?.(); slots[i] = { deps, cleanup: effect() }; }); }
  };
  const context = vm.createContext({ module: { exports: {} }, require: name => name === 'react' ? react : require(name),
    navigator: { language: 'ko-KR' }, document: { documentElement: { lang: 'en' } },
    window: { addEventListener: (name, callback) => { if (name === 'message') listener = callback; }, removeEventListener() {} },
    acquireVsCodeApi: () => api });
  vm.runInContext(appOutput, context);
  const render = () => { let passes = 0; do { dirty = false; cursor = 0; effects = []; tree = context.module.exports.App();
    for (const effect of effects) effect(); assert.ok(++passes < 10); } while (dirty); };
  const workbench = () => nodes(tree).find(node => node.type?.name === 'Workbench').props;
  const receive = message => { listener({ data: message }); render(); };
  try {
    render(); assert.equal(tree.props.locale, 'ko'); assert.equal(workbench().layout, 'auto');
    const seed = workbench().initialState, originalView = workbench().view;
    receive({ type: 'view:update', workspace: '/workspace', view: originalView, locale: 'en', layout: 'small',
      preferences: { language: 'auto', layout: 'small', mcp_path: '' } });
    assert.equal(tree.props.locale, 'en'); assert.equal(workbench().layout, 'small');
    receive({ type: 'settings:result', requestId: 'failed', workspace: '/workspace', ok: false, locale: 'ko', layout: 'large' });
    assert.equal(tree.props.locale, 'en'); assert.equal(workbench().layout, 'small');
    receive({ type: 'settings:result', requestId: 'save', workspace: '/workspace', ok: true, action: 'save', settings,
      locale: 'ko', layout: 'large', preferences: { language: 'ko', layout: 'large', mcp_path: '' } });
    assert.equal(tree.props.locale, 'ko'); assert.equal(workbench().layout, 'large');
    assert.equal(workbench().view, originalView); assert.equal(workbench().initialState, seed);
    assert.equal(workbench().settingsResult.requestId, 'save');
    receive({ type: 'settings:result', requestId: 'old-workspace', workspace: '/other', ok: true, locale: 'en', layout: 'small' });
    assert.equal(tree.props.locale, 'ko'); assert.equal(workbench().layout, 'large');
    receive({ type: 'settings:result', requestId: 'reset', workspace: '/workspace', ok: true, action: 'reset',
      settings: { ...settings, values: { ...settings.values, 'viewer.language': 'auto', 'viewer.layout': 'auto' } } });
    assert.equal(tree.props.locale, 'ko'); assert.equal(workbench().layout, 'auto');
    assert.equal(workbench().view, originalView); assert.equal(workbench().initialState, seed);
  } finally { for (const slot of slots) slot?.cleanup?.(); }
});

const profilesKey = 'behavior.profiles';
const excludeKey = 'behavior.exclude';
const withInheritance = (overrides, values = {}, extra = {}, defaults = currentDefaults) => ({
  ...settings, supports_inherit: true, overrides,
  fields: [...fields, { ...behaviorProfilesField, key: excludeKey },
    { key: 'behavior.delivery', section: 'behavior', type: 'select', allowed: ['adaptive', 'full'] }],
  defaults: { ...settings.defaults, [profilesKey]: defaults, [excludeKey]: [], 'behavior.delivery': 'adaptive' },
  values: { ...settings.values, [profilesKey]: defaults, [excludeKey]: [], 'behavior.delivery': 'adaptive', ...values },
  ...extra
});
const follow = h => h.find(node => node.props?.id === 'setting-behavior.exclude').props;
const resetProfiles = h => nodes(h.find(node => node.key === profilesKey)).find(node => node.props?.className === 'wb-settings-default').props.onClick();
test('Use default removes equal pins and allows new edits to replace a pending reset', () => withHarness({}, h => {
  h.respond({ settings: withInheritance(['viewer.language', 'search.max_results']) });
  const reset = key => nodes(h.find(node => node.key === key)).find(node => node.props?.className === 'wb-settings-default').props.onClick();
  reset('viewer.language'); reset('search.max_results'); h.render();
  h.field('viewer.language').props.onChange('ko'); h.render(); submit(h);
  assert.deepEqual(h.commands.at(-1).values, { $inherit: ['search.max_results'], 'viewer.language': 'ko' });
}));
test('Profile edits respect both current and legacy defaults, including clear all and reset', () => {
  for (const defaults of [currentDefaults, behaviorProfileIds]) withHarness({}, h => {
    h.respond({ settings: withInheritance([], {}, {}, defaults) });
    assert.deepEqual(h.field(profilesKey).props.value, defaults);
    assert.ok(h.find(node => node.type === 'p' && node.props.children.includes(`selects ${defaults.length} of 10`)));
    const help = key => h.find(node => node.props?.id === `setting-${key}-help`).props.children;
    assert.equal(help(profilesKey).includes('All ten'), defaults === behaviorProfileIds);
    assert.equal(help('behavior.delivery').includes('active wait'), defaults === currentDefaults);
    assert.equal(follow(h).checked, true);
    const subset = defaults.slice(0, -1);
    h.field(profilesKey).props.onChange(subset); h.render(); submit(h);
    assert.deepEqual(h.commands.at(-1).values, { [excludeKey]: ['ouroboros'] });
    h.respond({ settings: withInheritance([excludeKey], { [profilesKey]: subset, [excludeKey]: ['ouroboros'] }, {}, defaults) });
    h.field(profilesKey).props.onChange([]); h.render(); submit(h);
    assert.deepEqual(h.commands.at(-1).values, { [profilesKey]: [] });
    h.respond({ settings: withInheritance([profilesKey], { [profilesKey]: [] }, {}, defaults) });
    assert.equal(follow(h).checked, false); assert.equal(follow(h).disabled, true);
    resetProfiles(h); h.render(); submit(h);
    assert.equal(follow(h).checked, true); assert.deepEqual(h.field(profilesKey).props.value, defaults);
    assert.deepEqual(h.commands.at(-1).values, { $inherit: [profilesKey] });
  });
});
test('Choosing any optional profile or all ten pins the selection until it can follow defaults again', () => {
  for (const extra of ['completion', 'exploration', 'initiative', 'communication', 'all']) withHarness({}, h => {
    h.respond({ settings: withInheritance([]) });
    const selected = behaviorProfileIds.filter(id => currentDefaults.includes(id) || id === extra || extra === 'all');
    h.field(profilesKey).props.onChange(selected); h.render();
    assert.equal(follow(h).checked, false); assert.equal(follow(h).disabled, true);
    assert.match(renderToStaticMarkup(h.find(node => node.props?.id === 'setting-behavior.exclude-help')), /pins your selection/);
    submit(h); assert.deepEqual(h.commands.at(-1).values, { [profilesKey]: selected });
    h.respond({ settings: withInheritance([profilesKey], { [profilesKey]: selected }) });
    assert.equal(follow(h).disabled, true);
    h.field(profilesKey).props.onChange(currentDefaults); h.render();
    assert.equal(follow(h).checked, false); assert.equal(follow(h).disabled, false);
    follow(h).onChange({ target: { checked: true } }); h.render(); submit(h);
    assert.deepEqual(h.commands.at(-1).values, { $inherit: [profilesKey] });
  });
});
test('Inherited edits retain dormant exclusions until an explicit reset', () => withHarness({}, h => {
  h.respond({ settings: withInheritance([excludeKey], { [profilesKey]: currentDefaults.slice(1), [excludeKey]: ['intent-continuity', 'completion'] }) });
  h.field(profilesKey).props.onChange(currentDefaults.slice(0, -1)); h.render(); submit(h);
  assert.deepEqual(h.commands.at(-1).values, { [excludeKey]: ['completion', 'ouroboros'] });
  h.respond({ settings: withInheritance([excludeKey], { [profilesKey]: currentDefaults.slice(0, -1), [excludeKey]: ['completion', 'ouroboros'] }) });
  h.field(profilesKey).props.onChange(currentDefaults); h.render(); submit(h);
  assert.deepEqual(h.commands.at(-1).values, { [excludeKey]: ['completion'] });
  h.respond({ settings: withInheritance([excludeKey], { [excludeKey]: ['completion'] }) });
  resetProfiles(h); h.render(); submit(h);
  assert.deepEqual(h.commands.at(-1).values, { $inherit: [profilesKey] });
}));
test('Changing delivery leaves explicit profiles alone, including empty and equal pins', () => {
  for (const selected of [[], currentDefaults, behaviorProfileIds, behaviorProfileIds.slice(0, -1)]) withHarness({}, h => {
    h.respond({ settings: withInheritance([profilesKey], { [profilesKey]: selected }) });
    h.field('behavior.delivery').props.onChange('full'); h.render(); submit(h);
    assert.deepEqual(h.commands.at(-1).values, { 'behavior.delivery': 'full' });
    h.respond({ settings: withInheritance([profilesKey, 'behavior.delivery'], { [profilesKey]: selected, 'behavior.delivery': 'full' }) });
    resetProfiles(h); h.render(); submit(h);
    assert.deepEqual(h.commands.at(-1).values, { $inherit: [profilesKey] });
  });
});
test('An upgrade choice saves only that decision and uses the loaded revision', () => {
  for (const [label, choice] of [['Keep existing nine', 'keep'], ['Add Ouroboros only', 'add'], ['Follow latest defaults', 'follow']]) withHarness({}, h => {
    h.respond({ settings: withInheritance([profilesKey], { [profilesKey]: behaviorProfileIds.slice(0, -1) }, { upgrade: { id: 'ouroboros' } }) });
    assert.equal(h.commands.length, 1);
    assert.ok(h.find(node => node.type === 'p' && node.props.children.includes('switches to 6 profiles')));
    assert.equal(follow(h).disabled, true);
    h.find(node => node.type === 'button' && node.props.children === label).props.onClick();
    assert.deepEqual(h.commands.at(-1).values, { $upgrade: choice });
    assert.equal(h.commands.at(-1).revision, 'one');
  });
});
test('Manually pinning the same defaults survives a reload and reverting a pending reset', () => withHarness({}, h => {
  h.respond({ settings: withInheritance([]) });
  follow(h).onChange({ target: { checked: false } }); h.render(); submit(h);
  assert.deepEqual(h.commands.at(-1).values, { [profilesKey]: currentDefaults });
  h.respond({ settings: withInheritance([profilesKey]) });
  resetProfiles(h); h.render();
  follow(h).onChange({ target: { checked: false } }); h.render(); submit(h);
  assert.equal(h.commands.length, 2);
}));
