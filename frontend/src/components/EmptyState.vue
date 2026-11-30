<template>
  <div class="empty-state">
    <div class="empty-icon"><slot name="icon"><Inbox :size="30" /></slot></div>
    <h3 v-if="title">{{ title }}</h3>
    <p v-if="description">{{ description }}</p>
    <slot />
  </div>
</template>

<script setup>
import { Inbox } from 'lucide-vue-next'
defineProps({ title: String, description: String })
</script>

<style scoped>
.empty-state { display: flex; flex-direction: column; align-items: center; justify-content: center; padding: var(--space-10) var(--space-4); text-align: center; color: var(--color-text-secondary); }
.empty-icon { width: 64px; height: 64px; border-radius: 50%; background: var(--color-primary-50); color: var(--color-primary); display: flex; align-items: center; justify-content: center; margin-bottom: var(--space-4); }
.empty-state h3 { margin: 0 0 var(--space-2); font-size: var(--text-md); color: var(--color-text); }
.empty-state p { margin: 0; font-size: var(--text-sm); max-width: 320px; line-height: 1.7; }
</style>
