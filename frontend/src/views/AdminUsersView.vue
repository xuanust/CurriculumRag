<template>
  <div class="page-container">
    <el-card shadow="never">
      <template #header>
        <div class="card-head">
          <strong>用户与密钥管理（主管理员专属）</strong>
          <el-tag type="danger" size="small">super_admin</el-tag>
        </div>
      </template>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="路由与权限守卫已就绪；注册密钥查看/轮换与全量账号管控界面将在 M2.5-P4 阶段交付。"
      />
    </el-card>
  </div>
</template>

<script setup lang="ts"></script>

<style scoped>
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
</style>
