"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.TaplMcpClientPool = exports.WorkspaceTaplMcpClient = exports.TaplMcpToolError = void 0;
exports.taplMcpCommandCandidates = taplMcpCommandCandidates;
exports.taplMcpEnvironment = taplMcpEnvironment;
const node_fs_1 = require("node:fs");
const node_os_1 = require("node:os");
const node_path_1 = require("node:path");
const index_js_1 = require("@modelcontextprotocol/sdk/client/index.js");
const viewerTransport_1 = require("./viewerTransport");
const REQUEST_TIMEOUT_MS = 10000;
const MAX_MESSAGE_BYTES = 16 * 1024 * 1024;
class TaplMcpToolError extends Error {
    constructor(message) {
        super(message);
        this.name = 'TaplMcpToolError';
    }
}
exports.TaplMcpToolError = TaplMcpToolError;
class WorkspaceTaplMcpClient {
    constructor(workspace, factory = defaultConnectionFactory) {
        this.workspace = workspace;
        this.factory = factory;
        this.disposed = false;
    }
    async supportsTool(name) {
        return (await this.getConnection()).tools.has(name);
    }
    async callTool(name, args = {}) {
        let lastError;
        // A lost acknowledgement can follow a successful mutation.
        // Dispatch is intentionally opaque: future ctl versions may add writes.
        const attempts = ['tapl_save_settings', 'tapl_viewer_discard_run', 'tapl_viewer_dispatch'].includes(name) ? 1 : 2;
        for (let attempt = 0; attempt < attempts; attempt += 1) {
            const connection = await this.getConnection();
            if (name.startsWith('tapl_viewer_') && !connection.tools.has(name)) {
                throw new TaplMcpToolError(`This TAPL MCP server does not support ${name}.`);
            }
            try {
                const result = await connection.client.callTool({ name, arguments: args }, undefined, { timeout: REQUEST_TIMEOUT_MS });
                if (result.isError) {
                    throw new TaplMcpToolError(toolResultMessage(result.content));
                }
                if (isRecord(result.structuredContent)) {
                    return result.structuredContent;
                }
                const text = result.content.find((item) => item.type === 'text')?.text;
                if (text) {
                    const parsed = JSON.parse(text);
                    if (isRecord(parsed)) {
                        return parsed;
                    }
                }
                throw new Error(`${name} did not return structured object content.`);
            }
            catch (error) {
                if (error instanceof TaplMcpToolError) {
                    throw error;
                }
                lastError = error;
                await this.invalidate(connection);
            }
        }
        throw asError(lastError, 'TAPL MCP request failed after restarting the server.');
    }
    async dispose() {
        this.disposed = true;
        const connection = this.connection;
        this.connection = undefined;
        if (connection) {
            connection.closed = true;
            await closeQuietly(connection.client);
        }
    }
    async getConnection() {
        if (this.disposed) {
            throw new Error('TAPL MCP client has been disposed.');
        }
        if (this.connection && !this.connection.closed) {
            return this.connection;
        }
        if (!this.connecting) {
            const starting = this.startConnection();
            this.connecting = starting;
            void starting.finally(() => {
                if (this.connecting === starting) {
                    this.connecting = undefined;
                }
            }).catch(() => undefined);
        }
        const connection = await this.connecting;
        if (this.disposed) {
            connection.closed = true;
            await closeQuietly(connection.client);
            throw new Error('TAPL MCP client was disposed while starting.');
        }
        if (connection.closed) {
            throw new Error(`TAPL MCP server exited while starting: ${connection.command}`);
        }
        this.connection = connection;
        return connection;
    }
    async startConnection() {
        const failures = [];
        for (const command of this.workspace.commands) {
            const client = this.factory.createClient();
            const connection = { client, command, closed: false, tools: new Set() };
            client.onclose = () => {
                connection.closed = true;
                if (this.connection === connection) {
                    this.connection = undefined;
                }
            };
            try {
                const transport = this.factory.createTransport(command, this.workspace.cwd);
                await client.connect(transport, { timeout: REQUEST_TIMEOUT_MS });
                if (!connection.closed) {
                    connection.tools = await listToolNames(client);
                }
                if (!connection.closed) {
                    return connection;
                }
                failures.push(`${command}: server exited during initialization`);
            }
            catch (error) {
                failures.push(`${command}: ${errorMessage(error)}`);
            }
            connection.closed = true;
            await closeQuietly(client);
        }
        throw new Error([
            'Unable to start the TAPL MCP server.',
            `Tried: ${this.workspace.commands.join(', ') || '(no command candidates)'}.`,
            failures.length ? `Last error: ${failures[failures.length - 1]}` : ''
        ].filter(Boolean).join(' '));
    }
    async invalidate(connection) {
        connection.closed = true;
        if (this.connection === connection) {
            this.connection = undefined;
        }
        await closeQuietly(connection.client);
    }
}
exports.WorkspaceTaplMcpClient = WorkspaceTaplMcpClient;
class TaplMcpClientPool {
    constructor(factory = defaultConnectionFactory, idleMs = 60000) {
        this.factory = factory;
        this.idleMs = idleMs;
        this.sessions = new Map();
        this.closing = new Map();
        this.disposed = false;
    }
    callTool(workspace, name, args = {}) {
        return this.use(workspace, session => session.callTool(name, args));
    }
    supportsTool(workspace, name) {
        return this.use(workspace, session => session.supportsTool(name));
    }
    invalidate(workspaceKey) {
        for (const [key, entry] of this.sessions) {
            if (workspaceKey !== undefined && key !== workspaceKey)
                continue;
            this.sessions.delete(key);
            clearTimeout(entry.timer);
            // Retire immediately, but let any acknowledged or pending write finish.
            const drained = entry.active ? new Promise(resolve => { entry.drained = resolve; }) : Promise.resolve();
            const closing = Promise.all([this.closing.get(key), drained]).then(() => entry.session.dispose());
            this.closing.set(key, closing);
            void closing.then(() => {
                if (this.closing.get(key) === closing)
                    this.closing.delete(key);
            });
        }
    }
    async dispose() {
        this.disposed = true;
        this.invalidate();
        await Promise.all(this.closing.values());
    }
    async use(workspace, run) {
        if (this.disposed)
            throw new Error('TAPL MCP client pool has been disposed.');
        const key = workspace.key;
        const fingerprint = JSON.stringify([workspace.cwd, ...workspace.commands]);
        let entry = this.sessions.get(key);
        if (entry?.fingerprint !== fingerprint) {
            if (entry)
                this.invalidate(key);
            entry = { fingerprint, active: 0, session: new WorkspaceTaplMcpClient(workspace, this.factory) };
            this.sessions.set(key, entry);
        }
        clearTimeout(entry.timer);
        entry.active++;
        try {
            const previous = this.closing.get(key);
            if (previous)
                await previous;
            if (this.sessions.get(key) !== entry)
                throw new Error('TAPL workspace connection was retired.');
            return await run(entry.session);
        }
        finally {
            if (--entry.active === 0) {
                entry.drained?.();
                if (this.sessions.get(key) === entry) {
                    entry.timer = setTimeout(() => this.invalidate(key), this.idleMs);
                    entry.timer.unref();
                }
            }
        }
    }
}
exports.TaplMcpClientPool = TaplMcpClientPool;
function taplMcpCommandCandidates(configuredMcpPath, platform = process.platform, options = {}) {
    // A configured value is one executable, passed unchanged without a shell.
    if (configuredMcpPath !== '')
        return [configuredMcpPath];
    const { env = process.env, homeDir = (0, node_os_1.homedir)() } = options;
    const windows = platform === 'win32';
    const paths = windows ? node_path_1.win32 : node_path_1.posix;
    const executable = windows ? 'tapl-mcp.exe' : 'tapl-mcp';
    const brewPrefix = absoluteDirectory(env.HOMEBREW_PREFIX, paths);
    const installRoots = standaloneInstallRoots(platform, env, homeDir);
    return uniqueStrings([
        executable,
        !windows && brewPrefix ? paths.join(brewPrefix, 'bin', executable) : undefined,
        platform === 'linux' ? '/home/linuxbrew/.linuxbrew/bin/tapl-mcp' : undefined,
        windows ? undefined : '/opt/homebrew/bin/tapl-mcp',
        windows ? undefined : '/usr/local/bin/tapl-mcp',
        ...installRoots.map((root) => standaloneMcpExecutable(root, paths, windows))
    ]);
}
function standaloneInstallRoots(platform, env, homeDir) {
    if (platform === 'win32') {
        const appData = absoluteDirectory(env.LOCALAPPDATA, node_path_1.win32);
        return uniqueStrings([
            absoluteDirectory(env.TAPL_INSTALL_ROOT, node_path_1.win32),
            appData ? node_path_1.win32.join(appData, 'tapl') : undefined
        ]);
    }
    if (platform !== 'linux')
        return [];
    const home = absoluteDirectory(homeDir, node_path_1.posix);
    const dataHome = absoluteDirectory(env.XDG_DATA_HOME, node_path_1.posix) ?? (home ? node_path_1.posix.join(home, '.local', 'share') : undefined);
    return uniqueStrings([
        absoluteDirectory(env.TAPL_INSTALL_ROOT, node_path_1.posix),
        dataHome ? node_path_1.posix.join(dataHome, 'tapl') : undefined
    ]);
}
function standaloneMcpExecutable(root, paths, windows) {
    try {
        const installRoot = (0, node_fs_1.realpathSync)(root);
        const metadataPath = paths.join(installRoot, 'install.json');
        if (!(0, node_fs_1.lstatSync)(metadataPath).isFile())
            return undefined;
        const metadata = JSON.parse((0, node_fs_1.readFileSync)(metadataPath, 'utf8'));
        if (!isRecord(metadata) || metadata.schema_version !== 1 || metadata.method !== (windows ? 'powershell' : 'curl-sh')) {
            return undefined;
        }
        const recordedRoot = absoluteDirectory(metadata.install_root, paths);
        const recordedVenv = absoluteDirectory(metadata.venv, paths);
        if (!recordedRoot || !recordedVenv || paths.relative(installRoot, (0, node_fs_1.realpathSync)(recordedRoot)) !== '')
            return undefined;
        const venv = (0, node_fs_1.realpathSync)(recordedVenv);
        if (!isPathInside(paths.join(installRoot, 'versions'), venv, paths))
            return undefined;
        const command = windows ? paths.join(venv, 'Scripts', 'tapl-mcp.exe') : paths.join(venv, 'bin', 'tapl-mcp');
        const realCommand = (0, node_fs_1.realpathSync)(command);
        if (!isPathInside(venv, realCommand, paths) || !(0, node_fs_1.statSync)(realCommand).isFile())
            return undefined;
        return command;
    }
    catch {
        // A broken or incomplete install should leave other discovery candidates available.
        return undefined;
    }
}
function absoluteDirectory(value, paths) {
    if (typeof value !== 'string' || !paths.isAbsolute(value))
        return undefined;
    // Windows treats paths rooted at the current drive as absolute too.
    if (paths === node_path_1.win32 && paths.parse(value).root.length === 1)
        return undefined;
    return paths.normalize(value);
}
function isPathInside(directory, target, paths) {
    const relative = paths.relative(directory, target);
    return relative !== '' && relative !== '..' && !relative.startsWith(`..${paths.sep}`) && !paths.isAbsolute(relative);
}
function taplMcpEnvironment() {
    const delimiter = process.platform === 'win32' ? ';' : ':';
    const inherited = Object.fromEntries(Object.entries(process.env).filter((entry) => entry[1] !== undefined));
    return {
        ...inherited,
        TAPL_CLIENT: 'codex',
        TAPL_MCP_MODE: 'viewer',
        PATH: [process.env.PATH, '/opt/homebrew/bin', '/usr/local/bin'].filter(Boolean).join(delimiter)
    };
}
async function listToolNames(client) {
    const names = new Set();
    if (!client.listTools)
        return names;
    const seenCursors = new Set();
    let cursor;
    do {
        const page = await client.listTools(cursor === undefined ? {} : { cursor }, { timeout: REQUEST_TIMEOUT_MS });
        for (const tool of page.tools)
            names.add(tool.name);
        cursor = page.nextCursor;
        if (cursor !== undefined) {
            if (seenCursors.has(cursor))
                throw new Error('TAPL MCP repeated a tool list cursor.');
            seenCursors.add(cursor);
        }
    } while (cursor !== undefined);
    return names;
}
function uniqueStrings(values) {
    return [...new Set(values.filter((value) => Boolean(value)))];
}
function toolResultMessage(content) {
    const messages = content
        .filter((item) => item.type === 'text' && item.text)
        .map((item) => item.text);
    return messages.join('\n') || 'TAPL MCP tool returned an error.';
}
function errorMessage(error) {
    return error instanceof Error ? error.message : String(error);
}
function asError(error, fallback) {
    return error instanceof Error ? error : new Error(error === undefined ? fallback : String(error));
}
function isRecord(value) {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}
async function closeQuietly(client) {
    try {
        await client.close();
    }
    catch {
        // The process may already have exited.
    }
}
const defaultConnectionFactory = {
    createClient: () => new index_js_1.Client({ name: 'tapl-workflow-viewer', version: '2.0.0-beta1' }, { capabilities: {} }),
    createTransport: (command, cwd) => new viewerTransport_1.ViewerTransport(command, cwd, taplMcpEnvironment(), MAX_MESSAGE_BYTES)
};
//# sourceMappingURL=taplMcpClient.js.map