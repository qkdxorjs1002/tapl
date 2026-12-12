const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const path = require('node:path');
const { createInterface } = require('node:readline');

const fixture = path.join(__dirname, 'workbench.py');

async function startViewer(python, workspace, extra = [], cwd) {
  const server = spawn(python, [fixture, '--workspace', workspace, '--port', '0', ...extra],
    { cwd, stdio: ['ignore', 'pipe', 'pipe'] });
  server.stderr.pipe(process.stderr, { end: false });
  const lines = createInterface({ input: server.stdout });
  let timer;
  try {
    const line = await new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(new Error('Viewer fixture startup timed out')), 15000);
      server.once('error', reject);
      server.once('exit', code => reject(new Error(`Viewer fixture exited: ${code}`)));
      lines.once('line', resolve);
    });
    // Never accept a CLI announcement, which can refer to a developer's running Viewer.
    const match = /^tapl fixture (\d+): (http:\/\/127\.0\.0\.1:[1-9]\d*)$/.exec(line);
    assert.ok(match, `Unexpected Viewer fixture announcement: ${line}`);
    assert.equal(Number(match[1]), server.pid, 'the spawned fixture owns this Viewer');
    return { process: server, url: match[2] };
  } catch (error) {
    server.kill();
    throw error;
  } finally {
    clearTimeout(timer);
    lines.close();
  }
}

module.exports = { fixture, startViewer };
