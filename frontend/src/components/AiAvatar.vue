<template>
  <div class="ai-avatar" :style="{ width: size + 'px', height: size + 'px' }">
    <img :src="logo" alt="攀小智" />
  </div>
</template>

<script setup>
import logo from '@/assets/brand/logo.png'
defineProps({ size: { type: Number, default: 36 } })
</script>

<style scoped>
.ai-avatar { border-radius: 50%; background: #fff; border: 1px solid var(--color-border); display: flex; align-items: center; justify-content: center; flex-shrink: 0; overflow: hidden; box-shadow: var(--shadow-xs); }
.ai-avatar img { width: 84%; height: 84%; object-fit: contain; }
</style>
