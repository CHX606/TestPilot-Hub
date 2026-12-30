export type ColorSchemePref = 'light dark' | 'light' | 'dark';

export interface TargetFaultFlags {
  bug_idor_enabled: boolean;
  bug_concurrent_import: boolean;
  ui_refactor_v2: boolean;
}

export interface TargetConfigStatus {
  reachable: boolean;
  url: string;
  fault_flags: TargetFaultFlags;
  system_flags: {
    maintenance_readonly?: boolean;
    max_import_rows?: number;
};
  /** true：测的是用户自己配置的系统（没有演示开关和演示账号池） */
  custom?: boolean;
  error?: string;
  /** 填了代码目录 */
  has_code?: boolean;
}

export interface EfficiencyMetrics {
  adoption_metrics: {
    overall_adoption_rate: number;
    suites_approved: number;
    suites_reviewed: number;
    healings_approved: number;
    healings_reviewed: number;
  };
  false_positive_metrics: {
    false_positive_rate: number;
    false_positive_runs: number;
    real_bug_catches: number;
    total_ci_runs: number;
    defect_reports_count: number;
  };
  latency_comparison: {
    ci_deterministic_mean_ms: number;
    ai_exploration_or_healing_mean_ms: number;
    speedup_factor: number;
  };
  token_cost_metrics: {
    ci_regression_tokens: number;
    ai_generation_tokens: number;
    ai_healing_and_triage_tokens: number;
    /** 找 bug 和看代码 */
    ai_hunt_tokens: number;
    total_tokens: number;
    avg_tokens_per_ai_task: number;
    zero_token_ci_runs: number;
  };
  totals: {
    suites: number;
    ci_runs: number;
    defects: number;
    healing_proposals: number;
  };
}

export interface AccountStatusItem {
  username: string;
  role: string;
  department: string;
  locked: boolean;
  holder_id: string | null;
  lease_token_preview: string | null;
  remaining_ttl_ms: number;
}

export interface DashboardOverview {
  efficiency: EfficiencyMetrics;
  target: TargetConfigStatus;
  account_pool_summary: {
    total_accounts: number;
    busy_accounts: number;
    available_accounts: number;
    accounts: AccountStatusItem[];
  };
  benchmarks: {
    phase1_retrieval: {
      dataset_size: number;
      corpus: { total_chunks: number; prd_chunks: number; openapi_chunks: number; defect_chunks: number };
      baseline: { hit_at_1: number; hit_at_5: number; mrr_at_5: number; latency_p50_ms: number };
      upgraded: {
        hit_at_1: number;
        hit_at_5: number;
        mrr_at_5: number;
        latency_p50_ms: number;
        section_dedup_dropped_total: number;
      };
      improvement: { hit_at_1_delta: number; hit_at_5_delta: number; mrr_at_5_delta: number };
    } | null;
    phase2_account_pool: {
      parameters: { concurrent_workers: number; account_pool_size: number; expected_total_leases: number };
      results: {
        completed_leases: number;
        overlap_violations: number;
        forged_release_attempts_blocked: number;
        throughput_leases_per_sec: number;
        acquire_wait_p50_ms: number;
        crash_ttl_recovery_ms: number;
        per_account_lease_distribution: Record<string, number>;
      };
    } | null;
    phase3_e2e: Record<string, unknown> | null;
  };
}

export interface TestCaseItem {
  case_id: string;
  dimension: string;
  title: string;
  endpoint: string;
  preconditions: string;
  steps: string[];
  expected_result: string;
  evidence_chunk_ids: string[];
}

export interface EvidenceChunkRef {
  chunk_id: string;
  doc_type: string;
  section_title: string;
  rerank_score?: number;
  rrf_score?: number;
  snippet: string;
}

export interface SuiteVersionEntry {
  version: number;
  target_version: string;
  change_reason: string;
  author_id: string;
  created_at: string;
}

export interface TestSuite {
  suite_id: string;
  title: string;
  requirement_input: string;
  /** bugs 是“Bug 复查”：用例是加进来的 bug，没有脚本 */
  target_type: 'api' | 'ui' | 'bugs';
  role_required: string;
  exclusive_env: boolean;
  /** 列表接口只给用例条数（cases 为空），详情接口给全文 */
  cases_count?: number;
  visibility_tier: string;
  status: string;
  target_version: string;
  version: number;
  creator_id: string;
  reviewer_id: string | null;
  cases: TestCaseItem[];
  assumptions_and_questions: string[];
  evidence_chunks: EvidenceChunkRef[];
  script_code: string;
  smoke_passed: boolean;
  smoke_output: string;
  tokens_used: number;
  generation_ms: number;
  created_at: string;
  updated_at: string;
  version_history?: SuiteVersionEntry[];
}

export interface HttpSnapshotItem {
  method: string;
  url: string;
  status_code: number;
  response_body: unknown;
}

export interface RegressionRun {
  run_id: string;
  suite_id: string;
  suite_title: string;
  suite_version: number;
  target_type: 'api' | 'ui' | 'bugs';
  trigger_mode: string;
  run_prefix: string;
  account_leased: string;
  passed: boolean;
  exit_code: number;
  duration_ms: number;
  llm_tokens_used: number;
  stdout: string;
  stderr: string;
  http_snapshots: HttpSnapshotItem[];
  aria_snapshot: string;
  cleanup_summary: Record<string, number>;
  triage_status: string;
  created_at: string;
}

export interface DefectReport {
  defect_id: string;
  run_id: string;
  suite_id: string;
  title: string;
  severity: string;
  root_cause_category: string;
  endpoint: string;
  hypothesis: string;
  reproduction_steps: string[];
  http_snapshot: HttpSnapshotItem;
  evidence_chunk_ids: string[];
  tokens_used: number;
  status: string;
  created_at: string;
}

export interface HealingProposal {
  proposal_id: string;
  run_id: string;
  suite_id: string;
  base_suite_version: number;
  failure_summary: string;
  diagnosis_rationale: string;
  aria_snapshot: string;
  evidence_chunk_ids: string[];
  original_script: string;
  healed_script: string;
  unified_diff: string;
  sandbox_verified: boolean;
  sandbox_verify_ms: number;
  sandbox_output: string;
  tokens_used: number;
  healing_ms: number;
  status: string;
  reviewer_id: string | null;
  version: number;
  created_at: string;
}

export interface KnowledgeSearchResponse {
  query: string;
  queries_used: string[];
  matched_glossary_terms: string[];
  coarse_pool_size: number;
  dedup_stats: {
    input_count: number;
    kept_count: number;
    dropped_duplicate_section_count: number;
    distinct_sections: number;
    max_per_section: number | null;
  };
  rerank_enabled: boolean;
  latency_ms: number;
  hits: Array<{
    chunk_id: string;
    doc_type: string;
    module: string;
    section_id: string;
    section_title: string;
    http_method: string;
    endpoint_path: string;
    rrf_score: number;
    rerank_score?: number;
    matched_queries: string[];
    content: string;
  }>;
}

export interface ExperienceNote {
  note_id: string;
  /** 只给哪个系统用；* 是所有系统都适用 */
  tenant_id: string;
  owner_id: string;
  tier: string;
  module: string;
  title: string;
  content: string;
  applicable_version: string;
  status: string;
  version: number;
  reviewer_id: string | null;
  updated_at: string;
}

export interface HubNotification {
  notification_id: string;
  user_id: string;
  kind: 'suite_review' | 'suite_result' | 'healing_review' | 'account' | string;
  ref_id: string;
  title: string;
  body: string;
  created_at: string;
  read_at: string | null;
}

export interface HubAccount {
  user_id: string;
  display_name: string;
  role: 'lead' | 'tester';
  auth_source?: 'sso' | 'password';
  disabled: boolean;
  disabled_at: string | null;
  created_at: string;
  last_login_at: string | null;
}

export interface HubSecurityEvent {
  event_id: string;
  created_at: string;
  kind: string;
  outcome: 'ok' | 'failed' | 'denied' | string;
  user_id: string;
  ip: string;
  target: string;
  detail: Record<string, unknown>;
}
