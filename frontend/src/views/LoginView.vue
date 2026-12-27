<!--
  账号登录视图
  路由：`/login`（公开页面，隐藏顶栏）
  职责：提供普通用户/管理员模式切换登录表单，提交前由 `authStore.login` 完成 RSA-OAEP 加密，并按账号实际角色与 `redirect` 参数安全跳转。
  关联接口：`GET /api/auth/public-key`、`POST /api/auth/login`。
  上下游依赖：依赖 `stores/auth.ts` 与 `stores/admin.ts`。
-->
<template>
  <div class="auth-page">
    <header class="auth-bar">
      <span>CRAG <small>培养方案助手</small></span>
      <AppearanceMenu />
    </header>
    <div class="auth-shell">
      <!-- 左侧品牌介绍面板 -->
      <section class="brand-panel">
        <h1>课程培养方案<br />问答与学分分析</h1>
        <p>按专业和入学年份查找课程要求，核对原文，了解毕业还差多少学分。</p>
      </section>
      <!-- 右侧登录表单面板 -->
      <section class="form-panel">
        <h2>账号登录</h2>
        <RoleSwitch v-model="loginMode" />
        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          class="auth-form"
          @submit.prevent="handleSubmit"
        >
          <el-form-item label="用户名" prop="username">
            <el-input
              v-model="form.username"
              placeholder="请输入用户名"
              :prefix-icon="User"
              autocomplete="username"
              size="large"
            />
          </el-form-item>

          <el-form-item label="密码" prop="password">
            <el-input
              v-model="form.password"
              type="password"
              show-password
              placeholder="请输入登录密码"
              :prefix-icon="Lock"
              autocomplete="current-password"
              size="large"
            />
          </el-form-item>

          <div class="form-options">
            <el-checkbox v-model="form.rememberMe">7 天内记住登录</el-checkbox>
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
            {{ loginMode === 'admin' ? '进入管理后台' : '登录系统' }}
          </el-button>
        </el-form>

        <div class="auth-footer">
          <span>还没有账号？</span>
          <router-link to="/register" class="auth-link">立即注册</router-link>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import RoleSwitch from '@/components/RoleSwitch.vue'
import AppearanceMenu from '@/components/AppearanceMenu.vue'
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Lock, User } from '@element-plus/icons-vue'
import { useAdminStore } from '@/stores/admin'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const adminStore = useAdminStore()

// 登录模式默认值根据 redirect 是否指向 /admin 自动判断
const loginMode = ref<'user' | 'admin'>(
  String(route.query.redirect || '').startsWith('/admin') ? 'admin' : 'user',
)
const formRef = ref<FormInstance>()
const submitting = ref(false)
const errorMsg = ref('')

const form = reactive({
  username: '',
  password: '',
  rememberMe: false,
})

const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

/** 按账号真实角色校验并解析登录后目标路径，避免普通用户跳入管理后台 */
function resolveTargetPath(): string {
  const raw = typeof route.query.redirect === 'string' ? route.query.redirect : ''
  if (raw && raw.startsWith('/') && !raw.startsWith('/login') && !raw.startsWith('/register')) {
    if (raw.startsWith('/admin/users')) {
      return authStore.isSuperAdmin ? raw : authStore.defaultHomePath
    }
    if (raw.startsWith('/admin')) {
      return authStore.isAdmin ? raw : '/'
    }
    return raw
  }
  return authStore.defaultHomePath
}

/** 校验并执行 RSA-OAEP 加密登录，完成后按角色与来源提示分流 */
async function handleSubmit() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  submitting.value = true
  errorMsg.value = ''
  try {
    const res = await authStore.login({
      username: form.username,
      password: form.password,
      rememberMe: form.rememberMe,
    })

    if (res.user.role === 'user') {
      adminStore.setDebugMode(false)
    }

    const actualIsAdmin = res.user.role === 'admin' || res.user.role === 'super_admin'
    if (loginMode.value === 'admin' && !actualIsAdmin) {
      ElMessage.info('登录成功（当前账号为普通用户，已进入学生端）')
    } else if (loginMode.value === 'user' && actualIsAdmin) {
      ElMessage.info(`登录成功（当前账号为${authStore.roleLabel}，已进入管理后台）`)
    } else {
      ElMessage.success('登录成功')
    }

    await router.replace(resolveTargetPath())
  } catch (err: unknown) {
    errorMsg.value = err instanceof Error ? err.message : '登录失败，请检查用户名与密码'
  } finally {
    submitting.value = false
  }
}
</script>
