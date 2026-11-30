<template>
  <div class="brand" :class="{ 'brand-compact': compact, 'brand-light': light }">
    <img :src="logo" alt="攀枝花学院校徽" class="brand-logo" />
    <div class="brand-text" v-if="!compact">
      <div class="brand-school">攀枝花学院</div>
      <div class="brand-product">攀小智 <span>智能政策助手</span></div>
    </div>
  </div>
</template>

<script setup>
import logo from '@/assets/brand/logo.png'
defineProps({ compact: Boolean, light: Boolean })
</script>

<style scoped>
.brand { display: flex; align-items: center; gap: 12px; }
.brand-logo { width: 40px; height: 40px; object-fit: contain; flex-shrink: 0; }
.brand-compact .brand-logo { width: 34px; height: 34px; }
.brand-school { font-size: 16px; font-weight: 600; letter-spacing: 0.5px; color: var(--color-brand-deep); line-height: 1.25; }
.brand-product { font-size: 12px; color: var(--color-text-secondary); line-height: 1.4; margin-top: 2px; }
.brand-product span { color: var(--color-text-tertiary); }
.brand-light .brand-school { color: #fff; }
.brand-light .brand-product { color: rgba(255,255,255,0.8); }
.brand-light .brand-product span { color: rgba(255,255,255,0.55); }
</style>
