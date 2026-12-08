<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import type { ApiError } from '../api/client'

const router = useRouter()
const auth = useAuthStore()

const mode = ref<'login' | 'register'>('login')
const username = ref('')
const password = ref('')
const displayName = ref('')
const rememberMe = ref(true)
const loading = ref(false)
const errorMsg = ref('')

async function handleSubmit() {
  errorMsg.value = ''
  if (!username.value.trim() || !password.value) {
    errorMsg.value = '请填写账号与密码'
    return
  }

  loading.value = true
  try {
    if (mode.value === 'login') {
      await auth.login(username.value.trim(), password.value, rememberMe.value)
    } else {
      await auth.register(username.value.trim(), password.value, displayName.value.trim() || undefined)
    }
    await router.push('/')
  } catch (err) {
    const apiErr = err as ApiError
    errorMsg.value = apiErr?.message || '操作未成功，请检查输入重试'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="auth-shell">
    <div class="ambient-orb orb-1"></div>
    <div class="ambient-orb orb-2"></div>

    <main class="auth-card">
      <div class="brand-head">
        <img
          :src="'/avatars/zhixia/zhixia-avatar-2-summer-sky.jpg'"
          alt="林知夏"
          class="brand-avatar"
        />
        <div class="brand-meta">
          <span class="eyebrow">数字伴侣空间</span>
          <h1>林知夏 · 日常通讯录</h1>
          <p>一个账号与一位角色，只有一条一直延续下去的对话</p>
        </div>
      </div>

      <div class="mode-tabs" role="tablist">
        <button
          type="button"
          :class="['tab-btn', { active: mode === 'login' }]"
          @click="mode = 'login'; errorMsg = ''"
        >
          登录
        </button>
        <button
          type="button"
          :class="['tab-btn', { active: mode === 'register' }]"
          @click="mode = 'register'; errorMsg = ''"
        >
          注册新账号
        </button>
      </div>

      <form class="auth-form" @submit.prevent="handleSubmit">
        <label class="field">
          <span>用户名</span>
          <input
            v-model="username"
            type="text"
            autocomplete="username"
            placeholder="输入用户名"
            required
          />
        </label>

        <label v-if="mode === 'register'" class="field">
          <span>她怎么称呼你（选填）</span>
          <input
            v-model="displayName"
            type="text"
            placeholder="比如 阿彬 / 小林"
          />
        </label>

        <label class="field">
          <span>密码</span>
          <input
            v-model="password"
            type="password"
            autocomplete="current-password"
            :placeholder="mode === 'register' ? '至少 6 位字符' : '输入登录密码'"
            required
          />
        </label>

        <label v-if="mode === 'login'" class="remember-row">
          <input v-model="rememberMe" type="checkbox" />
          <span>30 天内在此浏览器保持免登录</span>
        </label>

        <div v-if="errorMsg" class="error-banner" role="alert">
          {{ errorMsg }}
        </div>

        <button type="submit" class="submit-btn" :disabled="loading">
          {{ loading ? '正在进入…' : mode === 'login' ? '进入空间' : '注册并开始认识她' }}
        </button>
      </form>
    </main>
  </div>
</template>

<style scoped>
.auth-shell {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--w-bg-canvas);
  color: var(--w-text-primary);
  position: relative;
  overflow: hidden;
}

.ambient-orb {
  position: absolute;
  border-radius: 50%;
  filter: blur(80px);
  pointer-events: none;
  opacity: 0.55;
}

.orb-1 {
  width: 420px;
  height: 420px;
  background: #EDE4D5;
  top: -100px;
  left: -80px;
}

.orb-2 {
  width: 360px;
  height: 360px;
  background: #E3EAE1;
  bottom: -90px;
  right: -60px;
}

.auth-card {
  position: relative;
  z-index: 1;
  width: 100%;
  max-width: 420px;
  padding: 34px 32px 30px;
  background: var(--w-bg-glass-strong);
  backdrop-filter: blur(24px) saturate(160%);
  border: 1px solid rgba(255, 255, 255, 0.75);
  box-shadow:
    0 18px 48px rgba(28, 25, 23, 0.06),
    0 1px 2px rgba(28, 25, 23, 0.04);
  border-radius: 24px;
}

.brand-head {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-bottom: 24px;
}

.brand-avatar {
  width: 60px;
  height: 60px;
  border-radius: 50%;
  object-fit: cover;
  border: 2px solid #FFFFFF;
  box-shadow: 0 4px 14px rgba(28, 25, 23, 0.09);
  flex-shrink: 0;
}

.eyebrow {
  display: inline-block;
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--w-accent);
  font-weight: 600;
  margin-bottom: 3px;
}

.brand-meta h1 {
  margin: 0;
  font-size: 19px;
  font-weight: 650;
  letter-spacing: -0.01em;
}

.brand-meta p {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--w-text-muted);
  line-height: 1.45;
}

.mode-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  padding: 4px;
  background: rgba(28, 25, 23, 0.05);
  border-radius: 12px;
  margin-bottom: 20px;
}

.tab-btn {
  border: none;
  background: transparent;
  padding: 8px 12px;
  font-size: 13.5px;
  font-weight: 500;
  color: var(--w-text-secondary);
  border-radius: 9px;
  cursor: pointer;
  transition: all 0.18s ease;
}

.tab-btn.active {
  background: #FFFFFF;
  color: var(--w-text-primary);
  box-shadow: 0 1px 3px rgba(28, 25, 23, 0.08);
}

.auth-form {
  display: flex;
  flex-direction: column;
  gap: 15px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field span {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--w-text-secondary);
}

.field input {
  padding: 11px 14px;
  border-radius: 12px;
  border: 1px solid var(--w-border-strong);
  background: rgba(255, 255, 255, 0.92);
  color: var(--w-text-primary);
  font-size: 14px;
  outline: none;
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.field input:focus {
  border-color: var(--w-text-primary);
  box-shadow: 0 0 0 3px rgba(28, 25, 23, 0.06);
}

.remember-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--w-text-secondary);
  cursor: pointer;
  user-select: none;
}

.error-banner {
  padding: 10px 12px;
  border-radius: 11px;
  background: rgba(239, 68, 68, 0.08);
  border: 1px solid rgba(239, 68, 68, 0.2);
  color: #B91C1C;
  font-size: 13px;
}

.submit-btn {
  margin-top: 4px;
  padding: 12px 16px;
  border: none;
  border-radius: 13px;
  background: var(--w-user-bubble-bg);
  color: var(--w-user-bubble-fg);
  font-size: 14px;
  font-weight: 550;
  cursor: pointer;
  transition: opacity 0.16s ease, transform 0.1s ease;
}

.submit-btn:hover:not(:disabled) {
  opacity: 0.92;
}

.submit-btn:active:not(:disabled) {
  transform: scale(0.99);
}

.submit-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
