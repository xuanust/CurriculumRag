export interface ApiErrorEnvelope {
  error: {
    code: string
    message: string
    detail?: Record<string, unknown>
    trace_id?: string
  }
}

export interface DocumentSummary {
  id: number
  doc_code: string
  title: string
  major: string
  grade: number
  effective_from_ym: string | null
  doc_type: string
  version_tag: string
  effective_year: number | null
  revision_status: string
  parse_status: 'uploaded' | 'parsing' | 'parsed' | 'needs_fix' | 'online' | 'failed'
  parse_version: number
  is_answerable: number
  page_count: number | null
  char_count: number | null
  uploaded_at: string
  parsed_at: string | null
  issues_unresolved: number
}

export interface DocumentUploadResponse {
  doc_id: number
  doc_code: string
  parse_status: string
  duplicate_of: string | null
  message: string
}

export interface VersionRuleItem {
  grade: number
  effective_from_ym: string | null
  doc_code: string
  title: string
}

export interface CreateSessionResponse {
  session_key: string
  major: string
  enrollment_ym: string | null
  grade: number | null
  available_grades: number[]
  version_rules: VersionRuleItem[]
  created_at: string
}

export interface CitationCard {
  index: number
  chunk_id: number
  doc_code: string
  doc_title: string
  major: string
  grade: number
  chunk_type: string
  page_no: number
  path: string
  table_no: string | null
  row_no: number | null
  snippet: string
  highlight: { char_start: number; char_end: number } | null
  is_subtotal: boolean
  version_group?: number
}

export interface AssertionItem {
  text: string
  type: 'numeric' | 'entity' | 'clause'
  verdict: 'supported' | 'weak' | 'unsupported'
  reason: string
  evidence_id: number | null
}

export interface VerifyPayload {
  action: 'pass' | 'degrade' | 'refuse'
  code: string | null
  banner: string | null
  assertions: AssertionItem[]
  unsupported_numeric: number
  unsupported_entity: number
  unsupported_clause: number
  weak_count: number
  weak_ratio: number
  subtotal_misuse: boolean
  retrieve_mode?: string | null
}

export interface MessageItem {
  id: number
  role: 'user' | 'assistant' | 'system'
  content: string
  rewritten_query: string | null
  intent: string | null
  status: 'answered' | 'degraded' | 'refused' | 'error'
  refusal_code: string | null
  citations: CitationCard[]
  verify: VerifyPayload | null
  latency_ms: number | null
  created_at: string
}

export interface SessionDetailResponse {
  session_key: string
  major: string
  enrollment_ym: string | null
  grade: number | null
  turn_count: number
  messages: MessageItem[]
}

export interface ChatQueryRequest {
  session_key?: string | null
  question: string
  major?: string | null
  enrollment_ym?: string | null
  grade?: number | null
  options?: {
    top_k?: number
    include_evidence_only?: boolean
    debug?: boolean
    student_hash?: string | null
  }
}

export interface ChunkContextResponse {
  chunk: {
    chunk_id: number
    chunk_type: string
    text: string
    structured_json: Record<string, unknown> | null
    doc_code: string
    doc_title: string
    major: string
    grade: number
    page_no: number
    row_no: number | null
    table_no: string | null
    course_code: string | null
    module_code: string | null
    is_subtotal: boolean
  }
  block: {
    block_id: number
    block_type: string
    heading: string | null
    path: string
    page_start: number
    page_end: number
    text_plain: string
    table: {
      header: TableHeaderCol[]
      rows: TableRowEdit[]
      total_rows: number
      target_row_no: number | null
      footnotes: string[]
    } | null
    highlight_span: { start: number; end: number } | null
  }
  has_pdf: boolean
}

export interface PasteTranscriptRow {
  seq?: number | null
  semester?: string | null
  course_code?: string | null
  course_name: string
  department?: string | null
  credit: number
  hours?: number | null
  score_raw?: string | null
  score_num?: number | null
  grade_point?: number | null
  score_flag?: string | null
  retake_semester?: string | null
  exam_method?: string | null
  exam_nature?: string | null
  course_attr?: string | null
  course_nature?: string | null
  gen_ed_category?: string | null
}

export interface IncompleteRowWarning {
  seq: number | null
  course_code: string | null
  course_name: string
  reason: string
}

export interface ParsePasteResponse {
  parsed_rows: PasteTranscriptRow[]
  added_count: number
  dedup_skipped: number
  incomplete_rows: IncompleteRowWarning[]
  warnings: string[]
}

export interface ModuleCreditItem {
  module_code: string
  module_name: string
  earned_credit: number
  required_credit: number | null
  gap: number | null
  baseline_status: 'confirmed' | 'draft' | 'missing'
  unresolved_count: number
}

export interface ReconciliationReport {
  raw_total_credit: number
  earned_credit: number
  failed_excluded: number
  retake_dedup: number
  unmatched_credit: number
  diff: number
  passed: boolean
}

export interface AmbiguousCourseItem {
  course_code: string | null
  course_name: string
  credit: number
  candidates: string[]
}

export interface UnmatchedCourseItem {
  course_code: string | null
  course_name: string
  credit: number
  course_nature: string | null
}

export interface GpaSummary {
  weighted_gpa: number | null
  weighted_avg_score: number | null
  gpa_credits: number
  graded_course_count: number
  passed_course_count: number
  failed_course_count: number
  retake_passed_count: number
  by_semester: Array<{
    semester: string
    weighted_gpa: number | null
    gpa_credits: number
    earned_credits: number
    course_count: number
  }>
  highest_courses: Array<{
    course_code: string | null
    course_name: string
    credit: number
    score_raw: string | null
    score_num: number | null
    grade_point: number
    semester: string | null
  }>
  lowest_passed_courses: Array<{
    course_code: string | null
    course_name: string
    credit: number
    score_raw: string | null
    score_num: number | null
    grade_point: number
    semester: string | null
  }>
}

export interface CreditAnalyzeResponse {
  student_hash: string
  major: string
  grade: number | null
  total_earned: number
  modules: ModuleCreditItem[]
  baseline_missing: string[]
  ambiguous: AmbiguousCourseItem[]
  unmatched: UnmatchedCourseItem[]
  gpa_summary?: GpaSummary | null
  failed_courses?: Array<{
    course_code: string | null
    course_name: string
    credit: number
    score_raw: string | null
    semester: string | null
    module_code: string | null
    gen_ed_category: string | null
  }>
  gen_ed_breakdown?: Array<{
    category: string
    earned_credit: number
    courses: Array<{
      course_code: string | null
      course_name: string
      credit: number
      score_raw: string | null
      semester: string | null
    }>
  }>
  reconciliation: ReconciliationReport
  warnings: string[]
  disclaimer: string
}

export interface GapReportResponse {
  module_code: string
  module_name: string
  earned_credit: number
  required_credit: number | null
  gap: number | null
  baseline_status: string
  missing_courses: Array<{
    course_code: string
    course_name: string
    credit: number | null
    course_type?: string | null
    open_semester?: string | null
    note?: string
  }>
  note: string
  disclaimer: string
}

export interface TaskStatusResponse {
  task_id: string
  status: 'running' | 'succeeded' | 'failed'
  progress: number
  result: Record<string, unknown> | null
  error: string | null
}

export interface ParseIssueItem {
  issue_id: number
  document_id?: number
  block_id?: number | null
  doc_code?: string
  page_no: number | null
  table_no: string | null
  issue_type: string
  severity: 'low' | 'medium' | 'high'
  raw_snippet: string | null
  detail: string | null
  resolved?: boolean
}

export interface TableHeaderCol {
  col: number
  name: string
  span: number
}

export interface TableRowEdit {
  row_no: number
  page: number | null
  is_subtotal: boolean
  module_code: string | null
  cells: Record<string, string | number | null>
  inherited_fields: string[]
  subtotal_note: string | null
}

export interface DocumentBlockItem {
  block_id: number
  block_type: 'section' | 'table' | 'clause_group'
  heading: string | null
  path: string
  page_start: number
  page_end: number
  rows: number
  issues: number
  issues_list: ParseIssueItem[]
  text_preview: string
  text_plain?: string
  structured_json: {
    module_code?: string | null
    table?: {
      header: TableHeaderCol[]
      rows: TableRowEdit[]
      footnotes?: string[]
    }
  } | null
}

export interface AdminDocumentDetailResponse {
  doc_id: number
  doc_code: string
  title: string
  major: string
  grade: number
  effective_from_ym: string | null
  page_count: number | null
  parse_version: number
  has_pdf: boolean
  parse_status: string
  total: number
  page: number
  size: number
  items: DocumentBlockItem[]
}

export interface TableBlockEditRequest {
  header: TableHeaderCol[]
  rows: TableRowEdit[]
  footnotes: string[]
  resolve_issue_ids: number[]
}

export interface TableBlockEditResponse {
  block_id: number
  rechunked: number
  reembedded: number
  skipped_cached: number
  parse_version: number
}

export interface BaselineInput {
  major: string
  grade: number
  module_code: string
  module_name: string
  required_credit: number
  source_doc_code: string
  source_page: number | null
  source_row_no: number | null
  evidence_text: string
  status: 'draft' | 'confirmed' | 'deprecated'
  confirmed_by: string | null
  note: string | null
}

export interface BaselineItem extends BaselineInput {
  id: number
  confirmed_at: string | null
  created_at: string
  updated_at: string
}

export interface IndexPartitionStatus {
  major: string
  grade: number
  doc_codes: string[]
  chunks_total: number
  chunks_embedded: number
  chunks_pending: number
  chunks_failed: number
  courses_count: number
  bm25_cached: boolean
}

export interface IndexStatusResponse {
  corpus_hash: string
  cached_partitions: number
  chunks_total: number
  chunks_embedded: number
  embed_model: string
  embed_dim: number
  rerank_model: string
  gen_model: string
  partitions: IndexPartitionStatus[]
}

export interface EvalRunSummary {
  run_id: number
  run_code: string
  config: Record<string, unknown>
  corpus_hash: string
  case_count: number
  overall: Record<string, number | null>
  by_type: Record<string, Record<string, number>>
  started_at: string
  finished_at: string | null
  operator: string | null
}

export interface EvalReportResponse {
  run_id: number
  run_code: string
  corpus_hash: string
  case_count: number
  overall: Record<string, number | null>
  by_type: Record<string, Record<string, number>>
  failures: Array<{ case_uid: string; stage: string; reason: string }>
}

export interface HealthResponse {
  status: string
  db: string
  vector_matrix: string
  bm25: string
  corpus_hash: string
  documents_online: number
  chunks: number
  chunks_embedded: number
}

export interface DepsHealthResponse {
  status: string
  deepseek: { reachable: boolean; latency_ms?: number; model?: string; error?: string }
  embedding: { reachable: boolean; latency_ms?: number; model?: string; error?: string }
  rerank: { reachable: boolean; latency_ms?: number; model?: string; error?: string }
}

export type UserRole = 'user' | 'admin' | 'super_admin'

export interface PublicKeyResponse {
  key_id: string
  public_key_pem: string
  algorithm: string
}

export interface UserProfile {
  id: number
  username: string
  display_name: string | null
  role: UserRole
  default_major: string | null
  default_enrollment_ym: string | null
  is_active: boolean
  last_login_at: string | null
  created_at: string
}

export interface AuthResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: UserProfile
}

export interface MeResponse {
  user: UserProfile
  available_majors: string[]
}

export interface MasterKeyResponse {
  register_key: string
  updated_at: string
  updated_by_username: string | null
}

export interface AdminUserItem {
  id: number
  username: string
  display_name: string | null
  role: UserRole
  default_major: string | null
  default_enrollment_ym: string | null
  is_active: boolean
  failed_login_attempts: number
  locked_until: string | null
  last_login_at: string | null
  created_at: string
}

export interface AdminUserListResponse {
  total: number
  items: AdminUserItem[]
}

export interface SessionListItem {
  session_key: string
  major: string
  enrollment_ym: string | null
  grade: number | null
  title: string
  turn_count: number
  created_at: string
  last_active_at: string
}

export interface LatestCreditResponse {
  has_data: boolean
  major: string | null
  grade: number | null
  rows: PasteTranscriptRow[]
  summary: CreditAnalyzeResponse | null
}
