<template>
  <div class="page-loading"><div class="spinner"></div><span v-if="text">{{ text }}</span></div>
</template>

<script setup>
defineProps({ text: { type: String, default: '加载中…' } })
</script>

<style scoped>
.page-loading { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; padding: 48px; color: var(--color-text-tertiary); font-size: var(--text-sm); }
.spinner { width: 28px; height: 28px; border: 2px solid var(--color-primary-100); border-top-color: var(--color-primary); border-radius: 50%; animation: spin 0.8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
