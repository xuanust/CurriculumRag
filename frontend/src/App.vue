<template>
  <div class="app-shell">
    <AppHeader />
    <main class="app-main">
      <router-view />
    </main>
    <AdminAuthDialog />
  </div>
</template>

<script setup lang="ts">
import { onMounted } from 'vue'
import AppHeader from '@/components/AppHeader.vue'
import AdminAuthDialog from '@/components/AdminAuthDialog.vue'
import { useAdminStore } from '@/stores/admin'
import { useStudentStore } from '@/stores/student'

const adminStore = useAdminStore()
const studentStore = useStudentStore()

onMounted(() => {
  adminStore.fetchHealth()
  studentStore.refreshAvailableMajors()
})
</script>
