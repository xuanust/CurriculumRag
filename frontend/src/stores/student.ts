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

export interface LocalSessionItem {
  sessionKey: string
  major: string
  enrollmentYm: string | null
  grade: number | null
  title: string
  createdAt: string
}

const storageKey = (uid: number) => `crag_student_state_v3_u${uid}`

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

function loadUserCache(uid: number): Partial<PersistedStudentState> {
  try {
    const raw = localStorage.getItem(storageKey(uid))
    return raw ? (JSON.parse(raw) as Partial<PersistedStudentState>) : {}
  } catch {
    return {}
  }
}

export const useStudentStore = defineStore('student', () => {
  const boundUserId = ref<number | null>(null)
  const studentHash = ref<string>('')

  const major = ref<string>('软件工程')
  const enrollmentYm = ref<string>('2024-09')
  const resolvedGrade = ref<number | null>(2024)
  const availableGrades = ref<number[]>([2020, 2024])
  const versionRules = ref<VersionRuleItem[]>([])
  const availableMajors = ref<string[]>(['软件工程'])

  const transcriptRows = ref<PasteTranscriptRow[]>([])
  const manualOverrides = ref<Record<string, string>>({})
  const creditSummary = ref<CreditAnalyzeResponse | null>(null)

  const sessions = ref<LocalSessionItem[]>([])
  const activeSessionKey = ref<string | null>(null)
  const attachCreditToChat = ref<boolean>(true)
  const versionMissingError = ref<string | null>(null)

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
      // keep fallback
    }
  }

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
      // preserve current state on transient failure
    }
  }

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
      // preserve current state on transient failure
    }
  }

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

  async function ensureActiveSession() {
    if (!activeSessionKey.value) {
      await createSessionForProfile(major.value, enrollmentYm.value)
    }
  }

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

  async function removeSession(sessionKey: string) {
    try {
      await apiFetch(`/api/chat/sessions/${encodeURIComponent(sessionKey)}`, {
        method: 'DELETE',
      })
    } catch {
      // proceed removing local reference if already gone
    }
    sessions.value = sessions.value.filter((s) => s.sessionKey !== sessionKey)
    if (activeSessionKey.value === sessionKey) {
      activeSessionKey.value = sessions.value[0]?.sessionKey || null
    }
  }

  async function clearCreditOnly() {
    try {
      await apiFetch('/api/credit/transcript', { method: 'DELETE' })
    } catch {
      // ignore transient error
    }
    transcriptRows.value = []
    manualOverrides.value = {}
    creditSummary.value = null
  }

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
