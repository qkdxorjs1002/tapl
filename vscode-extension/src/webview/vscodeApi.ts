import { translate } from '../i18n';
import { mergePersistedAppState, type PersistedAppState } from './appState';
import { InstalledViewerBridge, installedViewerChannel, type NativeVsCodeApi } from './installedViewerBridge';
import { sameMindmapValue } from './workbench/mindmapCache';
import type {
  BrowserApiCommand,
  DisplayLayout,
  HostMessage,
  HostCapabilities,
  InstalledViewerNavigation,
  RevisionMessage,
  SettingsResult,
  ViewerPreferences,
  WebviewCommand,
  WebviewView
} from './types';

type VsCodeApi = {
  postMessage: (message: WebviewCommand) => void;
  getState: () => unknown;
  setState: (state: unknown) => void;
  setPollingActive?: (active: boolean) => void;
  installedViewer?: boolean;
  subscribe?: (listener: (message: HostMessage) => void) => () => void;
};

type NavigationCommand = Exclude<BrowserApiCommand, { command: 'back' | 'chooseWorkspace' | 'revision' }>;

type PersistedState = {
  view?: WebviewView;
  locale?: 'en' | 'ko';
  layout?: DisplayLayout;
  preferences?: ViewerPreferences;
  capabilities?: HostCapabilities;
  workspace?: string;
  selectedSessionId?: string;
  selectedSourceDb?: string;
};

declare const acquireVsCodeApi: (() => NativeVsCodeApi) | undefined;

const SESSION_STATE_KEY = 'tapl.viewer.state.v1';
const SESSION_HISTORY_KEY = 'tapl.viewer.history.v1';
const HISTORY_LIMIT = 20;
const WORKSPACE_KEY = 'tapl.viewer.workspace.v1';

type ViewerStartupLink = { workspace: string; runId?: string; source_db?: string };

function readViewerStartupLink(location: Location | undefined): ViewerStartupLink | undefined {
  if (!location || !/^https?:$/.test(location.protocol) ||
      !['localhost', '127.0.0.1', '[::1]'].includes(location.hostname) || !location.hash) return;
  const values = new URLSearchParams(location.hash.slice(1));
  const workspace = values.get('workspace');
  const control = /[\x00-\x1f\x7f]/;
  if (!workspace || values.getAll('workspace').length !== 1 || control.test(workspace) ||
      !/^(?:\/(?![\\/])|[a-z]:[\\/](?![\\/]))/i.test(workspace)) return;
  const runId = values.get('run');
  const source = values.get('source_db');
  return runId && runId.length <= 256 && !control.test(runId) && source && /^tapl(?:-[^/\\]+)?\.db$/.test(source) && !control.test(source)
    ? { workspace, runId, source_db: source }
    : { workspace };
}

let api: VsCodeApi | undefined;

export function vscodeApi(): VsCodeApi {
  if (!api) {
    if (typeof acquireVsCodeApi === 'function') {
      const native = acquireVsCodeApi();
      const channel = installedViewerChannel();
      api = channel ? new BrowserApi(native, channel) : native;
    } else api = new BrowserApi();
  }
  return api;
}

class BrowserApi implements VsCodeApi {
  readonly installedViewer: boolean;
  readonly subscribe?: VsCodeApi['subscribe'];
  private readonly bridge?: InstalledViewerBridge;
  private pendingNavigation = false;
  private requestGeneration = 0;
  private workspaceGeneration = 0;
  private startupLink: ViewerStartupLink | undefined;
  private rememberWorkspace: boolean;
  private state: PersistedState;
  private savedNativeState?: PersistedAppState;
  private history: WebviewView[];
  private activeWorkspace: string | undefined;
  private revisionBaseline: string | undefined;
  private revisionWorkspace: string | undefined;
  private pollingActive = false;
  private pollingTimer: number | undefined;
  private backgroundFailureCount = 0;
  private revisionInFlight = false;
  private refreshInFlight = false;
  private refreshDirty = false;
  private trailingRefreshIsManual = false;
  private autoRefreshPending = false;
  private discardPending = false;
  private settingsGeneration = 0;
  private settingsPending = 0;
  private settingsWritePending = false;
  private settingsRevision: { workspace: string; revision: string } | undefined;
  private workspaceSelecting = false;
  private workspaceSelectionId = 0;

  constructor(native?: NativeVsCodeApi, channel?: string) {
    this.installedViewer = !!(native && channel);
    if (native && channel) {
      const bridge = new InstalledViewerBridge(native, channel, (navigation) => this.navigateFromHost(navigation));
      this.bridge = bridge;
      this.subscribe = (listener) => bridge.subscribe(listener);
      this.rememberWorkspace = false;
      this.savedNativeState = mergePersistedAppState(native.getState(), {}, false);
      this.state = { ...this.savedNativeState, layout: undefined };
      this.history = [];
    } else {
      this.startupLink = readViewerStartupLink(window.location);
      this.rememberWorkspace = !this.startupLink;
      this.state = this.startupLink ? {} : readStorage<PersistedState>(sessionStorage, SESSION_STATE_KEY) ?? {};
      const history = this.startupLink ? undefined : readStorage<WebviewView[]>(sessionStorage, SESSION_HISTORY_KEY);
      this.history = Array.isArray(history) ? history.slice(-HISTORY_LIMIT) : [];
    }
  }

  private navigateFromHost({ message, reset }: InstalledViewerNavigation): void {
    if (reset === true) {
      this.requestGeneration += 1;
      this.workspaceGeneration += 1;
      this.history = [];
      this.state = { ...this.state, workspace: undefined, view: undefined, capabilities: undefined,
        selectedSessionId: undefined, selectedSourceDb: undefined };
      this.activeWorkspace = undefined;
      this.settingsRevision = undefined;
      this.pendingNavigation = false;
      this.refreshDirty = false;
      this.autoRefreshPending = false;
      this.resetRevisionBaseline();
      this.resetBackgroundBackoff();
      this.bridge?.reset();
    }
    this.postMessage(message);
  }

  private readonly onVisibilityChange = (): void => {
    if (document.visibilityState === 'visible') {
      this.scheduleRevisionCheck(0);
    } else {
      this.clearRevisionTimer();
    }
  };

  private readonly onHashChange = (): void => {
    const link = readViewerStartupLink(window.location);
    if (!link) return;
    this.startupLink = link;
    this.rememberWorkspace = false;
    this.state.selectedSessionId = undefined;
    this.state.selectedSourceDb = undefined;
    this.history = [];
    this.persistHistory();
    this.postMessage({ command: 'ready' });
  };

  postMessage(message: WebviewCommand): void {
    if (this.bridge) {
      if (message.command === 'saveTourHistory' || message.command === 'chooseWorkspace') {
        this.bridge.native.postMessage(message);
        return;
      }
      if (message.command === 'browseWorkspace' || message.command === 'selectWorkspace') return;
    }
    if (message.command === 'saveTourHistory') return;
    if (message.command === 'browseWorkspace') { void this.browseWorkspace(message); return; }
    if (message.command === 'getSettings' || message.command === 'saveSettings' || message.command === 'resetSettings') {
      void this.settingsRequest(message); return;
    }
    if (message.command === 'selectWorkspace') { void this.selectWorkspace(message.workspace); return; }
    if (message.command === 'discardRun') {
      const workspace = this.currentWorkspace();
      if (this.discardPending || this.state.capabilities?.discardRun !== true || message.confirmed !== true
        || typeof message.runId !== 'string' || !message.runId.trim()
        || typeof message.confirmationRunId !== 'string' || message.confirmationRunId !== message.runId
        || typeof message.targetSessionId !== 'string' || message.targetSessionId.length > 256
        || message.targetSessionId !== message.targetSessionId.trim() || /[\x00-\x1f\x7f]/.test(message.targetSessionId)
        || !workspace || message.workspace !== workspace) {
        this.discardError(message.runId, 'RUN discard requires the complete matching RUN ID, explicit confirmation, and the current workspace.');
        return;
      }
    }
    if (message.command !== 'refresh') {
      this.pendingNavigation = false;
      this.requestGeneration += 1;
    }
    if (message.command === 'chooseWorkspace') {
      this.state.selectedSessionId = undefined;
      this.state.selectedSourceDb = undefined;
      this.workspaceGeneration += 1;
      this.autoRefreshPending = false;
      this.refreshDirty = false;
    }
    if (message.command === 'selectRun') {
      this.state.selectedSessionId = message.sessionId;
      this.state.selectedSourceDb = message.source_db;
    }
    if (message.command === 'back') {
      this.goBack();
      return;
    }
    if (message.command === 'chooseWorkspace') {
      this.showWorkspaceChooser();
      return;
    }
    if (message.command === 'refresh') {
      this.requestRefresh(false);
      return;
    }
    if (message.command === 'discardRun') this.discardPending = true;
    this.navigate(message);
  }

  /** Settings travel independently from page navigation and never replace the route snapshot. */
  private async settingsRequest(message: Extract<WebviewCommand, { command: 'getSettings' | 'saveSettings' | 'resetSettings' }>): Promise<void> {
    const workspace = this.currentWorkspace();
    const action = message.command === 'getSettings' ? 'get' : message.command === 'saveSettings' ? 'save' : 'reset';
    const error = (text: string, code: string) => this.publish({ type: 'settings:result', requestId: message.requestId,
      workspace, action, ok: false, message: text, code });
    if (typeof message.requestId !== 'string' || !message.requestId || message.requestId.length > 128
      || !workspace || (message.workspace !== undefined && message.workspace !== workspace)) {
      error('Settings require the current workspace.', 'workspace_mismatch'); return;
    }
    if (this.workspaceSelecting || this.settingsWritePending) {
      error('A settings write or workspace selection is already in progress.', 'busy'); return;
    }
    if (action !== 'get' && (message.workspace !== workspace || !('revision' in message)
      || typeof message.revision !== 'string' || !message.revision
      || this.settingsRevision?.workspace !== workspace || this.settingsRevision.revision !== message.revision
      || (message.command === 'resetSettings' && message.confirmed !== true)
      || (message.command === 'saveSettings' && (!isRecord(message.values) || Array.isArray(message.values))))) {
      error('Reload settings before saving; reset also requires explicit confirmation.', 'invalid_request'); return;
    }
    const generation = ++this.settingsGeneration;
    const workspaceGeneration = this.workspaceGeneration;
    const current = () => generation === this.settingsGeneration && workspaceGeneration === this.workspaceGeneration
      && workspace === this.currentWorkspace();
    this.settingsPending += 1;
    this.settingsWritePending = action !== 'get';
    this.clearRevisionTimer();
    try {
      const response = await this.request({ ...message, workspace, locale: navigator.language });
      const payload = await response.json() as SettingsResult;
      if (!current()) return;
      if (payload.type !== 'settings:result' || payload.requestId !== message.requestId || payload.workspace !== workspace) {
        error('This Viewer server does not support settings. Update TAPL and restart the Viewer.', 'unsupported'); return;
      }
      if (payload.ok && (!response.ok || !isRecord(payload.settings) || typeof payload.settings.revision !== 'string'
        || !Array.isArray(payload.settings.fields) || !isRecord(payload.settings.values) || !isRecord(payload.settings.defaults))) {
        error('Settings response was invalid.', 'invalid_response'); return;
      }
      if (payload.ok && payload.settings) {
        this.settingsRevision = { workspace, revision: payload.settings.revision };
        this.rememberPreferences(payload);
      }
      this.publish({ ...payload, action });
    } catch (failure) {
      if (current()) error(failure instanceof Error ? failure.message : 'Settings request failed.', 'request_failed');
    } finally {
      this.settingsPending -= 1;
      if (action !== 'get') this.settingsWritePending = false;
      this.scheduleRevisionCheck();
    }
  }

  /** Directory reads never navigate, persist a workspace, or interrupt RUN polling. */
  private async browseWorkspace(message: Extract<WebviewCommand, { command: 'browseWorkspace' }>): Promise<void> {
    try {
      const response = await this.request(message);
      const payload = await response.json() as HostMessage;
      if (!response.ok || payload.type !== 'workspace:directory' || payload.requestId !== message.requestId)
        throw new Error(`Directory request failed (${response.status}).`);
      this.publish(payload);
    } catch (error) {
      this.publish({ type: 'workspace:directory', requestId: message.requestId, ok: false,
        message: error instanceof Error ? error.message : 'Directory request failed.' });
    }
  }

  /** Validate a candidate without replacing the page or changing its selected owner. */
  private async selectWorkspace(candidate: string): Promise<void> {
    const selection = ++this.workspaceSelectionId;
    const generation = this.requestGeneration, workspaceGeneration = this.workspaceGeneration;
    const current = this.activeWorkspace ?? this.state.workspace;
    this.workspaceSelecting = true;
    this.clearRevisionTimer();
    const currentSelection = () => selection === this.workspaceSelectionId && generation === this.requestGeneration
      && workspaceGeneration === this.workspaceGeneration && current === (this.activeWorkspace ?? this.state.workspace);
    const settleSuperseded = () => {
      if (selection === this.workspaceSelectionId) this.publish({ type: 'workspace:result', ok: false,
        message: translate(this.state.locale ?? resolveBrowserLocale(), 'wbWorkspaceSelectionChanged') });
    };
    try {
      const response = await this.request({ command: 'selectWorkspace', workspace: candidate.trim(), locale: navigator.language });
      const payload = await response.json() as HostMessage;
      if (!currentSelection()) { settleSuperseded(); return; }
      if (!response.ok || payload.type === 'error'
        || ((payload.type === 'hydrate' || payload.type === 'view:update') && (payload.view.type === 'workspace' || payload.view.type === 'error'))) {
        const message = payload.type === 'error' ? payload.message
          : ((payload.type === 'hydrate' || payload.type === 'view:update') && (payload.view.type === 'workspace' || payload.view.type === 'error')) ? payload.view.message : undefined;
        throw new Error(message || `Viewer request failed (${response.status ?? 'invalid response'}).`);
      }
      if ((payload.type !== 'hydrate' && payload.type !== 'view:update') || payload.view.type !== 'overview' || !payload.workspace) {
        throw new Error('Workspace response was invalid.');
      }
      this.rememberPreferences(payload);
      if (!this.rememberWorkspace) {
        this.rememberWorkspace = true;
        this.startupLink = undefined;
        window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
      }
      if (payload.workspace === current && this.state.view?.type !== 'workspace') {
        this.setActiveWorkspace(payload.workspace);
        this.publish({ type: 'workspace:result', ok: true, workspace: payload.workspace });
        return;
      }
      this.requestGeneration += 1;
      this.workspaceGeneration += 1;
      this.autoRefreshPending = false; this.refreshDirty = false; this.pendingNavigation = false;
      this.state.selectedSessionId = undefined; this.state.selectedSourceDb = undefined;
      this.history = []; this.persistHistory();
      this.setActiveWorkspace(payload.workspace);
      this.publish(payload);
      this.publish({ type: 'workspace:result', ok: true, workspace: payload.workspace });
    } catch (error) {
      if (currentSelection()) this.publish({ type: 'workspace:result', ok: false, message: error instanceof Error ? error.message : 'Workspace selection failed.' });
      else settleSuperseded();
    } finally {
      if (selection === this.workspaceSelectionId) { this.workspaceSelecting = false; this.scheduleRevisionCheck(); }
    }
  }

  private navigate(message: NavigationCommand, view?: WebviewView): void {
    const generation = this.requestGeneration;
    this.pendingNavigation = true;
    this.clearRevisionTimer();
    void this.send(message, { view }).finally(() => {
      if (message.command === 'discardRun') this.discardPending = false;
      if (generation === this.requestGeneration) {
        this.pendingNavigation = false;
        this.scheduleRevisionCheck();
      }
    });
  }

  getState(): unknown {
    return this.state;
  }

  setState(state: unknown): void {
    const next = isRecord(state) ? state as PersistedState : {};
    const status = next.view?.type === 'overview' || next.view?.type === 'debug' ? next.view.status : undefined;
    this.state = { ...this.state, ...next, selectedSessionId: status?.session_id ?? this.state.selectedSessionId, selectedSourceDb: status?.source_db ?? this.state.selectedSourceDb };
    if (this.bridge) {
      const nativeState = mergePersistedAppState(this.state, {}, false);
      if (!sameMindmapValue(this.savedNativeState, nativeState)) {
        this.savedNativeState = nativeState;
        this.bridge.native.setState(nativeState);
      }
    } else writeStorage(sessionStorage, SESSION_STATE_KEY, this.state);
    this.scheduleRevisionCheck();
  }

  setPollingActive(active: boolean): void {
    if (this.pollingActive === active) {
      return;
    }
    this.pollingActive = active;
    if (active) {
      document.addEventListener('visibilitychange', this.onVisibilityChange);
      if (!this.bridge) window.addEventListener('hashchange', this.onHashChange);
      this.scheduleRevisionCheck();
      return;
    }
    document.removeEventListener('visibilitychange', this.onVisibilityChange);
    if (!this.bridge) window.removeEventListener('hashchange', this.onHashChange);
    this.clearRevisionTimer();
  }

  private request(message: BrowserApiCommand & { locale?: string }): Promise<Pick<Response, 'ok' | 'status' | 'json'>> {
    if (this.bridge) return this.bridge.request(message);
    return fetch('/api/message', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(message)
    });
  }

  private recentWorkspace(): string {
    return this.bridge ? '' : readStorage<string>(localStorage, WORKSPACE_KEY) ?? '';
  }

  private currentWorkspace(): string {
    return this.activeWorkspace ?? (this.bridge ? '' : this.state.workspace ?? this.recentWorkspace());
  }

  private publish(message: HostMessage): void {
    if (!this.bridge) {
      window.dispatchEvent(new MessageEvent('message', { data: message }));
      return;
    }
    if ((message.type === 'hydrate' || message.type === 'view:update') && message.view.type === 'workspace') {
      // The native error page routes folder selection through VS Code's workspace picker.
      message = { ...message, workspace: '', view: { type: 'error', message: message.view.message ?? '' } };
    } else if (message.type === 'error' && !message.discardResult && !this.activeWorkspace) {
      message = { ...message, type: 'view:update', workspace: '', view: { type: 'error', message: message.message } };
    }
    this.bridge.publish(message);
  }

  private async send(
    message: NavigationCommand,
    options: { background?: boolean; view?: WebviewView } = {}
  ): Promise<boolean> {
    const selectionEpoch = this.workspaceSelectionId;
    const previous = options.view ?? this.state.view;
    const generation = this.requestGeneration;
    const workspaceGeneration = this.workspaceGeneration;
    const activeWorkspace = this.activeWorkspace;
    const recentWorkspace = this.recentWorkspace();
    const link = message.command === 'ready' ? this.startupLink : undefined;
    const requestWorkspace = message.command === 'discardRun'
      ? message.workspace
      : message.command === 'ready'
      ? link?.workspace ?? (this.rememberWorkspace ? '' : this.activeWorkspace ?? '')
      : message.command === 'selectWorkspace'
        ? message.workspace.trim()
        : this.activeWorkspace ?? recentWorkspace;
    const request = {
      ...(this.state.selectedSourceDb && message.command !== 'openRun' && message.command !== 'records'
        && message.command !== 'selectRun' && message.command !== 'discardRun'
        ? { source_db: this.state.selectedSourceDb } : {}),
      ...(this.state.selectedSessionId !== undefined ? { sessionId: this.state.selectedSessionId } : {}),
      ...message,
      ...(link?.runId ? { runId: link.runId, source_db: link.source_db } : {}),
      workspace: requestWorkspace,
      locale: navigator.language,
      ...refreshContext(message, previous)
    };

    try {
      const response = await this.request(request);
      const payload = await response.json() as HostMessage;
      if (options.background && selectionEpoch !== this.workspaceSelectionId) return true;
      if (generation !== this.requestGeneration || workspaceGeneration !== this.workspaceGeneration || activeWorkspace !== this.activeWorkspace) {
        // Resolve an outstanding confirmation without letting its old overview
        // replace a more recent selection. Workspace switches dismiss the dialog.
        if (message.command === 'discardRun' && workspaceGeneration === this.workspaceGeneration && activeWorkspace === this.activeWorkspace) {
          const discardResult = 'discardResult' in payload && payload.discardResult
            ? payload.discardResult
            : { runId: message.runId, ok: false, message: 'RUN discard response was unavailable.' };
          this.publish({ type: 'error', message: discardResult.message ?? '',
            locale: this.state.locale ?? resolveBrowserLocale(), layout: this.state.layout ?? 'auto', discardResult });
          this.autoRefreshPending = true;
        }
        return true; // A newer navigation or workspace selection owns the screen.
      }
      if (!response.ok) {
        throw new Error(payload.type === 'error' && typeof payload.message === 'string'
          ? payload.message
          : `Viewer request failed (${response.status}).`);
      }
      if (message.command === 'discardRun' && !('discardResult' in payload && payload.discardResult)) {
        throw new Error('RUN discard response was invalid.');
      }
      if (
        options.background
        && (payload.type === 'error' || ((payload.type === 'hydrate' || payload.type === 'view:update') && payload.view.type === 'error'))
      ) {
        return false;
      }
      if (payload.type === 'hydrate' || payload.type === 'view:update') this.rememberPreferences(payload);
      if (link) this.startupLink = undefined;
      if ((payload.type === 'hydrate' || payload.type === 'view:update') && 'workspace' in payload) {
        if ((this.activeWorkspace ?? this.state.workspace) !== payload.workspace) {
          this.history = [];
          this.persistHistory();
        }
        this.setActiveWorkspace(payload.workspace);
      }
      if (
        message.command === 'ready' && !link && this.rememberWorkspace
        && (payload.type === 'hydrate' || payload.type === 'view:update')
        && payload.view.type === 'workspace'
        && recentWorkspace
      ) {
        await this.send({ command: 'selectWorkspace', workspace: recentWorkspace });
        return true;
      }
      if (!this.bridge && !link && (message.command === 'ready' || message.command === 'selectWorkspace')
        && (isMemoryView(previous) || isExactView(previous) || overviewRunId(previous))
        && (payload.type === 'hydrate' || payload.type === 'view:update')
        && (!isMemoryView(previous) || payload.capabilities?.associativeMemory === true)
        && payload.workspace === recentWorkspace
        && payload.workspace === this.state.workspace
        && payload.view.type !== 'workspace') {
        return this.send({ command: 'refresh' }, { view: previous });
      }
      if (shouldPushHistory(message, previous, payload)) {
        this.pushHistory(previous as WebviewView);
      }
      this.publish(payload);
      return true;
    } catch (error) {
      if (workspaceGeneration !== this.workspaceGeneration || activeWorkspace !== this.activeWorkspace
        || (generation !== this.requestGeneration && message.command !== 'discardRun')) {
        return true;
      }
      if (!options.background) {
        if (message.command === 'discardRun') {
          this.discardError(message.runId, error instanceof Error ? error.message : 'The local viewer request failed.');
          return false;
        }
        this.publish({
          type: 'error',
          message: error instanceof Error ? error.message : 'The local viewer request failed.',
          locale: this.state.locale ?? resolveBrowserLocale(),
          layout: this.state.layout ?? 'auto'
        });
      }
      return false;
    }
  }

  private discardError(runId: string, message: string): void {
    this.publish({ type: 'error', message, locale: this.state.locale ?? resolveBrowserLocale(),
      layout: this.state.layout ?? 'auto', discardResult: { runId, ok: false, message } });
  }

  private requestRefresh(background: boolean): void {
    if (this.settingsPending || this.workspaceSelecting || this.pendingNavigation || this.state.view?.type === 'workspace') {
      return;
    }
    if (this.refreshInFlight) {
      this.refreshDirty = true;
      this.trailingRefreshIsManual ||= !background;
      return;
    }
    this.refreshInFlight = true;
    void this.runRefresh(background);
  }

  private async runRefresh(initiallyBackground: boolean): Promise<void> {
    let background = initiallyBackground;
    try {
      do {
        this.refreshDirty = false;
        this.trailingRefreshIsManual = false;
        this.autoRefreshPending = false;
        const succeeded = await this.send({ command: 'refresh' }, { background });
        if (succeeded) {
          this.resetBackgroundBackoff();
        } else if (background) {
          if (this.refreshDirty && this.trailingRefreshIsManual) {
            background = false;
            continue;
          }
          this.autoRefreshPending = true;
          this.recordBackgroundFailure();
          break;
        }
        if (!this.refreshDirty) {
          break;
        }
        background = !this.trailingRefreshIsManual;
      } while (true);
    } finally {
      this.refreshInFlight = false;
      this.scheduleRevisionCheck();
    }
  }

  private scheduleRevisionCheck(delay = this.pollDelay()): void {
    if (!this.shouldPoll() || this.revisionInFlight) {
      this.clearRevisionTimer();
      return;
    }
    this.clearRevisionTimer();
    this.pollingTimer = window.setTimeout(() => {
      this.pollingTimer = undefined;
      void this.checkRevision();
    }, delay);
  }

  private async checkRevision(): Promise<void> {
    if (!this.shouldPoll() || this.revisionInFlight) {
      return;
    }
    this.revisionInFlight = true;
    const selectionEpoch = this.workspaceSelectionId;
    const generation = this.requestGeneration;
    const workspaceGeneration = this.workspaceGeneration;
    const request = this.revisionRequest();
    try {
      const response = await this.request(request);
      const payload: unknown = await response.json();
      if (this.workspaceSelecting || selectionEpoch !== this.workspaceSelectionId) return;
      if (generation !== this.requestGeneration || workspaceGeneration !== this.workspaceGeneration || request.workspace !== this.revisionRequest().workspace) {
        return;
      }
      if (!response.ok) {
        throw new Error(`Viewer revision request failed (${response.status}).`);
      }
      if (!isRevisionMessage(payload)) {
        throw new Error('Viewer revision response was invalid.');
      }
      if (payload.workspaceValid) {
        this.handleRevision(payload);
      } else {
        this.handleInvalidWorkspace(payload);
      }
      this.resetBackgroundBackoff();
    } catch {
      // Polling is opportunistic: leave the current screen intact and retry later.
      if (workspaceGeneration === this.workspaceGeneration) this.recordBackgroundFailure();
    } finally {
      this.revisionInFlight = false;
      this.scheduleRevisionCheck();
    }
  }

  private revisionRequest(): Extract<BrowserApiCommand, { command: 'revision' }> {
    return {
      command: 'revision',
      workspace: this.activeWorkspace ?? this.recentWorkspace()
    };
  }

  private handleRevision(message: RevisionMessage): void {
    if (this.revisionWorkspace !== message.workspace) {
      this.revisionWorkspace = message.workspace;
      this.revisionBaseline = undefined;
    }
    if (this.revisionBaseline === undefined) {
      this.revisionBaseline = message.revision;
      this.autoRefreshPending = true;
    } else if (this.revisionBaseline !== message.revision) {
      this.revisionBaseline = message.revision;
      this.autoRefreshPending = true;
    }
    if (this.autoRefreshPending) {
      this.requestRefresh(true);
    }
  }

  private handleInvalidWorkspace(message: RevisionMessage): void {
    this.requestGeneration += 1;
    this.workspaceGeneration += 1;
    this.history = [];
    this.persistHistory();
    this.activeWorkspace = undefined;
    this.resetRevisionBaseline();
    this.autoRefreshPending = false;
    this.publish({
      type: 'view:update',
      view: {
        type: 'workspace',
        workspace: message.workspace,
        message: message.message
      },
      locale: this.state.locale ?? resolveBrowserLocale(),
      layout: this.state.layout ?? 'auto',
      capabilities: this.state.capabilities,
      workspace: this.activeWorkspace
    });
  }

  private shouldPoll(): boolean {
    return this.pollingActive
      && !this.workspaceSelecting
      && !this.settingsPending
      && !this.pendingNavigation
      && (!this.bridge || !!this.activeWorkspace)
      && document.visibilityState === 'visible'
      && !!this.state.view
      && this.state.view.type !== 'workspace';
  }

  private pollDelay(): number {
    return Math.min(1_000 * (2 ** this.backgroundFailureCount), 30_000);
  }

  private recordBackgroundFailure(): void {
    this.backgroundFailureCount = Math.min(this.backgroundFailureCount + 1, 5);
  }

  private resetBackgroundBackoff(): void {
    this.backgroundFailureCount = 0;
  }

  private clearRevisionTimer(): void {
    if (this.pollingTimer !== undefined) {
      window.clearTimeout(this.pollingTimer);
      this.pollingTimer = undefined;
    }
  }

  private resetRevisionBaseline(): void {
    this.revisionBaseline = undefined;
    this.revisionWorkspace = undefined;
  }

  private setActiveWorkspace(workspace: string | undefined): void {
    const nextWorkspace = workspace ?? '';
    if ((this.activeWorkspace ?? this.state.workspace ?? '') !== nextWorkspace) this.settingsRevision = undefined;
    if (this.activeWorkspace !== nextWorkspace) {
      this.activeWorkspace = nextWorkspace;
      this.resetRevisionBaseline();
    }
    if (nextWorkspace && this.rememberWorkspace) {
      writeStorage(localStorage, WORKSPACE_KEY, nextWorkspace);
    }
  }

  private goBack(): void {
    const previous = this.history.pop();
    this.persistHistory();
    if (!previous) {
      this.navigate({ command: 'ready' });
      return;
    }
    if (isMemoryView(previous) || isExactView(previous)) {
      this.navigate({ command: 'refresh' }, previous);
      return;
    }
    this.publish({
      type: 'view:update',
      view: previous,
      locale: this.state.locale ?? resolveBrowserLocale(),
      layout: this.state.layout ?? 'auto',
      capabilities: this.state.capabilities,
      workspace: this.activeWorkspace
    });
  }

  private showWorkspaceChooser(): void {
    this.resetRevisionBaseline();
    if (this.state.view && this.state.view.type !== 'workspace') {
      this.pushHistory(this.state.view);
    }
    this.publish({
      type: 'view:update',
      view: {
        type: 'workspace',
        workspace: this.activeWorkspace || readStorage<string>(localStorage, WORKSPACE_KEY) || '',
        message: ''
      },
      locale: this.state.locale ?? resolveBrowserLocale(),
      layout: this.state.layout ?? 'auto',
      capabilities: this.state.capabilities,
      workspace: this.activeWorkspace
    });
  }

  /** Store presentation metadata without replacing the current route or its unsaved settings draft. */
  private rememberPreferences(message: Extract<HostMessage, { type: 'hydrate' | 'view:update' | 'settings:result' }>): void {
    if (message.locale === 'en' || message.locale === 'ko') this.state.locale = message.locale;
    if (message.layout) this.state.layout = message.layout;
    if (message.preferences) this.state.preferences = message.preferences;
    if (!this.bridge) writeStorage(sessionStorage, SESSION_STATE_KEY, this.state);
  }

  private pushHistory(view: WebviewView): void {
    if (this.history.length >= HISTORY_LIMIT) this.history.shift();
    this.history.push(view);
    this.persistHistory();
  }

  private persistHistory(): void {
    if (!this.bridge) writeStorage(sessionStorage, SESSION_HISTORY_KEY, this.history);
  }
}

function refreshContext(
  message: NavigationCommand,
  view: WebviewView | undefined
): Record<string, unknown> {
  if (message.command !== 'refresh' || !view) {
    return {};
  }
  if (view.type === 'run') {
    return { viewType: view.type, runId: view.snapshot.run.id, source_db: view.snapshot.run.source_db };
  }
  if (view.type === 'overview' || view.type === 'debug') {
    const runId = overviewRunId(view);
    return { viewType: view.type, runId, source_db: runId ? view.status.active_run?.source_db ?? view.status.source_db : undefined };
  }
  if (view.type === 'records') {
    return { viewType: view.type, query: view.query, scope: view.scope, runId: view.runId,
      source_db: view.source_db, offset: view.offset, limit: view.limit };
  }
  if (view.type === 'memories') {
    return { viewType: view.type, query: view.query, offset: view.offset };
  }
  if (view.type === 'memory' || view.type === 'memorySource') {
    return { viewType: view.type, memoryId: view.memoryId, source_db: view.source_db };
  }
  if (view.type === 'archive' || view.type === 'archiveEvents') {
    return { viewType: view.type, archiveId: view.archive.id, source_db: view.archive.source_db };
  }
  if (view.type === 'search') {
    return { viewType: view.type, query: view.search.query };
  }
  if (view.type === 'searchItem') {
    return { viewType: view.type, itemId: view.result.id, source_db: view.result.source_db };
  }
  return { viewType: view.type };
}

function isMemoryView(view: WebviewView | undefined): boolean {
  return view?.type === 'memories' || view?.type === 'memory' || view?.type === 'memorySource';
}

function overviewRunId(view: WebviewView | undefined): string | undefined {
  return view?.type === 'overview' || view?.type === 'debug' ? view.status.active_run?.id : undefined;
}

function isExactView(view: WebviewView | undefined): boolean {
  return view?.type === 'run' || view?.type === 'records' || view?.type === 'searchItem'
    || view?.type === 'archive' || view?.type === 'archiveEvents';
}

function shouldPushHistory(
  command: NavigationCommand,
  previous: WebviewView | undefined,
  response: HostMessage
): boolean {
  if (!previous || command.command === 'ready' || command.command === 'refresh' || command.command === 'selectWorkspace' || command.command === 'discardRun') {
    return false;
  }
  return (response.type === 'hydrate' || response.type === 'view:update')
    && response.view.type !== 'error'
    && response.view.type !== 'workspace';
}

function resolveBrowserLocale(): 'en' | 'ko' {
  return navigator.language.toLowerCase().startsWith('ko') ? 'ko' : 'en';
}

function readStorage<T>(storage: Storage, key: string): T | undefined {
  try {
    const value = storage.getItem(key);
    return value ? JSON.parse(value) as T : undefined;
  } catch {
    return undefined;
  }
}

function writeStorage(storage: Storage, key: string, value: unknown): void {
  try {
    storage.setItem(key, JSON.stringify(value));
  } catch {
    // Private browsing or storage policy can disable persistence; the viewer still works.
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function isRevisionMessage(value: unknown): value is RevisionMessage {
  return isRecord(value)
    && value.type === 'revision'
    && typeof value.revision === 'string'
    && typeof value.workspace === 'string'
    && typeof value.workspaceValid === 'boolean'
    && typeof value.message === 'string';
}
