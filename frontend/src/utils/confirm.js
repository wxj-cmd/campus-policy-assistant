import { ref } from 'vue'

export const confirmState = ref({ visible: false, title: '', message: '', confirmText: '确定', cancelText: '取消', type: 'warning' })
let resolver = null

export function confirm(options) {
  const opts = typeof options === 'string'
    ? { message: options }
    : options
  confirmState.value = {
    visible: true,
    title: opts.title || '提示',
    message: opts.message || '',
    confirmText: opts.confirmText || '确定',
    cancelText: opts.cancelText || '取消',
    type: opts.type || 'warning',
  }
  return new Promise((resolve) => { resolver = resolve })
}

export function resolveConfirm(value) {
  confirmState.value.visible = false
  if (resolver) { resolver(value); resolver = null }
}
