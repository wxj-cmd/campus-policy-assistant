import { ref } from 'vue'

export const toasts = ref([])
let seq = 0

export function toast(message, type = 'info', duration = 3000) {
  const id = ++seq
  toasts.value.push({ id, message, type })
  setTimeout(() => dismiss(id), duration)
  return id
}

export function dismiss(id) {
  toasts.value = toasts.value.filter((t) => t.id !== id)
}

export const success = (msg) => toast(msg, 'success')
export const error = (msg) => toast(msg, 'error')
export const warning = (msg) => toast(msg, 'warning')
export default { toast, success, error, warning }
