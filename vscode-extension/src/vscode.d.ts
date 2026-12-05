declare module 'vscode' {
  export class Uri {
    scheme: string;
    path: string;
    fsPath: string;
    static parse(value: string): Uri;
    static file(path: string): Uri;
    static joinPath(base: Uri, ...pathSegments: string[]): Uri;
    with(change: { path: string }): Uri;
  }

  export class ThemeIcon {
    constructor(id: string);
  }

  export class EventEmitter<T> {
    event: Event<T>;
    fire(data: T): void;
    dispose(): void;
  }

  export class TreeItem {
    label?: string | TreeItemLabel;
    description?: string | boolean;
    tooltip?: string;
    contextValue?: string;
    iconPath?: ThemeIcon;
    resourceUri?: Uri;
    command?: Command;
    collapsibleState?: TreeItemCollapsibleState;
    constructor(label: string, collapsibleState?: TreeItemCollapsibleState);
  }

  export class RelativePattern {
    constructor(base: WorkspaceFolder | Uri | string, pattern: string);
  }

  export enum TreeItemCollapsibleState {
    None = 0,
    Collapsed = 1,
    Expanded = 2
  }

  export enum FileType {
    Unknown = 0,
    File = 1,
    Directory = 2,
    SymbolicLink = 64
  }

  export enum ViewColumn {
    One = 1,
    Two = 2,
    Three = 3
  }

  export interface TreeItemLabel {
    label: string;
    highlights?: [number, number][];
  }

  export interface Command {
    command: string;
    title: string;
    arguments?: unknown[];
  }

  export interface Disposable {
    dispose(): void;
  }

  export interface ExtensionContext {
    subscriptions: Disposable[];
    extensionUri: Uri;
    globalState?: { get(key: string): unknown; update(key: string, value: unknown): Thenable<void> };
  }

  export interface WorkspaceFolder {
    uri: Uri;
    name: string;
    index: number;
  }

  export interface FileSystemWatcher extends Disposable {
    onDidChange(listener: (uri: Uri) => unknown): Disposable;
    onDidCreate(listener: (uri: Uri) => unknown): Disposable;
    onDidDelete(listener: (uri: Uri) => unknown): Disposable;
  }

  export interface Webview {
    html: string;
    cspSource: string;
    options: WebviewOptions;
    asWebviewUri(localResource: Uri): Uri;
    onDidReceiveMessage(listener: (message: unknown) => unknown): Disposable;
    postMessage(message: unknown): Thenable<boolean>;
  }

  export interface WebviewOptions {
    enableScripts?: boolean;
    localResourceRoots?: Uri[];
  }

  export interface WebviewPanelOptions {
    retainContextWhenHidden?: boolean;
  }

  export interface WebviewPanel extends Disposable {
    title: string;
    readonly visible: boolean;
    readonly active: boolean;
    webview: Webview;
    onDidChangeViewState(listener: (event: { webviewPanel: WebviewPanel }) => unknown): Disposable;
    reveal(viewColumn?: ViewColumn): void;
    onDidDispose(listener: () => unknown): Disposable;
  }

  export interface FileStat {
    type: FileType;
  }

  export interface InputBoxOptions {
    prompt?: string;
    value?: string;
    placeHolder?: string;
  }

  export interface WorkspaceConfiguration {
    get<T>(section: string, defaultValue: T): T;
  }

  export interface ConfigurationChangeEvent {
    affectsConfiguration(section: string): boolean;
  }

  export type Event<T> = (listener: (e: T) => unknown) => Disposable;

  export interface TreeDataProvider<T> {
    onDidChangeTreeData?: Event<T | undefined | null | void>;
    getTreeItem(element: T): TreeItem;
    getChildren(element?: T): Thenable<T[]> | T[];
  }

  export type ProviderResult<T> = T | undefined | null | Thenable<T | undefined | null>;

  export interface WindowState { readonly focused: boolean; }

  export namespace window {
    export const state: WindowState;
    export function onDidChangeWindowState(listener: (state: WindowState) => unknown): Disposable;
    export function showWorkspaceFolderPick(): Thenable<WorkspaceFolder | undefined>;
    export function registerTreeDataProvider<T>(viewId: string, treeDataProvider: TreeDataProvider<T>): Disposable;
    export function createWebviewPanel(
      viewType: string,
      title: string,
      showOptions: ViewColumn,
      options?: WebviewPanelOptions & WebviewOptions
    ): WebviewPanel;
    export function showInformationMessage(message: string): Thenable<string | undefined>;
    export function showWarningMessage(message: string): Thenable<string | undefined>;
    export function showInputBox(options?: InputBoxOptions): Thenable<string | undefined>;
  }

  export namespace workspace {
    export const isTrusted: boolean;
    export const workspaceFolders: readonly WorkspaceFolder[] | undefined;
    export const fs: {
      stat(uri: Uri): Thenable<FileStat>;
      readDirectory(uri: Uri): Thenable<[string, FileType][]>;
      readFile(uri: Uri): Thenable<Uint8Array>;
    };
    export function getConfiguration(section?: string, scope?: Uri | null): WorkspaceConfiguration;
    export function onDidChangeWorkspaceFolders(listener: () => unknown): Disposable;
    export function onDidGrantWorkspaceTrust(listener: () => unknown): Disposable;
    export function onDidChangeConfiguration(listener: (event: ConfigurationChangeEvent) => unknown): Disposable;
    export function createFileSystemWatcher(globPattern: RelativePattern): FileSystemWatcher;
  }

  export namespace commands {
    export function registerCommand(command: string, callback: (...args: unknown[]) => unknown): Disposable;
    export function executeCommand<T = unknown>(command: string, ...rest: unknown[]): Thenable<T>;
  }

  export namespace env {
    export const language: string;
  }
}

declare class TextDecoder {
  constructor(label?: string, options?: { fatal?: boolean; ignoreBOM?: boolean });
  decode(input?: Uint8Array): string;
}

declare function setTimeout(handler: () => void, timeout?: number): number;
declare function clearTimeout(handle?: number): void;
declare const process: {
  env: Record<string, string | undefined>;
  platform: string;
};

declare module 'path' {
  export function dirname(path: string): string;
  export function join(...paths: string[]): string;
}

declare module 'node:path' {
  interface PlatformPath {
    readonly sep: string;
    isAbsolute(path: string): boolean;
    join(...paths: string[]): string;
    normalize(path: string): string;
    parse(path: string): { root: string };
    relative(from: string, to: string): string;
  }
  export const posix: PlatformPath;
  export const win32: PlatformPath;
  export function basename(path: string): string;
  export function dirname(path: string): string;
  export function isAbsolute(path: string): boolean;
  export function join(...paths: string[]): string;
}
declare module 'node:crypto' {
  export function randomBytes(size: number): { toString(encoding: 'hex'): string };
}

declare module 'node:os' {
  export function homedir(): string;
}

declare module 'node:fs' {
  export function lstatSync(path: string): { isFile(): boolean };
  export function readFileSync(path: string): Uint8Array;
  export function readFileSync(path: string, encoding: 'utf8'): string;
  export function realpathSync(path: string): string;
  export function statSync(path: string): { isFile(): boolean };
}

declare module 'node:fs/promises' {
  export function lstat(path: string): Promise<{ isDirectory(): boolean; isFile(): boolean }>;
  export function realpath(path: string): Promise<string>;
  export function readdir(path: string): Promise<string[]>;
  export function stat(path: string, options: { bigint: true }): Promise<{
    ino: bigint; size: bigint; mtimeNs: bigint; ctimeNs: bigint; isFile(): boolean;
  }>;
}
