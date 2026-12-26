/**
 * 后端 REST / SSE 接口 TypeScript 类型定义汇总
 * - 职责：集中描述错误处理、文档解析、会话问答、证据溯源、断言校验、学分归集、基线管理、索引状态、评测报告及用户认证等数据结构。
 * - 上下游依赖：无运行时依赖；被 `api/*`、`stores/*`、`components/*` 及全部 `views/*` 视图引用。
 */

/** 统一 API 错误响应信封 */
export interface ApiErrorEnvelope {
  error: {
    code: string
    message: string
    detail?: Record<string, unknown>
    trace_id?: string
  }
}

/** 培养方案与语料文档摘要（对应 `/api/documents` 与 `/api/admin/documents`） */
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

/** 文档上传登记响应 */
export interface DocumentUploadResponse {
  doc_id: number
  doc_code: string
  parse_status: string
  duplicate_of: string | null
  message: string
}

/** 专业-入学年月到培养方案版本的映射规则条目 */
export interface VersionRuleItem {
  grade: number
  effective_from_ym: string | null
  doc_code: string
  title: string
}

/** 创建问答会话接口响应 */
export interface CreateSessionResponse {
  session_key: string
  major: string
  enrollment_ym: string | null
  grade: number | null
  available_grades: number[]
  version_rules: VersionRuleItem[]
  created_at: string
}

/** 问答引用溯源卡片（前端支持点击打开原文定位抽屉） */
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

/** 单条断言校验明细（数值 / 实体 / 条款） */
export interface AssertionItem {
  text: string
  type: 'numeric' | 'entity' | 'clause'
  verdict: 'supported' | 'weak' | 'unsupported'
  reason: string
  evidence_id: number | null
}

/** 回答校验汇总结果（通过 / 降级 / 拒答） */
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

/** 历史会话中的单条消息记录 */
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

/** 会话详情与历史消息响应 */
export interface SessionDetailResponse {
  session_key: string
  major: string
  enrollment_ym: string | null
  grade: number | null
  turn_count: number
  messages: MessageItem[]
}

/** 流式问答请求体（对应 `POST /api/chat/query`） */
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

/** 切片原文上下文详情（对应 `GET /api/chunks/{id}/context`） */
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

/** 教务成绩单解析后的单行课程记录 */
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

/** 粘贴解析时被拦截的截断/残缺行告警 */
export interface IncompleteRowWarning {
  seq: number | null
  course_code: string | null
  course_name: string
  reason: string
}

/** 网页粘贴成绩单解析响应 */
export interface ParsePasteResponse {
  parsed_rows: PasteTranscriptRow[]
  added_count: number
  dedup_skipped: number
  incomplete_rows: IncompleteRowWarning[]
  warnings: string[]
}

/** 按课程模块汇总的学分与基线对比条目 */
export interface ModuleCreditItem {
  module_code: string
  module_name: string
  earned_credit: number
  required_credit: number | null
  gap: number | null
  baseline_status: 'confirmed' | 'draft' | 'missing'
  unresolved_count: number
}

/** 学分守恒对账报告（原始总学分 = 已归集 + 未匹配 + 重修剔除 + 不及格剔除） */
export interface ReconciliationReport {
  raw_total_credit: number
  earned_credit: number
  failed_excluded: number
  retake_dedup: number
  unmatched_credit: number
  diff: number
  passed: boolean
}

/** 命中多个候选模块、需人工确认归属的课程 */
export interface AmbiguousCourseItem {
  course_code: string | null
  course_name: string
  credit: number
  candidates: string[]
}

/** 未能匹配到培养方案模块的课程 */
export interface UnmatchedCourseItem {
  course_code: string | null
  course_name: string
  credit: number
  course_nature: string | null
}

/** 绩点与成绩分布统计摘要（剔除 P/NP 等非绩点课程） */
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

/** 学分归集分析完整响应（对应 `POST /api/credit/analyze`） */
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

/** 模块选课池未见修读课程清单响应（对应 `GET /api/credit/gap`） */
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

/** 后端异步任务（解析 / 索引重建）轮询状态 */
export interface TaskStatusResponse {
  task_id: string
  status: 'running' | 'succeeded' | 'failed'
  progress: number
  result: Record<string, unknown> | null
  error: string | null
}

/** 文档解析异常记录（用于定位与勾选解决） */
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

/** 表格块表头列定义 */
export interface TableHeaderCol {
  col: number
  name: string
  span: number
}

/** 在线表格编辑器中的单行数据模型 */
export interface TableRowEdit {
  row_no: number
  page: number | null
  is_subtotal: boolean
  module_code: string | null
  cells: Record<string, string | number | null>
  inherited_fields: string[]
  subtotal_note: string | null
}

/** 文档解析块明细（正文段落 / 表格 / 条款组） */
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

/** 管理端文档详情与解析块分页响应 */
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

/** 保存表格块在线编辑的请求体 */
export interface TableBlockEditRequest {
  header: TableHeaderCol[]
  rows: TableRowEdit[]
  footnotes: string[]
  resolve_issue_ids: number[]
}

/** 保存表格块并增量更新索引的统计响应 */
export interface TableBlockEditResponse {
  block_id: number
  rechunked: number
  reembedded: number
  skipped_cached: number
  parse_version: number
}

/** 毕业要求学分基线创建/更新入参 */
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

/** 毕业要求学分基线持久化条目 */
export interface BaselineItem extends BaselineInput {
  id: number
  confirmed_at: string | null
  created_at: string
  updated_at: string
}

/** 单个专业-版本分区的向量与 BM25 索引状态 */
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

/** 全局索引状态与模型配置响应 */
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

/** 单次评测任务摘要 */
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

/** 单次评测完整报告与四阶段失败归因 */
export interface EvalReportResponse {
  run_id: number
  run_code: string
  corpus_hash: string
  case_count: number
  overall: Record<string, number | null>
  by_type: Record<string, Record<string, number>>
  failures: Array<{ case_uid: string; stage: string; reason: string }>
}

/** 本地服务健康检查响应（对应 `GET /api/health`） */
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

/** 外部模型依赖实时探活响应（对应 `GET /api/health/deps`） */
export interface DepsHealthResponse {
  status: string
  deepseek: { reachable: boolean; latency_ms?: number; model?: string; error?: string }
  embedding: { reachable: boolean; latency_ms?: number; model?: string; error?: string }
  rerank: { reachable: boolean; latency_ms?: number; model?: string; error?: string }
}

/** 系统三层用户角色枚举 */
export type UserRole = 'user' | 'admin' | 'super_admin'

/** RSA-OAEP 前端加密公钥响应 */
export interface PublicKeyResponse {
  key_id: string
  public_key_pem: string
  algorithm: string
}

/** 当前登录用户资料 */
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

/** 登录 / 注册 / 改密成功后返回的令牌与用户信息 */
export interface AuthResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: UserProfile
}

/** 当前登录态与可选专业列表响应（对应 `GET /api/auth/me`） */
export interface MeResponse {
  user: UserProfile
  available_majors: string[]
}

/** 主管理员注册密钥信息响应 */
export interface MasterKeyResponse {
  register_key: string
  updated_at: string
  updated_by_username: string | null
}

/** 管理端用户列表单项（含锁定与失败次数状态） */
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

/** 管理端用户列表分页响应 */
export interface AdminUserListResponse {
  total: number
  items: AdminUserItem[]
}

/** 服务端会话历史摘要条目 */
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

/** 最近一次服务端保存的成绩单与分析摘要 */
export interface LatestCreditResponse {
  has_data: boolean
  major: string | null
  grade: number | null
  rows: PasteTranscriptRow[]
  summary: CreditAnalyzeResponse | null
}
