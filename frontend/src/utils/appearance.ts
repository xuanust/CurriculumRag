import { ref, watchEffect } from 'vue'

export const springs = {
  crisp: [500, 42, 0.9],
  silky: [280, 30, 0.95],
  springy: [330, 22, 0.9],
} as const
const saved = localStorage.getItem('crag-motion')
export const feel = ref<keyof typeof springs>(saved === 'crisp' || saved === 'springy' ? saved : 'silky')
export const dark = ref(localStorage.getItem('crag-theme') === 'dark')

watchEffect(() => {
  const root = document.documentElement
  root.dataset.motionFeel = feel.value
  root.classList.toggle('dark', dark.value)
  localStorage.setItem('crag-motion', feel.value)
  localStorage.setItem('crag-theme', dark.value ? 'dark' : 'light')
}, { flush: 'sync' })
