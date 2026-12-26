/**
 * 学生端学习口径、会话与成绩单状态 Store（Pinia）
 * - 职责：按用户 ID 隔离缓存与同步专业、入学年月映射版本、历史会话列表、已导入成绩单、手动归集覆盖及学分分析结果；提供一键清除隐私数据能力。
 * - 关联接口：`/api/documents`、`/api/chat/sessions`、`/api/credit/latest`、`/api/credit/transcript`。
 * - 上下游依赖：依赖 `api/http.ts` 与 `types/api.ts`；由 `App.vue` 绑定登录用户，供 `ChatView.vue`、`CreditView.vue`、`UserProfileDialog.vue` 共享。
 */
import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import { apiFetch } from '@/api/http'
import type {
  CreateSessionResponse,
  CreditAnalyzeResponse,
  DocumentSummary,
  LatestCreditResponse,
  PasteTranscriptRow,
  SessionListItem,
  UserProfile,
  VersionRuleItem,
} from '@/types/api'

/** 前端展示与切换使用的会话摘要项 */
export interface LocalSessionItem {
  sessionKey: string
  major: string
  enrollmentYm: string | null
  grade: number | null
  title: string
  createdAt: string
}

// 按用户 ID 分槽的本地缓存键，防止多账号切换串数据
const storageKey = (uid: number) => `crag_student_state_v3_u${uid}`

/** 持久化至 localStorage 的学生端状态快照结构 */
interface PersistedStudentState {
  major: string
  enrollmentYm: string
  resolvedGrade: number | null
  availableGrades: number[]
  versionRules: VersionRuleItem[]
  transcriptRows: PasteTranscriptRow[]
  manualOverrides: Record<string, string>
  creditSummary: CreditAnalyzeResponse | null
  sessions: LocalSessionItem[]
  activeSessionKey: string | null
  attachCreditToChat: boolean
}

/** 读取指定用户的本地状态缓存，解析失败时返回空对象 */
function loadUserCache(uid: number): Partial<PersistedStudentState> {
  try {
    const raw = localStorage.getItem(storageKey(uid))
    return raw ? (JSON.parse(raw) as Partial<PersistedStudentState>) : {}
  } catch {
    return {}
  }
}

/** 学生端问答与学分分析共享 Store */
export const useStudentStore = defineStore('student', () => {
  /** 当前绑定的登录用户 ID 与传给后端的隔离标识 `uid_<id>` */
  const boundUserId = ref<number | null>(null)
  const studentHash = ref<string>('')

  // 培养方案适用口径状态（专业 + 入学年月自动映射方案版本）
  const major = ref<string>('软件工程')
  const enrollmentYm = ref<string>('2024-09')
  const resolvedGrade = ref<number | null>(2024)
  const availableGrades = ref<number[]>([2020, 2024])
  const versionRules = ref<VersionRuleItem[]>([])
  const availableMajors = ref<string[]>(['软件工程'])

  // 成绩单导入、人工归集覆盖及汇总结果
  const transcriptRows = ref<PasteTranscriptRow[]>([])
  const manualOverrides = ref<Record<string, string>>({})
  const creditSummary = ref<CreditAnalyzeResponse | null>(null)

  // 会话列表、当前会话与提问携带成绩上下文开关
  const sessions = ref<LocalSessionItem[]>([])
  const activeSessionKey = ref<string | null>(null)
  const attachCreditToChat = ref<boolean>(true)
  const versionMissingError = ref<string | null>(null)

  /** 将当前用户学生端状态写入 localStorage（会话最多保留 30 条） */
  function persist() {
    if (boundUserId.value === null) return
    const payload: PersistedStudentState = {
      major: major.value,
      enrollmentYm: enrollmentYm.value,
      resolvedGrade: resolvedGrade.value,
      availableGrades: availableGrades.value,
      versionRules: versionRules.value,
      transcriptRows: transcriptRows.value,
      manualOverrides: manualOverrides.value,
      creditSummary: creditSummary.value,
      sessions: sessions.value.slice(0, 30),
      activeSessionKey: activeSessionKey.value,
      attachCreditToChat: attachCreditToChat.value,
    }
    localStorage.setItem(storageKey(boundUserId.value), JSON.stringify(payload))
  }

  /** 深度监听关键状态变更并自动持久化到当前用户命名空间 */
  watch(
    [
      major,
      enrollmentYm,
      resolvedGrade,
      availableGrades,
      versionRules,
      transcriptRows,
      manualOverrides,
      creditSummary,
      sessions,
      activeSessionKey,
      attachCreditToChat,
    ],
    persist,
    { deep: true },
  )

  /** 登出或切换账号前清空内存中的学生端状态 */
  function resetInMemoryState() {
    boundUserId.value = null
    studentHash.value = ''
    major.value = '软件工程'
    enrollmentYm.value = '2024-09'
    resolvedGrade.value = 2024
    availableGrades.value = [2020, 2024]
    versionRules.value = []
    transcriptRows.value = []
    manualOverrides.value = {}
    creditSummary.value = null
    sessions.value = []
    activeSessionKey.value = null
    attachCreditToChat.value = true
    versionMissingError.value = null
  }

  /** 从在线文档列表提取可用专业集合 */
  async function refreshAvailableMajors() {
    try {
      const docs = await apiFetch<DocumentSummary[]>('/api/documents')
      const set = new Set<string>(docs.map((d) => d.major).filter(Boolean))
      if (set.size > 0) {
        availableMajors.value = Array.from(set)
        if (!set.has(major.value)) {
          major.value = availableMajors.value[0]
        }
      }
    } catch {
      // 拉取失败时保留当前兜底专业列表
    }
  }

  /** 拉取服务端保存的当前账号历史会话列表并修正当前选中会话 */
  async function loadServerSessions() {
    if (boundUserId.value === null) return
    try {
      const list = await apiFetch<SessionListItem[]>('/api/chat/sessions')
      sessions.value = list.map((s) => ({
        sessionKey: s.session_key,
        major: s.major,
        enrollmentYm: s.enrollment_ym,
        grade: s.grade,
        title: s.title,
        createdAt: s.created_at,
      }))
      if (
        activeSessionKey.value &&
        !sessions.value.some((s) => s.sessionKey === activeSessionKey.value)
      ) {
        activeSessionKey.value = sessions.value[0]?.sessionKey || null
      } else if (!activeSessionKey.value && sessions.value.length > 0) {
        activeSessionKey.value = sessions.value[0].sessionKey
      }
    } catch {
      // 瞬时网络失败时保留现有会话状态
    }
  }

  /** 拉取服务端最近一次保存的成绩单与学分汇总结果 */
  async function loadServerCredit() {
    if (boundUserId.value === null) return
    try {
      const res = await apiFetch<LatestCreditResponse>('/api/credit/latest')
      if (res.has_data) {
        transcriptRows.value = res.rows || []
        creditSummary.value = res.summary || null
      } else if (transcriptRows.value.length === 0) {
        creditSummary.value = null
      }
    } catch {
      // 瞬时网络失败时保留现有成绩单状态
    }
  }

  /** 绑定指定登录用户：先恢复本地缓存，再并发向服务端同步最新专业、会话与成绩数据 */
  async function bindToUser(user: UserProfile) {
    if (boundUserId.value === user.id) {
      return
    }
    resetInMemoryState()
    const cached = loadUserCache(user.id)
    const hasCache = Object.keys(cached).length > 0

    boundUserId.value = user.id
    studentHash.value = `uid_${user.id}`

    major.value = cached.major || user.default_major || '软件工程'
    enrollmentYm.value = cached.enrollmentYm || user.default_enrollment_ym || '2024-09'
    resolvedGrade.value = cached.resolvedGrade ?? 2024
    availableGrades.value = cached.availableGrades || [2020, 2024]
    versionRules.value = cached.versionRules || []
    transcriptRows.value = cached.transcriptRows || []
    manualOverrides.value = cached.manualOverrides || {}
    creditSummary.value = cached.creditSummary || null
    sessions.value = cached.sessions || []
    activeSessionKey.value = cached.activeSessionKey || null
    attachCreditToChat.value = cached.attachCreditToChat ?? true

    if (!hasCache) {
      if (user.default_major) major.value = user.default_major
      if (user.default_enrollment_ym) enrollmentYm.value = user.default_enrollment_ym
    }

    await Promise.all([refreshAvailableMajors(), loadServerSessions(), loadServerCredit()])
  }

  /** 按专业与入学年月创建新会话，并同步后端解析出的适用培养方案版本 */
  async function createSessionForProfile(
    targetMajor = major.value,
    targetYm = enrollmentYm.value,
    label = 'web',
  ): Promise<CreateSessionResponse | null> {
    major.value = targetMajor
    enrollmentYm.value = targetYm
    versionMissingError.value = null

    try {
      const res = await apiFetch<CreateSessionResponse>('/api/chat/sessions', {
        method: 'POST',
        body: {
          major: targetMajor,
          enrollment_ym: targetYm,
          client_label: label,
        },
      })
      resolvedGrade.value = res.grade
      availableGrades.value = res.available_grades
      versionRules.value = res.version_rules
      const item: LocalSessionItem = {
        sessionKey: res.session_key,
        major: res.major,
        enrollmentYm: res.enrollment_ym,
        grade: res.grade,
        title: `${res.major} · ${res.enrollment_ym || ''}（${res.grade}版）`,
        createdAt: res.created_at,
      }
      sessions.value = [
        item,
        ...sessions.value.filter((s) => s.sessionKey !== res.session_key),
      ]
      activeSessionKey.value = res.session_key
      return res
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : '当前入学年月暂无可用培养方案'
      resolvedGrade.value = null
      versionMissingError.value = msg
      activeSessionKey.value = null
      return null
    }
  }

  /** 确保当前存在激活会话，无会话时按当前口径自动新建 */
  async function ensureActiveSession() {
    if (!activeSessionKey.value) {
      await createSessionForProfile(major.value, enrollmentYm.value)
    }
  }

  /** 首问发送后将默认版本标题替换为问题摘要 */
  function updateSessionTitle(sessionKey: string, firstQuestion: string) {
    const idx = sessions.value.findIndex((s) => s.sessionKey === sessionKey)
    if (idx >= 0) {
      const shortQ = firstQuestion.trim().slice(0, 18)
      const s = sessions.value[idx]
      if (s.title.includes('版）') && shortQ) {
        sessions.value[idx] = {
          ...s,
          title: `${shortQ}${firstQuestion.length > 18 ? '…' : ''} (${s.grade ?? ''}版)`,
        }
      }
    }
  }

  /** 删除服务端与本地指定会话，必要时回退选中首条剩余会话 */
  async function removeSession(sessionKey: string) {
    try {
      await apiFetch(`/api/chat/sessions/${encodeURIComponent(sessionKey)}`, {
        method: 'DELETE',
      })
    } catch {
      // 服务端记录可能已不存在，继续移除本地引用
    }
    sessions.value = sessions.value.filter((s) => s.sessionKey !== sessionKey)
    if (activeSessionKey.value === sessionKey) {
      activeSessionKey.value = sessions.value[0]?.sessionKey || null
    }
  }

  /** 仅清空当前账号成绩单、手动归集覆盖与分析摘要 */
  async function clearCreditOnly() {
    try {
      await apiFetch('/api/credit/transcript', { method: 'DELETE' })
    } catch {
      // 忽略瞬时请求异常，仍清空前端暂存
    }
    transcriptRows.value = []
    manualOverrides.value = {}
    creditSummary.value = null
  }

  /** 一键清除当前账号全部隐私数据（服务端与本地的成绩记录、所有会话），并新建空白会话 */
  async function wipeLocalPrivacyData() {
    const keysToDelete = sessions.value.map((s) => s.sessionKey)
    await Promise.allSettled([
      apiFetch('/api/credit/transcript', { method: 'DELETE' }),
      ...keysToDelete.map((key) =>
        apiFetch(`/api/chat/sessions/${encodeURIComponent(key)}`, { method: 'DELETE' }),
      ),
    ])

    transcriptRows.value = []
    manualOverrides.value = {}
    creditSummary.value = null
    sessions.value = []
    activeSessionKey.value = null
    if (boundUserId.value !== null) {
      localStorage.removeItem(storageKey(boundUserId.value))
    }
    await createSessionForProfile(major.value, enrollmentYm.value)
  }

  return {
    boundUserId,
    major,
    enrollmentYm,
    resolvedGrade,
    availableGrades,
    versionRules,
    availableMajors,
    studentHash,
    transcriptRows,
    manualOverrides,
    creditSummary,
    sessions,
    activeSessionKey,
    attachCreditToChat,
    versionMissingError,
    resetInMemoryState,
    bindToUser,
    refreshAvailableMajors,
    loadServerSessions,
    loadServerCredit,
    createSessionForProfile,
    ensureActiveSession,
    updateSessionTitle,
    removeSession,
    clearCreditOnly,
    wipeLocalPrivacyData,
  }
})
