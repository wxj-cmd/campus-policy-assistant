<template>
  <div class="agent-steps">
    <button class="agent-toggle" @click="open = !open">
      <span class="agent-dot" :class="{ active: active }"></span>
      <Sparkles :size="14" />
      <span>{{ title }}</span>
      <span v-if="active" class="agent-running">进行中</span>
      <ChevronDown :size="14" class="agent-chevron" :class="{ open }" />
    </button>
    <Transition name="slide">
      <ol v-if="open" class="agent-list">
        <li v-for="(step, i) in steps" :key="i">
          <span class="step-index">{{ i + 1 }}</span>
          <span>{{ step }}</span>
        </li>
        <li v-if="!steps.length" class="step-empty">本次回答未调用深度检索工具</li>
      </ol>
    </Transition>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { Sparkles, ChevronDown } from 'lucide-vue-next'
defineProps({
  steps: { type: Array, default: () => [] },
  active: { type: Boolean, default: false },
  title: { type: String, default: '查证过程' },
})
const open = ref(false)
</script>

<style scoped>
.agent-steps { border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface-muted); overflow: hidden; }
.agent-toggle { display: flex; align-items: center; gap: 7px; padding: 6px 10px; width: 100%; text-align: left; font-size: var(--text-xs); color: var(--color-text-secondary); }
.agent-toggle:hover { color: var(--color-text); }
.agent-toggle svg { flex-shrink: 0; }
.agent-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--color-success); }
.agent-dot.active { background: var(--color-primary); animation: pulse 1.2s infinite; }
.agent-running { margin-left: auto; color: var(--color-primary); }
.agent-chevron { margin-left: auto; transition: transform var(--duration-fast); }
.agent-toggle .agent-running + .agent-chevron { margin-left: 0; }
.agent-chevron.open { transform: rotate(180deg); }
.agent-list { margin: 0; padding: 4px 10px 10px 30px; list-style: none; border-top: 1px solid var(--color-divider); }
.agent-list li { display: flex; align-items: baseline; gap: 8px; font-size: var(--text-xs); color: var(--color-text-secondary); padding: 3px 0; line-height: 1.5; }
.step-index { display: inline-flex; align-items: center; justify-content: center; width: 16px; height: 16px; border-radius: 50%; background: var(--color-primary-50); color: var(--color-primary); font-size: 10px; flex-shrink: 0; }
.step-empty { color: var(--color-text-tertiary); }
@keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.35; } }
.slide-enter-active, .slide-leave-active { transition: all var(--duration-fast) var(--ease); }
.slide-enter-from, .slide-leave-to { opacity: 0; transform: translateY(-4px); }
</style>
