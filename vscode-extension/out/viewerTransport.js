"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.ViewerTransport = void 0;
const node_net_1 = require("node:net");
const node_path_1 = require("node:path");
const stdio_js_1 = require("@modelcontextprotocol/sdk/client/stdio.js");
const stdio_js_2 = require("@modelcontextprotocol/sdk/shared/stdio.js");
/**
 * Old installations answer initialize over stdio. A shared installation
 * instead gives the extension a short-lived, single-use Viewer connection.
 * The launcher selects the install, cwd and role. No Agent credential or
 * workspace selector passes through the webview.
 */
class ViewerTransport {
    constructor(command, cwd, env, maxBufferSize) {
        this.closed = false;
        this.buffer = new stdio_js_2.ReadBuffer({ maxBufferSize });
        this.launcher = new stdio_js_1.StdioClientTransport({
            command, cwd, env: { ...env, TAPL_VIEWER_HANDOFF: '1' }, stderr: 'ignore', maxBufferSize
        });
    }
    async start() {
        this.launcher.onclose = () => { if (!this.socket)
            this.finish(); };
        this.launcher.onerror = error => this.onerror?.(error);
        this.launcher.onmessage = message => {
            if (this.closed || this.socket)
                return;
            if ('method' in message && message.method === 'notifications/tapl/viewer') {
                try {
                    this.attach(message.params);
                }
                catch (error) {
                    this.fail(error);
                }
                return;
            }
            this.initialize = undefined;
            this.onmessage?.(message);
        };
        await this.launcher.start();
    }
    attach(params) {
        const data = params;
        const first = this.initialize;
        if (!first || data?.protocol !== 1 || typeof data.ticket !== 'string' || !/^[a-f0-9]{64}$/.test(data.ticket)) {
            throw new Error('Invalid TAPL Viewer handoff.');
        }
        this.initialize = undefined;
        let socket;
        if (process.platform === 'win32' && typeof data.port === 'number' && Number.isInteger(data.port)) {
            socket = (0, node_net_1.createConnection)({ host: '127.0.0.1', port: data.port });
        }
        else if (process.platform !== 'win32' && typeof data.path === 'string' && (0, node_path_1.isAbsolute)(data.path)) {
            socket = (0, node_net_1.createConnection)({ path: data.path });
        }
        else {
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
            }
            catch (error) {
                this.fail(error);
            }
        });
        // Only the SDK handshake can be transferred. Never resend a tool call.
        socket.write(JSON.stringify({ ticket: data.ticket }) + '\n' + (0, stdio_js_2.serializeMessage)(first));
        this.closingLauncher = this.launcher.close();
    }
    async send(message) {
        if (this.closed)
            throw new Error('TAPL Viewer transport closed.');
        const socket = this.socket;
        if (!socket) {
            if ('method' in message && message.method === 'initialize')
                this.initialize = message;
            return this.launcher.send(message);
        }
        await new Promise((resolve, reject) => socket.write((0, stdio_js_2.serializeMessage)(message), error => error ? reject(error) : resolve()));
    }
    fail(error) {
        this.onerror?.(error instanceof Error ? error : new Error(String(error)));
        void this.close();
    }
    finish() {
        if (this.closed)
            return;
        this.closed = true;
        this.buffer.clear();
        this.onclose?.();
    }
    async close() {
        this.socket?.destroy();
        this.finish();
        this.closingLauncher ?? (this.closingLauncher = this.launcher.close());
        await this.closingLauncher;
    }
}
exports.ViewerTransport = ViewerTransport;
//# sourceMappingURL=viewerTransport.js.map