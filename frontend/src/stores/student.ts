import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import { apiFetch } from '@/api/http'
import type {
  CreateSessionResponse,
  CreditAnalyzeResponse,
  DocumentSummary,
  PasteTranscriptRow,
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

const STORAGE_KEY = 'crag_student_state_v2'

function generateStudentHash(): string {
  const bytes = new Uint8Array(6)
  crypto.getRandomValues(bytes)
  const hex = Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
  return `stu_${hex}`
}

interface PersistedStudentState {
  major: string
  enrollmentYm: string
  resolvedGrade: number | null
  availableGrades: number[]
  versionRules: VersionRuleItem[]
  studentHash: string
  transcriptRows: PasteTranscriptRow[]
  manualOverrides: Record<string, string>
  creditSummary: CreditAnalyzeResponse | null
  sessions: LocalSessionItem[]
  activeSessionKey: string | null
  attachCreditToChat: boolean
}

function loadInitialState(): Partial<PersistedStudentState> {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    return raw ? (JSON.parse(raw) as Partial<PersistedStudentState>) : {}
  } catch {
    return {}
  }
}

export const useStudentStore = defineStore('student', () => {
  const init = loadInitialState()

  const major = ref<string>(init.major || '软件工程')
  const enrollmentYm = ref<string>(init.enrollmentYm || '2024-09')
  const resolvedGrade = ref<number | null>(init.resolvedGrade ?? 2024)
  const availableGrades = ref<number[]>(init.availableGrades || [2020, 2024])
  const versionRules = ref<VersionRuleItem[]>(init.versionRules || [])
  const availableMajors = ref<string[]>(['软件工程'])

  const studentHash = ref<string>(init.studentHash || generateStudentHash())
  const transcriptRows = ref<PasteTranscriptRow[]>(init.transcriptRows || [])
  const manualOverrides = ref<Record<string, string>>(init.manualOverrides || {})
  const creditSummary = ref<CreditAnalyzeResponse | null>(init.creditSummary || null)

  const sessions = ref<LocalSessionItem[]>(init.sessions || [])
  const activeSessionKey = ref<string | null>(init.activeSessionKey || null)
  const attachCreditToChat = ref<boolean>(init.attachCreditToChat ?? true)
  const versionMissingError = ref<string | null>(null)

  function persist() {
    const payload: PersistedStudentState = {
      major: major.value,
      enrollmentYm: enrollmentYm.value,
      resolvedGrade: resolvedGrade.value,
      availableGrades: availableGrades.value,
      versionRules: versionRules.value,
      studentHash: studentHash.value,
      transcriptRows: transcriptRows.value,
      manualOverrides: manualOverrides.value,
      creditSummary: creditSummary.value,
      sessions: sessions.value.slice(0, 30),
      activeSessionKey: activeSessionKey.value,
      attachCreditToChat: attachCreditToChat.value,
    }
    localStorage.setItem(STORAGE_KEY, JSON.stringify(payload))
  }

  watch(
    [
      major,
      enrollmentYm,
      resolvedGrade,
      availableGrades,
      versionRules,
      studentHash,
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
      // Create an unmapped placeholder session key cleared so user knows version is invalid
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

  function removeSession(sessionKey: string) {
    sessions.value = sessions.value.filter((s) => s.sessionKey !== sessionKey)
    if (activeSessionKey.value === sessionKey) {
      activeSessionKey.value = sessions.value[0]?.sessionKey || null
    }
  }

  function clearCreditOnly() {
    transcriptRows.value = []
    manualOverrides.value = {}
    creditSummary.value = null
    studentHash.value = generateStudentHash()
  }

  async function wipeLocalPrivacyData() {
    transcriptRows.value = []
    manualOverrides.value = {}
    creditSummary.value = null
    sessions.value = []
    activeSessionKey.value = null
    studentHash.value = generateStudentHash()
    localStorage.removeItem(STORAGE_KEY)
    await createSessionForProfile(major.value, enrollmentYm.value)
  }

  return {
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
    refreshAvailableMajors,
    createSessionForProfile,
    ensureActiveSession,
    updateSessionTitle,
    removeSession,
    clearCreditOnly,
    wipeLocalPrivacyData,
  }
})
