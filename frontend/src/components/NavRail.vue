<template>
  <span ref="rail" class="nav-rail" aria-hidden="true" />
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useSpring } from '@/utils/useSpring'

const route = useRoute()
const rail = ref<HTMLElement>()
let visible = false
let pendingFrame = 0
const slide = useSpring(0, x => rail.value?.style.setProperty('--x', x + 'px'))
const stretch = useSpring(0, width => rail.value?.style.setProperty('--width', String(width)))
const resize = new ResizeObserver(() => {
  if (pendingFrame) cancelAnimationFrame(pendingFrame)
  pendingFrame = requestAnimationFrame(() => {
    pendingFrame = 0
    align()
  })
})

function align() {
  const line = rail.value
  const nav = line?.parentElement
  if (!line || !nav) return
  const link = nav.querySelector<HTMLElement>('a.active')
  line.hidden = !link
  if (!link) {
    visible = false
    return
  }
  const rect = link.getBoundingClientRect()
  slide(rect.left - nav.getBoundingClientRect().left, !visible)
  stretch(rect.width, !visible)
  visible = true
}

watch(() => route.path, align, { flush: 'post' })
onMounted(() => {
  align()
  const nav = rail.value?.parentElement
  if (!nav) return
  resize.observe(nav)
  nav.querySelectorAll('a').forEach(link => resize.observe(link))
})
onBeforeUnmount(() => {
  if (pendingFrame) cancelAnimationFrame(pendingFrame)
  resize.disconnect()
})
</script>

<style scoped>
.nav-rail {
  position: absolute;
  pointer-events: none;
  left: 0;
  bottom: -3px;
  height: 2px;
  width: 1px;
  background: var(--primary);
  transform-origin: left;
  transform: translateX(var(--x, 0px)) scaleX(var(--width, 0));
}
</style>
