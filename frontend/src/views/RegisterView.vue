<!--
  账号注册视图
  路由：`/register`（公开页面，隐藏顶栏）
  职责：支持注册普通用户（可选默认专业与入学年月）或管理员（必填主管理员注册密钥），提供实时密码强度校验，并通过 RSA-OAEP 密文提交。
  关联接口：`GET /api/auth/public-key`、`POST /api/auth/register`。
  上下游依赖：依赖 `stores/auth.ts`、`stores/admin.ts` 与 `stores/student.ts`。
-->
<template>
  <div class="auth-page">
    <header class="auth-bar">
      <span>CRAG <small>培养方案助手</small></span>
      <AppearanceMenu />
    </header>
    <div class="register-card">
      <h1>注册新账号</h1>
      <!-- 账号角色切换（普通用户 / 管理员） -->
      <RoleSwitch :model-value="form.role" @update:model-value="switchRole" />
      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        class="reg-form"
        @submit.prevent="handleSubmit"
      >
        <div class="two-col">
          <el-form-item label="用户名" prop="username">
            <el-input
              v-model="form.username"
              placeholder="3–32 位字母、数字、下划线或中文"
              :prefix-icon="User"
              autocomplete="username"
            />
          </el-form-item>

          <el-form-item label="昵称（可选）" prop="displayName">
            <el-input v-model="form.displayName" placeholder="例如：张三" />
          </el-form-item>
        </div>

        <div class="two-col">
          <el-form-item label="密码" prop="password">
            <el-input
              v-model="form.password"
              type="password"
              show-password
              placeholder="8–72 位，需同时含字母和数字"
              :prefix-icon="Lock"
              autocomplete="new-password"
            />
          </el-form-item>

          <el-form-item label="确认密码" prop="confirmPassword">
            <el-input
              v-model="form.confirmPassword"
              type="password"
              show-password
              placeholder="请再次输入密码"
              :prefix-icon="Lock"
              autocomplete="new-password"
            />
          </el-form-item>
        </div>

        <!-- 实时密码强度校验清单 -->
        <div class="strength-bar">
          <span class="chk-item" :class="{ ok: pwdChecks.length }">
            <el-icon><CircleCheck v-if="pwdChecks.length" /><CircleClose v-else /></el-icon>
            长度 8–72 位
          </span>
          <span class="chk-item" :class="{ ok: pwdChecks.letter }">
            <el-icon><CircleCheck v-if="pwdChecks.letter" /><CircleClose v-else /></el-icon>
            包含字母
          </span>
          <span class="chk-item" :class="{ ok: pwdChecks.digit }">
            <el-icon><CircleCheck v-if="pwdChecks.digit" /><CircleClose v-else /></el-icon>
            包含数字
          </span>
        </div>

        <!-- 普通用户可选默认学习口径配置 -->
        <div v-if="form.role === 'user'" class="section-box">
          <div class="section-title">默认培养方案（可选，之后可修改）</div>
          <div class="two-col">
            <el-form-item label="默认专业">
              <el-select
                v-model="form.defaultMajor"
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

            <el-form-item label="入学年月">
              <el-date-picker
                v-model="form.defaultEnrollmentYm"
                type="month"
                format="YYYY年MM月"
                value-format="YYYY-MM"
                placeholder="选择入学年月"
                clearable
                style="width: 100%"
              />
            </el-form-item>
          </div>
        </div>

        <!-- 管理员必填主管理员注册密钥 -->
        <div v-else class="section-box admin-key-box">
          <div class="section-title">主管理员授权校验（必填）</div>
          <el-form-item label="主管理员密钥" prop="adminKey">
            <el-input
              v-model="form.adminKey"
              type="password"
              show-password
              placeholder="请输入主管理员提供的注册密钥"
              :prefix-icon="Key"
              autocomplete="off"
            />
          </el-form-item>
          <p class="hint-text">
            密钥将通过 RSA-OAEP 公钥加密后发送至后端比对，若无密钥请联系主管理员获取。
          </p>
        </div>

        <div class="form-options">
          <el-checkbox v-model="form.rememberMe">注册后 7 天内记住登录</el-checkbox>
        </div>

        <el-alert
          v-if="errorMsg"
          :title="errorMsg"
          type="error"
          show-icon
          :closable="false"
          style="margin-bottom: 16px"
        />

        <el-button
          type="primary"
          size="large"
          class="submit-btn"
          :loading="submitting"
          native-type="submit"
        >
          {{ form.role === 'admin' ? '验证密钥并注册管理员' : '立即注册并登录' }}
        </el-button>
      </el-form>

      <div class="auth-footer">
        <span>已有账号？</span>
        <router-link to="/login" class="auth-link">返回登录</router-link>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import RoleSwitch from '@/components/RoleSwitch.vue'
import AppearanceMenu from '@/components/AppearanceMenu.vue'
import { computed, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { CircleCheck, CircleClose, Key, Lock, User } from '@element-plus/icons-vue'
import { useAdminStore } from '@/stores/admin'
import { useAuthStore } from '@/stores/auth'
import { useStudentStore } from '@/stores/student'

const router = useRouter()
const authStore = useAuthStore()
const adminStore = useAdminStore()
const studentStore = useStudentStore()

// 表单引用、提交状态与密码实时规则检查结果
const formRef = ref<FormInstance>()
const submitting = ref(false)
const errorMsg = ref('')

const form = reactive({
  role: 'user' as 'user' | 'admin',
  username: '',
  displayName: '',
  password: '',
  confirmPassword: '',
  defaultMajor: '',
  defaultEnrollmentYm: '',
  adminKey: '',
  rememberMe: false,
})

const pwdChecks = computed(() => ({
  length: form.password.length >= 8 && form.password.length <= 72,
  letter: /[A-Za-z]/.test(form.password),
  digit: /[0-9]/.test(form.password),
}))

/** 切换注册角色并清除管理员密钥字段的旧校验错误 */
function switchRole(role: 'user' | 'admin') {
  form.role = role
  errorMsg.value = ''
  formRef.value?.clearValidate('adminKey')
}

// 注册表单校验规则（用户名格式、密码强度、确认密码一致性、管理员密钥必填）
const rules: FormRules = {
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    {
      pattern: /^[A-Za-z0-9_\u4e00-\u9fff]{3,32}$/,
      message: '需为 3–32 位字母、数字、下划线或中文',
      trigger: 'blur',
    },
  ],
  password: [
    { required: true, message: '请输入密码', trigger: 'blur' },
    {
      validator: (_rule, val: string, cb) => {
        if (!val || val.length < 8 || val.length > 72 || !/[A-Za-z]/.test(val) || !/[0-9]/.test(val)) {
          cb(new Error('密码需为 8–72 位，且同时包含字母和数字'))
        } else {
          cb()
        }
      },
      trigger: 'blur',
    },
  ],
  confirmPassword: [
    { required: true, message: '请再次输入密码', trigger: 'blur' },
    {
      validator: (_rule, val: string, cb) => {
        if (val !== form.password) {
          cb(new Error('两次输入的密码不一致'))
        } else {
          cb()
        }
      },
      trigger: 'blur',
    },
  ],
  adminKey: [
    {
      validator: (_rule, val: string, cb) => {
        if (form.role === 'admin' && !val?.trim()) {
          cb(new Error('注册管理员必须提供主管理员密钥'))
        } else {
          cb()
        }
      },
      trigger: 'blur',
    },
  ],
}

/** 校验并加密提交注册请求，成功后自动登录并同步学生端默认口径 */
async function handleSubmit() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  submitting.value = true
  errorMsg.value = ''
  try {
    const res = await authStore.register({
      username: form.username,
      password: form.password,
      role: form.role,
      displayName: form.displayName || undefined,
      defaultMajor: form.role === 'user' ? form.defaultMajor || undefined : undefined,
      defaultEnrollmentYm:
        form.role === 'user' ? form.defaultEnrollmentYm || undefined : undefined,
      adminKey: form.role === 'admin' ? form.adminKey.trim() : undefined,
      rememberMe: form.rememberMe,
    })

    if (res.user.role === 'user') {
      adminStore.setDebugMode(false)
      if (res.user.default_major) studentStore.major = res.user.default_major
      if (res.user.default_enrollment_ym) {
        studentStore.enrollmentYm = res.user.default_enrollment_ym
      }
    }

    ElMessage.success(res.user.role === 'admin' ? '管理员注册成功，已自动登录' : '注册成功，已自动登录')
    await router.replace(authStore.defaultHomePath)
  } catch (err: unknown) {
    errorMsg.value = err instanceof Error ? err.message : '注册失败，请检查填写信息'
  } finally {
    submitting.value = false
  }
}
</script>
