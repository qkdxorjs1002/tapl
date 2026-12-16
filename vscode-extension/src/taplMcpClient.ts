import { lstatSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { posix, win32 } from 'node:path';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { ViewerTransport } from './viewerTransport';

const REQUEST_TIMEOUT_MS = 10_000;
const MAX_MESSAGE_BYTES = 16 * 1024 * 1024;

export interface TaplMcpWorkspace {
  key: string;
  cwd: string;
  commands: readonly string[];
}

export interface TaplMcpClientLike {
  onclose?: () => void;
  onerror?: (error: Error) => void;
  connect(transport: TaplMcpTransportLike, options?: { timeout?: number }): Promise<void>;
  listTools?(
    params?: { cursor?: string },
    options?: { timeout?: number }
  ): Promise<{ tools: Array<{ name: string }>; nextCursor?: string }>;
  callTool(
    params: { name: string; arguments?: Record<string, unknown> },
    resultSchema?: undefined,
    options?: { timeout?: number }
  ): Promise<{
    isError?: boolean;
    structuredContent?: Record<string, unknown>;
    content: Array<{ type: string; text?: string }>;
  }>;
  close(): Promise<void>;
}

export interface TaplMcpTransportLike {
  start(): Promise<void>;
  send(message: unknown): Promise<void>;
  close(): Promise<void>;
  onclose?: () => void;
  onerror?: (error: Error) => void;
  onmessage?: (message: never) => void;
}

export interface TaplMcpConnectionFactory {
  createClient(): TaplMcpClientLike;
  createTransport(command: string, cwd: string): TaplMcpTransportLike;
}

interface Connection {
  client: TaplMcpClientLike;
  command: string;
  closed: boolean;
  tools: ReadonlySet<string>;
}

export class TaplMcpToolError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'TaplMcpToolError';
  }
}

export class WorkspaceTaplMcpClient {
  private connection: Connection | undefined;
  private connecting: Promise<Connection> | undefined;
  private disposed = false;

  constructor(
    readonly workspace: TaplMcpWorkspace,
    private readonly factory: TaplMcpConnectionFactory = defaultConnectionFactory
  ) {}

  async supportsTool(name: string): Promise<boolean> {
    return (await this.getConnection()).tools.has(name);
  }

  async callTool(name: string, args: Record<string, unknown> = {}): Promise<Record<string, unknown>> {
    let lastError: unknown;
    // A lost acknowledgement can follow a successful mutation.
    // Dispatch is intentionally opaque: future ctl versions may add writes.
    const attempts = ['tapl_save_settings', 'tapl_viewer_discard_run', 'tapl_viewer_dispatch'].includes(name) ? 1 : 2;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      const connection = await this.getConnection();
      if (name.startsWith('tapl_viewer_') && !connection.tools.has(name)) {
        throw new TaplMcpToolError(`This TAPL MCP server does not support ${name}.`);
      }
      try {
        const result = await connection.client.callTool(
          { name, arguments: args },
          undefined,
          { timeout: REQUEST_TIMEOUT_MS }
        );
        if (result.isError) {
          throw new TaplMcpToolError(toolResultMessage(result.content));
        }
        if (isRecord(result.structuredContent)) {
          return result.structuredContent;
        }
        const text = result.content.find((item) => item.type === 'text')?.text;
        if (text) {
          const parsed: unknown = JSON.parse(text);
          if (isRecord(parsed)) {
            return parsed;
          }
        }
        throw new Error(`${name} did not return structured object content.`);
      } catch (error) {
        if (error instanceof TaplMcpToolError) {
          throw error;
        }
        lastError = error;
        await this.invalidate(connection);
      }
    }
    throw asError(lastError, 'TAPL MCP request failed after restarting the server.');
  }

  async dispose(): Promise<void> {
    this.disposed = true;
    const connection = this.connection;
    this.connection = undefined;
    if (connection) {
      connection.closed = true;
      await closeQuietly(connection.client);
    }
  }

  private async getConnection(): Promise<Connection> {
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

  private async startConnection(): Promise<Connection> {
    const failures: string[] = [];
    for (const command of this.workspace.commands) {
      const client = this.factory.createClient();
      const connection: Connection = { client, command, closed: false, tools: new Set() };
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
      } catch (error) {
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

  private async invalidate(connection: Connection): Promise<void> {
    connection.closed = true;
    if (this.connection === connection) {
      this.connection = undefined;
    }
    await closeQuietly(connection.client);
  }
}

interface PoolEntry {
  fingerprint: string;
  session: WorkspaceTaplMcpClient;
  active: number;
  timer?: ReturnType<typeof setTimeout>;
  drained?: () => void;
}

export class TaplMcpClientPool {
  private readonly sessions = new Map<string, PoolEntry>();
  private readonly closing = new Map<string, Promise<void>>();
  private disposed = false;

  constructor(private readonly factory: TaplMcpConnectionFactory = defaultConnectionFactory,
              private readonly idleMs = 60_000) {}

  callTool(workspace: TaplMcpWorkspace, name: string, args: Record<string, unknown> = {}): Promise<Record<string, unknown>> {
    return this.use(workspace, session => session.callTool(name, args));
  }

  supportsTool(workspace: TaplMcpWorkspace, name: string): Promise<boolean> {
    return this.use(workspace, session => session.supportsTool(name));
  }

  invalidate(workspaceKey?: string): void {
    for (const [key, entry] of this.sessions) {
      if (workspaceKey !== undefined && key !== workspaceKey) continue;
      this.sessions.delete(key);
      clearTimeout(entry.timer);
      // Retire immediately, but let any acknowledged or pending write finish.
      const drained = entry.active ? new Promise<void>(resolve => { entry.drained = resolve; }) : Promise.resolve();
      const closing = Promise.all([this.closing.get(key), drained]).then(() => entry.session.dispose());
      this.closing.set(key, closing);
      void closing.then(() => {
        if (this.closing.get(key) === closing) this.closing.delete(key);
      });
    }
  }

  async dispose(): Promise<void> {
    this.disposed = true;
    this.invalidate();
    await Promise.all(this.closing.values());
  }

  private async use<T>(workspace: TaplMcpWorkspace, run: (session: WorkspaceTaplMcpClient) => Promise<T>): Promise<T> {
    if (this.disposed) throw new Error('TAPL MCP client pool has been disposed.');
    const key = workspace.key;
    const fingerprint = JSON.stringify([workspace.cwd, ...workspace.commands]);
    let entry = this.sessions.get(key);
    if (entry?.fingerprint !== fingerprint) {
      if (entry) this.invalidate(key);
      entry = { fingerprint, active: 0, session: new WorkspaceTaplMcpClient(workspace, this.factory) };
      this.sessions.set(key, entry);
    }
    clearTimeout(entry.timer);
    entry.active++;
    try {
      const previous = this.closing.get(key);
      if (previous) await previous;
      if (this.sessions.get(key) !== entry) throw new Error('TAPL workspace connection was retired.');
      return await run(entry.session);
    } finally {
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

export function taplMcpCommandCandidates(
  configuredMcpPath: string,
  platform = process.platform,
  options: { env?: typeof process.env; homeDir?: string } = {}
): string[] {
  // A configured value is one executable, passed unchanged without a shell.
  if (configuredMcpPath !== '') return [configuredMcpPath];
  const { env = process.env, homeDir = homedir() } = options;
  const windows = platform === 'win32';
  const paths = windows ? win32 : posix;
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

function standaloneInstallRoots(platform: string, env: typeof process.env, homeDir: string): string[] {
  if (platform === 'win32') {
    const appData = absoluteDirectory(env.LOCALAPPDATA, win32);
    return uniqueStrings([
      absoluteDirectory(env.TAPL_INSTALL_ROOT, win32),
      appData ? win32.join(appData, 'tapl') : undefined
    ]);
  }
  if (platform !== 'linux') return [];
  const home = absoluteDirectory(homeDir, posix);
  const dataHome = absoluteDirectory(env.XDG_DATA_HOME, posix) ?? (home ? posix.join(home, '.local', 'share') : undefined);
  return uniqueStrings([
    absoluteDirectory(env.TAPL_INSTALL_ROOT, posix),
    dataHome ? posix.join(dataHome, 'tapl') : undefined
  ]);
}

function standaloneMcpExecutable(root: string, paths: typeof posix, windows: boolean): string | undefined {
  try {
    const installRoot = realpathSync(root);
    const metadataPath = paths.join(installRoot, 'install.json');
    if (!lstatSync(metadataPath).isFile()) return undefined;
    const metadata: unknown = JSON.parse(readFileSync(metadataPath, 'utf8'));
    if (!isRecord(metadata) || metadata.schema_version !== 1 || metadata.method !== (windows ? 'powershell' : 'curl-sh')) {
      return undefined;
    }
    const recordedRoot = absoluteDirectory(metadata.install_root, paths);
    const recordedVenv = absoluteDirectory(metadata.venv, paths);
    if (!recordedRoot || !recordedVenv || paths.relative(installRoot, realpathSync(recordedRoot)) !== '') return undefined;

    const venv = realpathSync(recordedVenv);
    if (!isPathInside(paths.join(installRoot, 'versions'), venv, paths)) return undefined;
    const command = windows ? paths.join(venv, 'Scripts', 'tapl-mcp.exe') : paths.join(venv, 'bin', 'tapl-mcp');
    const realCommand = realpathSync(command);
    if (!isPathInside(venv, realCommand, paths) || !statSync(realCommand).isFile()) return undefined;
    return command;
  } catch {
    // A broken or incomplete install should leave other discovery candidates available.
    return undefined;
  }
}

function absoluteDirectory(value: unknown, paths: typeof posix): string | undefined {
  if (typeof value !== 'string' || !paths.isAbsolute(value)) return undefined;
  // Windows treats paths rooted at the current drive as absolute too.
  if (paths === win32 && paths.parse(value).root.length === 1) return undefined;
  return paths.normalize(value);
}

function isPathInside(directory: string, target: string, paths: typeof posix): boolean {
  const relative = paths.relative(directory, target);
  return relative !== '' && relative !== '..' && !relative.startsWith(`..${paths.sep}`) && !paths.isAbsolute(relative);
}

export function taplMcpEnvironment(): Record<string, string> {
  const delimiter = process.platform === 'win32' ? ';' : ':';
  const inherited = Object.fromEntries(
    Object.entries(process.env).filter((entry): entry is [string, string] => entry[1] !== undefined)
  );
  return {
    ...inherited,
    TAPL_CLIENT: 'codex',
    TAPL_MCP_MODE: 'viewer',
    PATH: [process.env.PATH, '/opt/homebrew/bin', '/usr/local/bin'].filter(Boolean).join(delimiter)
  };
}

async function listToolNames(client: TaplMcpClientLike): Promise<ReadonlySet<string>> {
  const names = new Set<string>();
  if (!client.listTools) return names;
  const seenCursors = new Set<string>();
  let cursor: string | undefined;
  do {
    const page = await client.listTools(cursor === undefined ? {} : { cursor }, { timeout: REQUEST_TIMEOUT_MS });
    for (const tool of page.tools) names.add(tool.name);
    cursor = page.nextCursor;
    if (cursor !== undefined) {
      if (seenCursors.has(cursor)) throw new Error('TAPL MCP repeated a tool list cursor.');
      seenCursors.add(cursor);
    }
  } while (cursor !== undefined);
  return names;
}

function uniqueStrings(values: Array<string | undefined>): string[] {
  return [...new Set(values.filter((value): value is string => Boolean(value)))];
}

function toolResultMessage(content: Array<{ type: string; text?: string }>): string {
  const messages = content
    .filter((item) => item.type === 'text' && item.text)
    .map((item) => item.text as string);
  return messages.join('\n') || 'TAPL MCP tool returned an error.';
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function asError(error: unknown, fallback: string): Error {
  return error instanceof Error ? error : new Error(error === undefined ? fallback : String(error));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

async function closeQuietly(client: TaplMcpClientLike): Promise<void> {
  try {
    await client.close();
  } catch {
    // The process may already have exited.
  }
}

const defaultConnectionFactory: TaplMcpConnectionFactory = {
  createClient: () => new Client(
    { name: 'tapl-workflow-viewer', version: '2.0.0-beta1' },
    { capabilities: {} }
  ) as TaplMcpClientLike,
  createTransport: (command, cwd) =>
    new ViewerTransport(command, cwd, taplMcpEnvironment(), MAX_MESSAGE_BYTES) as TaplMcpTransportLike
};
