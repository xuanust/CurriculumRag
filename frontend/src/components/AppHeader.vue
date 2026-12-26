<!--
  全局顶部导航栏组件
  职责：展示品牌标识、学生端主导航（问答 / 学分分析）、管理员专属服务状态探活气泡、Debug 校验透视开关、前后台切换及账号下拉菜单；处于 `/admin` 路由下渲染管理子导航。
  关联接口：`/api/health`、`/api/health/deps`、`/api/auth/logout`。
  上下游依赖：被 `App.vue` 挂载；依赖 `components/UserProfileDialog.vue`、`stores/admin.ts` 与 `stores/auth.ts`。
-->
<template>
  <header class="crag-header">
    <!-- 主导航栏：品牌与学生前台入口 + 右侧诊断/账户区 -->
    <div class="header-main">
      <div class="header-left">
        <router-link :to="authStore.defaultHomePath" class="brand">
          <span class="brand-badge">CRAG</span>
          <span class="brand-title">课程培养方案智能问答与学分分析系统</span>
        </router-link>

        <nav class="primary-nav">
          <router-link to="/" class="nav-link" :class="{ active: route.path === '/' }">
            <el-icon><ChatDotRound /></el-icon>
            <span>智能问答</span>
          </router-link>
          <router-link to="/credit" class="nav-link" :class="{ active: route.path === '/credit' }">
            <el-icon><DataAnalysis /></el-icon>
            <span>学分归集分析</span>
          </router-link>
        </nav>
      </div>

      <div class="header-right">
        <!-- 管理员专属：服务健康探活、校验透视开关与前后台切换 -->
        <template v-if="authStore.isAdmin">
          <el-popover placement="bottom-end" :width="340" trigger="click">
            <template #reference>
              <div class="health-pill" title="点击查看服务状态与外部模型依赖">
                <span
                  class="status-dot"
                  :class="adminStore.health?.status === 'ok' ? 'ok' : 'warn'"
                />
                <span v-if="adminStore.health">
                  在线 {{ adminStore.health.documents_online }} 份 ·
                  {{ adminStore.health.chunks_embedded }}/{{ adminStore.health.chunks }} 切片
                </span>
                <span v-else>状态检查中...</span>
              </div>
            </template>

            <div class="health-pop">
              <div class="pop-row">
                <span class="pop-label">语料指纹 (corpus_hash)</span>
                <code>{{ adminStore.health?.corpus_hash || '-' }}</code>
              </div>
              <div class="pop-row">
                <span class="pop-label">向量矩阵 / BM25</span>
                <span>
                  {{ adminStore.health?.vector_matrix || '-' }} /
                  {{ adminStore.health?.bm25 || '-' }}
                </span>
              </div>
              <el-divider style="margin: 10px 0" />
              <div class="pop-actions">
                <el-button
                  size="small"
                  :loading="adminStore.depsLoading"
                  type="primary"
                  plain
                  @click="probeDeps"
                >
                  探测外部模型依赖
                </el-button>
                <el-button size="small" @click="adminStore.fetchHealth()">刷新本地状态</el-button>
              </div>
              <div v-if="adminStore.depsHealth" class="deps-box">
                <div class="dep-item">
                  <span>DeepSeek 生成</span>
                  <el-tag
                    size="small"
                    :type="adminStore.depsHealth.deepseek?.reachable ? 'success' : 'danger'"
                  >
                    {{
                      adminStore.depsHealth.deepseek?.reachable
                        ? `正常 (${adminStore.depsHealth.deepseek.latency_ms}ms)`
                        : '不可用'
                    }}
                  </el-tag>
                </div>
                <div class="dep-item">
                  <span>百炼 Embedding</span>
                  <el-tag
                    size="small"
                    :type="adminStore.depsHealth.embedding?.reachable ? 'success' : 'danger'"
                  >
                    {{
                      adminStore.depsHealth.embedding?.reachable
                        ? `正常 (${adminStore.depsHealth.embedding.latency_ms}ms)`
                        : '不可用'
                    }}
                  </el-tag>
                </div>
                <div class="dep-item">
                  <span>百炼 Rerank</span>
                  <el-tag
                    size="small"
                    :type="adminStore.depsHealth.rerank?.reachable ? 'success' : 'danger'"
                  >
                    {{
                      adminStore.depsHealth.rerank?.reachable
                        ? `正常 (${adminStore.depsHealth.rerank.latency_ms}ms)`
                        : '不可用'
                    }}
                  </el-tag>
                </div>
              </div>
            </div>
          </el-popover>

          <div class="debug-toggle" title="开启后显示查询改写与断言级校验详情">
            <span class="debug-label">Debug 校验透视</span>
            <el-switch
              :model-value="adminStore.debugMode"
              size="small"
              @update:model-value="(v: string | number | boolean) => adminStore.setDebugMode(Boolean(v))"
            />
          </div>

          <el-button
            v-if="isAdminRoute"
            size="small"
            plain
            @click="router.push('/')"
          >
            <el-icon style="margin-right: 4px"><Monitor /></el-icon>
            进入学生前台
          </el-button>
          <el-button
            v-else
            size="small"
            type="primary"
            plain
            @click="router.push('/admin/documents')"
          >
            <el-icon style="margin-right: 4px"><Setting /></el-icon>
            返回管理后台
          </el-button>
        </template>

        <!-- 通用账号下拉菜单（个人资料 / 修改密码 / 退出登录） -->
        <el-dropdown v-if="authStore.user" trigger="click" @command="handleAccountCommand">
          <button type="button" class="user-trigger">
            <el-icon><User /></el-icon>
            <span class="user-name">
              {{ authStore.user.display_name || authStore.user.username }}
            </span>
            <el-tag
              size="small"
              :type="
                authStore.isSuperAdmin ? 'danger' : authStore.isAdmin ? 'warning' : 'primary'
              "
            >
              {{ authStore.roleLabel }}
            </el-tag>
            <el-icon class="arrow-icon"><ArrowDown /></el-icon>
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="profile">
                <el-icon><EditPen /></el-icon>
                <span>个人设置与修改密码</span>
              </el-dropdown-item>
              <el-dropdown-item divided command="logout">
                <el-icon><SwitchButton /></el-icon>
                <span>退出登录</span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </div>

    <!-- 管理后台二级子导航（仅管理员位于 /admin/* 路由时显示） -->
    <div v-if="authStore.isAdmin && isAdminRoute" class="admin-subnav">
      <div class="admin-subnav-inner">
        <div class="subnav-links">
          <router-link
            to="/admin/documents"
            class="sub-link"
            :class="{ active: route.path.startsWith('/admin/documents') }"
          >
            文档与在线表格编辑器
          </router-link>
          <router-link
            to="/admin/baselines"
            class="sub-link"
            :class="{ active: route.path === '/admin/baselines' }"
          >
            要求学分基线建档
          </router-link>
          <router-link
            to="/admin/index"
            class="sub-link"
            :class="{ active: route.path === '/admin/index' }"
          >
            索引分区与重建
          </router-link>
          <router-link
            to="/admin/eval"
            class="sub-link"
            :class="{ active: route.path === '/admin/eval' }"
          >
            评测对比与失败归因
          </router-link>
          <router-link
            v-if="authStore.isSuperAdmin"
            to="/admin/users"
            class="sub-link super-link"
            :class="{ active: route.path === '/admin/users' }"
          >
            用户与密钥管理
          </router-link>
        </div>
        <div class="subnav-right">
          <el-tag size="small" :type="authStore.isSuperAdmin ? 'danger' : 'warning'" effect="plain">
            {{ authStore.isSuperAdmin ? '主管理员工作台' : '管理员工作台' }}
          </el-tag>
        </div>
      </div>
    </div>

    <!-- 个人中心与改密弹窗 -->
    <UserProfileDialog v-model="profileDialogVisible" />
  </header>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowDown,
  ChatDotRound,
  DataAnalysis,
  EditPen,
  Monitor,
  Setting,
  SwitchButton,
  User,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import UserProfileDialog from '@/components/UserProfileDialog.vue'
import { useAdminStore } from '@/stores/admin'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const adminStore = useAdminStore()
const authStore = useAuthStore()

// 个人资料弹窗显隐与当前是否位于管理后台路由
const profileDialogVisible = ref(false)
const isAdminRoute = computed(() => route.path.startsWith('/admin'))

/** 主动探测 DeepSeek / Embedding / Rerank 外部模型依赖可达性 */
async function probeDeps() {
  try {
    await adminStore.fetchDepsHealth(true)
  } catch {
    ElMessage.error('外部依赖探测请求失败')
  }
}

/** 处理右上角账号下拉菜单指令（打开个人中心 / 退出登录） */
async function handleAccountCommand(cmd: string) {
  if (cmd === 'profile') {
    profileDialogVisible.value = true
  } else if (cmd === 'logout') {
    await authStore.logout()
    ElMessage.success('已退出登录')
    await router.replace('/login')
  }
}
</script>

<style scoped>
/* 顶部导航栏固定高度、主/子导航及状态探活气泡样式 */
.crag-header {
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
  flex-shrink: 0;
  z-index: 20;
}

.header-main {
  max-width: 1440px;
  margin: 0 auto;
  height: 54px;
  padding: 0 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 24px;
  min-width: 0;
}

.brand {
  display: flex;
  align-items: center;
  gap: 8px;
  text-decoration: none;
  color: #0f172a;
  font-weight: 700;
  white-space: nowrap;
}

.brand-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: #1d4ed8;
  color: #ffffff;
  font-size: 11px;
  letter-spacing: 0.5px;
  padding: 3px 7px;
  border-radius: 6px;
}

.brand-title {
  font-size: 15px;
}

.primary-nav {
  display: flex;
  align-items: center;
  gap: 6px;
}

.nav-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 12px;
  border-radius: 8px;
  text-decoration: none;
  color: #475569;
  font-size: 13.5px;
  font-weight: 500;
  transition: all 0.15s ease;
}

.nav-link:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.nav-link.active {
  background: #eff6ff;
  color: #1d4ed8;
  font-weight: 600;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.health-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 999px;
  background: #f8fafc;
  font-size: 12px;
  color: #334155;
  cursor: pointer;
}

.health-pill:hover {
  border-color: #cbd5e1;
  background: #f1f5f9;
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.status-dot.ok {
  background: #10b981;
  box-shadow: 0 0 0 2px rgba(16, 185, 129, 0.2);
}

.status-dot.warn {
  background: #f59e0b;
}

.debug-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #475569;
}

.user-trigger {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 999px;
  background: #f8fafc;
  color: #1e293b;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.user-trigger:hover {
  background: #f1f5f9;
  border-color: #cbd5e1;
}

.user-name {
  max-width: 110px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.arrow-icon {
  font-size: 12px;
  color: #64748b;
}

.admin-subnav {
  background: #f8fafc;
  border-top: 1px solid #e2e8f0;
}

.admin-subnav-inner {
  max-width: 1440px;
  margin: 0 auto;
  padding: 6px 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.subnav-links {
  display: flex;
  align-items: center;
  gap: 14px;
}

.sub-link {
  text-decoration: none;
  font-size: 13px;
  color: #475569;
  padding: 4px 8px;
  border-radius: 6px;
}

.sub-link:hover {
  color: #0f172a;
  background: #e2e8f0;
}

.sub-link.active {
  color: #1d4ed8;
  background: #dbeafe;
  font-weight: 600;
}

.sub-link.super-link.active {
  color: #b91c1c;
  background: #fee2e2;
}

.subnav-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.pop-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12.5px;
  margin-bottom: 6px;
}

.pop-label {
  color: #64748b;
}

.pop-actions {
  display: flex;
  gap: 8px;
}

.deps-box {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.dep-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12.5px;
}
</style>
