import axios from 'axios'

export const api = axios.create({ baseURL: '/api/v1', timeout: 15_000 })

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('x_agent_ops_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const original = error.config as (typeof error.config & { _retry?: boolean }) | undefined
    const refreshToken = localStorage.getItem('x_agent_ops_refresh_token')
    if (error.response?.status === 401 && original && !original._retry && refreshToken && !original.url?.includes('/auth/refresh')) {
      original._retry = true
      try {
        const { data } = await api.post('/auth/refresh', { refresh_token: refreshToken })
        localStorage.setItem('x_agent_ops_token', data.access_token)
        localStorage.setItem('x_agent_ops_refresh_token', data.refresh_token)
        original.headers = original.headers || {}
        original.headers.Authorization = `Bearer ${data.access_token}`
        return api(original)
      } catch {
        localStorage.removeItem('x_agent_ops_token')
        localStorage.removeItem('x_agent_ops_refresh_token')
        window.location.href = '/login'
      }
    }
    if (error.response?.status === 401) {
      localStorage.removeItem('x_agent_ops_token')
      localStorage.removeItem('x_agent_ops_refresh_token')
      window.location.href = '/login'
    }
    return Promise.reject(error)
  },
)
