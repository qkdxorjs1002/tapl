const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const Module = require('node:module');
const { buildSync } = require('esbuild');

function load(source) {
  const filename = path.join(__dirname, `${source}-virtual.cjs`);
  const output = buildSync({ entryPoints: [path.join(__dirname, '../src', `${source}.ts`)], bundle: true,
    platform: 'node', format: 'cjs', write: false, external: ['@modelcontextprotocol/sdk/*'] }).outputFiles[0].text;
  const mod = new Module(filename, module); mod.filename = filename; mod.paths = module.paths; mod._compile(output, filename);
  return mod.exports;
}
const { loadViewerConfig, viewerConfigRequiresTrust } = load('viewerConfig');
const { taplMcpCommandCandidates } = load('taplMcpClient');
const defaults = { language: 'auto', layout: 'auto', mcp_path: '' };
test('user-scoped relative executables still require workspace trust', () => {
  const configuration = (scope, mcp_path) => ({ scope, path: '/config.toml', exists: true, preferences: { ...defaults, mcp_path } });
  assert.equal(viewerConfigRequiresTrust(configuration('workspace', '/trusted/program')), true);
  for (const command of ['./tapl-mcp', '../bin/tapl-mcp', 'custom-program']) {
    assert.equal(viewerConfigRequiresTrust(configuration('user', command)), true);
  }
  assert.equal(viewerConfigRequiresTrust(configuration('user', path.resolve('/trusted/program'))), false);
  assert.equal(viewerConfigRequiresTrust(configuration('workspace', '')), false);
});
function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tapl-viewer-config-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const workspace = path.join(root, 'parent', 'workspace'), homeDir = path.join(root, 'home');
  fs.mkdirSync(workspace, { recursive: true }); fs.mkdirSync(homeDir, { recursive: true });
  const local = path.join(workspace, '.tapl', 'config.toml'), user = path.join(homeDir, '.tapl', 'config.toml');
  const write = (file, text) => { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, text); };
  return { workspace, homeDir, local, user, write, read: () => loadViewerConfig(workspace, { homeDir }) };
}

test('bootstrap selects one local or user file, never ancestors or per-key merges', t => {
  const h = fixture(t);
  h.write(path.join(path.dirname(h.workspace), '.tapl', 'config.toml'), '[viewer]\nlanguage="ko"');
  assert.deepEqual(h.read(), { path: h.local, exists: false, scope: 'workspace', preferences: defaults });
  h.write(h.user, '[viewer]\nlanguage="ko"\nlayout="large"\nmcp_path="custom-server"');
  assert.deepEqual(h.read().preferences, { language: 'ko', layout: 'large', mcp_path: 'custom-server' });
  assert.equal(h.read().scope, 'user');
  h.write(h.local, '[viewer]\nlayout="small"');
  assert.deepEqual(h.read().preferences, { ...defaults, layout: 'small' });
  assert.equal(h.read().path, h.local);
  fs.unlinkSync(h.local); assert.equal(h.read().path, h.user);
  fs.unlinkSync(h.user); assert.deepEqual(h.read().preferences, defaults);
});

test('native TOML bootstrap handles dotted/quoted keys, multiline strings and unrelated values', t => {
  const h = fixture(t);
  h.write(h.local, `viewer.language = " KO "\nviewer.layout = 'Medium'\nviewer.mcp_path = '''/a directory/tapl-mcp'''\n[unrelated]\ntext = """literal [viewer] # ignored\nlayout = 'invalid'"""\nlarge_integer = 9223372036854775807\ndates = [1979-05-27T07:32:00Z]\n`);
  assert.deepEqual(h.read().preferences, { language: 'ko', layout: 'medium', mcp_path: '/a directory/tapl-mcp' });
  h.write(h.local, '"viewer" = { "language" = "en", "layout" = "large" }');
  assert.deepEqual(h.read().preferences, { ...defaults, language: 'en', layout: 'large' });
});

test('invalid selected TOML and bootstrap fields fail clearly without user fallback', t => {
  const h = fixture(t); h.write(h.user, '[viewer]\nlanguage="en"');
  for (const text of ['[viewer', '[viewer]\nlanguage="ko"\nlanguage="en"', 'viewer="ko"', 'viewer=[]',
    '[viewer]\nlanguage=true', '[viewer]\nlanguage="fr"', '[viewer]\nlayout="tiny"',
    '[viewer]\nmcp_path=[]', '[viewer]\nmcp_path="bad\\npath"', '[viewer]\nmcp_path="bad\\u0085path"']) {
    h.write(h.local, text);
    assert.throws(h.read, error => error.message.includes(h.local) && /Unable to read TAPL configuration/.test(error.message));
  }
  fs.writeFileSync(h.local, Buffer.from([0x23, 0x20, 0xc0, 0xaf]));
  assert.throws(h.read, /Unable to read TAPL configuration/);
  fs.writeFileSync(h.local, '\ufeff[viewer]\nlanguage="en"');
  assert.throws(h.read, /Unable to read TAPL configuration/);
});

test('bootstrap observes external edits, creation, deletion and exact executable strings', t => {
  const h = fixture(t); assert.equal(h.read().exists, false);
  h.write(h.local, '[viewer]\nlanguage="en"\nmcp_path="  /a directory/tapl-mcp  "');
  assert.equal(h.read().preferences.mcp_path, '  /a directory/tapl-mcp  ');
  h.write(h.local, '[viewer]\nlanguage="ko"\nlayout="large"');
  assert.deepEqual(h.read().preferences, { ...defaults, language: 'ko', layout: 'large' });
  fs.unlinkSync(h.local); assert.equal(h.read().exists, false);
});

test('configured MCP command is the sole unchanged executable; only empty discovers defaults', () => {
  for (const value of ['/a directory/tapl-mcp', 'tapl-mcp --flag', ' ', '  tapl-mcp  ']) {
    assert.deepEqual(taplMcpCommandCandidates(value), [value]);
  }
});

test('host PATH precedes Homebrew fallbacks and relative prefixes are ignored', () => {
  const linux = ['tapl-mcp', '/home/linuxbrew/.linuxbrew/bin/tapl-mcp', '/opt/homebrew/bin/tapl-mcp', '/usr/local/bin/tapl-mcp'];
  assert.deepEqual(taplMcpCommandCandidates('', 'linux', { env: { HOMEBREW_PREFIX: 'relative' }, homeDir: '' }), linux);
  assert.deepEqual(taplMcpCommandCandidates('', 'linux', { env: { HOMEBREW_PREFIX: '/home/linuxbrew/.linuxbrew' }, homeDir: '' }), linux);
  assert.deepEqual(taplMcpCommandCandidates('', 'darwin', { env: { HOMEBREW_PREFIX: '/custom/brew' } }), [
    'tapl-mcp', '/custom/brew/bin/tapl-mcp', '/opt/homebrew/bin/tapl-mcp', '/usr/local/bin/tapl-mcp'
  ]);
  assert.deepEqual(taplMcpCommandCandidates('', 'win32', { env: {} }), ['tapl-mcp.exe']);
});

test('Linux standalone discovery uses the active version and falls back from an invalid custom root', {
  skip: process.platform === 'win32'
}, t => {
  const { homeDir, write } = fixture(t);
  const defaultRoot = path.join(homeDir, '.local', 'share', 'tapl');
  const xdgData = path.join(homeDir, 'custom data');
  const xdgRoot = path.join(xdgData, 'tapl');
  const overrideRoot = path.join(homeDir, 'custom install');
  const metadataFor = (root, venv) => JSON.stringify({ schema_version: 1, method: 'curl-sh', install_root: root, venv });
  const install = (root, version) => {
    const venv = path.join(root, 'versions', version);
    const command = path.join(venv, 'bin', 'tapl-mcp');
    write(command, '');
    write(path.join(root, 'install.json'), metadataFor(root, venv));
    return fs.realpathSync(command);
  };
  install(defaultRoot, 'old');
  const active = install(defaultRoot, 'active');
  const xdgCommand = install(xdgRoot, 'active');
  const overridden = install(overrideRoot, 'active');
  const discover = (env = {}) => taplMcpCommandCandidates('', 'linux', { env, homeDir });
  assert.equal(discover().at(-1), active);
  assert.equal(discover({ XDG_DATA_HOME: xdgData }).at(-1), xdgCommand);
  const env = { XDG_DATA_HOME: xdgData, TAPL_INSTALL_ROOT: overrideRoot };
  assert.deepEqual(discover(env).slice(-2), [overridden, xdgCommand]);

  write(path.join(overrideRoot, 'install.json'), metadataFor(overrideRoot, path.join(defaultRoot, 'versions', 'active')));
  assert.deepEqual(discover(env).slice(-2), ['/usr/local/bin/tapl-mcp', xdgCommand]);
  const escaped = path.join(overrideRoot, 'versions', 'escaped');
  fs.symlinkSync(path.join(defaultRoot, 'versions', 'active'), escaped);
  write(path.join(overrideRoot, 'install.json'), metadataFor(overrideRoot, escaped));
  assert.deepEqual(discover(env).slice(-2), ['/usr/local/bin/tapl-mcp', xdgCommand]);
  const command = install(overrideRoot, 'symlink');
  fs.unlinkSync(command);
  fs.symlinkSync(active, command);
  assert.deepEqual(discover(env).slice(-2), ['/usr/local/bin/tapl-mcp', xdgCommand]);
  write(path.join(overrideRoot, 'install.json'), '{invalid');
  assert.deepEqual(discover(env).slice(-2), ['/usr/local/bin/tapl-mcp', xdgCommand]);
  fs.unlinkSync(path.join(xdgRoot, 'install.json'));
  assert.equal(discover(env).at(-1), '/usr/local/bin/tapl-mcp');
});

test('Windows standalone discovery selects the native MCP in the active venv', t => {
  const root = 'C:\\Users\\User Name\\AppData\\Local\\tapl';
  const venv = path.win32.join(root, 'versions', 'active');
  const metadataPath = path.win32.join(root, 'install.json');
  const command = path.win32.join(venv, 'Scripts', 'tapl-mcp.exe');
  const files = new Set([metadataPath, command]);
  const paths = new Set([...files, root, venv]);
  const isFile = (file) => ({ isFile: () => files.has(file) });
  t.mock.method(fs, 'lstatSync', isFile);
  t.mock.method(fs, 'statSync', isFile);
  t.mock.method(fs, 'realpathSync', (file) => {
    if (paths.has(file)) return file;
    throw new Error(`Missing path: ${file}`);
  });
  t.mock.method(fs, 'readFileSync', (file) => {
    assert.equal(file, metadataPath);
    return JSON.stringify({ schema_version: 1, method: 'powershell', install_root: root, venv });
  });
  const discover = (env) => taplMcpCommandCandidates('', 'win32', { env });
  assert.deepEqual(discover({ LOCALAPPDATA: path.win32.dirname(root) }), ['tapl-mcp.exe', command]);
  assert.deepEqual(discover({ TAPL_INSTALL_ROOT: root }), ['tapl-mcp.exe', command]);
  assert.deepEqual(discover({ TAPL_INSTALL_ROOT: '\\tapl' }), ['tapl-mcp.exe']);
  files.delete(command);
  paths.delete(command);
  assert.deepEqual(discover({ LOCALAPPDATA: path.win32.dirname(root) }), ['tapl-mcp.exe']);
});
