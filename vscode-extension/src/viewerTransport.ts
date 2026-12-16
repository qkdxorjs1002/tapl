import { createConnection, type Socket } from 'node:net';
import { isAbsolute } from 'node:path';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';
import { ReadBuffer, serializeMessage } from '@modelcontextprotocol/sdk/shared/stdio.js';
import type { JSONRPCMessage } from '@modelcontextprotocol/sdk/types.js';

/**
 * Old installations answer initialize over stdio. A shared installation
 * instead gives the extension a short-lived, single-use Viewer connection.
 * The launcher selects the install, cwd and role. No Agent credential or
 * workspace selector passes through the webview.
 */
export class ViewerTransport {
  private readonly launcher: StdioClientTransport;
  private readonly buffer: ReadBuffer;
  private socket?: Socket;
  private initialize?: JSONRPCMessage;
  private closingLauncher?: Promise<void>;
  private closed = false;
  onmessage?: (message: JSONRPCMessage) => void;
  onerror?: (error: Error) => void;
  onclose?: () => void;

  constructor(command: string, cwd: string, env: Record<string, string>, maxBufferSize: number) {
    this.buffer = new ReadBuffer({ maxBufferSize });
    this.launcher = new StdioClientTransport({
      command, cwd, env: { ...env, TAPL_VIEWER_HANDOFF: '1' }, stderr: 'ignore', maxBufferSize
    });
  }

  async start(): Promise<void> {
    this.launcher.onclose = () => { if (!this.socket) this.finish(); };
    this.launcher.onerror = error => this.onerror?.(error);
    this.launcher.onmessage = message => {
      if (this.closed || this.socket) return;
      if ('method' in message && message.method === 'notifications/tapl/viewer') {
        try { this.attach(message.params); } catch (error) { this.fail(error); }
        return;
      }
      this.initialize = undefined;
      this.onmessage?.(message);
    };
    await this.launcher.start();
  }

  private attach(params: unknown): void {
    const data = params as { protocol?: number; ticket?: string; path?: string; port?: number };
    const first = this.initialize;
    if (!first || data?.protocol !== 1 || typeof data.ticket !== 'string' || !/^[a-f0-9]{64}$/.test(data.ticket)) {
      throw new Error('Invalid TAPL Viewer handoff.');
    }
    this.initialize = undefined;
    let socket: Socket;
    if (process.platform === 'win32' && typeof data.port === 'number' && Number.isInteger(data.port)) {
      socket = createConnection({ host: '127.0.0.1', port: data.port });
    } else if (process.platform !== 'win32' && typeof data.path === 'string' && isAbsolute(data.path)) {
      socket = createConnection({ path: data.path });
    } else {
      throw new Error('Invalid TAPL Viewer endpoint.');
    }
    this.socket = socket;
    socket.on('error', error => this.fail(error));
    socket.on('close', () => this.finish());
    socket.on('data', chunk => {
      try {
        this.buffer.append(chunk);
        for (let message = this.buffer.readMessage(); message; message = this.buffer.readMessage()) {
          this.onmessage?.(message);
        }
      } catch (error) { this.fail(error); }
    });
    // Only the SDK handshake can be transferred. Never resend a tool call.
    socket.write(JSON.stringify({ ticket: data.ticket }) + '\n' + serializeMessage(first));
    this.closingLauncher = this.launcher.close();
  }

  async send(message: JSONRPCMessage): Promise<void> {
    if (this.closed) throw new Error('TAPL Viewer transport closed.');
    const socket = this.socket;
    if (!socket) {
      if ('method' in message && message.method === 'initialize') this.initialize = message;
      return this.launcher.send(message);
    }
    await new Promise<void>((resolve, reject) =>
      socket.write(serializeMessage(message), error => error ? reject(error) : resolve()));
  }

  private fail(error: unknown): void {
    this.onerror?.(error instanceof Error ? error : new Error(String(error)));
    void this.close();
  }

  private finish(): void {
    if (this.closed) return;
    this.closed = true;
    this.buffer.clear();
    this.onclose?.();
  }

  async close(): Promise<void> {
    this.socket?.destroy();
    this.finish();
    this.closingLauncher ??= this.launcher.close();
    await this.closingLauncher;
  }
}
