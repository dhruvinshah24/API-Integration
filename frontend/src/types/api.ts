export type WorkspaceRole = "admin" | "developer" | "viewer";

export type WorkflowState =
  | "intake"
  | "needs_clarification"
  | "docs_ingested"
  | "spec_ready"
  | "repo_analysed"
  | "gaps_identified"
  | "plan_ready"
  | "awaiting_approval"
  | "approved"
  | "stale"
  | "executing"
  | "completed"
  | "failed"
  | "cancelled";

export type JobType =
  | "dummy_noop"
  | "analyse_docs"
  | "analyse_repo"
  | "analyse_gaps"
  | "generate_plan";

export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export interface HealthResponse {
  status: "ok" | "degraded";
  database: "ok" | "unavailable";
  app_env: string;
  version: string;
}

export interface UserSummary {
  id: string;
  email: string;
  full_name: string;
  is_active: boolean;
}

export interface WorkspaceMembership {
  workspace_id: string;
  workspace_name: string;
  workspace_slug: string;
  role: WorkspaceRole;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  user: UserSummary;
}

export interface CurrentUserResponse {
  user: UserSummary;
  workspaces: WorkspaceMembership[];
}

export interface IntegrationCase {
  design_summary?: {provider:string;repository:string;job:string;finished:string} | null;
  id: string;
  workspace_id: string;
  created_by: string;
  title: string;
  goal: string;
  constraints_json: Record<string, unknown>;
  status: WorkflowState | string;
  current_stage: number;
  repo_source_path: string | null;
  active_doc_hash: string | null;
  active_commit_sha: string | null;
  active_plan_version: number | null;
  created_at: string;
  updated_at: string;
}

export interface IntegrationCaseCreate {
  title: string;
  goal: string;
  constraints_json?: Record<string, unknown>;
  repo_source_path?: string | null;
}

export interface IntegrationCaseUpdate {
  title?: string;
  goal?: string;
  constraints_json?: Record<string, unknown>;
  repo_source_path?: string | null;
}

export interface IntegrationCaseListResponse {
  items: IntegrationCase[];
  total: number;
  limit: number;
  offset: number;
}

export interface AllowedTransitionInfo {
  state: WorkflowState;
  stage: number;
}

export interface WorkflowStateResponse {
  case_id: string;
  status: WorkflowState;
  current_stage: number;
  allowed_transitions: AllowedTransitionInfo[];
  updated_at: string;
}

export interface WorkflowTransitionRequest {
  target_state: WorkflowState;
  expected_state?: WorkflowState;
  reason?: string;
}

export interface Job {
  id: string;
  case_id: string;
  created_by: string;
  job_type: JobType | string;
  status: JobStatus;
  progress_pct: number;
  current_step: string | null;
  payload_json: Record<string, unknown>;
  result_json: Record<string, unknown> | null;
  error_json: Record<string, unknown> | null;
  attempts: number;
  max_attempts: number;
  lease_owner: string | null;
  lease_expires_at: string | null;
  heartbeat_at: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface JobCreateRequest {
  job_type: JobType;
  payload_json: Record<string, unknown>;
  max_attempts?: number;
}

export interface JobListResponse {
  items: Job[];
  total: number;
  limit: number;
  offset: number;
}

export interface AuditEvent {
  id: string;
  case_id: string | null;
  actor_id: string | null;
  actor_type: "user" | "system" | "worker" | string;
  event_type: string;
  resource_type: string;
  resource_id: string | null;
  details_json: Record<string, unknown>;
  correlation_id: string | null;
  created_at: string;
}

export interface AuditEventListResponse {
  items: AuditEvent[];
  total: number;
  limit: number;
  offset: number;
}

export interface DocumentationSource {
  id: string;
  case_id: string;
  created_by: string;
  source_type: string;
  origin_kind: string;
  origin_url: string | null;
  original_filename: string;
  content_sha256: string;
  byte_size: number;
  parser_version: string;
  parse_status: string;
  warnings_json: string[];
  parse_error_json: Record<string, unknown> | null;
  created_at: string;
}

export interface DocumentationSection {
  id: string;
  source_id: string;
  case_id: string;
  section_order: number;
  section_key: string;
  heading: string;
  page_number: number | null;
  source_pointer_json: Record<string, unknown>;
  content_text: string;
  created_at: string;
}

export interface DocumentationListResponse {
  sources: DocumentationSource[];
  sections: DocumentationSection[];
  total_sections: number;
}

export type FactConfidence = "documented" | "inferred" | "unknown";

export interface DocEvidenceRef {
  source_id: string;
  filename: string;
  format: string;
  schema_path?: string | null;
  page_number?: number | null;
  line_start?: number | null;
  line_end?: number | null;
  anchor?: string | null;
  heading?: string | null;
  origin_kind?: string | null;
  origin_url?: string | null;
  extraction_method?: string | null;
  confidence?: FactConfidence | null;
  excerpt?: string | null;
}

export interface BaseUrlSpec {
  url: string;
  description?: string | null;
  confidence: FactConfidence;
  evidence: DocEvidenceRef[];
}

export interface AuthSchemeSpec {
  name: string;
  scheme_type: string;
  location?: string | null;
  header_or_param_name?: string | null;
  scheme?: string | null;
  bearer_format?: string | null;
  description?: string | null;
  confidence: FactConfidence;
  evidence: DocEvidenceRef[];
}

export interface ParameterSpec {
  name: string;
  location: string;
  required: boolean;
  schema_def: Record<string, unknown>;
  description?: string | null;
  confidence: FactConfidence;
}

export interface RequestBodySpec {
  required: boolean;
  content_types: string[];
  schemas_by_content_type: Record<string, Record<string, unknown>>;
  description?: string | null;
  confidence: FactConfidence;
}

export interface ResponseSpec {
  status_code: string;
  description?: string | null;
  content_types: string[];
  schemas_by_content_type: Record<string, Record<string, unknown>>;
  is_error: boolean;
  confidence: FactConfidence;
}

export interface EndpointSpec {
  operation_id?: string | null;
  method: string;
  path: string;
  summary?: string | null;
  description?: string | null;
  tags: string[];
  auth_scheme_names: string[];
  parameters: ParameterSpec[];
  request_body?: RequestBodySpec | null;
  responses: ResponseSpec[];
  error_codes: string[];
  confidence: FactConfidence;
  evidence: DocEvidenceRef[];
}

export interface RateLimitSpec {
  scope: string;
  requests?: number | null;
  window?: string | null;
  limit_header?: string | null;
  retry_after_header?: string | null;
  description: string;
  confidence: FactConfidence;
  evidence: DocEvidenceRef[];
}

export interface PaginationSpec {
  style: string;
  page_param?: string | null;
  limit_param?: string | null;
  cursor_param?: string | null;
  next_field?: string | null;
  description: string;
  confidence: FactConfidence;
  evidence: DocEvidenceRef[];
}

export interface ErrorFormatSpec {
  status_codes: string[];
  format_type?: string | null;
  fields: string[];
  description?: string | null;
  confidence: FactConfidence;
  evidence: DocEvidenceRef[];
}

export interface ApiConstraintSpec {
  category: string;
  summary: string;
  confidence: FactConfidence;
  evidence: DocEvidenceRef[];
}

export interface ConflictAlternativeEntry {
  value: string;
  source_id?: string | null;
  filename?: string | null;
  format?: string | null;
}

export interface ConflictRecord {
  field_path: string;
  fact_key: string;
  summary: string;
  primary_value: string;
  competing_values: string[];
  primary_format?: string | null;
  primary_source_id?: string | null;
  primary_source_filename?: string | null;
  precedence_rule?: string | null;
  resolution_reason?: string | null;
  competing_entries?: ConflictAlternativeEntry[];
  resolution_status: "unresolved_conflict" | "primary_retained_with_alternatives";
  evidence: DocEvidenceRef[];
}

export interface ServiceSpecSourceSummary {
  source_id: string;
  filename: string;
  format: string;
  origin_kind: string;
  origin_url?: string | null;
  parse_status: string;
  endpoints_count?: number;
  auth_schemes_count?: number;
  required_headers_count?: number;
  error_formats_count?: number;
  base_urls_count?: number;
  rate_limits_count?: number;
  pagination_count?: number;
  constraints_count?: number;
  warnings_count?: number;
}

export interface ServiceSpecData {
  schema_version?: string;
  title: string;
  api_version: string;
  description?: string | null;
  doc_bundle_hash: string;
  precedence_rule?: string | null;
  base_urls: BaseUrlSpec[];
  auth_schemes: AuthSchemeSpec[];
  endpoints: EndpointSpec[];
  required_headers: ParameterSpec[];
  webhooks: Array<Record<string, unknown>>;
  rate_limits: RateLimitSpec[];
  pagination: PaginationSpec[];
  error_formats: ErrorFormatSpec[];
  constraints: ApiConstraintSpec[];
  conflicts: ConflictRecord[];
  unknown_fields: string[];
  source_summary: ServiceSpecSourceSummary[];
  documentation_references: DocEvidenceRef[];
  extraction_warnings: string[];
}

export interface ServiceSpecificationResponse {
  id: string;
  case_id: string;
  created_by_job_id: string | null;
  version: number;
  doc_bundle_hash: string;
  spec_json: ServiceSpecData;
  created_at: string;
}

export interface RepositoryFolderLimits {
  max_files: number;
  max_file_bytes: number;
  max_total_bytes: number;
  max_directory_depth: number;
  max_path_length: number;
  max_path_component_bytes: number;
}

export interface RepositorySource {
  retrieval_metadata?: { provider?: string; repository?: string; commit?: string; reference?: string; folder_name?: string } | null;
  id: string;
  case_id: string;
  created_by: string;
  origin_kind: string;
  original_filename: string;
  archive_sha256: string;
  byte_size: number;
  parser_version: string;
  analysis_status: string;
  file_count: number;
  excluded_files_count: number;
  total_uncompressed_bytes: number;
  files_manifest_json: Array<{ relative_path: string; byte_size: number; sha256?: string }>;
  excluded_files_json: Array<{ relative_path: string; reason: string }>;
  coverage_json: Record<string, unknown> | null;
  error_json: Record<string, unknown> | null;
  created_at: string;
}

export interface RepositoryListResponse {
  repositories: RepositorySource[];
  total: number;
}

export interface CodeEvidenceRef {
  repo_source_id: string;
  file_path: string;
  line_start: number;
  line_end: number;
  symbol_name: string | null;
  extraction_method: string;
  confidence: string;
  excerpt: string | null;
}

export interface RepositoryIndex {
  snapshot_hash: string;
  files: Array<{ path: string; module: string; role: string; state: string; namespace?: string | null; reason?: string | null }>;
  symbols: Array<{ path: string; name: string; kind: string; start: number; end: number; links?: string[] }>;
  edges: Array<{ source: string; target: string; path: string; line: number; kind: string; confidence: string }>;
  warnings: string[];
}

export interface CapabilityMapData {
  repository_index?: RepositoryIndex | null;
  schema_version: string;
  repo_source_id: string;
  snapshot_hash: string;
  commit_sha: string | null;
  framework_detection: {
    primary_framework: string;
    php_version_constraint: string | null;
    parser_target_php_version: string | null;
    parser_runtime_php_version: string | null;
    nikic_parser_version: string | null;
    php_version_resolution_status: string;
    detected_frameworks: Array<{ name: string; version_constraint: string | null; confidence: string }>;
    composer_packages: Array<{ name: string; version_constraint: string; section: string }>;
  };
  coverage: {
    total_files_in_archive: number;
    analyzed_php_files: number;
    excluded_files_count: number;
    truncated: boolean;
    syntax_error_files: Array<{ file_path: string; reason: string; line_start?: number | null }>;
    version_mismatch_files: Array<{ file_path: string; reason: string; line_start?: number | null }>;
    unresolved_dynamic_constructs: Array<{ file_path: string; line: number; kind: string; reason: string }>;
    limitations: string[];
  };
  routes: Array<{
    method: string;
    path: string;
    is_dynamic_path: boolean;
    handler_symbol: string | null;
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  controllers: Array<{
    class_fqn: string;
    file_path: string;
    methods: Array<{ name: string; visibility: string; line_start: number; line_end: number }>;
    dependencies: string[];
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  services: Array<{
    class_fqn: string;
    file_path: string;
    injected_dependencies: string[];
    public_methods: string[];
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  persistence_models: Array<{
    entity_name: string;
    table_or_collection: string | null;
    persistence_style: string;
    operations: string[];
    is_dynamic_query: boolean;
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  external_http_clients: Array<{
    client_library: string;
    http_method: string | null;
    target_url_or_expr: string | null;
    is_dynamic_target: boolean;
    caller_symbol: string | null;
    auth_header_hints: string[];
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  auth_and_middleware: Array<{
    kind: string;
    name: string;
    header_or_mechanism: string | null;
    enforcement_scope: string | null;
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  validation_rules: Array<{
    target_symbol: string | null;
    rules_by_field: Record<string, string[]>;
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  responses_and_errors: Array<{
    handler_symbol: string | null;
    status_codes: string[];
    content_types: string[];
    exception_classes: string[];
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  config_references: Array<{
    config_key: string;
    source_file: string;
    access_pattern: string;
    implementation_status: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  relationships: Array<{
    source_symbol: string;
    relation: string;
    target_symbol: string;
    confidence: string;
    evidence: CodeEvidenceRef[];
  }>;
  analysis_warnings: string[];
}

export interface CapabilityMapResponse {
  id: string;
  case_id: string;
  repository_source_id: string;
  created_by_job_id: string | null;
  version: number;
  snapshot_hash: string;
  primary_framework: string;
  map_json: CapabilityMapData;
  created_at: string;
}

export type RequirementCategory =
  | "endpoint"
  | "authentication"
  | "request_payload"
  | "http_header"
  | "request_parameter"
  | "response_handling"
  | "rate_limit"
  | "pagination"
  | "error_handling"
  | "webhook"
  | "operational_constraint"
  | "persistence_prereq"
  | "configuration";

export type GapStatus =
  | "optional_unselected"
  | "already_implemented"
  | "partially_implemented"
  | "missing"
  | "conflicting_implementation"
  | "requires_investigation"
  | "undetermined";

export type GapAnalysisStatus = "valid" | "stale" | "invalid";

export type RiskLevel = "low" | "medium" | "high" | "critical";

export type PlanStatus =
  | "ready_for_review"
  | "superseded"
  | "stale"
  | "invalid"
  | "awaiting_approval"
  | "approved"
  | "rejected"
  | "changes_requested";

export type PlanDecisionType = "approved" | "rejected" | "changes_requested";

export type EpistemicStatus =
  | "verified_fact"
  | "inferred_from_evidence"
  | "assumption"
  | "recommendation";

export interface GapEvidenceRef {
  source_kind: "documentation" | "code";
  source_id: string;
  location: string;
  symbol_or_path?: string | null;
  confidence: FactConfidence;
  excerpt?: string | null;
}

export interface ServiceSpecFactRef {
  spec_section: string;
  fact_key: string;
  summary: string;
  details_json: Record<string, unknown>;
  confidence: FactConfidence;
}

export interface MatchedCapabilityRef {
  capability_id: string;
  capability_section: string;
  symbol_or_path: string;
  implementation_status: string;
  confidence: FactConfidence;
  match_signals: string[];
}

export interface GapItem {
  requirement_id: string;
  requirement_description: string;
  category: RequirementCategory;
  service_spec_fact: ServiceSpecFactRef;
  doc_evidence: DocEvidenceRef[];
  matched_capabilities: MatchedCapabilityRef[];
  code_evidence: CodeEvidenceRef[];
  evidence_refs: GapEvidenceRef[];
  status: GapStatus;
  confidence: FactConfidence;
  explanation: string;
  risk_level: RiskLevel;
  risk_or_impact: string;
  recommended_next_action: string;
  uncertainty_notes: string[];
  matching_rule_id: string;
  outbound_operations?: Array<{
    call_site_id: string;
    transport: string;
    receiver: string | null;
    http_method: string | null;
    target: string | null;
    mapping: "verified" | "unresolved";
    call_source: CodeEvidenceRef;
    invocation_sources: CodeEvidenceRef[];
    headers: string[];
    payload_paths: string[];
    validation_guards: Array<{ path: string; rule: string; anchors: Array<{ line_start: number }> }>;
  }>;
}

export interface GapSummaryCounts {
  total_requirements: number;
  optional_unselected?: number;
  already_implemented: number;
  partially_implemented: number;
  missing: number;
  conflicting_implementation: number;
  requires_investigation: number;
  undetermined: number;
}

export interface GapMatrixData {
  schema_version: string;
  engine_version: string;
  rules_version: string;
  service_spec_id: string;
  service_spec_version: number;
  doc_bundle_hash: string;
  capability_map_id: string;
  capability_map_version: number;
  snapshot_hash: string;
  primary_framework: string;
  input_fingerprint: string;
  analysis_status: GapAnalysisStatus;
  generated_at: string;
  summary: GapSummaryCounts;
  items: GapItem[];
  unresolved_doc_conflicts: ConflictRecord[];
  unknown_spec_fields: string[];
  coverage_limitations: string[];
}

export interface GapMatrixResponse {
  saved_design_job_id?: string | null;
  review_notes?: string[];
  id: string;
  case_id: string;
  service_spec_id: string;
  capability_map_id: string;
  created_by_job_id: string | null;
  version: number;
  service_spec_version: number;
  capability_map_version: number;
  doc_bundle_hash: string;
  snapshot_hash: string;
  engine_version: string;
  rules_version: string;
  input_fingerprint: string;
  analysis_status: GapAnalysisStatus;
  is_current: boolean;
  primary_framework: string;
  summary: GapSummaryCounts;
  matrix_json: GapMatrixData;
  total_items: number;
  limit: number;
  offset: number;
  created_at: string;
}

export interface GapSummaryAlignment {
  requirement_id: string;
  deterministic_status: GapStatus;
  planning_note: string;
  epistemic_status: EpistemicStatus;
}

export interface ArchitectureChangeDraft {
  title: string;
  rationale: string;
  requirement_ids: string[];
  doc_source_ids: string[];
  code_files: string[];
  epistemic_status: EpistemicStatus;
}

export interface ReferencedFileDraft {
  file_path: string;
  role: string;
  reason: string;
}

export interface ProposedFileChangeDraft {
  action: "create" | "modify";
  file_path: string;
  component_role: string;
  summary: string;
  requirement_ids: string[];
  epistemic_status: EpistemicStatus;
}

export interface PlanStepDraft {
  step_id: string;
  step_order: number;
  title: string;
  description: string;
  depends_on: string[];
  target_requirement_ids: string[];
  affected_files: string[];
  acceptance_criteria: string[];
  doc_source_ids: string[];
  epistemic_status: EpistemicStatus;
}

export interface AuthSecurityDraft {
  requirement_id: string;
  mechanism: string;
  config_keys_only: string[];
  implementation_notes: string;
  epistemic_status: EpistemicStatus;
}

export interface EndpointMappingDraft {
  requirement_id: string;
  method: string;
  path: string;
  request_fields: string[];
  response_fields: string[];
  mapping_notes: string;
  epistemic_status: EpistemicStatus;
}

export interface ErrorRetryDraft {
  scope: string;
  status_codes: string[];
  retry_policy: string;
  idempotency_strategy: string;
  requirement_ids: string[];
  epistemic_status: EpistemicStatus;
}

export interface DatabaseChangeDraft {
  change_type: "none_required" | "migration" | "model_update";
  target: string;
  reason: string;
  epistemic_status: EpistemicStatus;
}

export interface TestingStrategyDraft {
  framework_test_runner: string;
  unit_tests: string[];
  mock_integration_tests: string[];
  contract_checks: string[];
  regression_scope: string[];
}

export interface RiskDependencyDraft {
  risk: string;
  severity: RiskLevel;
  mitigation: string;
  related_requirement_ids: string[];
}

export interface OpenQuestionDraft {
  question_id: string;
  question: string;
  why_needed: string;
  related_requirement_id: string | null;
  blocking: boolean;
}

export interface ComplexityEstimateDraft {
  level: "low" | "medium" | "high" | "very_high";
  estimated_person_days_range: string;
  is_estimate: true;
  estimate_disclaimer: string;
}

export interface IntegrationPlanDraft {
  executive_summary: string;
  current_capabilities_summary: string;
  identified_gaps_summary: GapSummaryAlignment[];
  architecture_changes: ArchitectureChangeDraft[];
  existing_files_to_reference: ReferencedFileDraft[];
  proposed_file_changes: ProposedFileChangeDraft[];
  api_integration_steps: PlanStepDraft[];
  auth_and_security_requirements: AuthSecurityDraft[];
  request_response_mappings: EndpointMappingDraft[];
  error_handling_and_retries: ErrorRetryDraft[];
  database_changes: DatabaseChangeDraft[];
  testing_strategy: TestingStrategyDraft;
  risks_and_dependencies: RiskDependencyDraft[];
  open_questions: OpenQuestionDraft[];
  complexity_estimate: ComplexityEstimateDraft;
  ai_review?: {
    status: "passed";
    calls: number;
    refinements: number;
    reserved_tokens: number;
    suggestions: number;
    blocking_findings: 0;
    critic_prompt_version: string;
  } | null;
  plan_review?: {
    analysis_notes?: string[];
    schema_version: "1.0";
    dispositions: Array<{
      requirement_id: string;
      kind: "implementation" | "investigation" | "deferral_proposed" | "deferred";
      step_id: string | null;
      reason: string;
    }>;
    steps: Array<{
      step_id: string;
      scope: Array<{
        requirement_id: string;
        file_path: string;
        action: "modify" | "create";
        symbol: string;
        evidence_id: string;
      }>;
      checks: Array<{
        requirement_id: string;
        assertions: string[];
        scenario: string;
        expected_result: string;
      }>;
      guidance?: Record<string, {
        operation: string;
        current: string[];
        source_lines?: string[];
        request_examples?: string[];
        related: string[];
        instructions: string[];
        examples: string[];
        authentication: string;
        responses: string[];
        testing: string[];
      }>;
      supporting_tests?: Array<{
        requirement_id: string;
        file_path: string;
        action: "modify" | "create";
        test_class: string;
        test_methods: string[];
        acceptance_by_method: Record<string, string>;
        reason: string;
      }>;
    }>;
    prerequisites: Array<{
      requirement_id: string;
      prerequisite_id: string;
      basis: "outbound_operation" | "response_status" | "success_continuation";
    }>;
    approved_deferrals: Array<{ requirement_id: string; actor_id: string; reason: string }>;
  } | null;
}

export interface PlanStepResponse {
  id: string;
  plan_id: string;
  case_id: string;
  step_id: string;
  step_order: number;
  title: string;
  description: string;
  depends_on_json: string[];
  target_requirement_ids_json: string[];
  affected_files_json: string[];
  acceptance_criteria_json: string[];
  doc_source_ids_json: string[];
  epistemic_status: EpistemicStatus;
  created_at: string;
}

export interface PlanStepCommentInput {
  step_id: string;
  comment: string;
}

export interface PlanApprovalResponse {
  id: string;
  workspace_id: string;
  case_id: string;
  plan_id: string;
  plan_version: number;
  plan_content_hash: string;
  gap_matrix_id: string;
  gap_matrix_version: number;
  gap_input_fingerprint: string;
  service_spec_fingerprint: string;
  doc_bundle_hash: string;
  snapshot_hash: string;
  approval_digest: string;
  decision: PlanDecisionType;
  decided_by: string;
  decision_reason: string | null;
  step_comments_json: Array<{ step_id: string; comment: string }>;
  submitted_by: string | null;
  submitted_at: string | null;
  submission_correlation_id: string | null;
  decision_correlation_id: string | null;
  idempotency_key: string | null;
  decided_at: string;
  applicable_to_current_inputs: boolean;
}

export interface PlanDecisionListResponse {
  items: PlanApprovalResponse[];
  total: number;
  plan_version: number;
  plan_status: PlanStatus;
  approval_applicable_to_current_inputs: boolean;
}

export interface IntegrationPlanSummary {
  id: string;
  workspace_id: string;
  case_id: string;
  version: number;
  gap_matrix_id: string;
  gap_matrix_version: number;
  service_spec_id: string;
  service_spec_version: number;
  capability_map_id: string;
  capability_map_version: number;
  gap_input_fingerprint: string;
  service_spec_fingerprint: string;
  doc_bundle_hash: string;
  snapshot_hash: string;
  ai_plan_run_id: string | null;
  created_by_job_id: string | null;
  provider: string;
  model_name: string;
  prompt_template_id: string;
  prompt_template_version: string;
  primary_framework: string;
  status: PlanStatus;
  is_current: boolean;
  is_stale: boolean;
  submitted_by: string | null;
  submitted_at: string | null;
  submission_correlation_id: string | null;
  latest_decision: PlanDecisionType | null;
  latest_decision_by: string | null;
  latest_decision_at: string | null;
  latest_decision_reason: string | null;
  approval_applicable_to_current_inputs: boolean;
  executive_summary: string;
  steps_count: number;
  open_questions_count: number;
  generated_at: string;
  created_at: string;
  updated_at: string;
}

export interface IntegrationPlanListResponse {
  items: IntegrationPlanSummary[];
  total: number;
  limit: number;
  offset: number;
  current_version: number | null;
}

export interface IntegrationPlanResponse {
  id: string;
  workspace_id: string;
  case_id: string;
  version: number;
  gap_matrix_id: string;
  gap_matrix_version: number;
  service_spec_id: string;
  service_spec_version: number;
  capability_map_id: string;
  capability_map_version: number;
  gap_input_fingerprint: string;
  service_spec_fingerprint: string;
  doc_bundle_hash: string;
  snapshot_hash: string;
  plan_content_hash: string;
  ai_plan_run_id: string | null;
  created_by_job_id: string | null;
  provider: string;
  model_name: string;
  prompt_template_id: string;
  prompt_template_version: string;
  primary_framework: string;
  status: PlanStatus;
  is_current: boolean;
  is_stale: boolean;
  submitted_by: string | null;
  submitted_at: string | null;
  submission_correlation_id: string | null;
  latest_decision: PlanDecisionType | null;
  latest_decision_by: string | null;
  latest_decision_at: string | null;
  latest_decision_reason: string | null;
  approval_applicable_to_current_inputs: boolean;
  plan_json: IntegrationPlanDraft;
  steps: PlanStepResponse[];
  approvals: PlanApprovalResponse[];
  generated_at: string;
  created_at: string;
  updated_at: string;
}

export type ExecutionStatus = "initializing" | "initialized" | "failed" | "accepted" | "rejected" | "closed";

export interface ExecutionRun {
  id: string;
  plan_version: number;
  approval_digest: string;
  execution_binding_digest: string;
  status: ExecutionStatus;
  failure_code: string | null;
  retention_until: string | null;
  cleaned_at: string | null;
  created_at: string;
}

export interface ExecutionValidation {
  step_id: string;
  step_commit: string;
  status: "passed" | "failed" | "error";
  repair_attempt: number;
  checks: Array<{
    kind: "scope" | "security" | "lint" | "static" | "tests";
    status: "passed" | "failed" | "skipped" | "error";
    code: string;
    files: string[];
    tool_version?: string | null;
  }>;
}

export interface ExecutionProgress {
  head_commit: string | null;
  inputs_current: boolean;
  can_apply_next_step: boolean;
  preflight_blocker: { error_code: string; detail: string } | null;
  steps: Array<{
    step_id: string;
    commit: string;
    files: string[];
    validation: ExecutionValidation | null;
    can_revalidate?: boolean;
  }>;
}

export interface ExecutionDelivery {
  run_id: string;
  execution_binding_digest: string;
  baseline_commit: string;
  head_commit: string;
  diff_sha256: string;
  artifacts: Record<string, { filename: string; sha256: string; byte_size: number; media_type: string }>;
}

export interface ExecutionChangeMatrix {
  steps: Array<{ step_id: string; requirement_ids: string[]; commit: string }>;
  files: Array<{ path: string; status: string; step_ids: string[] }>;
}

export interface ExecutionBehavioralReceipt {
  step_id: string;
  commit: string;
  exact_final_commit: boolean;
  suite_checks: Array<{
    status: "passed" | "failed" | "unavailable" | "not_executed";
    code: string;
    version: string | null;
  }>;
}

export interface ExecutionVerificationRequirement {
  requirement_id: string;
  requirement: string;
  section: string;
  baseline_status: string | null;
  comparison_baseline_status: string | null;
  final_status: string | null;
  outcome: "resolved" | "partially_resolved" | "unchanged" | "regressed" | "indeterminate";
  static_final_evidence: Array<{
    file_path: string;
    symbol_name: string | null;
    line_start: number;
    line_end: number;
  }>;
}

export interface ExecutionValidationSummary {
  post_execution?: {
    schema_version: string;
    analysis_status: "complete" | "unavailable";
    unavailable_code?: string | null;
    baseline_commit: string;
    final_commit: string;
    execution_binding_digest: string;
    pinned_spec_version: number;
    comparison_matcher: { engine: string; rules: string };
    requirements?: ExecutionVerificationRequirement[];
    outcomes?: Partial<Record<ExecutionVerificationRequirement["outcome"], number>>;
    regressions?: string[];
    unresolved?: string[];
    behavioral_tests?: ExecutionBehavioralReceipt[];
    historical_behavioral_tests?: ExecutionBehavioralReceipt[] | null;
  };
}

export interface ExecutionDecision {
  decision: "accepted" | "rejected" | "closed";
  expected_diff_sha256: string | null;
  decided_at: string;
  actor_id: string;
  reason: string | null;
  closeout_evidence: { blocker_code: string; validation_receipts: ExecutionValidation[] } | null;
}
