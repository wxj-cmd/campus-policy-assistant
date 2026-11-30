import axios from 'axios'

const api = axios.create({ baseURL: '/api', timeout: 60000 })

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
}, (error) => Promise.reject(error))

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const original = error.config
    if (error.response?.status === 401 && !original._retry) {
      original._retry = true
      const refreshToken = localStorage.getItem('refresh_token')
      if (refreshToken) {
        try {
          const res = await axios.post('/api/auth/refresh', { refresh_token: refreshToken })
          const newToken = res.data.access_token
          localStorage.setItem('access_token', newToken)
          original.headers.Authorization = `Bearer ${newToken}`
          return api(original)
        } catch {
          localStorage.removeItem('access_token')
          localStorage.removeItem('refresh_token')
          localStorage.removeItem('user')
          window.location.href = '/login'
        }
      } else {
        window.location.href = '/login'
      }
    }
    return Promise.reject(error)
  }
)

export const authApi = {
  login: (username, password) => api.post('/auth/login', { username, password }),
  register: (data) => api.post('/auth/register', data),
  refreshToken: (refresh_token) => api.post('/auth/refresh', { refresh_token }),
  getMe: () => api.get('/auth/me'),
}

export const conversationApi = {
  list: () => api.get('/conversations'),
  create: (title = '新对话') => api.post('/conversations', { title }),
  getDetail: (id) => api.get(`/conversations/${id}`),
  updateTitle: (id, title) => api.put(`/conversations/${id}/title`, { title }),
  delete: (id) => api.delete(`/conversations/${id}`),
}

export const chatApi = {
  send: (question, conversation_id = null) =>
    api.post('/chat', { question, conversation_id, stream: true }),
}

export const policyApi = {
  list: (params) => api.get('/policies', { params }),
  detail: (source) => api.get('/docs', { params: { source } }),
  previewBlob: (source) => api.get('/docs/preview', { params: { source }, responseType: 'blob' }),
  fileBlob: (source) => api.get('/docs/file', { params: { source }, responseType: 'blob' }),
}

export const escalationApi = {
  submit: (data) => api.post('/escalations', data),
}

export const adminApi = {
  listUsers: (params) => api.get('/admin/users', { params }),
  updateUserStatus: (id, status) => api.put(`/admin/users/${id}/status`, null, { params: { status } }),
  updateUserRole: (id, role) => api.put(`/admin/users/${id}/role`, null, { params: { role } }),
  getUserConversations: (username) => api.get('/admin/conversations', { params: { username } }),
  getConversationDetail: (id) => api.get(`/admin/conversations/${id}`),
  getLogs: (params) => api.get('/admin/logs', { params }),
  clearCache: () => api.post('/admin/cache/clear'),
  overview: () => api.get('/admin/overview'),
  listEscalations: (params) => api.get('/admin/escalations', { params }),
  resolveEscalation: (id, data) => api.put(`/admin/escalations/${id}`, data),
}

export default api
