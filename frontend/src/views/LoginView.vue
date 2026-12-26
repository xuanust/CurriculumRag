<!--
  账号登录视图
  路由：`/login`（公开页面，隐藏顶栏）
  职责：提供普通用户/管理员模式切换登录表单，提交前由 `authStore.login` 完成 RSA-OAEP 加密，并按账号实际角色与 `redirect` 参数安全跳转。
  关联接口：`GET /api/auth/public-key`、`POST /api/auth/login`。
  上下游依赖：依赖 `stores/auth.ts` 与 `stores/admin.ts`。
-->
<template>
  <div class="auth-page">
    <div class="auth-shell">
      <!-- 左侧品牌介绍与安全特性面板 -->
      <section class="brand-panel">
        <div class="brand-top">
          <span class="brand-badge">CRAG</span>
          <span class="brand-ver">v2.0</span>
        </div>
        <h1 class="brand-heading">课程培养方案智能问答与学分分析系统</h1>
        <p class="brand-desc">
          面向多学院、多版本培养方案的可溯源 RAG 问答与学分归集分析平台。
          请登录账号以访问对应角色工作台。
        </p>

        <div class="security-list">
          <div class="sec-item">
            <el-icon><Lock /></el-icon>
            <span>RSA-OAEP-SHA256 前端传输加密，抓包无明文</span>
          </div>
          <div class="sec-item">
            <el-icon><Checked /></el-icon>
            <span>scrypt 加盐慢哈希存库与令牌版本即时吊销</span>
          </div>
          <div class="sec-item">
            <el-icon><Setting /></el-icon>
            <span>普通用户 / 管理员 / 主管理员三层权限隔离</span>
          </div>
        </div>
      </section>

      <!-- 右侧登录表单卡片 -->
      <section class="form-panel">
        <div class="form-head">
          <h2>账号登录</h2>
          <p class="form-sub">
            {{
              loginMode === 'admin'
                ? '管理员 / 主管理员登录后进入管理后台工作台'
                : '普通用户登录后进入纯净学生端问答与学分分析'
            }}
          </p>
        </div>

        <el-radio-group v-model="loginMode" class="mode-switch" size="default">
          <el-radio-button value="user">普通用户登录</el-radio-button>
          <el-radio-button value="admin">管理员登录</el-radio-button>
        </el-radio-group>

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
              @keyup.enter="handleSubmit"
            />
          </el-form-item>

          <div class="form-options">
            <el-checkbox v-model="form.rememberMe">7 天内记住登录</el-checkbox>
            <span class="crypto-pill">
              <el-icon><Lock /></el-icon>
              <span>已启用 RSA-OAEP 加密传输</span>
            </span>
          </div>

          <el-alert
            v-if="errorMsg"
            :title="errorMsg"
            type="error"
            show-icon
            :closable="false"
            style="margin-bottom: 14px"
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
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Checked, Lock, Setting, User } from '@element-plus/icons-vue'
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

<style scoped>
/* 登录页双栏卡片布局与移动端响应式适配 */
.auth-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: linear-gradient(135deg, #eff6ff 0%, #f4f6fa 45%, #e2e8f0 100%);
}

.auth-shell {
  width: 100%;
  max-width: 920px;
  display: grid;
  grid-template-columns: 1.05fr 1fr;
  background: #ffffff;
  border-radius: 16px;
  border: 1px solid #e2e8f0;
  box-shadow: 0 20px 45px -20px rgba(15, 23, 42, 0.18);
  overflow: hidden;
}

.brand-panel {
  background: linear-gradient(160deg, #1d4ed8 0%, #1e3a8a 100%);
  color: #ffffff;
  padding: 40px 36px;
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.brand-top {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 18px;
}

.brand-badge {
  background: rgba(255, 255, 255, 0.2);
  color: #ffffff;
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.6px;
}

.brand-ver {
  font-size: 12px;
  opacity: 0.8;
}

.brand-heading {
  margin: 0 0 14px;
  font-size: 24px;
  line-height: 1.38;
  font-weight: 700;
}

.brand-desc {
  margin: 0 0 28px;
  font-size: 14px;
  line-height: 1.7;
  color: rgba(255, 255, 255, 0.88);
}

.security-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sec-item {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  color: rgba(255, 255, 255, 0.92);
  background: rgba(255, 255, 255, 0.1);
  border: 1px solid rgba(255, 255, 255, 0.14);
  padding: 10px 12px;
  border-radius: 8px;
}

.form-panel {
  padding: 40px 36px;
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.form-head h2 {
  margin: 0;
  font-size: 22px;
  color: #0f172a;
}

.form-sub {
  margin: 6px 0 18px;
  font-size: 13px;
  color: #64748b;
}

.mode-switch {
  display: flex;
  margin-bottom: 18px;
}

.mode-switch :deep(.el-radio-button) {
  flex: 1;
}

.mode-switch :deep(.el-radio-button__inner) {
  width: 100%;
}

.form-options {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: -4px 0 16px;
}

.crypto-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: #047857;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  padding: 2px 8px;
  border-radius: 999px;
}

.submit-btn {
  width: 100%;
  font-weight: 600;
}

.auth-footer {
  margin-top: 20px;
  text-align: center;
  font-size: 13.5px;
  color: #64748b;
}

.auth-link {
  color: #1d4ed8;
  font-weight: 600;
  text-decoration: none;
  margin-left: 4px;
}

.auth-link:hover {
  text-decoration: underline;
}

@media (max-width: 780px) {
  .auth-shell {
    grid-template-columns: 1fr;
  }
  .brand-panel {
    padding: 28px 24px;
  }
  .form-panel {
    padding: 28px 24px;
  }
}
</style>
