<template>
  <el-dialog
    v-model="adminStore.authDialogVisible"
    title="管理后台身份验证"
    width="420px"
    :close-on-click-modal="false"
  >
    <el-alert
      type="info"
      :closable="false"
      show-icon
      style="margin-bottom: 14px"
      title="访问 /api/admin/* 或 /api/eval/* 需要提供与后端 .env 一致的 ADMIN_TOKEN（仅缓存在当前浏览器标签页 sessionStorage）。"
    />
    <el-form @submit.prevent="saveToken">
      <el-form-item label="ADMIN_TOKEN">
        <el-input
          v-model="tokenInput"
          type="password"
          show-password
          placeholder="请输入管理员 Bearer Token"
          autocomplete="off"
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="clearToken">清除密钥</el-button>
      <el-button @click="adminStore.authDialogVisible = false">取消</el-button>
      <el-button type="primary" @click="saveToken">保存并应用</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useAdminStore } from '@/stores/admin'

const adminStore = useAdminStore()
const tokenInput = ref(adminStore.adminToken)

watch(
  () => adminStore.authDialogVisible,
  (visible) => {
    if (visible) {
      tokenInput.value = adminStore.adminToken
    }
  },
)

function saveToken() {
  adminStore.setToken(tokenInput.value)
  adminStore.authDialogVisible = false
  if (adminStore.adminToken) {
    ElMessage.success('管理员令牌已保存，可刷新当前页面或重新操作')
  }
}

function clearToken() {
  tokenInput.value = ''
  adminStore.setToken('')
  adminStore.authDialogVisible = false
  ElMessage.info('已清除管理员令牌')
}
</script>
