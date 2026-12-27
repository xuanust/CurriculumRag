<!--
  管理后台 - 用户与主管理员密钥管理视图
  路由：`/admin/users`（仅 super_admin 角色可访问）
  职责：展示与治理主管理员注册密钥（显隐切换、复制、随机重置、RSA-OAEP 加密自定义新密钥），以及全量用户账号检索、角色筛选、禁用/启用与删除。
  关联接口：`GET/PUT /api/admin/auth/register-key`、`GET /api/admin/auth/users`、`PATCH /api/admin/auth/users/{id}/status`、`DELETE /api/admin/auth/users/{id}`。
  上下游依赖：依赖 `api/http.ts`、`utils/crypto.ts`、`stores/auth.ts` 与 `types/api.ts`。
-->
<template>
  <div class="page-container">
    <h1>账号与权限</h1>
    <!-- 卡片 1：主管理员注册密钥治理 -->
    <el-card shadow="never" class="section-card">
      <template #header>
        <div class="card-header">
          <div class="header-title">
            <el-icon><Key /></el-icon>
            <span>主管理员注册密钥管理</span>
            <el-tag size="small" type="danger">super_admin 专属</el-tag>
          </div>
          <div class="header-actions">
            <el-button size="small" :loading="keyLoading" @click="loadRegisterKey">
              刷新
            </el-button>
            <el-button size="small" type="warning" plain @click="openCustomKeyDialog">
              自定义新密钥
            </el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :loading="rotating"
              @click="handleRandomRotate"
            >
              一键随机重置密钥
            </el-button>
          </div>
        </div>
      </template>

      <el-alert
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 16px"
        title="注册普通管理员账号时必须提供此密钥；密钥在数据库中以 AES-256-GCM 加密存储，重置后旧密钥立即失效。"
      />

      <div class="key-panel">
        <div class="key-display-row">
          <span class="key-label">当前注册密钥：</span>
          <code class="key-value">
            {{ keyVisible ? registerKeyInfo?.register_key || '-' : '••••••••••••••••••••' }}
          </code>
          <el-button size="small" plain @click="keyVisible = !keyVisible">
            <el-icon style="margin-right: 4px">
              <Hide v-if="keyVisible" />
              <View v-else />
            </el-icon>
            {{ keyVisible ? '隐藏' : '显示' }}
          </el-button>
          <el-button
            size="small"
            type="primary"
            plain
            :disabled="!registerKeyInfo?.register_key"
            @click="copyRegisterKey"
          >
            <el-icon style="margin-right: 4px"><CopyDocument /></el-icon>
            复制密钥
          </el-button>
        </div>

        <div class="key-meta">
          <span>最近更新人：<strong>{{ registerKeyInfo?.updated_by_username || '系统初始化' }}</strong></span>
          <span>更新时间：<strong>{{ formatTime(registerKeyInfo?.updated_at || null) }}</strong></span>
        </div>
      </div>
    </el-card>

    <!-- 卡片 2：全量账号列表、筛选与状态/删除管理 -->
    <el-card shadow="never" class="section-card" style="margin-top: 16px">
      <template #header>
        <div class="card-header">
          <div class="header-title">
            <el-icon><User /></el-icon>
            <span>全量账号与权限管理</span>
            <el-tag size="small" type="info">共 {{ userTotal }} 个账号</el-tag>
          </div>
          <div class="filter-bar">
            <el-select
              v-model="roleFilter"
              clearable
              placeholder="全部角色"
              size="small"
              style="width: 140px"
              @change="loadUsers"
            >
              <el-option label="普通用户 (user)" value="user" />
              <el-option label="管理员 (admin)" value="admin" />
              <el-option label="主管理员 (super_admin)" value="super_admin" />
            </el-select>
            <el-input
              v-model="keyword"
              clearable
              size="small"
              placeholder="搜索用户名或昵称"
              style="width: 200px"
              @keyup.enter="loadUsers"
              @clear="loadUsers"
            />
            <el-button size="small" type="primary" plain :loading="usersLoading" @click="loadUsers">
              查询
            </el-button>
          </div>
        </div>
      </template>

      <el-table :data="users" v-loading="usersLoading" border stripe size="small">
        <el-table-column prop="id" label="ID" width="60" align="center" />
        <el-table-column prop="username" label="用户名" min-width="130" />
        <el-table-column label="昵称" min-width="110">
          <template #default="{ row }">
            {{ row.display_name || '-' }}
          </template>
        </el-table-column>
        <el-table-column label="角色" width="120" align="center">
          <template #default="{ row }">
            <el-tag
              size="small"
              :type="
                row.role === 'super_admin'
                  ? 'danger'
                  : row.role === 'admin'
                    ? 'warning'
                    : 'primary'
              "
            >
              {{
                row.role === 'super_admin'
                  ? '主管理员'
                  : row.role === 'admin'
                    ? '管理员'
                    : '普通用户'
              }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="默认专业 / 入学年月" min-width="180">
          <template #default="{ row }">
            <span v-if="row.default_major || row.default_enrollment_ym">
              {{ row.default_major || '-' }} / {{ row.default_enrollment_ym || '-' }}
            </span>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110" align="center">
          <template #default="{ row }">
            <el-tag v-if="!row.is_active" size="small" type="info">已禁用</el-tag>
            <el-tag v-else-if="isLocked(row.locked_until)" size="small" type="danger">
              锁定中
            </el-tag>
            <el-tag v-else size="small" type="success">正常</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="最近登录" width="160">
          <template #default="{ row }">
            {{ formatTime(row.last_login_at) }}
          </template>
        </el-table-column>
        <el-table-column label="注册时间" width="160">
          <template #default="{ row }">
            {{ formatTime(row.created_at) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="160" fixed="right" align="center">
          <template #default="{ row }">
            <el-button
              size="small"
              link
              :type="row.is_active ? 'warning' : 'success'"
              :disabled="isProtected(row)"
              @click="toggleUserStatus(row)"
            >
              {{ row.is_active ? '禁用' : '启用' }}
            </el-button>
            <el-button
              size="small"
              link
              type="danger"
              :disabled="isProtected(row)"
              @click="removeUser(row)"
            >
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 自定义主管理员注册密钥弹窗（经 RSA-OAEP 加密提交） -->
    <el-dialog
      v-model="customDialogVisible"
      title="自定义主管理员注册密钥"
      width="420px"
      :close-on-click-modal="false"
    >
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom: 16px"
        title="新密钥提交前将经 RSA-OAEP 加密传输，保存后旧密钥立即失效。"
      />
      <el-form label-position="top" @submit.prevent="submitCustomKey">
        <el-form-item label="新注册密钥（6–64 位）">
          <el-input
            v-model="customKeyInput"
            type="password"
            show-password
            placeholder="请输入新的主管理员注册密钥"
            autocomplete="off"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="customDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="rotating" @click="submitCustomKey">
          保存并启用
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CopyDocument, Hide, Key, User, View } from '@element-plus/icons-vue'
import { apiFetch } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import type { AdminUserItem, AdminUserListResponse, MasterKeyResponse } from '@/types/api'
import { withEncryptedPayload } from '@/utils/crypto'

const authStore = useAuthStore()

// 主管理员注册密钥显隐、加载/轮换状态与自定义密钥弹窗状态
const keyLoading = ref(false)
const rotating = ref(false)
const keyVisible = ref(false)
const registerKeyInfo = ref<MasterKeyResponse | null>(null)

const customDialogVisible = ref(false)
const customKeyInput = ref('')

// 全量用户表格、角色筛选与关键字搜索状态
const usersLoading = ref(false)
const users = ref<AdminUserItem[]>([])
const userTotal = ref(0)
const roleFilter = ref('')
const keyword = ref('')

/** 将 ISO 时间戳格式化为 `YYYY-MM-DD HH:mm:ss` */
function formatTime(iso: string | null): string {
  if (!iso) return '-'
  return iso.replace('T', ' ').slice(0, 19)
}

/** 判断账号登录锁定截止时间是否仍在未来 */
function isLocked(lockedUntil: string | null): boolean {
  if (!lockedUntil) return false
  const ts = Date.parse(lockedUntil)
  return !Number.isNaN(ts) && ts > Date.now()
}

/** 保护当前登录账号与所有主管理员账号，禁止在界面禁用或删除 */
function isProtected(row: AdminUserItem): boolean {
  return row.id === authStore.user?.id || row.role === 'super_admin'
}

/** 拉取当前生效的主管理员注册密钥及更新元信息 */
async function loadRegisterKey() {
  keyLoading.value = true
  try {
    registerKeyInfo.value = await apiFetch<MasterKeyResponse>('/api/admin/auth/register-key')
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '加载主管理员密钥失败')
  } finally {
    keyLoading.value = false
  }
}

/** 将当前注册密钥复制到剪贴板 */
async function copyRegisterKey() {
  const val = registerKeyInfo.value?.register_key
  if (!val) return
  try {
    await navigator.clipboard.writeText(val)
    ElMessage.success('注册密钥已复制到剪贴板')
  } catch {
    ElMessage.warning('当前浏览器不支持自动复制，请点击「显示」后手动复制')
  }
}

/** 二次确认后由后端一键随机重置注册密钥（旧密钥立即失效） */
async function handleRandomRotate() {
  try {
    await ElMessageBox.confirm(
      '重置后旧密钥将立即失效，后续管理员注册必须使用新密钥，是否继续？',
      '确认重置注册密钥',
      { type: 'warning', confirmButtonText: '确认重置', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  rotating.value = true
  try {
    const res = await apiFetch<MasterKeyResponse>('/api/admin/auth/register-key', {
      method: 'PUT',
      body: {},
    })
    registerKeyInfo.value = res
    keyVisible.value = true
    ElMessage.success('已生成新注册密钥，旧密钥已失效')
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '重置注册密钥失败')
  } finally {
    rotating.value = false
  }
}

/** 打开自定义注册密钥弹窗并清空上次输入 */
function openCustomKeyDialog() {
  customKeyInput.value = ''
  customDialogVisible.value = true
}

/** 校验长度后使用 RSA-OAEP 加密提交自定义注册密钥 */
async function submitCustomKey() {
  const trimmed = customKeyInput.value.trim()
  if (trimmed.length < 6 || trimmed.length > 64) {
    ElMessage.warning('自定义注册密钥长度需为 6–64 位')
    return
  }

  rotating.value = true
  try {
    const res = await withEncryptedPayload({ newKey: trimmed }, (keyId, encrypted) =>
      apiFetch<MasterKeyResponse>('/api/admin/auth/register-key', {
        method: 'PUT',
        body: {
          encrypted_new_key: encrypted.newKey,
          key_id: keyId,
        },
      }),
    )
    registerKeyInfo.value = res
    keyVisible.value = true
    customDialogVisible.value = false
    customKeyInput.value = ''
    ElMessage.success('自定义注册密钥已生效，旧密钥已失效')
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '更新自定义密钥失败')
  } finally {
    rotating.value = false
  }
}

/** 按角色与关键字筛选拉取全量用户列表 */
async function loadUsers() {
  usersLoading.value = true
  try {
    const params = new URLSearchParams()
    if (roleFilter.value) params.set('role', roleFilter.value)
    if (keyword.value.trim()) params.set('keyword', keyword.value.trim())
    const qs = params.toString()
    const res = await apiFetch<AdminUserListResponse>(
      `/api/admin/auth/users${qs ? `?${qs}` : ''}`,
    )
    users.value = res.items
    userTotal.value = res.total
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '加载用户列表失败')
  } finally {
    usersLoading.value = false
  }
}

/** 二次确认后启用或禁用目标账号（禁用会吊销其既有令牌） */
async function toggleUserStatus(row: AdminUserItem) {
  const nextActive = !row.is_active
  const actionText = nextActive ? '启用' : '禁用'
  try {
    await ElMessageBox.confirm(
      nextActive
        ? `确定启用账号「${row.username}」并清除登录锁定状态吗？`
        : `确定禁用账号「${row.username}」吗？禁用后该账号现有登录令牌将立即失效。`,
      `确认${actionText}账号`,
      { type: nextActive ? 'info' : 'warning', confirmButtonText: `确认${actionText}`, cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  try {
    await apiFetch(`/api/admin/auth/users/${row.id}/status`, {
      method: 'PATCH',
      body: { is_active: nextActive },
    })
    ElMessage.success(`账号「${row.username}」已${actionText}`)
    await loadUsers()
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : `${actionText}账号失败`)
  }
}

/** 二次确认后永久删除目标非受保护账号 */
async function removeUser(row: AdminUserItem) {
  try {
    await ElMessageBox.confirm(
      `确定永久删除账号「${row.username}」吗？此操作不可撤销。`,
      '确认删除账号',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  try {
    await apiFetch(`/api/admin/auth/users/${row.id}`, { method: 'DELETE' })
    ElMessage.success(`账号「${row.username}」已删除`)
    await loadUsers()
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '删除账号失败')
  }
}

// 页面挂载时并发加载注册密钥信息与用户列表
onMounted(() => {
  loadRegisterKey()
  loadUsers()
})
</script>

<style scoped>
/* 密钥展示面板、卡片头部与筛选栏布局样式 */
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.header-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: var(--foreground);
}

.header-actions,
.filter-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.key-panel {
  background: var(--muted);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
}

.key-display-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.key-label {
  font-size: 14px;
  color: var(--muted-foreground);
  font-weight: 500;
}

.key-value {
  background: var(--background);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 6px 12px;
  font-size: 14px;
  letter-spacing: 0.6px;
  color: var(--foreground);
  min-width: 220px;
}

.key-meta {
  margin-top: 12px;
  display: flex;
  flex-wrap: wrap;
  gap: 20px;
  font-size: 13px;
  color: var(--muted-foreground);
}

.muted {
  color: var(--muted-foreground);
}
</style>
