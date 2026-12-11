import type { SupportedLocale } from '../../i18n';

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
