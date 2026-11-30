<template>
  <Teleport to="body">
    <Transition name="fade">
      <div v-if="state.visible" class="confirm-mask" @click.self="resolveConfirm(false)">
        <div class="confirm-box" role="dialog" aria-modal="true">
          <div class="confirm-icon" :class="`confirm-${state.type}`">
            <AlertTriangle v-if="state.type === 'warning'" :size="22" />
            <Info v-else :size="22" />
          </div>
          <h3>{{ state.title }}</h3>
          <p>{{ state.message }}</p>
          <div class="confirm-actions">
            <button class="btn btn-ghost" @click="resolveConfirm(false)">{{ state.cancelText }}</button>
            <button class="btn btn-primary" :class="{ 'btn-danger': state.type === 'danger' }" @click="resolveConfirm(true)">{{ state.confirmText }}</button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
import { AlertTriangle, Info } from 'lucide-vue-next'
import { confirmState as state, resolveConfirm } from '@/utils/confirm'
</script>

<style scoped>
.confirm-mask { position: fixed; inset: 0; z-index: 3000; background: rgba(15, 28, 48, 0.42); display: flex; align-items: center; justify-content: center; padding: 20px; }
.confirm-box { width: 100%; max-width: 400px; background: var(--color-surface); border-radius: var(--radius-lg); padding: var(--space-6); box-shadow: var(--shadow-lg); text-align: center; }
.confirm-icon { width: 48px; height: 48px; border-radius: 50%; display: flex; align-items: center; justify-content: center; margin: 0 auto var(--space-4); background: var(--color-warning-bg); color: var(--color-warning); }
.confirm-danger { background: var(--color-danger-bg); color: var(--color-danger); }
.confirm-box h3 { margin: 0 0 var(--space-2); font-size: var(--text-lg); }
.confirm-box p { margin: 0 0 var(--space-6); color: var(--color-text-secondary); font-size: var(--text-base); }
.confirm-actions { display: flex; gap: var(--space-3); justify-content: flex-end; }
.btn { padding: 9px 18px; border-radius: var(--radius-sm); font-size: var(--text-base); transition: all var(--duration-fast) var(--ease); }
.btn-ghost { border: 1px solid var(--color-border); background: var(--color-surface); }
.btn-ghost:hover { background: var(--color-surface-muted); }
.btn-primary { background: var(--color-primary); color: #fff; }
.btn-primary:hover { background: var(--color-primary-hover); }
.btn-danger { background: var(--color-danger); }
.btn-danger:hover { background: #d93b40; }
</style>
