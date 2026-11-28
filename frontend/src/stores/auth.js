import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { authApi } from '@/api'

export const useAuthStore = defineStore('auth', () => {
  const user = ref(JSON.parse(localStorage.getItem('user') || 'null'))
  const accessToken = ref(localStorage.getItem('access_token') || '')
  const refreshToken = ref(localStorage.getItem('refresh_token') || '')

  const isLoggedIn = computed(() => !!accessToken.value)
  const role = computed(() => user.value?.role || '')
  const isAdmin = computed(() => ['admin', 'super_admin'].includes(role.value))
  const isSuperAdmin = computed(() => role.value === 'super_admin')
  const displayName = computed(() => user.value?.display_name || user.value?.username || '')

  async function login(username, password) {
    const res = await authApi.login(username, password)
    const data = res.data

    accessToken.value = data.access_token
    refreshToken.value = data.refresh_token
    user.value = data.user

    localStorage.setItem('access_token', data.access_token)
    localStorage.setItem('refresh_token', data.refresh_token)
    localStorage.setItem('user', JSON.stringify(data.user))

    return data
  }

  async function register(data) {
    const res = await authApi.register(data)
    return res.data
  }

  function logout() {
    user.value = null
    accessToken.value = ''
    refreshToken.value = ''
    ;['user', 'access_token', 'refresh_token'].forEach((key) => localStorage.removeItem(key))
  }

  async function fetchUser() {
    try {
      const res = await authApi.getMe()
      user.value = res.data
      localStorage.setItem('user', JSON.stringify(res.data))
    } catch {
      logout()
    }
  }

  return {
    user,
    accessToken,
    refreshToken,
    isLoggedIn,
    role,
    isAdmin,
    isSuperAdmin,
    displayName,
    login,
    register,
    logout,
    fetchUser,
  }
})
