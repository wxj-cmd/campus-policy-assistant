<template>
  <button class="source-link" type="button" @click="$emit('preview', source)" :title="`在右侧预览：${name}`">
    <span class="source-icon"><FileText :size="15" /></span>
    <span class="source-title truncate">{{ name }}</span>
    <span v-if="permission" class="source-perm">{{ permission === 'teacher' ? '教师可见' : '公开' }}</span>
    <ExternalLink :size="14" class="source-arrow" />
  </button>
</template>

<script setup>
import { computed } from 'vue'
import { FileText, ExternalLink } from 'lucide-vue-next'

const props = defineProps({ source: { type: Object, required: true } })
defineEmits(['preview'])

const name = computed(() => props.source.source || props.source.file_name || props.source.title || '未知文件')
const permission = computed(() => props.source.permission || '')
</script>

<style scoped>
.source-link {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  text-align: left;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface);
  transition: border-color var(--duration-fast), background var(--duration-fast);
}
.source-link:hover {
  border-color: var(--color-primary);
  background: var(--color-primary-50, #f4f7ff);
}
.source-icon { color: var(--color-primary); display: flex; flex-shrink: 0; }
.source-title {
  flex: 1;
  min-width: 0;
  font-size: var(--text-sm);
  color: var(--color-primary);
  font-weight: 500;
}
.source-link:hover .source-title { text-decoration: underline; }
.source-perm {
  font-size: 11px;
  color: var(--color-text-tertiary);
  background: var(--color-surface-muted);
  padding: 1px 7px;
  border-radius: var(--radius-full);
  flex-shrink: 0;
}
.source-arrow { color: var(--color-text-tertiary); flex-shrink: 0; }
.truncate { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
