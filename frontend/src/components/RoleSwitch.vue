<template>
  <div class="roles" role="group" aria-label="账号身份">
    <span ref="thumb" class="thumb" aria-hidden="true" />
    <button v-for="role in roles" :key="role" type="button"
      :aria-pressed="modelValue === role" @click="emit('update:modelValue', role)">
      {{ role === 'user' ? '学生' : '管理员' }}
    </button>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useSpring } from '@/utils/useSpring'

const roles = ['user', 'admin'] as const
type Role = typeof roles[number]
const props = defineProps<{ modelValue: Role }>()
const emit = defineEmits<{ 'update:modelValue': [role: Role] }>()
const thumb = ref<HTMLElement>()
const move = useSpring(roles.indexOf(props.modelValue), position => {
  if (thumb.value) thumb.value.style.transform = 'translateX(' + position * 100 + '%)'
})
watch(() => props.modelValue, role => move(roles.indexOf(role)))
</script>

<style scoped>
.roles {
  display: grid;
  grid-template-columns: 1fr 1fr;
  position: relative;
  background: var(--segmented-track);
  border-radius: 9999px;
  padding: 4px;
  margin: 24px 0;
}
.thumb {
  position: absolute;
  inset: 4px auto 4px 4px;
  width: calc(50% - 4px);
  border: 1px solid var(--segmented-thumb-border);
  border-radius: inherit;
  background: var(--segmented-thumb);
  box-shadow: 0 1px 2px rgb(0 0 0 / 6%);
}
button {
  position: relative;
  border-radius: inherit;
  height: 36px;
  border: none;
  color: var(--muted-foreground);
  background: transparent;
  cursor: pointer;
}
button[aria-pressed=true] { color: var(--foreground); font-weight: 600; }
</style>
