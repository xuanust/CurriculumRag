<!--
  个人中心与修改密码弹窗组件
  职责：展示当前账号只读信息，支持编辑昵称与默认专业/入学年月，以及通过 RSA-OAEP 加密提交修改登录密码。
  关联接口：`PUT /api/auth/profile`、`POST /api/auth/change-password`。
  上下游依赖：被 `components/AppHeader.vue` 调用；依赖 `stores/auth.ts` 与 `stores/student.ts`。
-->
<template>
  <el-dialog
    :model-value="modelValue"
    title="个人中心"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-tabs v-model="activeTab">
      <!-- 基本资料与默认学习口径页签 -->
      <el-tab-pane label="基本资料" name="profile">
        <div v-if="authStore.user" class="meta-box">
          <div class="meta-row">
            <span class="meta-label">用户名</span>
            <strong>{{ authStore.user.username }}</strong>
          </div>
          <div class="meta-row">
            <span class="meta-label">角色身份</span>
            <el-tag
              size="small"
              :type="
                authStore.user.role === 'super_admin'
                  ? 'danger'
                  : authStore.user.role === 'admin'
                    ? 'warning'
                    : 'primary'
              "
            >
              {{ authStore.roleLabel }}
            </el-tag>
          </div>
          <div class="meta-row">
            <span class="meta-label">注册时间</span>
            <span>{{ formatTime(authStore.user.created_at) }}</span>
          </div>
          <div class="meta-row">
            <span class="meta-label">最近登录</span>
            <span>{{ formatTime(authStore.user.last_login_at) }}</span>
          </div>
        </div>

        <el-form label-position="top" @submit.prevent="saveProfile">
          <el-form-item label="显示昵称">
            <el-input v-model="profileForm.displayName" placeholder="可选，用于界面展示" />
          </el-form-item>

          <el-form-item label="默认专业">
            <el-select
              v-model="profileForm.defaultMajor"
              filterable
              clearable
              placeholder="选择默认专业"
              style="width: 100%"
            >
              <el-option
                v-for="m in authStore.availableMajors"
                :key="m"
                :label="m"
                :value="m"
              />
            </el-select>
          </el-form-item>

          <el-form-item label="默认入学年月">
            <el-date-picker
              v-model="profileForm.defaultEnrollmentYm"
              type="month"
              format="YYYY年MM月"
              value-format="YYYY-MM"
              clearable
              placeholder="选择默认入学年月"
              style="width: 100%"
            />
          </el-form-item>

          <div class="dialog-actions">
            <el-button @click="emit('update:modelValue', false)">取消</el-button>
            <el-button type="primary" :loading="savingProfile" native-type="submit">
              保存资料
            </el-button>
          </div>
        </el-form>
      </el-tab-pane>

      <!-- RSA-OAEP 加密修改密码页签 -->
      <el-tab-pane label="修改密码" name="password">
        <el-alert
          type="info"
          :closable="false"
          show-icon
          style="margin-bottom: 16px"
          title="旧密码与新密码均经 RSA-OAEP 加密传输；修改成功后旧登录令牌将立即失效。"
        />

        <el-form
          ref="pwdFormRef"
          :model="pwdForm"
          :rules="pwdRules"
          label-position="top"
          @submit.prevent="submitChangePassword"
        >
          <el-form-item label="当前密码" prop="oldPassword">
            <el-input
              v-model="pwdForm.oldPassword"
              type="password"
              show-password
              placeholder="请输入当前密码"
              autocomplete="current-password"
            />
          </el-form-item>

          <el-form-item label="新密码" prop="newPassword">
            <el-input
              v-model="pwdForm.newPassword"
              type="password"
              show-password
              placeholder="8–72 位，且同时包含字母与数字"
              autocomplete="new-password"
            />
          </el-form-item>

          <el-form-item label="确认新密码" prop="confirmNewPassword">
            <el-input
              v-model="pwdForm.confirmNewPassword"
              type="password"
              show-password
              placeholder="请再次输入新密码"
              autocomplete="new-password"
            />
          </el-form-item>

          <div class="dialog-actions">
            <el-button @click="emit('update:modelValue', false)">取消</el-button>
            <el-button type="primary" :loading="savingPassword" native-type="submit">
              确认修改
            </el-button>
          </div>
        </el-form>
      </el-tab-pane>
    </el-tabs>
  </el-dialog>
</template>

<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useStudentStore } from '@/stores/student'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', val: boolean): void
}>()

const authStore = useAuthStore()
const studentStore = useStudentStore()

// 当前激活页签、提交loading状态及密码表单实例
const activeTab = ref<'profile' | 'password'>('profile')
const savingProfile = ref(false)
const savingPassword = ref(false)
const pwdFormRef = ref<FormInstance>()

// 基本资料编辑表单与修改密码表单
const profileForm = reactive({
  displayName: '',
  defaultMajor: '',
  defaultEnrollmentYm: '',
})

const pwdForm = reactive({
  oldPassword: '',
  newPassword: '',
  confirmNewPassword: '',
})

// 密码强度校验规则（8–72 位，同时含字母与数字，两次输入一致）
const pwdRules: FormRules = {
  oldPassword: [{ required: true, message: '请输入当前密码', trigger: 'blur' }],
  newPassword: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    {
      validator: (_rule, val: string, cb) => {
        if (!val || val.length < 8 || val.length > 72 || !/[A-Za-z]/.test(val) || !/[0-9]/.test(val)) {
          cb(new Error('新密码需为 8–72 位，且同时包含字母与数字'))
        } else {
          cb()
        }
      },
      trigger: 'blur',
    },
  ],
  confirmNewPassword: [
    { required: true, message: '请再次输入新密码', trigger: 'blur' },
    {
      validator: (_rule, val: string, cb) => {
        if (val !== pwdForm.newPassword) {
          cb(new Error('两次输入的新密码不一致'))
        } else {
          cb()
        }
      },
      trigger: 'blur',
    },
  ],
}

// 弹窗打开时回填用户当前资料并清空密码输入与校验态
watch(
  () => props.modelValue,
  (open) => {
    if (open && authStore.user) {
      activeTab.value = 'profile'
      profileForm.displayName = authStore.user.display_name || ''
      profileForm.defaultMajor = authStore.user.default_major || ''
      profileForm.defaultEnrollmentYm = authStore.user.default_enrollment_ym || ''
      pwdForm.oldPassword = ''
      pwdForm.newPassword = ''
      pwdForm.confirmNewPassword = ''
      pwdFormRef.value?.clearValidate()
    }
  },
)

/** 将 ISO 时间戳格式化为 `YYYY-MM-DD HH:mm:ss` */
function formatTime(iso: string | null): string {
  if (!iso) return '-'
  return iso.replace('T', ' ').slice(0, 19)
}

/** 保存个人资料并同步更新学生端默认专业与入学年月 */
async function saveProfile() {
  savingProfile.value = true
  try {
    const updated = await authStore.updateProfile({
      display_name: profileForm.displayName.trim() || null,
      default_major: profileForm.defaultMajor || null,
      default_enrollment_ym: profileForm.defaultEnrollmentYm || null,
    })
    if (updated.default_major) {
      studentStore.major = updated.default_major
    }
    if (updated.default_enrollment_ym) {
      studentStore.enrollmentYm = updated.default_enrollment_ym
    }
    ElMessage.success('个人资料已更新')
    emit('update:modelValue', false)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '更新资料失败')
  } finally {
    savingProfile.value = false
  }
}

/** 校验表单后调用认证 Store 加密修改密码 */
async function submitChangePassword() {
  if (!pwdFormRef.value) return
  const valid = await pwdFormRef.value.validate().catch(() => false)
  if (!valid) return

  savingPassword.value = true
  try {
    await authStore.changePassword(pwdForm.oldPassword, pwdForm.newPassword)
    ElMessage.success('密码修改成功，旧登录令牌已失效')
    pwdForm.oldPassword = ''
    pwdForm.newPassword = ''
    pwdForm.confirmNewPassword = ''
    emit('update:modelValue', false)
  } catch (err: unknown) {
    ElMessage.error(err instanceof Error ? err.message : '修改密码失败')
  } finally {
    savingPassword.value = false
  }
}
</script>

<style scoped>
/* 个人元信息摘要卡片与弹窗底部按钮布局 */
.meta-box {
  background: var(--muted);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 14px;
  margin-bottom: 16px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.meta-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  color: var(--foreground);
}

.meta-label {
  color: var(--muted-foreground);
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 6px;
}
</style>
