import { useEffect, useRef, useState, type ReactNode } from 'react';
import { settingsFieldText, settingsOptionText, type TranslationKey } from '../../i18n';
import { useI18n } from '../i18n';
import type { SettingsDocument, SettingsField, SettingsResult, WebviewCommand } from '../types';
import { PageHeading } from './components';
import { Icon } from './Icon';
import { behaviorProfileText, selectionActionsText, viewerFieldText } from './behaviorProfiles';
import { useDialogMotion } from './workbenchMotion';
import './settings.css';

type Values = Record<string, unknown>;
type UpgradeDocument = SettingsDocument & { supports_inherit?: boolean; upgrade?: { id: string } };
const profilesKey = 'behavior.profiles';
const excludeKey = 'behavior.exclude';
const profileList = (value: unknown): string[] => Array.isArray(value) ? value : [];

function settingsEdits(doc: UpgradeDocument, draft: Values, inherit: string[], follow: boolean): Values {
  const edits = changedSettings(doc, draft);
  if (!doc.supports_inherit) return edits;
  const reset = new Set(inherit);
  if (!reset.has(profilesKey) && (profilesKey in edits || follow === doc.overrides.includes(profilesKey))) {
    const selected = profileList(draft[profilesKey]);
    if (follow) {
      delete edits[profilesKey];
      // An older exclusion can still matter if a later release restores that default.
      const defaults = profileList(doc.defaults[profilesKey]);
      const previous = profileList(doc.values[excludeKey]);
      const allowed = doc.fields.find(field => field.key === profilesKey)?.allowed ?? defaults;
      const excluded = allowed.filter(id => !selected.includes(id) && (defaults.includes(id) || previous.includes(id)));
      if (excluded.length) edits[excludeKey] = excluded;
      else if (doc.overrides.includes(profilesKey) || doc.overrides.includes(excludeKey)) reset.add(profilesKey);
    } else {
      edits[profilesKey] = selected;
    }
  }
  for (const key of reset) delete edits[key];
  if (reset.size) edits.$inherit = Array.from(reset);
  return edits;
}

type Candidate = { model: string; reasoning_effort?: string };
type Profile = { name: string; description?: string; characteristics: string; delegation_bias: string; candidates: Candidate[] };
function validEfforts(name: string, efforts: string[], claude: boolean): boolean {
  return Array.isArray(efforts) && (claude || efforts.length > 0) && (!claude || name !== 'inherit' || !efforts.length) &&
    efforts.every(effort => typeof effort === 'string' && effort.trim()) && new Set(efforts.map(effort => effort.trim())).size === efforts.length;
}
function validCandidates(candidates: Candidate[], claude: boolean): boolean {
  return Array.isArray(candidates) && candidates.every(candidate => typeof candidate.model === 'string' && candidate.model.trim() &&
    (claude ? candidate.reasoning_effort == null || typeof candidate.reasoning_effort === 'string' : typeof candidate.reasoning_effort === 'string' && candidate.reasoning_effort.trim())) &&
    new Set(candidates.map(candidate => JSON.stringify([candidate.model.trim(), candidate.reasoning_effort?.trim() ?? '']))).size === candidates.length;
}
const same = (left: unknown, right: unknown): boolean => JSON.stringify(left) === JSON.stringify(right);
export function changedSettings(document: SettingsDocument, draft: Values): Values {
  return Object.fromEntries(document.fields.filter((field) => !same(draft[field.key], document.values[field.key])).map((field) => [field.key, draft[field.key]]));
}
/** Input checks help typing; the server validates the complete prospective configuration. */
export function settingsValueError(field: SettingsField, value: unknown): TranslationKey | undefined {
  if (field.type === 'boolean') return typeof value === 'boolean' ? undefined : 'settingsInvalidValue';
  if (field.type === 'integer' || field.type === 'number') {
    return typeof value !== 'number' || !Number.isFinite(value) || (field.type === 'integer' && !Number.isInteger(value)) ||
      (field.min != null && value < field.min) || (field.max != null && value > field.max) ? 'settingsInvalidNumber' : undefined;
  }
  if (field.type === 'select') return typeof value === 'string' && field.allowed?.includes(value) ? undefined : 'settingsInvalidValue';
  if (field.type === 'multi-select') return Array.isArray(value) && value.every((entry) => typeof entry === 'string' && field.allowed?.includes(entry)) && new Set(value).size === value.length ? undefined : 'settingsInvalidValue';
  if (field.type === 'string') return typeof value === 'string' ? undefined : 'settingsInvalidValue';
  if (field.type === 'string-list') return Array.isArray(value) && value.every((entry) => typeof entry === 'string' && entry.trim()) && new Set(value).size === value.length ? undefined : 'settingsInvalidList';
  const claude = field.key.startsWith('clients.claude-code.');
  if (field.type === 'models') {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return 'settingsInvalidModels';
    return Object.entries(value).every(([name, efforts]) => name.trim() && name === name.trim() && validEfforts(name, efforts, claude)) ? undefined : 'settingsInvalidModels';
  }
  if (field.type === 'profiles') {
    if (!Array.isArray(value)) return 'settingsInvalidProfiles';
    const names = value.map((entry) => typeof entry?.name === 'string' ? entry.name.trim() : '');
    if (new Set(names).size !== names.length || names.some((name) => !name)) return 'settingsInvalidProfiles';
    return value.every((profile) => typeof profile.characteristics === 'string' && (profile.description == null || typeof profile.description === 'string') && ['inherit', 'prefer', 'neutral', 'avoid'].includes(profile.delegation_bias) &&
      validCandidates(profile.candidates, claude)) ? undefined : 'settingsInvalidProfiles';
  }
  return 'settingsInvalidValue';
}
let requestSequence = 0;
export interface SettingsViewProps {
  active: boolean;
  workspace?: string;
  result?: SettingsResult;
  send: (command: WebviewCommand) => void;
  back?: () => void;
}
export function SettingsView(props: SettingsViewProps): JSX.Element {
  const { t, locale } = useI18n();
  const [document, setDocument] = useState<UpgradeDocument>();
  const [inherit, setInherit] = useState<string[]>([]);
  const [follow, setFollow] = useState(true);
  const [draft, setDraft] = useState<Values>({});
  const defaults = profileList(document?.defaults[profilesKey]);
  const selected = profileList(draft[profilesKey]);
  const optional = document?.fields.find(field => field.key === profilesKey)?.allowed?.filter(id => !defaults.includes(id)) ?? [];
  const optionalNames = optional.map(id => behaviorProfileText(locale, id)?.label ?? id).join(', ');
  const usesOptional = optional.some(id => selected.includes(id));
  const [editorErrors, setEditorErrors] = useState<Record<string, boolean>>({});
  const [pending, setPending] = useState<'get' | 'save' | 'reset'>();
  const [error, setError] = useState<{ key?: TranslationKey; message?: string; stale?: boolean }>();
  const [notice, setNotice] = useState<TranslationKey>();
  const [confirmation, setConfirmation] = useState<'reset' | 'reload'>();
  const [fieldGenerations, setFieldGenerations] = useState<Record<string, number>>({});
  const request = useRef<{ id: string; workspace?: string; action: 'get' | 'save' | 'reset' }>();
  const loadedWorkspace = useRef<string>();
  const responseWorkspace = useRef<string>();
  const sendRef = useRef(props.send);
  sendRef.current = props.send;
  const changes = document ? settingsEdits(document, draft, inherit, follow) : {};
  const dirty = Object.keys(changes).length > 0 || Object.values(editorErrors).some(Boolean);
  const errors = document ? Object.fromEntries(document.fields.map((field) => [field.key, editorErrors[field.key] ? 'settingsInvalidModels' : settingsValueError(field, draft[field.key])])) as Record<string, TranslationKey | undefined> : {};
  const invalid = Object.values(errors).some(Boolean);
  const issue = (action: 'get' | 'save' | 'reset', values = changes) => {
    if (request.current) return;
    const workspace = props.workspace ?? responseWorkspace.current;
    if (action !== 'get' && (!workspace || !document)) return;
    const id = `settings-${Date.now()}-${++requestSequence}`;
    request.current = { id, workspace, action };
    setPending(action); setError(undefined); setNotice(undefined);
    if (action === 'get') sendRef.current({ command: 'getSettings', requestId: id, workspace });
    else if (action === 'save') sendRef.current({ command: 'saveSettings', requestId: id, workspace: workspace!, revision: document!.revision, values });
    else sendRef.current({ command: 'resetSettings', requestId: id, workspace: workspace!, revision: document!.revision, confirmed: true });
  };
  useEffect(() => {
    request.current = undefined;
    loadedWorkspace.current = undefined;
    responseWorkspace.current = undefined;
    setDocument(undefined); setDraft({}); setEditorErrors({}); setPending(undefined); setError(undefined); setNotice(undefined); setConfirmation(undefined);
  }, [props.workspace]);
  useEffect(() => {
    const key = props.workspace ?? '';
    if (props.active && loadedWorkspace.current !== key) {
      loadedWorkspace.current = key;
      issue('get');
    }
  }, [props.active, props.workspace]);
  useEffect(() => {
    const result = props.result, current = request.current;
    if (!result || !current || result.requestId !== current.id || (current.workspace && result.workspace !== current.workspace)) return;
    request.current = undefined; setPending(undefined);
    if (result.ok && result.settings) {
      responseWorkspace.current = result.workspace;
      const settings = result.settings;
      setInherit([]);
      setFollow(!settings.overrides.includes(profilesKey));
      setDocument(settings); setDraft(settings.values); setEditorErrors({});
      // Preserve nested disclosure state on save unless the server replaced the draft.
      setFieldGenerations(previous => {
        const next = { ...previous };
        for (const { key } of settings.fields) {
          if (current.action !== 'save' || !same(draft[key], settings.values[key])) next[key] = (next[key] ?? 0) + 1;
        }
        return next;
      });
      setError(undefined); setConfirmation(undefined);
      if (current.action !== 'get') setNotice(current.action === 'save' ? 'settingsSaved' : 'settingsResetDone');
    } else {
      const stale = /conflict|stale|revision/.test(result.code ?? '') || /changed elsewhere|stale revision/i.test(result.message ?? '');
      const unsupported = /unsupported|unknown_command|method_not_found/.test(result.code ?? '');
      setError({ key: stale ? 'settingsStale' : unsupported ? 'settingsUnsupported' : undefined, message: result.message || t('settingsFailed'), stale });
    }
  }, [props.result]);
  useEffect(() => {
    if (!pending) return;
    const id = request.current?.id;
    const timeout = setTimeout(() => {
      if (request.current?.id !== id) return;
      request.current = undefined; setPending(undefined); setError({ key: 'settingsTimeout' });
    }, 20000);
    return () => clearTimeout(timeout);
  }, [pending]);
  useEffect(() => {
    if (!dirty || typeof window === 'undefined') return;
    const prevent = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', prevent);
    return () => window.removeEventListener('beforeunload', prevent);
  }, [dirty]);
  const update = (key: string, value: unknown, reset = false) => {
    setDraft(current => ({ ...current, [key]: value }));
    setNotice(undefined);
    if (!document?.supports_inherit) return;
    const overridden = document.overrides.includes(key) || (key === profilesKey && document.overrides.includes(excludeKey));
    setInherit(keys => reset && overridden ? [...new Set([...keys, key])] : keys.filter(k => k !== key));
    if (key === profilesKey) {
      if (reset) setFollow(true);
      else if (Array.isArray(value) && (!value.length || value.some(id => !defaults.includes(id)))) setFollow(false);
    }
  };
  const useDefault = (key: string) => {
    update(key, document!.defaults[key], true);
    setEditorErrors(current => ({ ...current, [key]: false }));
    setFieldGenerations(current => ({ ...current, [key]: (current[key] ?? 0) + 1 }));
  };
  const sectionLabel = (section: string): string => {
    const labels: Record<string, TranslationKey> = { workflow: 'settingsWorkflow', behavior: 'settingsBehavior', recall: 'settingsRecall', search: 'settingsSearch', viewer: 'settingsViewer', subagents: 'settingsCodex', 'clients.claude-code.subagents': 'settingsClaude' };
    return labels[section] ? t(labels[section]) : section;
  };
  useEffect(() => { if (!props.active) setConfirmation(undefined); }, [props.active]);
  const groups = new Map<string, SettingsField[]>();
  for (const field of document?.fields ?? []) {
    if (field.key === excludeKey) continue;
    if (!groups.has(field.section)) groups.set(field.section, []);
    groups.get(field.section)!.push(field);
  }
  return <section className="wb-settings" aria-label={t('wbSettings')}>
    {props.active && <PageHeading title={t('wbSettings')} back={props.back} />}
    <p className="wb-settings-intro">{t('settingsIntro')}</p>
    <div className="wb-settings-runtime-title"><h2>{t('settingsRuntime')}</h2></div>
    {document && <div className="wb-settings-target"><span>{t('settingsPath')}</span><code>{document.path}</code>{!document.exists && <small>{t('settingsNotCreated')}</small>}</div>}
    {error && <div className="wb-settings-message wb-settings-error" role="alert"><Icon name="alert" /><div><p>{error.key ? t(error.key) : error.message}</p>{error.key && error.message && !error.stale && <small>{error.message}</small>}
      <button type="button" className="btn btn-sm btn-secondary" disabled={!!pending} onClick={() => dirty ? setConfirmation('reload') : issue('get')}>{t(document ? 'settingsReload' : 'settingsRetry')}</button></div></div>}
    {notice && <p className="wb-settings-message" role="status"><Icon name="check" />{t(notice)}</p>}
    {pending === 'get' && <p className="wb-loading-line" role="status">{t('settingsLoading')}</p>}
    {document?.upgrade?.id === 'ouroboros' && <section className="wb-upgrade">
      <h3>{locale === 'ko' ? '우로보로스 계획 점검' : 'Ouroboros plan review'}</h3>
      <p>{locale === 'ko'
        ? `기존 9개에는 우로보로스가 없습니다. 최신 기본값을 따르면 우로보로스를 포함한 ${defaults.length}개로 바뀌며 이후 기본값 변경도 반영됩니다. 우로보로스만 추가하면 10개로 고정하고, 기존 설정을 유지하면 9개로 고정합니다.`
        : `Your previous nine profiles omit Ouroboros. Following defaults switches to ${defaults.length} profiles including Ouroboros and tracks future changes. Adding Ouroboros pins all ten. Keeping your selection pins the original nine.`}</p>
      {optional.length > 0 && <p>{locale === 'ko'
        ? `최신 기본값에서 빠지는 프로필은 ${optionalNames}입니다.`
        : `Following defaults turns off these profiles — ${optionalNames}.`}</p>}
      <fieldset disabled={!!pending || dirty || error?.stale}>
        <button className="btn btn-primary btn-sm" type="button" onClick={() => issue('save', { $upgrade: 'follow' })}>
          {locale === 'ko' ? '최신 기본값 따르기' : 'Follow latest defaults'}
        </button>
        <button className="btn btn-secondary btn-sm" type="button" onClick={() => issue('save', { $upgrade: 'add' })}>
          {locale === 'ko' ? '우로보로스만 추가' : 'Add Ouroboros only'}
        </button>
        <button className="btn btn-ghost btn-sm" type="button" onClick={() => issue('save', { $upgrade: 'keep' })}>
          {locale === 'ko' ? '기존 9개 유지' : 'Keep existing nine'}
        </button>
      </fieldset>
      <small>{dirty ? (locale === 'ko' ? '먼저 편집 중인 설정을 저장하세요.' : 'Save your edits first.')
        : (locale === 'ko' ? '선택하면 위 파일의 행동 프로필만 즉시 저장합니다.' : 'Your choice immediately saves only the behavior selection in the file above.')}</small>
    </section>}
    {document && <><form id="wb-runtime-settings-form" onSubmit={(event) => { event.preventDefault(); if (!pending && dirty && !invalid && !error?.stale) issue('save'); }}>
      <fieldset disabled={!!pending} className="wb-settings-fields">
        {Array.from(groups, ([section, fields]) => <details open className="wb-settings-card" key={section} aria-labelledby={`settings-section-${section}`}>
          <SettingsSummary className="wb-settings-section-title" invalid={fields.some(field => !!errors[field.key])}>
            <Icon name={section.includes('subagents') ? 'plan' : section === 'search' ? 'search' : section === 'recall' ? 'book' : 'settings'} />
            <h2 id={`settings-section-${section}`} data-tapl-tour={section === 'viewer' ? 'display-settings' : undefined}>{sectionLabel(section)}</h2>
          </SettingsSummary>
          {fields.map((field) => {
            const copy = viewerFieldText(locale, field.key, field.description, optional.length > 0), id = `setting-${field.key}`;
            const defaultValue = String(document.defaults[field.key] ?? '');
            const selection = field.key === profilesKey && document.supports_inherit;
            const noProfilesSelected = selection && !selected.length;
            const overridden = document.overrides.includes(field.key) || (selection && document.overrides.includes(excludeKey));
            const canReset = !same(draft[field.key], document.defaults[field.key]) ||
              (document.supports_inherit && !inherit.includes(field.key) && (overridden || (selection && !follow)));
            const grouped = ['models', 'profiles', 'string-list', 'multi-select'].includes(field.type);
            const Row = grouped ? 'details' : 'div';
            return <Row className={grouped ? 'wb-settings-field wb-settings-field-wide' : 'wb-settings-field'} key={field.key} open={grouped || undefined}>
              {grouped && <SettingsSummary className="wb-settings-field-copy" invalid={!!errors[field.key]}>
                <span className="wb-settings-field-label" id={`${id}-label`}>{copy.label}</span>
              </SettingsSummary>}
              <div className="wb-settings-field-copy">
                {!grouped && <label htmlFor={id} id={`${id}-label`}>{copy.label}</label>}
                <code>{field.key}</code><p id={`${id}-help`}>{copy.help}</p>
                {field.key === profilesKey && field.allowed && Array.isArray(document.defaults[profilesKey]) && <p>{locale === 'ko'
                  ? `설치된 taplctl의 기본 선택은 전체 ${field.allowed.length}개 중 ${defaults.length}개입니다.`
                  : `The installed taplctl selects ${defaults.length} of ${field.allowed.length} profiles by default.`}</p>}
                <div className="wb-settings-field-meta"><span className="wb-settings-badge">{t(overridden && !inherit.includes(field.key) ? 'settingsOverride' : 'settingsDefault')}</span>
                  {canReset && <button type="button" className="wb-settings-default" onClick={() => useDefault(field.key)}>{t('settingsUseDefault')}</button>}
                </div>
              </div>
              <div className="wb-settings-control">
                {selection && <div className="wb-settings-field-copy wb-settings-follow">
                  <input id="setting-behavior.exclude" type="checkbox" checked={follow}
                    aria-describedby="setting-behavior.exclude-help" disabled={noProfilesSelected || usesOptional}
                    onChange={event => {
                      setFollow(event.target.checked);
                      setInherit(keys => keys.filter(key => key !== profilesKey));
                    }} />
                  <label htmlFor="setting-behavior.exclude">
                    {locale === 'ko' ? '업데이트 시 새 기본 프로필 자동 적용' : 'Automatically enable new default profiles on update'}
                  </label>
                  <p id="setting-behavior.exclude-help">
                    {locale === 'ko'
                      ? '켜면 TAPL 업데이트로 추가된 기본 프로필을 자동으로 사용합니다. 직접 해제한 프로필은 계속 꺼져 있습니다.'
                      : 'When on, TAPL enables new default profiles as updates add them. Profiles you turned off stay off.'}
                    <br />
                    {locale === 'ko'
                      ? '끄면 업데이트 후에도 지금 선택한 프로필만 사용합니다.'
                      : 'When off, TAPL keeps only the profiles you selected, even after an update.'}
                    {optional.length > 0 && <><br />{locale === 'ko'
                      ? `기본값에 없는 프로필(${optionalNames})을 선택하면 자동 적용이 꺼지고 현재 선택으로 고정됩니다.`
                      : `Selecting a profile outside the defaults (${optionalNames}) turns this setting off and pins your selection.`}</>}
                    {usesOptional && <><br />{locale === 'ko'
                      ? '자동 적용을 켜려면 기본값에 없는 프로필을 모두 해제하세요.'
                      : 'Deselect those profiles to follow defaults again.'}</>}
                    {noProfilesSelected && <><br />{locale === 'ko'
                      ? '이 설정을 변경하려면 아래에서 프로필을 하나 이상 선택하세요.'
                      : 'Select at least one profile below to change this setting.'}</>}
                  </p>
                </div>}
                <SettingEditor key={`${field.key}:${fieldGenerations[field.key] ?? 0}`} field={field} value={draft[field.key]} id={id} invalid={!!errors[field.key]} onChange={(value) => update(field.key, value)} onInvalid={(invalid) => setEditorErrors((current) => current[field.key] === invalid ? current : { ...current, [field.key]: invalid })} />
                {errors[field.key] && <p id={`${id}-error`} className="wb-settings-input-error">{t(errors[field.key]!)}</p>}
                {!grouped && <small className="wb-settings-default-hint">{t('settingsDefaultValue', { value: field.type === 'select' ? settingsOptionText(locale, defaultValue) : defaultValue })}</small>}
              </div>
            </Row>;
          })}
        </details>)}
      </fieldset>
    </form>
      <div className="wb-settings-savebar">
        <div><span className={dirty ? 'wb-settings-dirty' : ''} role="status">{t(pending === 'save' ? 'settingsSaving' : pending === 'reset' ? 'settingsResetting' : dirty ? 'settingsDirty' : 'settingsClean')}</span>{invalid && <small>{t('settingsInvalid')}</small>}</div>
        <div className="wb-settings-actions"><button type="button" className="btn btn-secondary btn-sm" disabled={!!pending} onClick={() => setConfirmation('reset')}>{t('settingsReset')}</button><button type="submit" form="wb-runtime-settings-form" className="btn btn-primary btn-sm" disabled={!!pending || !dirty || invalid || error?.stale}>{t('settingsSave')}</button></div>
      </div>
      {document.restart_required?.length ? <p className="wb-settings-footnote">{t('settingsRestart')}</p> : null}
    </>}
    <SettingsConfirmation open={!!confirmation && props.active} title={t(confirmation === 'reset' ? 'settingsResetTitle' : 'settingsReloadTitle')} help={t(confirmation === 'reset' ? 'settingsResetHelp' : 'settingsReloadHelp')} confirm={t(confirmation === 'reset' ? 'settingsConfirmReset' : 'settingsConfirmReload')} cancel={t('settingsCancel')} close={() => setConfirmation(undefined)} accept={() => { setConfirmation(undefined); issue(confirmation === 'reset' ? 'reset' : 'get'); }} />
  </section>;
}

function SettingsSummary({ className = '', invalid, children }: { className?: string; invalid: boolean; children: ReactNode }): JSX.Element {
  const { t } = useI18n();
  return <summary className={`wb-settings-summary ${className}`}>
    {children}
    {invalid && <span className="wb-settings-warning"><Icon name="alert" /><span className="wb-sr-only">{t('settingsInvalid')}</span></span>}
    <Icon name="chevron" />
  </summary>;
}

function SettingsConfirmation({ open, title, help, confirm, cancel, close, accept }: { open: boolean; title: string; help: string; confirm: string; cancel: string; close: () => void; accept: () => void }): JSX.Element | null {
  const dialog = useRef<HTMLDialogElement>(null), cancelRef = useRef<HTMLButtonElement>(null);
  const present = useDialogMotion(open, dialog, cancelRef);
  // Retain the closing prompt's copy while its parent clears confirmation.
  const copy = useRef({ title, help, confirm, cancel });
  if (open) copy.current = { title, help, confirm, cancel };
  if (!present) return null;
  return <dialog ref={dialog} className="wb-dialog wb-settings-dialog" data-wb-motion="presence" aria-hidden={!open} aria-labelledby="settings-confirm-title" aria-describedby="settings-confirm-help" onCancel={(event) => { event.preventDefault(); close(); }}>
    <h2 id="settings-confirm-title">{copy.current.title}</h2><p id="settings-confirm-help">{copy.current.help}</p><div className="wb-settings-actions"><button ref={cancelRef} type="button" className="btn btn-secondary btn-sm" onClick={close}>{copy.current.cancel}</button><button type="button" className="btn btn-primary btn-sm" onClick={accept}>{copy.current.confirm}</button></div>
  </dialog>;
}

function SettingEditor({ field, value, id, invalid, onChange, onInvalid }: { field: SettingsField; value: unknown; id: string; invalid: boolean; onChange: (value: unknown) => void; onInvalid: (invalid: boolean) => void }): JSX.Element {
  const { locale } = useI18n();
  const common = { id, 'aria-labelledby': `${id}-label`, 'aria-describedby': `${id}-help${invalid ? ` ${id}-error` : ''}`, 'aria-invalid': invalid, 'data-wb-focus': id };
  if (field.type === 'boolean') return <input {...common} type="checkbox" className="toggle toggle-sm" checked={value === true} onChange={(event) => onChange(event.currentTarget.checked)} />;
  if (field.type === 'integer' || field.type === 'number') return <input {...common} className="input input-bordered" type="number" min={field.min} max={field.max} step={field.type === 'integer' ? 1 : 'any'} value={typeof value === 'number' ? value : String(value ?? '')} onChange={(event) => onChange(event.currentTarget.value === '' ? '' : Number(event.currentTarget.value))} />;
  if (field.type === 'select') return <select {...common} className="select select-bordered" value={String(value ?? '')} onChange={(event) => onChange(event.currentTarget.value)}>{(field.allowed ?? []).map((option) => <option key={option} value={option}>{settingsOptionText(locale, option)}</option>)}</select>;
  if (field.type === 'multi-select') return <MultiSelectEditor field={field} value={value} id={id} invalid={invalid} onChange={onChange} />;
  if (field.type === 'string-list') return <div {...common} role="group"><StringList value={Array.isArray(value) ? value : []} label={settingsFieldText(locale, field.key, field.description).label} onChange={onChange} /></div>;
  const claude = field.key.startsWith('clients.claude-code.');
  if (field.type === 'models') return <div {...common} role="group"><ModelsEditor value={value as Record<string, string[]>} claude={claude} onChange={onChange} onInvalid={onInvalid} /></div>;
  if (field.type === 'profiles') return <div {...common} role="group"><ProfilesEditor value={Array.isArray(value) ? value : []} claude={claude} onChange={onChange} /></div>;
  if (field.key === 'viewer.mcp_path') return <input {...common} className="input input-bordered" type="text" value={String(value ?? '')} onChange={(event) => onChange(event.currentTarget.value)} />;
  return <textarea {...common} className="textarea textarea-bordered" rows={3} value={String(value ?? '')} onChange={(event) => onChange(event.currentTarget.value)} />;
}
export function MultiSelectEditor({ field, value, id, invalid, onChange }: { field: SettingsField; value: unknown; id: string; invalid: boolean; onChange: (value: string[]) => void }): JSX.Element {
  const { locale } = useI18n();
  const options = field.allowed ?? [], selected = Array.isArray(value) ? value : [];
  const actions = selectionActionsText(locale);
  const toggle = (option: string, checked: boolean) => onChange(options.filter((entry) => entry === option ? checked : selected.includes(entry)));
  return <fieldset id={id} className="wb-settings-multiselect" aria-describedby={`${id}-help${invalid ? ` ${id}-error` : ''}`} aria-invalid={invalid}>
    <legend className="wb-sr-only">{settingsFieldText(locale, field.key, field.description).label}</legend>
    <div className="wb-settings-actions wb-settings-selection-actions">
      <button type="button" className="btn btn-secondary btn-sm" disabled={options.every((option) => selected.includes(option)) && !invalid} onClick={() => onChange([...options])}>{actions.selectAll}</button>
      <button type="button" className="btn btn-secondary btn-sm" disabled={!selected.length && !invalid} onClick={() => onChange([])}>{actions.clearAll}</button>
    </div>
    <div className="wb-settings-choices">{options.map((option) => {
      const optionId = `${id}-${encodeURIComponent(option)}`, copy = field.key === 'behavior.profiles' ? behaviorProfileText(locale, option) : undefined;
      return <div className="wb-settings-choice" key={option}>
        <input id={optionId} type="checkbox" className="checkbox checkbox-sm" name={field.key} value={option} checked={selected.includes(option)} aria-labelledby={`${optionId}-label`} aria-describedby={`${copy?.help ? `${optionId}-help` : `${id}-help`}${invalid ? ` ${id}-error` : ''}`} aria-invalid={invalid} data-wb-focus={optionId} onChange={(event) => toggle(option, event.currentTarget.checked)} />
        <label htmlFor={optionId}><span id={`${optionId}-label`} className="wb-settings-choice-label">{copy?.label ?? settingsOptionText(locale, option)}</span><code>{option}</code>{copy?.help && <span id={`${optionId}-help`} className="wb-settings-choice-help">{copy.help}</span>}</label>
      </div>;
    })}</div>
  </fieldset>;
}
function RemoveButton({ label, onClick }: { label: string; onClick: () => void }): JSX.Element {
  return <button type="button" className="btn btn-ghost btn-sm btn-square" aria-label={label} onClick={onClick}><Icon name="trash" /></button>;
}
function StringList({ value, label, onChange }: { value: string[]; label: string; onChange: (value: string[]) => void }): JSX.Element {
  const { t } = useI18n();
  return <div className="wb-settings-list">{value.map((entry, index) => <div className="wb-settings-list-row" key={index}><input className="input input-bordered" value={entry} aria-label={`${label} ${index + 1}`} onChange={(event) => onChange(value.map((item, i) => i === index ? event.currentTarget.value : item))} /><RemoveButton label={`${t('settingsRemove')} ${index + 1}`} onClick={() => onChange(value.filter((_, i) => i !== index))} /></div>)}{!value.length && <p className="wb-settings-empty">{t('settingsEmpty')}</p>}<button type="button" className="btn btn-ghost btn-sm wb-settings-add" onClick={() => onChange([...value, ''])}>+ {t('settingsAddEntry')}</button></div>;
}
function ModelsEditor({ value, claude, onChange, onInvalid }: { value: Record<string, string[]>; claude: boolean; onChange: (value: Record<string, string[]>) => void; onInvalid: (invalid: boolean) => void }): JSX.Element {
  const { t } = useI18n();
  const [rows, setRows] = useState(() => Object.entries(value ?? {}).map(([name, efforts], id) => ({ id, name, efforts })));
  const nextId = useRef(rows.length);
  const change = (next: typeof rows) => {
    setRows(next);
    const names = next.map((row) => row.name.trim());
    const invalid = names.some((name) => !name) || new Set(names).size !== names.length;
    onInvalid(invalid);
    // Keep invalid duplicate rows in component state; never collapse them into the saved dictionary.
    if (!invalid) onChange(Object.fromEntries(next.map((row) => [row.name, row.efforts])));
  };
  return <div className="wb-settings-repeaters">
    {rows.map((row, index) => {
      const invalidName = !row.name.trim() || row.name !== row.name.trim() || rows.some(other => other !== row && other.name.trim() === row.name.trim());
      const invalidEfforts = !validEfforts(row.name, row.efforts, claude);
      return <details open className="wb-settings-repeater" key={row.id}>
        <SettingsSummary invalid={invalidName || invalidEfforts}>{row.name.trim() || `${t('settingsModelId')} ${index + 1}`}</SettingsSummary>
        <div className="wb-settings-stack">
          <div className="wb-settings-repeater-heading">
            <label className="wb-settings-nested-label">{t('settingsModelId')}
              <input className="input input-bordered" value={row.name} aria-invalid={invalidName} onChange={(event) => change(rows.map(item => item === row ? { ...item, name: event.currentTarget.value } : item))} />
            </label>
            <RemoveButton label={`${t('settingsRemove')} ${row.name || index + 1}`} onClick={() => change(rows.filter(item => item !== row))} />
          </div>
          <details open>
            <SettingsSummary className="wb-settings-nested-title" invalid={invalidEfforts}>{t('settingsEfforts')}</SettingsSummary>
            <p className="wb-settings-nested-help">{t('settingsEffortsHelp')}</p>
            <StringList value={row.efforts} label={`${t('settingsEfforts')} ${row.name}`} onChange={(efforts) => change(rows.map(item => item === row ? { ...item, efforts } : item))} />
          </details>
        </div>
      </details>;
    })}
    {!rows.length && <p className="wb-settings-empty">{t('settingsEmpty')}</p>}
    <button type="button" className="btn btn-secondary btn-sm" onClick={() => change([...rows, { id: nextId.current++, name: '', efforts: [] }])}>+ {t('settingsAddModel')}</button>
  </div>;
}

function swapped<T>(items: T[], a: number, b: number): T[] {
  const next = [...items];
  [next[a], next[b]] = [next[b], next[a]];
  return next;
}

function ProfilesEditor({ value, claude, onChange }: { value: Profile[]; claude: boolean; onChange: (value: Profile[]) => void }): JSX.Element {
  const { t, locale } = useI18n();
  // Keep native disclosure state with the profile through renames, moves and deletions.
  const [keys, setKeys] = useState(() => value.map((_, index) => index));
  const nextId = useRef(value.length);
  const patch = (index: number, change: Partial<Profile>) => onChange(value.map((profile, i) => i === index ? { ...profile, ...change } : profile));
  const move = (index: number, offset: number) => {
    setKeys(swapped(keys, index, index + offset));
    onChange(swapped(value, index, index + offset));
  };
  const remove = (index: number) => {
    setKeys(keys.filter((_, i) => i !== index));
    onChange(value.filter((_, i) => i !== index));
  };
  const add = () => {
    setKeys([...keys, nextId.current++]);
    onChange([...value, { name: '', description: '', characteristics: '', delegation_bias: 'inherit', candidates: [] }]);
  };
  return <div className="wb-settings-repeaters">
    {value.map((profile, index) => {
      const invalidName = !profile.name.trim() || value.some((other, i) => i !== index && other.name.trim() === profile.name.trim());
      const invalidCandidates = !validCandidates(profile.candidates, claude);
      const candidates = profile.candidates;
      return <details open className="wb-settings-repeater" key={keys[index]}>
        <SettingsSummary invalid={invalidName || invalidCandidates}>
          <span className="wb-settings-order">{index + 1}</span>{profile.name.trim() || t('settingsProfileName')}
        </SettingsSummary>
        <div className="wb-settings-stack">
          <div className="wb-settings-repeater-heading">
            <label className="wb-settings-nested-label">{t('settingsProfileName')}
              <input className="input input-bordered" value={profile.name} aria-invalid={invalidName} onChange={(event) => patch(index, { name: event.currentTarget.value })} />
            </label>
            <div className="wb-settings-reorder">
              <button type="button" className="btn btn-ghost btn-sm btn-square" aria-label={t('settingsMoveUp')} disabled={index === 0} onClick={() => move(index, -1)}>↑</button>
              <button type="button" className="btn btn-ghost btn-sm btn-square" aria-label={t('settingsMoveDown')} disabled={index === value.length - 1} onClick={() => move(index, 1)}>↓</button>
              <RemoveButton label={`${t('settingsRemove')} ${profile.name || index + 1}`} onClick={() => remove(index)} />
            </div>
          </div>
          <NestedLabel title={t('settingsDescription')}><textarea className="textarea textarea-bordered" value={profile.description ?? ''} rows={2} onChange={(event) => patch(index, { description: event.currentTarget.value })} /></NestedLabel>
          <NestedLabel title={t('settingsCharacteristics')}><textarea className="textarea textarea-bordered" value={profile.characteristics} rows={2} onChange={(event) => patch(index, { characteristics: event.currentTarget.value })} /></NestedLabel>
          <NestedLabel title={t('settingsBias')}><select className="select select-bordered" value={profile.delegation_bias} onChange={(event) => patch(index, { delegation_bias: event.currentTarget.value })}>{(['inherit', 'prefer', 'neutral', 'avoid'] as const).map((bias) => <option key={bias} value={bias}>{t(({ inherit: 'settingsInherited', prefer: 'settingsPrefer', neutral: 'settingsNeutral', avoid: 'settingsAvoid' } as const)[bias])}</option>)}</select></NestedLabel>
          <details open>
            <SettingsSummary className="wb-settings-nested-title" invalid={invalidCandidates}>{t('settingsCandidates')}</SettingsSummary>
            {!candidates.length && <p className="wb-settings-nested-help">{locale === 'ko'
              ? '후보가 비어 있으면 위임 시 현재 도구가 지원하는 허용 모델 중에서 선택합니다. 사용할 수 있는 모델이 없으면 메인 에이전트가 처리합니다.'
              : 'With no preferred candidates, delegation uses an allowed model supported by the current tool. The main agent handles the work if none is available.'}</p>}
            {candidates.map((candidate, i) => <div className="wb-settings-candidate" key={i}>
              <span className="wb-settings-order">{i + 1}</span>
              <NestedLabel title={t('settingsCandidateModel')}><input className="input input-bordered" value={candidate.model} onChange={(event) => patch(index, { candidates: candidates.map((entry, j) => j === i ? { ...entry, model: event.currentTarget.value } : entry) })} /></NestedLabel>
              <NestedLabel title={t('settingsCandidateEffort')}><input className="input input-bordered" value={candidate.reasoning_effort ?? ''} onChange={(event) => patch(index, { candidates: candidates.map((entry, j) => j === i ? { ...entry, reasoning_effort: event.currentTarget.value } : entry) })} /></NestedLabel>
              <div className="wb-settings-reorder">
                <button type="button" className="btn btn-ghost btn-sm btn-square" aria-label={t('settingsMoveUp')} disabled={i === 0} onClick={() => patch(index, { candidates: swapped(candidates, i, i - 1) })}>↑</button>
                <button type="button" className="btn btn-ghost btn-sm btn-square" aria-label={t('settingsMoveDown')} disabled={i === candidates.length - 1} onClick={() => patch(index, { candidates: swapped(candidates, i, i + 1) })}>↓</button>
                <RemoveButton label={`${t('settingsRemove')} ${t('settingsCandidateModel')} ${i + 1}`} onClick={() => patch(index, { candidates: candidates.filter((_, j) => j !== i) })} />
              </div>
            </div>)}
            <button type="button" className="btn btn-ghost btn-sm wb-settings-add" onClick={() => patch(index, { candidates: [...candidates, { model: '', reasoning_effort: '' }] })}>+ {t('settingsAddCandidate')}</button>
          </details>
        </div>
      </details>;
    })}
    {!value.length && <p className="wb-settings-empty">{t('settingsEmpty')}</p>}
    <button type="button" className="btn btn-secondary btn-sm" onClick={add}>+ {t('settingsAddProfile')}</button>
  </div>;
}
function NestedLabel({ title, children }: { title: string; children: ReactNode }): JSX.Element { return <label className="wb-settings-nested-label">{title}{children}</label>; }
