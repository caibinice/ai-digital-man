import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { apiRequest, setCsrfToken } from '../api/client'

export interface UserProfile {
  id: string
  username: string
  display_name: string
  role: 'admin' | 'member'
  timezone: string
  quiet_hours: { start: string; end: string }
  global_mute: boolean
  created_at: string
}

interface AuthResponse {
  user: UserProfile
  csrf_token: string
}

export const useAuthStore = defineStore('auth', () => {
  const user = ref<UserProfile | null>(null)
  const initialized = ref(false)
  const isAuthenticated = computed(() => !!user.value)
  const isAdmin = computed(() => user.value?.role === 'admin')

  async function checkSession(): Promise<boolean> {
    try {
      const res = await apiRequest<AuthResponse>('/api/v1/auth/me')
      user.value = res.user
      setCsrfToken(res.csrf_token)
      return true
    } catch {
      user.value = null
      setCsrfToken('')
      return false
    } finally {
      initialized.value = true
    }
  }

  async function login(username: string, password: string, rememberMe = true): Promise<void> {
    const res = await apiRequest<AuthResponse>('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password, remember_me: rememberMe }),
    })
    user.value = res.user
    setCsrfToken(res.csrf_token)
    initialized.value = true
  }

  async function register(username: string, password: string, displayName?: string): Promise<void> {
    const res = await apiRequest<AuthResponse>('/api/v1/auth/register', {
      method: 'POST',
      body: JSON.stringify({
        username,
        password,
        display_name: displayName || username,
      }),
    })
    user.value = res.user
    setCsrfToken(res.csrf_token)
    initialized.value = true
  }

  async function logout(): Promise<void> {
    try {
      await apiRequest('/api/v1/auth/logout', { method: 'POST' })
    } catch {
      // ignore
    }
    user.value = null
    setCsrfToken('')
  }

  return {
    user,
    initialized,
    isAuthenticated,
    isAdmin,
    checkSession,
    login,
    register,
    logout,
  }
})
