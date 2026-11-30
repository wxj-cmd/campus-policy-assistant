<template>
  <div class="toast-host" aria-live="polite">
    <TransitionGroup name="toast">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="`toast-${t.type}`" role="status">
        <CheckCircle2 v-if="t.type === 'success'" :size="17" />
        <AlertCircle v-else-if="t.type === 'error'" :size="17" />
        <AlertTriangle v-else-if="t.type === 'warning'" :size="17" />
        <Info v-else :size="17" />
        <span>{{ t.message }}</span>
        <button class="toast-close" @click="dismiss(t.id)" aria-label="关闭"><X :size="14" /></button>
      </div>
    </TransitionGroup>
  </div>
</template>

<script setup>
import { CheckCircle2, AlertCircle, AlertTriangle, Info, X } from 'lucide-vue-next'
import { toasts, dismiss } from '@/utils/toast'
</script>

<style scoped>
.toast-host { position: fixed; top: 20px; right: 20px; z-index: 2000; display: flex; flex-direction: column; gap: 10px; pointer-events: none; }
.toast { pointer-events: auto; display: flex; align-items: center; gap: 10px; min-width: 220px; max-width: 360px; padding: 11px 12px; background: var(--color-surface); border: 1px solid var(--color-border); border-left: 3px solid var(--color-primary); border-radius: var(--radius-md); box-shadow: var(--shadow-md); font-size: var(--text-sm); color: var(--color-text); }
.toast-success { border-left-color: var(--color-success); }
.toast-error { border-left-color: var(--color-danger); }
.toast-warning { border-left-color: var(--color-warning); }
.toast svg { flex-shrink: 0; }
.toast-success svg { color: var(--color-success); }
.toast-error svg { color: var(--color-danger); }
.toast-warning svg { color: var(--color-warning); }
.toast-info svg { color: var(--color-primary); }
.toast span { flex: 1; }
.toast-close { color: var(--color-text-tertiary); display: flex; padding: 2px; }
.toast-close:hover { color: var(--color-text); }
.toast-enter-active, .toast-leave-active { transition: all var(--duration) var(--ease); }
.toast-enter-from, .toast-leave-to { opacity: 0; transform: translateX(20px); }
@media (max-width: 640px) { .toast-host { top: 12px; right: 12px; left: 12px; } .toast { max-width: none; } }
</style>
