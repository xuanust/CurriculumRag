<!--
  学生端智能问答主视图
  路由：`/`（需登录）
  职责：提供培养方案适用口径切换（专业 + 入学年月自动映射版本）、多会话管理、一键清除隐私数据、SSE 流式问答、跨版本双栏对比展示、引用溯源卡片与原文抽屉联动，以及断言级校验透视。
  关联接口：`GET/POST/DELETE /api/chat/sessions`、`POST /api/chat/query`（SSE）。
  上下游依赖：依赖 `api/http.ts`、`api/sse.ts`、`utils/markdown.ts`、`components/EvidenceDrawer.vue`、`stores/student.ts` 与 `stores/admin.ts`。
-->
<template>
  <div class="chat-layout">
    <!-- 左侧边栏：适用口径卡片、成绩关联开关、会话历史与隐私清理 -->
    <button class="sidebar-toggle" type="button" :aria-expanded="sidebarOpen"
      aria-controls="chat-options" @click="sidebarOpen = !sidebarOpen">
      {{ sidebarOpen ? '返回问答' : '培养方案与历史会话' }}
    </button>
    <aside id="chat-options" class="chat-sidebar" :class="{ open: sidebarOpen }">
      <div class="profile-card">
        <div class="card-title">培养方案</div>

        <div class="field-group">
          <label class="field-label">专业</label>
          <el-select
            :model-value="studentStore.major"
            size="small"
            style="width: 100%"
            @change="onMajorChange"
          >
            <el-option
              v-for="m in studentStore.availableMajors"
              :key="m"
              :label="m"
              :value="m"
            />
          </el-select>
        </div>

        <div class="field-group">
          <label class="field-label">入学年月</label>
          <el-date-picker
            :model-value="studentStore.enrollmentYm"
            type="month"
            format="YYYY年MM月"
            value-format="YYYY-MM"
            placeholder="选择入学年月"
            :clearable="false"
            size="small"
            style="width: 100%"
            @update:model-value="onYmChange"
          />
          <div class="quick-ym-row">
            <el-tag
              v-for="ym in ['2021-09', '2023-09', '2024-09']"
              :key="ym"
              size="small"
              :effect="studentStore.enrollmentYm === ym ? 'dark' : 'plain'"
              class="ym-chip"
              @click="onYmChange(ym)"
            >
              {{ ym }}
            </el-tag>
          </div>
        </div>

        <div v-if="studentStore.versionMissingError" class="version-banner error">
          <strong>暂无对应版本：</strong>{{ studentStore.versionMissingError }}
        </div>
        <div v-else class="version-banner ok">
          {{ studentStore.enrollmentYm }} 入学 → 适用
          <strong>{{ studentStore.resolvedGrade ?? '-' }} 版</strong>培养方案
        </div>

        <div v-if="studentStore.creditSummary" class="credit-link-box">
          <div class="credit-link-top">
            <span>
              已关联成绩（{{ studentStore.creditSummary.total_earned }} 学分<template v-if="studentStore.creditSummary.gpa_summary?.weighted_gpa !== null && studentStore.creditSummary.gpa_summary?.weighted_gpa !== undefined">
                · GPA {{ studentStore.creditSummary.gpa_summary.weighted_gpa }}
              </template>）
            </span>
            <router-link to="/credit" class="mini-link">查看分析</router-link>
          </div>
          <el-checkbox v-model="studentStore.attachCreditToChat" size="small">
            提问时携带个人学分与成绩上下文
          </el-checkbox>
        </div>
      </div>

      <div class="sessions-header">
        <span>历史会话</span>
        <el-button size="small" type="primary" plain @click="startNewSession">
          <el-icon style="margin-right: 2px"><Plus /></el-icon>
          新对话
        </el-button>
      </div>

      <div class="sessions-list">
        <div
          v-for="s in studentStore.sessions"
          :key="s.sessionKey"
          class="session-item"
          :class="{ active: s.sessionKey === studentStore.activeSessionKey }"
        >
          <button type="button" class="session-title" :title="s.title"
            @click="selectSession(s); sidebarOpen = false">{{ s.title }}</button>
          <el-button
            size="small"
            link
            type="danger"
            aria-label="删除会话"
            @click.stop="removeSessionItem(s.sessionKey)"
          >
            <el-icon><Delete /></el-icon>
          </el-button>
        </div>
        <div v-if="studentStore.sessions.length === 0" class="empty-sessions">
          暂无历史会话
        </div>
      </div>

      <div class="sidebar-footer">
        <el-button
          size="small"
          type="danger"
          plain
          style="width: 100%"
          @click="handleWipePrivacy"
        >
          <el-icon style="margin-right: 4px"><Delete /></el-icon>
          清除成绩与会话
        </el-button>
      </div>
    </aside>

    <!-- 中央问答主区域 -->
    <section class="chat-stage">
      <div ref="msgScrollRef" class="messages-scroll">
        <!-- 空会话欢迎页与演示快捷提问卡片 -->
        <div v-if="messages.length === 0 && !streaming" class="welcome-panel">
          <h1 class="welcome-title">{{ studentStore.major || '课程' }}培养方案问答</h1>
          <p class="welcome-desc">
            {{ studentStore.resolvedGrade ? '当前使用 ' + studentStore.resolvedGrade + ' 版培养方案。' : '请选择入学年月。' }}
            选择下方问题，或输入课程名称提问。点击回答中的引用编号可查看原文。
          </p>
          <div class="demo-grid">
            <button type="button"
              v-for="demo in displayedPrompts"
              :key="demo.title"
              class="demo-card"
              @click="useDemoPrompt(demo.question)"
            >
              <div class="demo-tag">{{ demo.tag }}</div>
              <div class="demo-q">{{ demo.title }}</div>
              <div class="demo-sub">{{ demo.question }}</div>
            </button>
          </div>
        </div>

        <!-- 对话消息列表（外层统一委托处理 .cite-sup 引用角标点击） -->
        <div v-else class="messages-list" :key="studentStore.activeSessionKey ?? undefined" @click="handleCitationClickDelegate">
          <div v-for="msg in messages" :key="msg.localId" class="msg-row" :class="msg.role">
            <!-- 用户消息气泡 -->
            <div v-if="msg.role === 'user'" class="user-bubble">
              {{ msg.content }}
            </div>

            <!-- 助手消息气泡 -->
            <div v-else class="assistant-bubble">
              <!-- 流式处理阶段提示条 -->
              <div v-if="msg.isStreaming || msg.stageText" class="stage-bar">
                <el-icon v-if="msg.isStreaming" class="is-loading"><Loading /></el-icon>
                <span>{{ msg.stageText }}</span>
              </div>

              <!-- 拒答卡片（校验不通过或超纲拦截时完整替代流式正文） -->
              <div v-if="msg.status === 'refused' || msg.refusal" class="refusal-card">
                <div class="refusal-head">
                  <el-tag type="danger" effect="dark" size="small">
                    {{ msg.refusal?.code || msg.refusal_code || 'REFUSED' }}
                  </el-tag>
                  <span class="refusal-title">依据不足或超出范围，系统已拒答</span>
                </div>
                <div class="refusal-body">{{ msg.refusal?.message || msg.content }}</div>
                <div v-if="msg.refusal?.suggestion" class="refusal-sub">
                  建议：{{ msg.refusal.suggestion }}
                </div>
                <div v-if="msg.refusal?.searched_scope" class="refusal-scope">
                  检索范围：{{ msg.refusal.searched_scope }}
                </div>
              </div>

              <!-- 正常或降级回答内容区 -->
              <template v-else>
                <el-alert
                  v-if="msg.status === 'degraded' || msg.verify?.action === 'degrade'"
                  type="warning"
                  :closable="false"
                  show-icon
                  style="margin-bottom: 10px"
                  :title="msg.verify?.banner || '部分内容依据较弱或发生降级，请点击引用卡片核对培养方案原文。'"
                />

                <!-- 跨版本并列对比视图（按【20XX版】分栏渲染） -->
                <div v-if="getCompareColumns(msg)" class="compare-grid">
                  <div
                    v-for="col in getCompareColumns(msg)!"
                    :key="col.grade"
                    class="compare-col"
                  >
                    <div class="compare-col-head">
                      <el-tag size="small" type="primary">{{ col.grade }} 版培养方案</el-tag>
                    </div>
                    <div
                      class="answer-html"
                      :data-version-group="col.grade"
                      v-html="formatAnswerHtml(col.text)"
                    />
                    <div v-if="col.citations.length" class="col-cites">
                      <button type="button"
                        v-for="c in col.citations"
                        :key="c.chunk_id"
                        class="cite-card"
                        @click="openEvidence(c.chunk_id)"
                      >
                        <div class="cite-top">
                          <span class="cite-badge">[{{ c.index }}]</span>
                          <span class="cite-doc">{{ c.doc_title }}</span>
                          <span class="cite-page">第 {{ c.page_no }} 页</span>
                          <el-tag v-if="c.is_subtotal" size="small" type="warning">小计行</el-tag>
                        </div>
                        <div class="cite-path">{{ c.path }}</div>
                        <div class="cite-snippet">{{ c.snippet }}</div>
                      </button>
                    </div>
                  </div>
                </div>

                <!-- 标准单版本 Markdown 回答 -->
                <div v-else class="answer-html" v-html="formatAnswerHtml(msg.content)" />
              </template>

              <!-- 原文溯源引用卡片区（非对比模式或带召回证据的拒答场景展示） -->
              <div
                v-if="!getCompareColumns(msg) && msg.citations.length > 0"
                class="citations-wrap"
              >
                <div class="citations-title">引用来源</div>
                <div class="citations-grid">
                  <button type="button"
                    v-for="c in msg.citations"
                    :key="`${c.chunk_id}-${c.index}`"
                    class="cite-card"
                    @click="openEvidence(c.chunk_id)"
                  >
                    <div class="cite-top">
                      <span class="cite-badge">[{{ c.index }}]</span>
                      <span class="cite-doc">{{ c.doc_title }}</span>
                      <span class="cite-page">第 {{ c.page_no }} 页</span>
                      <span v-if="c.row_no !== null" class="cite-page">行 {{ c.row_no }}</span>
                      <el-tag v-if="c.is_subtotal" size="small" type="warning">小计行</el-tag>
                    </div>
                    <div class="cite-path">{{ c.path }}</div>
                    <div class="cite-snippet">{{ c.snippet }}</div>
                  </button>
                </div>
              </div>

              <!-- 校验状态摘要栏与 Debug 明细展开控制 -->
              <div v-if="!msg.isStreaming && (msg.verify || msg.latency_ms)" class="msg-meta-bar">
                <div class="meta-pills">
                  <el-tag v-if="msg.intent" size="small" type="info">意图: {{ msg.intent }}</el-tag>
                  <el-tag v-if="msg.retrieve_mode" size="small" type="info">
                    {{ msg.retrieve_mode }}
                  </el-tag>
                  <el-tag v-if="msg.latency_ms" size="small" type="info">
                    {{ msg.latency_ms }} ms
                  </el-tag>
                  <el-tag
                    v-if="msg.verify"
                    size="small"
                    :type="
                      msg.verify.action === 'pass'
                        ? 'success'
                        : msg.verify.action === 'degrade'
                          ? 'warning'
                          : 'danger'
                    "
                  >
                    校验: {{ msg.verify.action }}
                    <template v-if="msg.verify.assertions?.length">
                      ({{ msg.verify.assertions.length }} 断言)
                    </template>
                  </el-tag>
                </div>
                <el-button
                  v-if="msg.verify || msg.rewritten_query"
                  size="small"
                  link
                  type="primary"
                  @click="msg.showDebug = !msg.showDebug"
                >
                  {{ msg.showDebug || adminStore.debugMode ? '收起校验明细' : '展开校验明细' }}
                </el-button>
              </div>

              <div
                v-if="!msg.isStreaming && (adminStore.debugMode || msg.showDebug) && (msg.verify || msg.rewritten_query)"
                class="debug-panel"
              >
                <div v-if="msg.rewritten_query" class="debug-line">
                  <strong>改写问句：</strong>{{ msg.rewritten_query }}
                </div>
                <div v-if="msg.verify" class="debug-line">
                  <strong>弱支撑占比：</strong>{{ (msg.verify.weak_ratio * 100).toFixed(1) }}% ｜
                  <strong>小计误用拦截：</strong>{{ msg.verify.subtotal_misuse ? '是' : '否' }}
                </div>
                <el-table
                  v-if="msg.verify?.assertions?.length"
                  :data="msg.verify.assertions"
                  size="small"
                  border
                  style="margin-top: 6px"
                >
                  <el-table-column prop="type" label="类型" width="80" />
                  <el-table-column prop="text" label="断言内容" min-width="140" />
                  <el-table-column prop="verdict" label="结论" width="110">
                    <template #default="{ row }">
                      <el-tag
                        size="small"
                        :type="
                          row.verdict === 'supported'
                            ? 'success'
                            : row.verdict === 'weak'
                              ? 'warning'
                              : 'danger'
                        "
                      >
                        {{ row.verdict }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="evidence_id" label="引用" width="66" />
                  <el-table-column prop="reason" label="核验说明" min-width="160" />
                </el-table>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 底部提问输入区（快捷个人学业问句 + 仅返回证据开关 + 输入框） -->
      <div class="composer-box">
        <div v-if="studentStore.creditSummary && studentStore.attachCreditToChat" class="quick-ask-bar">
          <span class="quick-ask-label">学业分析快捷问：</span>
          <el-tag
            v-for="qp in personalPrompts"
            :key="qp.title"
            size="small"
            class="quick-ask-chip"
            role="button" tabindex="0"
            @keydown.enter.prevent="useDemoPrompt(qp.question)"
            @keydown.space.prevent="useDemoPrompt(qp.question)"
            effect="plain"
            @click="useDemoPrompt(qp.question)"
          >
            {{ qp.title }}
          </el-tag>
        </div>
        <div class="composer-controls">
          <el-checkbox v-model="includeEvidenceOnly" size="small">
            只查原文
          </el-checkbox>
          <span class="composer-hint">Enter 发送 · Shift+Enter 换行</span>
        </div>
        <div class="composer-input-row">
          <el-input
            v-model="questionInput"
            type="textarea"
            :rows="2"
            resize="none"
            placeholder="请输入培养方案相关问题，如：数据结构几学分？先修课程是什么？"
            @keydown.enter.exact.prevent="sendQuestion"
          />
          <el-button
            v-if="streaming"
            type="danger"
            class="send-btn"
            @click="abortStream"
          >
            停止
          </el-button>
          <el-button
            v-else
            type="primary"
            class="send-btn"
            :disabled="!questionInput.trim() || !!studentStore.versionMissingError"
            @click="sendQuestion"
          >
            发送
          </el-button>
        </div>
      </div>
    </section>

    <!-- 原文证据定位右侧抽屉 -->
    <EvidenceDrawer v-model:visible="drawerVisible" :chunk-id="drawerChunkId" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete, Loading, Plus } from '@element-plus/icons-vue'
import EvidenceDrawer from '@/components/EvidenceDrawer.vue'
import { ApiError, apiFetch } from '@/api/http'
import { streamChatQuery } from '@/api/sse'
import { renderMarkdownHtml } from '@/utils/markdown'
import { useAdminStore } from '@/stores/admin'
import { useStudentStore, type LocalSessionItem } from '@/stores/student'
import type { CitationCard, SessionDetailResponse, VerifyPayload } from '@/types/api'

/** 前端渲染用对话消息视图模型（补充流式阶段与折叠态字段） */
interface UIMessage {
  localId: string
  role: 'user' | 'assistant'
  content: string
  status: 'answered' | 'degraded' | 'refused' | 'error'
  refusal_code?: string | null
  refusal?: {
    code: string
    message: string
    suggestion?: string
    searched_scope?: string
  } | null
  citations: CitationCard[]
  verify: VerifyPayload | null
  rewritten_query: string | null
  intent: string | null
  retrieve_mode: string | null
  latency_ms: number | null
  stageText: string
  isStreaming: boolean
  showDebug: boolean
}

const sidebarOpen = ref(false)
const studentStore = useStudentStore()
const adminStore = useAdminStore()

// 对话消息、输入框、仅返回证据开关、流式状态与中止控制器
const messages = ref<UIMessage[]>([])
const questionInput = ref('')
const includeEvidenceOnly = ref(false)
const streaming = ref(false)
const msgScrollRef = ref<HTMLElement | null>(null)
let abortCtrl: AbortController | null = null

// 原文证据定位抽屉状态
const drawerVisible = ref(false)
const drawerChunkId = ref<number | null>(null)

// 关联个人成绩后的学业分析快捷问句
const personalPrompts = [
  {
    tag: '已修课程',
    title: '个性选修已修课程',
    question: '我的个性选修学过的课都有哪些？',
  },
  {
    tag: '可选修读课程',
    title: '还可以修哪些个性选修课',
    question: '我还可以修读的个性选修课程有哪些？',
  },
  {
    tag: '通识类别缺口',
    title: '通识还需修哪个类别',
    question: '我的通识教育课程还需修读哪个类别的？',
  },
  {
    tag: 'GPA 与挂科',
    title: '分析成绩、绩点与挂科',
    question: '分析一下我的成绩、绩点（GPA）和挂科情况',
  },
  {
    tag: '未修必修对照',
    title: '必修与缺口对照',
    question: '对照培养方案，我还有哪些必修课和学分缺口需要修读？',
  },
  {
    tag: '重修与补考',
    title: '重修与补考记录',
    question: '我成绩单里有哪些课是重修或补考过的？分别考了多少分？',
  },
]

// 通用培养方案答辩演示快捷问句
const demoPrompts = [
  {
    tag: '单门课程',
    title: '查询课程学分',
    question: '数据结构这门课有多少学分？',
  },
  {
    tag: '版本对比',
    title: '比较不同年份的课程要求',
    question: '对比软件工程2020版和2024版培养方案中数据结构的学分变化',
  },
  {
    tag: '毕业要求',
    title: '核对模块学分',
    question: '专业核心课程要求多少学分？',
  },
  {
    tag: '课程目录',
    title: '核对课程是否收录',
    question: '《量子计算导论》这门课几学分？',
  },
  {
    tag: '适用范围',
    title: '了解排课问题的回答范围',
    question: '帮我排一下大二的选课课表',
  },
]

// 关联个人成绩且开启携带上下文时优先展示学业分析快捷问句
const displayedPrompts = computed(() =>
  studentStore.creditSummary && studentStore.attachCreditToChat
    ? [...personalPrompts, ...demoPrompts.slice(0, 2)]
    : demoPrompts,
)

/** 视图更新后自动滚动消息容器到底部 */
function scrollToBottom() {
  nextTick(() => {
    if (msgScrollRef.value) {
      msgScrollRef.value.scrollTop = msgScrollRef.value.scrollHeight
    }
  })
}

/** 拉取指定会话历史消息并映射为前端渲染模型 */
async function loadSessionMessages(sessionKey: string) {
  try {
    const detail = await apiFetch<SessionDetailResponse>(`/api/chat/sessions/${sessionKey}`)
    messages.value = detail.messages
      .filter((m) => m.role === 'user' || m.role === 'assistant')
      .map((m) => ({
        localId: `srv_${m.id}`,
        role: m.role as 'user' | 'assistant',
        content: m.content,
        status: m.status,
        refusal_code: m.refusal_code,
        refusal:
          m.status === 'refused'
            ? {
                code: m.refusal_code || 'REFUSED',
                message: m.content,
              }
            : null,
        citations: m.citations || [],
        verify: m.verify || null,
        rewritten_query: m.rewritten_query,
        intent: m.intent,
        retrieve_mode:
          m.verify?.retrieve_mode ||
          (m.citations?.some((c) => c.version_group) ? 'compare' : null),
        latency_ms: m.latency_ms,
        stageText: '',
        isStreaming: false,
        showDebug: false,
      }))
    scrollToBottom()
  } catch (err: unknown) {
    if (err instanceof ApiError && err.status === 404) {
      studentStore.sessions = studentStore.sessions.filter((s) => s.sessionKey !== sessionKey)
      if (studentStore.activeSessionKey === sessionKey) {
        studentStore.activeSessionKey = studentStore.sessions[0]?.sessionKey || null
      }
    }
    messages.value = []
  }
}

// 挂载时同步服务端会话列表并加载当前激活会话消息
onMounted(async () => {
  await studentStore.loadServerSessions()
  await studentStore.ensureActiveSession()
  if (studentStore.activeSessionKey) {
    await loadSessionMessages(studentStore.activeSessionKey)
  }
})

/** 切换专业时新建对应口径会话 */
async function onMajorChange(newMajor: string) {
  messages.value = []
  await studentStore.createSessionForProfile(newMajor, studentStore.enrollmentYm)
}

/** 切换入学年月时重新映射方案版本并新建会话 */
async function onYmChange(newYm: string | null) {
  if (!newYm) return
  messages.value = []
  await studentStore.createSessionForProfile(studentStore.major, newYm)
}

/** 手动发起空白新对话 */
async function startNewSession() {
  sidebarOpen.value = false
  messages.value = []
  await studentStore.createSessionForProfile(studentStore.major, studentStore.enrollmentYm)
}

/** 切换到指定历史会话并同步该会话保存的口径 */
async function selectSession(item: LocalSessionItem) {
  studentStore.activeSessionKey = item.sessionKey
  studentStore.major = item.major
  if (item.enrollmentYm) studentStore.enrollmentYm = item.enrollmentYm
  studentStore.resolvedGrade = item.grade
  studentStore.versionMissingError = null
  await loadSessionMessages(item.sessionKey)
}

/** 删除历史会话；若删除当前会话则切换至剩余首条或清空画布 */
async function removeSessionItem(sessionKey: string) {
  const wasActive = studentStore.activeSessionKey === sessionKey
  await studentStore.removeSession(sessionKey)
  if (wasActive) {
    if (studentStore.activeSessionKey) {
      await loadSessionMessages(studentStore.activeSessionKey)
    } else {
      messages.value = []
    }
  }
}

/** 二次确认后一键清除当前账号在服务端与本地的全部成绩与会话数据 */
async function handleWipePrivacy() {
  try {
    await ElMessageBox.confirm(
      '将清除当前账号在服务端与本地保存的全部对话会话、成绩单记录及手动归集覆盖，是否确认？',
      '清除个人隐私数据',
      { type: 'warning', confirmButtonText: '确认清除', cancelButtonText: '取消' },
    )
    messages.value = []
    await studentStore.wipeLocalPrivacyData()
    ElMessage.success('已清除当前账号的成绩与会话历史')
  } catch {
    // cancelled
  }
}

/** 填入演示问句并立即发送 */
function useDemoPrompt(q: string) {
  questionInput.value = q
  sendQuestion()
}

/** 中止当前进行中的 SSE 流式问答 */
function abortStream() {
  abortCtrl?.abort()
  abortCtrl = null
  streaming.value = false
}

/** 发送提问并消费 SSE 6 类事件（meta / delta / verify / citations / refusal / done） */
async function sendQuestion() {
  const q = questionInput.value.trim()
  if (!q || streaming.value) return
  if (studentStore.versionMissingError) {
    ElMessage.warning(studentStore.versionMissingError)
    return
  }

  await studentStore.ensureActiveSession()
  if (!studentStore.activeSessionKey) {
    ElMessage.error('无法初始化当前版本会话')
    return
  }

  const sessKey = studentStore.activeSessionKey
  studentStore.updateSessionTitle(sessKey, q)

  messages.value.push({
    localId: `u_${Date.now()}`,
    role: 'user',
    content: q,
    status: 'answered',
    citations: [],
    verify: null,
    rewritten_query: null,
    intent: null,
    retrieve_mode: null,
    latency_ms: null,
    stageText: '',
    isStreaming: false,
    showDebug: false,
  })

  const assistantMsg: UIMessage = {
    localId: `a_${Date.now()}`,
    role: 'assistant',
    content: '',
    status: 'answered',
    citations: [],
    verify: null,
    rewritten_query: null,
    intent: null,
    retrieve_mode: null,
    latency_ms: null,
    stageText: '理解问题与检索中...',
    isStreaming: true,
    showDebug: false,
  }
  messages.value.push(assistantMsg)
  const msgIdx = messages.value.length - 1
  const currentMsg = () => messages.value[msgIdx]

  questionInput.value = ''
  streaming.value = true
  scrollToBottom()

  abortCtrl = new AbortController()
  try {
    await streamChatQuery(
      {
        session_key: sessKey,
        question: q,
        major: studentStore.major,
        enrollment_ym: studentStore.enrollmentYm,
        options: {
          top_k: 30,
          include_evidence_only: includeEvidenceOnly.value,
          debug: true,
          student_hash:
            studentStore.attachCreditToChat && studentStore.creditSummary
              ? studentStore.studentHash
              : null,
        },
      },
      {
        onMeta(data) {
          const m = currentMsg()
          m.intent = (data.intent as string) || null
          m.retrieve_mode = (data.retrieve_mode as string) || null
          m.rewritten_query = (data.rewritten as string) || null
          const cnt = data.candidate_count as number | undefined
          if (data.retrieve_mode === 'compare') {
            m.stageText = '跨版本隔离检索与生成中...'
          } else if (cnt !== undefined) {
            m.stageText = `已检索到 ${cnt} 条证据，准备生成...`
          }
          scrollToBottom()
        },
        onDelta(data) {
          const m = currentMsg()
          if (m.status !== 'refused') {
            m.stageText = '流式生成中...'
            m.content += data.text || ''
            scrollToBottom()
          }
        },
        onVerify(data) {
          const m = currentMsg()
          m.verify = data
          m.stageText = `断言校验：${data.action}`
          if (data.action === 'refuse') {
            // 校验阶段判定拒答时，彻底丢弃已流式输出的正文
            m.content = ''
            m.status = 'refused'
          } else if (data.action === 'degrade') {
            m.status = 'degraded'
          }
        },
        onCitations(data) {
          const m = currentMsg()
          if (data.content && m.status !== 'refused') {
            m.content = data.content
          }
          m.citations = data.citations || []
          scrollToBottom()
        },
        onRefusal(data) {
          const m = currentMsg()
          // 收到拒答事件时以拒答卡片文案覆盖气泡内容
          m.content = data.message
          m.refusal = data
          m.refusal_code = data.code
          if (m.status !== 'degraded') {
            m.status = 'refused'
          }
          scrollToBottom()
        },
        onDone(data) {
          const m = currentMsg()
          m.isStreaming = false
          m.stageText = ''
          m.status = (data.status as UIMessage['status']) || m.status
          m.latency_ms = (data.latency_ms as number) || null
          scrollToBottom()
        },
      },
      abortCtrl.signal,
    )
  } catch (err: unknown) {
    const m = currentMsg()
    m.isStreaming = false
    m.stageText = ''
    if ((err as Error)?.name === 'AbortError') {
      m.content = m.content || '（已手动停止生成）'
    } else {
      m.status = 'error'
      m.content = err instanceof Error ? err.message : '问答请求异常'
    }
  } finally {
    streaming.value = false
    abortCtrl = null
  }
}

/** 跨版本并列对比分栏数据结构 */
interface CompareCol {
  grade: number
  text: string
  citations: CitationCard[]
}

/** 解析回答中的【20XX版】标记；若命中两版及以上则拆分为双栏结构并归组引用卡片 */
function getCompareColumns(msg: UIMessage): CompareCol[] | null {
  if (msg.status === 'refused') return null
  const regex = /【(20\d{2})版(?:培养方案)?】\s*\n?/g
  const matches = Array.from(msg.content.matchAll(regex))
  if (matches.length < 2) return null

  const cols: CompareCol[] = []
  for (let i = 0; i < matches.length; i++) {
    const g = Number(matches[i][1])
    const start = (matches[i].index || 0) + matches[i][0].length
    const end = i + 1 < matches.length ? matches[i + 1].index || msg.content.length : msg.content.length
    const body = msg.content.slice(start, end).trim()
    const scopedCites = msg.citations.filter((c) => c.version_group === g || c.grade === g)
    cols.push({ grade: g, text: body, citations: scopedCites })
  }
  return cols
}

/** 将问答 Markdown 文本安全渲染为 HTML */
function formatAnswerHtml(text: string): string {
  return renderMarkdownHtml(text || '')
}

/** 打开右侧原文证据抽屉定位指定切片 */
function openEvidence(chunkId: number) {
  drawerChunkId.value = chunkId
  drawerVisible.value = true
}

/** 事件委托：拦截回答正文中的 `.cite-sup` [n] 按钮点击并定位对应版本组的引用切片 */
function handleCitationClickDelegate(ev: MouseEvent) {
  const target = ev.target as HTMLElement | null
  if (!target) return
  const btn = target.closest('.cite-sup') as HTMLElement | null
  if (!btn) return
  const idxNum = Number(btn.dataset.citeIdx)
  if (!idxNum) return

  const msgEl = btn.closest('.msg-row')
  if (!msgEl) return
  const rowIndex = Array.from(msgEl.parentElement?.children || []).indexOf(msgEl)
  const msg = messages.value[rowIndex]
  if (!msg) return

  const groupEl = btn.closest('[data-version-group]') as HTMLElement | null
  const groupGrade = groupEl ? Number(groupEl.dataset.versionGroup) : null

  const found =
    (groupGrade
      ? msg.citations.find((c) => c.index === idxNum && (c.version_group === groupGrade || c.grade === groupGrade))
      : null) ||
    msg.citations.find((c) => c.index === idxNum) ||
    msg.citations[0]

  if (found) {
    openEvidence(found.chunk_id)
  }
}
</script>

<style scoped>
/* 问答页整体双栏布局（左侧口径与会话栏 + 右侧消息流与输入框） */
.chat-layout {
  display: flex;
  height: 100%;
  max-width: 1440px;
  margin: 0 auto;
  background: var(--background);
  border-left: 1px solid var(--border);
  border-right: 1px solid var(--border);
}

.chat-sidebar {
  width: 288px;
  flex-shrink: 0;
  border-right: 1px solid var(--border);
  background: var(--muted);
  display: flex;
  flex-direction: column;
  padding: 16px;
  gap: 12px;
}

.profile-card {
  background: var(--background);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
}

.card-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--foreground);
  margin-bottom: 10px;
}

.field-group {
  margin-bottom: 10px;
}

.field-label {
  display: block;
  font-size: 12px;
  color: var(--muted-foreground);
  margin-bottom: 4px;
}

.quick-ym-row {
  margin-top: 6px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.ym-chip {
  cursor: pointer;
}

.version-banner {
  padding: 7px 10px;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.4;
}

.version-banner.ok {
  background: var(--muted);
  color: var(--primary);
  border: 1px solid var(--border);
}

.version-banner.error {
  background: var(--el-color-danger-light-9);
  color: var(--danger-text);
  border: 1px solid var(--el-color-danger-light-5);
}

.credit-link-box {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  font-size: 12px;
  color: var(--foreground);
}

.credit-link-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
}

.mini-link {
  color: var(--primary);
  text-decoration: none;
  white-space: nowrap;
  flex-shrink: 0;
  margin-left: 8px;
}

.sessions-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  font-weight: 600;
  color: var(--muted-foreground);
}

.sessions-list {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-height: 0;
}

.session-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border-radius: 8px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background-color var(--dur-fast) var(--ease-standard), color var(--dur-fast) var(--ease-standard);
}

.session-item:hover {
  background: var(--border);
}

.session-item.active {
  background: var(--muted);
  border-color: var(--border);
  color: var(--primary);
  font-weight: 600;
}

.session-title {
  background: transparent;
  border: 0;
  text-align: left;
  cursor: pointer;
  color: inherit;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding-right: 6px;
}

.empty-sessions {
  font-size: 12px;
  color: var(--muted-foreground);
  text-align: center;
  padding: 20px 0;
}

.chat-stage {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.messages-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px;
}

.welcome-panel {
  max-width: 760px;
  margin: 48px auto 24px;
}

.welcome-title {
  font: 600 32px/1.3 var(--font-editorial);
  margin: 0 0 12px;
}

.welcome-desc {
  font-size: 14px;
  color: var(--muted-foreground);
  line-height: 1.75;
  margin: 0 0 32px;
}

.demo-grid { border-top: 1px solid var(--border); }

.demo-card {
  display: grid;
  width: 100%;
  grid-template-columns: 104px 1fr 20px;
  align-items: center;
  text-align: left;
  gap: 4px 16px;
  border: 0;
  border-bottom: 1px solid var(--border);
  padding: 16px 8px;
  color: var(--foreground);
  background: transparent;
  cursor: pointer;
}

.demo-card:hover { background: var(--muted); }
.demo-tag, .demo-sub { color: var(--muted-foreground); font-size: 13px; }
.demo-q { font-size: 16px; font-weight: 600; }
.demo-sub { grid-column: 2; line-height: 1.6; }
.demo-card::after { content: '↗'; grid-area: 1 / 3; }

.messages-list {
  display: flex;
  flex-direction: column;
  gap: 18px;
  max-width: 760px;
  margin: 0 auto;
}

.msg-row {
  display: flex;
  flex-direction: column;
}

.msg-row.user {
  align-items: flex-end;
}

.user-bubble {
  max-width: 78%;
  background: var(--primary);
  color: var(--primary-foreground);
  padding: 10px 14px;
  border-radius: 12px 12px 2px 12px;
  font-size: 14px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.assistant-bubble { width: 100%; overflow-wrap: anywhere; }

.stage-bar {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--primary);
  background: var(--muted);
  padding: 4px 10px;
  border-radius: 999px;
  margin-bottom: 10px;
}

/* 助手回答区 Markdown 渲染样式（配合 utils/markdown.ts 输出类名） */
.answer-html {
  font-size: 14px;
  line-height: 1.75;
  color: var(--foreground);
}

.answer-html :deep(.md-h1) {
  font-size: 17px;
  font-weight: 700;
  color: var(--foreground);
  margin: 12px 0 8px;
  padding-bottom: 4px;
  border-bottom: 2px solid var(--border);
}

.answer-html :deep(.md-h2) {
  font-size: 16px;
  font-weight: 700;
  color: var(--primary);
  margin: 12px 0 6px;
}

.answer-html :deep(.md-h3),
.answer-html :deep(.md-h4) {
  font-size: 15px;
  font-weight: 700;
  color: var(--foreground);
  margin: 10px 0 6px;
  padding-left: 8px;
  border-left: 3px solid var(--primary);
}

.answer-html :deep(.md-p) {
  margin: 6px 0;
}

.answer-html :deep(.md-quote) {
  margin: 8px 0;
  padding: 9px 12px;
  background: var(--muted);
  border-left: 4px solid var(--primary);
  border-radius: 0 8px 8px 0;
  color: var(--primary);
  line-height: 1.65;
}

.answer-html :deep(.md-mark) {
  background: #fef08a;
  color: #854d0e;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 4px;
}

.answer-html :deep(.md-strong) {
  font-weight: 700;
  color: var(--foreground);
}

.answer-html :deep(.md-code) {
  background: var(--border);
  color: var(--foreground);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 13px;
  font-family: var(--font-mono);
}

.answer-html :deep(.md-table-wrap) {
  width: 100%;
  overflow-x: auto;
  margin: 10px 0;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--background);
}

.answer-html :deep(.md-table) {
  width: 100%;
  min-width: max-content;
  border-collapse: collapse;
  font-size: 13px;
  line-height: 1.55;
}

.answer-html :deep(.md-table th) {
  background: var(--muted);
  color: var(--foreground);
  font-weight: 700;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  border-right: 1px solid var(--border);
  white-space: nowrap;
}

.answer-html :deep(.md-table td) {
  padding: 7px 10px;
  border-bottom: 1px solid var(--border);
  border-right: 1px solid var(--muted);
  color: var(--foreground);
  vertical-align: top;
  word-break: keep-all;
}

.answer-html :deep(.md-table th:last-child),
.answer-html :deep(.md-table td:last-child) {
  border-right: none;
}

.answer-html :deep(.md-table tbody tr:nth-child(even)) {
  background: var(--muted);
}

.answer-html :deep(.md-table tbody tr:last-child td) {
  border-bottom: none;
}

.answer-html :deep(.md-list) {
  margin: 6px 0;
  padding-left: 20px;
}

.answer-html :deep(.md-list li) {
  margin: 3px 0;
}

.answer-html :deep(.md-hr) {
  border: none;
  border-top: 1px dashed var(--border);
  margin: 10px 0;
}

.refusal-card {
  background: var(--el-color-danger-light-9);
  border: 1px solid var(--el-color-danger-light-5);
  border-radius: 8px;
  padding: 12px 14px;
}

.refusal-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.refusal-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--danger-text);
}

.refusal-body {
  font-size: 14px;
  color: var(--danger-text);
  line-height: 1.6;
}

.refusal-sub,
.refusal-scope {
  margin-top: 6px;
  font-size: 13px;
  color: var(--danger-text);
}

.compare-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}

@media (max-width: 900px) {
  .compare-grid {
    grid-template-columns: 1fr;
  }
}

.compare-col {
  background: var(--background);
  border: 1px solid var(--muted);
  border-radius: 8px;
  padding: 12px;
  min-width: 0;
  overflow-x: hidden;
}

.compare-col .answer-html {
  min-width: 0;
  overflow-wrap: anywhere;
}

.compare-col-head {
  margin-bottom: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--muted);
}

.col-cites {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.citations-wrap {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
}

.citations-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--muted-foreground);
  margin-bottom: 8px;
}

.citations-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(260px, 100%), 1fr));
  gap: 8px;
}

.cite-card {
  text-align: left;
  color: inherit;
  min-width: 0;
  background: var(--background);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 9px 11px;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease-standard), color var(--dur-fast) var(--ease-standard);
}

.cite-card:hover {
  border-color: var(--primary);
  box-shadow: 0 2px 6px rgba(59, 130, 246, 0.12);
}

.cite-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}

.cite-badge {
  font-weight: 700;
  color: var(--primary);
  font-size: 13px;
}

.cite-doc {
  font-size: 12px;
  font-weight: 600;
  color: var(--foreground);
}

.cite-page {
  font-size: 12px;
  color: var(--muted-foreground);
}

.cite-path {
  font-size: 12px;
  color: var(--muted-foreground);
  margin-bottom: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cite-snippet {
  font-size: 12px;
  color: var(--muted-foreground);
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.msg-meta-bar {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.meta-pills {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.debug-panel {
  margin-top: 10px;
  background: var(--background);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 13px;
}

.debug-line {
  margin-bottom: 4px;
  color: var(--foreground);
}

.composer-box {
  border-top: 1px solid var(--border);
  padding: 10px 24px 14px;
  background: var(--background);
}

.quick-ask-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.quick-ask-label {
  font-size: 12px;
  color: var(--muted-foreground);
}

.quick-ask-chip {
  cursor: pointer;
}

.composer-controls {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.composer-hint {
  font-size: 12px;
  color: var(--muted-foreground);
}

.composer-input-row {
  display: flex;
  gap: 10px;
  align-items: flex-end;
}

.send-btn {
  height: 54px;
  min-width: 82px;
}

.sidebar-toggle { display: none; }
.chat-sidebar { overflow-y: auto; }
.chat-stage, .messages-scroll { min-height: 0; min-width: 0; }
.composer-box { width: min(100%, 808px); margin: 0 auto; }
@media (max-width: 760px) {
  .chat-layout { flex-direction: column; position: relative; overflow: clip; }
  .sidebar-toggle {
    display: block;
    padding: 12px;
    border: none;
    background: var(--muted);
    color: var(--foreground);
  }
  .sidebar-toggle { height: 48px; flex: none; }
  .chat-sidebar {
    position: absolute;
    inset: 48px 0 0;
    width: 100%;
    z-index: 2;
    visibility: hidden;
    transform: translateX(-100%);
    transition: transform var(--dur-slow) var(--ease-standard), visibility 0s var(--dur-slow);
  }
  .chat-sidebar.open {
    visibility: visible;
    transform: translateX(0);
    transition-delay: 0s;
  }
  .chat-stage {
    transition: opacity var(--dur-base) var(--ease-standard), visibility 0s var(--dur-base);
  }
  .chat-sidebar.open + .chat-stage { visibility: hidden; opacity: 0; pointer-events: none; }
  .chat-sidebar:not(.open) + .chat-stage { transition-delay: 0s; }
  .composer-hint { display: none; }
  .messages-scroll, .composer-box { padding: 12px 16px; }
  .welcome-panel { margin: 16px auto; }
  .welcome-title { font-size: 24px; }
  .demo-card { grid-template-columns: 1fr 20px; }
  .demo-card::after { grid-area: 1 / 2; }
  .demo-sub, .demo-q { grid-column: 1; }
  .send-btn { min-width: 60px; }
}
</style>
