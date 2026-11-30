<template>
  <span class="role-tag" :class="`role-${normalized}`">{{ label }}</span>
</template>

<script setup>
import { computed } from 'vue'
const props = defineProps({ role: { type: String, default: 'student' } })
const normalized = computed(() => {
  const map = { student: 'student', teacher: 'teacher', admin: 'admin', super_admin: 'superadmin' }
  return map[props.role] || 'student'
})
const label = computed(() => ({
  student: '学生', teacher: '教师', admin: '管理员', superadmin: '超级管理员',
})[normalized.value])
</script>

<style scoped>
.role-tag { display: inline-flex; align-items: center; padding: 2px 9px; border-radius: var(--radius-full); font-size: var(--text-xs); font-weight: 500; white-space: nowrap; line-height: 1.6; }
.role-student { background: var(--color-primary-50); color: var(--color-primary); }
.role-teacher { background: #E8F6F1; color: #21805A; }
.role-admin { background: var(--color-warning-bg); color: #A66C00; }
.role-superadmin { background: #F3EAFE; color: #7B3FA0; }
</style>
