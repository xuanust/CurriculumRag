import { onBeforeUnmount, onMounted } from 'vue'
import { feel, springs } from './appearance'

// Retarget the running integrator without discarding its current velocity.
export function useSpring(initial: number, render: (position: number) => void) {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  let target = initial
  let position = target
  let velocity = 0
  let frame = 0
  let last = 0

  function draw() { render(position) }

  function settle() {
    cancelAnimationFrame(frame)
    frame = velocity = 0
    position = target
    draw()
  }

  function step(now: number) {
    const [k, damping, mass] = springs[feel.value]
    let remaining = Math.min(0.05, (now - last) / 1000)
    last = now
    while (remaining > 0) {
      const dt = Math.min(remaining, 1 / 240)
      velocity += (k * (target - position) - damping * velocity) / mass * dt
      position += velocity * dt
      remaining -= dt
    }
    if (Math.abs(target - position) < 0.0005 && Math.abs(velocity) < 0.005) return settle()
    draw()
    frame = requestAnimationFrame(step)
  }

  onMounted(() => {
    settle()
    reduced.addEventListener('change', settle)
  })
  onBeforeUnmount(() => {
    cancelAnimationFrame(frame)
    reduced.removeEventListener('change', settle)
  })

  return (next: number, immediate = false) => {
    target = next
    if (immediate || reduced.matches) return settle()
    if (!frame && position !== target) {
      last = performance.now()
      frame = requestAnimationFrame(step)
    }
  }
}
