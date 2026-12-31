import { settingsFieldText, type SupportedLocale } from '../../i18n';

/** Older servers select the whole catalog and still use the original delivery rules. */
export function viewerFieldText(locale: SupportedLocale, key: string, description: string, hasOptionalProfiles: boolean) {
  const copy = settingsFieldText(locale, key, description);
  if (!hasOptionalProfiles) return copy;
  if (key === 'behavior.profiles') return { label: copy.label, help: locale === 'ko'
    ? 'TAPL이 전달할 수 있는 행동 지시를 선택합니다. 모두 해제하면 추가 지시를 적용하지 않습니다. SubAgent 라우팅과 별개입니다.'
    : 'Choose which instructions TAPL can send. Clear all to disable additions. This selection is separate from SubAgent routing.' };
  if (key === 'behavior.delivery') return { label: copy.label, help: locale === 'ko'
    ? '자동 조절은 상황에 따라 전달할 지시와 상세 수준을 정합니다. taplctl 10.x에서는 작업이 막히거나 원인을 진단할 때 복구를, 대기 중인 작업에는 모니터링을, Strict 모드에서 계획을 세우거나 초안을 검토할 때 우로보로스를 전달합니다. 전문을 선택하면 항상 선택한 모든 프로필의 전체 내용을 전달합니다.'
    : 'Adaptive adjusts which instructions to send and how much detail to include. In taplctl 10.x, Recovery applies to blocked work or diagnosis, Monitoring to an active wait, and Ouroboros to planning or draft review in Strict mode. Full always sends the complete text of every selected profile.' };
  return copy;
}

/** Display copy only; editable IDs and their order come from the server registry. */
const profiles: Record<string, [string, string, string, string]> = {
  'intent-continuity': ['Intent continuity', 'Preserve the objective, context, accepted corrections, and existing content.', '의도 유지', '목표와 맥락, 반영된 수정 사항, 기존 내용을 유지합니다.'],
  clarification: ['Clarification', 'Ask focused questions about choices that materially change the result.', '명확화', '결과를 크게 바꾸는 선택 사항을 구체적으로 질문합니다.'],
  completion: ['Completion', 'Carry the requested, authorized stage to its actual endpoint.', '완수', '요청과 승인이 이루어진 단계를 실제 완료 지점까지 수행합니다.'],
  verification: ['Verification', 'Check the affected user behavior and match claims to evidence.', '검증', '영향을 받는 사용자 동작을 확인하고 근거에 맞게 결과를 설명합니다.'],
  exploration: ['Exploration', 'Look up relevant facts, sources, and dependencies to resolve uncertainty.', '탐색', '불확실한 부분을 해소하기 위해 관련 사실과 출처, 의존성을 조사합니다.'],
  initiative: ['Initiative', 'Pursue small, directly related improvements within existing authorization.', '주도성', '이미 승인된 범위에서 작업과 직접 관련된 작은 개선을 진행합니다.'],
  recovery: ['Recovery', 'Diagnose observed failures and use supported remedies or alternatives.', '복구', '발생한 실패의 원인을 파악하고 지원되는 해결책이나 대안을 적용합니다.'],
  monitoring: ['Monitoring', 'Observe requested waits until a defined condition or time window is reached.', '모니터링', '요청받은 대기를 정해진 조건이나 시간 범위까지 관찰합니다.'],
  communication: ['Communication', 'Present progress and final results clearly in the requested format.', '소통', '진행 상황과 최종 결과를 요청한 형식에 맞춰 명확하게 전달합니다.'],
  ouroboros: ['Ouroboros', 'Trace scenarios, close plan gaps, and inspect second-order impacts in a bounded review.', '우로보로스 (Ouroboros)', '정해진 검토 범위에서 시나리오를 따라가며 계획의 빈틈과 후속 영향을 확인합니다.']
};

export function behaviorProfileText(locale: SupportedLocale, id: string): { label: string; help: string } | undefined {
  const copy = profiles[id];
  return copy ? { label: copy[locale === 'ko' ? 2 : 0], help: copy[locale === 'ko' ? 3 : 1] } : undefined;
}

export function selectionActionsText(locale: SupportedLocale): { selectAll: string; clearAll: string } {
  return locale === 'ko' ? { selectAll: '전체 선택', clearAll: '전체 해제' } : { selectAll: 'Select all', clearAll: 'Clear all' };
}
