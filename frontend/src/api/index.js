import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 60000,
})

// 请求拦截器：自动添加 Token
api.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('access_token')
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => Promise.reject(error)
)

// 响应拦截器：Token 过期自动刷新
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config

    // 401 且不是刷新 Token 的请求
    if (error.response?.status === 401 && !originalRequest._retry) {
      originalRequest._retry = true

      const refreshToken = localStorage.getItem('refresh_token')
      if (refreshToken) {
        try {
          const res = await axios.post('/api/auth/refresh', {
            refresh_token: refreshToken,
          })
          const newToken = res.data.access_token
          localStorage.setItem('access_token', newToken)
          originalRequest.headers.Authorization = `Bearer ${newToken}`
          return api(originalRequest)
        } catch {
          // 刷新失败，跳转登录
          localStorage.clear()
          window.location.href = '/login'
        }
      } else {
        localStorage.clear()
        window.location.href = '/login'
      }
    }

    return Promise.reject(error)
  }
)

// ==================== 认证接口 ====================

export const authApi = {
  login(username, password) {
    return api.post('/auth/login', { username, password })
  },
  register(data) {
    return api.post('/auth/register', data)
  },
  refreshToken(refreshToken) {
    return api.post('/auth/refresh', { refresh_token: refreshToken })
  },
  getMe() {
    return api.get('/auth/me')
  },
}

// ==================== 对话接口 ====================

export const conversationApi = {
  list() {
    return api.get('/conversations')
  },
  create(title = '新对话') {
    return api.post('/conversations', { title })
  },
  getDetail(convId) {
    return api.get(`/conversations/${convId}`)
  },
  updateTitle(convId, title) {
    return api.put(`/conversations/${convId}/title`, { title })
  },
  delete(convId) {
    return api.delete(`/conversations/${convId}`)
  },
}

// ==================== 问答接口 ====================

export const chatApi = {
  send(question, conversationId = null) {
    return api.post('/chat', { question, conversation_id: conversationId, stream: true })
  },
}

// ==================== 后台管理接口 ====================

export const adminApi = {
  listUsers(params) {
    return api.get('/admin/users', { params })
  },
  updateUserStatus(userId, status) {
    return api.put(`/admin/users/${userId}/status`, null, { params: { status } })
  },
  updateUserRole(userId, role) {
    return api.put(`/admin/users/${userId}/role`, null, { params: { role } })
  },
  getUserConversations(username) {
    return api.get('/admin/conversations', { params: { username } })
  },
  getConversationDetail(convId) {
    return api.get(`/admin/conversations/${convId}`)
  },
  getLogs(params) {
    return api.get('/admin/logs', { params })
  },
}

export default api
