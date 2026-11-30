<template>
  <div class="source-card">
    <button class="source-head" @click="expanded = !expanded" :aria-expanded="expanded">
      <span class="source-icon"><FileText :size="15" /></span>
      <span class="source-title truncate">{{ name }}</span>
      <span v-if="permission" class="source-perm">{{ permission === 'teacher' ? '教师可见' : '公开' }}</span>
      <ChevronDown :size="15" class="source-chevron" :class="{ open: expanded }" />
    </button>
    <Transition name="slide">
      <div v-if="expanded" class="source-body">
        <div v-if="page" class="source-meta">页码 / 位置：{{ page }}</div>
        <div class="source-excerpt">{{ content || '（该片段无正文预览）' }}</div>
      </div>
    </Transition>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { FileText, ChevronDown } from 'lucide-vue-next'
const props = defineProps({ source: { type: Object, required: true } })
const expanded = ref(false)
const name = computed(() => props.source.source || props.source.file_name || props.source.title || '未知文件')
const content = computed(() => props.source.content || props.source.text || '')
const page = computed(() => props.source.page || '')
const permission = computed(() => props.source.permission || '')
</script>

<style scoped>
.source-card { border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface); overflow: hidden; }
.source-card:hover { border-color: var(--color-primary-100); }
.source-head { display: flex; align-items: center; gap: 8px; width: 100%; padding: 8px 10px; text-align: left; }
.source-icon { color: var(--color-primary); display: flex; flex-shrink: 0; }
.source-title { flex: 1; font-size: var(--text-sm); color: var(--color-text); font-weight: 500; }
.source-perm { font-size: 11px; color: var(--color-text-tertiary); background: var(--color-surface-muted); padding: 1px 7px; border-radius: var(--radius-full); flex-shrink: 0; }
.source-chevron { color: var(--color-text-tertiary); transition: transform var(--duration-fast); flex-shrink: 0; }
.source-chevron.open { transform: rotate(180deg); }
.source-body { padding: 0 10px 10px 33px; border-top: 1px solid var(--color-divider); }
.source-meta { font-size: var(--text-xs); color: var(--color-text-tertiary); padding-top: 8px; }
.source-excerpt { font-size: var(--text-sm); color: var(--color-text-secondary); line-height: 1.7; margin-top: 4px; white-space: pre-wrap; max-height: 180px; overflow-y: auto; }
.slide-enter-active, .slide-leave-active { transition: all var(--duration-fast) var(--ease); }
.slide-enter-from, .slide-leave-to { opacity: 0; transform: translateY(-4px); }
</style>
