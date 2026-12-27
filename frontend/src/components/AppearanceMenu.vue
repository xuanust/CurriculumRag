<template>
  <el-popover v-model:visible="open" placement="bottom-end" trigger="click" :width="248">
    <template #reference>
      <button class="appearance" type="button" aria-label="外观设置" title="外观设置">
        <el-icon :size="18"><Setting /></el-icon>
      </button>
    </template>
    <div ref="line" class="theme-line">深色模式<el-switch :model-value="dark" aria-label="深色模式" @change="toggle" /></div>
    <el-radio-group v-model="feel" aria-label="动效手感" size="small">
      <el-radio-button value="crisp">利落</el-radio-button>
      <el-radio-button value="silky">流畅</el-radio-button>
      <el-radio-button value="springy">轻弹</el-radio-button>
    </el-radio-group>
  </el-popover>
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { Setting } from '@element-plus/icons-vue'
import { dark, feel } from '@/utils/appearance'

const open = ref(false)
const line = ref<HTMLElement>()

function onKeydown(ev: KeyboardEvent) {
  if (ev.key === 'Escape') open.value = false
}

watch(open, (isOpen) => {
  if (isOpen) window.addEventListener('keydown', onKeydown)
  else window.removeEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))

function toggle() {
  const rect = line.value?.getBoundingClientRect()
  if (rect) document.documentElement.style.setProperty('--origin', rect.right - 20 + 'px ' + (rect.top + rect.height / 2) + 'px')
  const change = () => { dark.value = !dark.value }
  if (!document.startViewTransition || matchMedia('(prefers-reduced-motion: reduce)').matches) {
    return change()
  }
  document.startViewTransition(change)
}
</script>

<style scoped>
.appearance {
  display: grid;
  place-items: center;
  background: transparent;
  color: var(--foreground);
  border: none;
  width: 36px;
  height: 36px;
  border-radius: 8px;
  cursor: pointer;
}
.appearance:hover { background: var(--muted); }
.theme-line { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
</style>
