<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import {
  Lock,
  PanelRightOpen,
  PanelRightClose,
  Send,
  Image as ImageIcon,
  Mic,
  LogOut,
  SlidersHorizontal,
  Sparkles,
  BookOpen,
  HeartHandshake,
  ArrowDown,
  Square,
  Smartphone,
  Copy,
  Check,
  X,
} from 'lucide-vue-next'
import { useAuthStore } from '../stores/auth'
import { useCompanionStore, type AgentItem, type ChatMessage } from '../stores/companion'

const router = useRouter()
const auth = useAuthStore()
const store = useCompanionStore()

const draftText = ref('')
const drawerOpen = ref(true)
const drawerTab = ref<'diaries' | 'memories' | 'prefs'>('diaries')
const toastText = ref('')
const scrollEl = ref<HTMLElement | null>(null)
const textareaEl = ref<HTMLTextAreaElement | null>(null)
const fileInputEl = ref<HTMLInputElement | null>(null)
const pendingImages = ref<string[]>([])
const uploadingImage = ref(false)
const hasUnreadBelow = ref(false)
const isNearBottom = ref(true)
const qqBindData = ref<{ code: string; command: string; expires_in_sec: number } | null>(null)
const issuingBindCode = ref(false)
const copiedBindCmd = ref(false)

let toastTimer: number | null = null
let pollTimer: number | null = null

function showToast(msg: string) {
  toastText.value = msg
  if (toastTimer) window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    toastText.value = ''
  }, 2400)
}

const stageLabelMap: Record<string, string> = {
  acquaintance: '初识',
  friend: '熟络',
  confidant: '老友',
}

const currentStageLabel = computed(() => {
  const st = store.activeAgent?.relationship?.stage || 'friend'
  return stageLabelMap[st] || '熟络'
})

const headerPresenceText = computed(() => {
  if (store.livePresence === 'searching') return '正在上网翻翻看…'
  if (store.livePresence === 'thinking') return '正在想怎么回你…'
  if (store.livePresence === 'typing') return '对方正在输入…'
  if (store.activeAgent?.relationship && !store.activeAgent.relationship.proactive_enabled) {
    return '在线 · 乖乖勿扰中（装自闭）'
  }
  return store.activeAgent?.presence?.status_note || '在线 · 桌边瞎逛中'
})

function checkScrollPosition() {
  const el = scrollEl.value
  if (!el) return
  const dist = el.scrollHeight - el.scrollTop - el.clientHeight
  isNearBottom.value = dist < 72
  if (isNearBottom.value) {
    hasUnreadBelow.value = false
  }

  // Upward infinite cursor pagination
  if (el.scrollTop < 36 && store.hasMoreHistory && !store.loadingHistory) {
    const prevHeight = el.scrollHeight
    store.loadOlderMessages().then(async (added) => {
      if (added > 0) {
        await nextTick()
        if (scrollEl.value) {
          scrollEl.value.scrollTop = scrollEl.value.scrollHeight - prevHeight
        }
      }
    })
  }
}

async function scrollToBottom(force = false) {
  await nextTick()
  const el = scrollEl.value
  if (!el) return
  if (force || isNearBottom.value) {
    el.scrollTop = el.scrollHeight
    hasUnreadBelow.value = false
    isNearBottom.value = true
  } else {
    hasUnreadBelow.value = true
  }
}

function handleSelectAgent(ag: AgentItem) {
  if (ag.status_mode !== 'online') {
    showToast(`「${ag.display_name}」正在筹备独立灵魂档案与记忆空间，敬请期待`)
    return
  }
  if (ag.id !== store.activeAgentId) {
    store.loadInitialConversation(ag.id).then(() => scrollToBottom(true))
    store.loadSidebar(ag.id)
  }
}

function autoResizeInput() {
  const el = textareaEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 132)}px`
}

function handleComposerKeydown(e: KeyboardEvent) {
  // CRITICAL IME GUARD: Do NOT send while Chinese input method composition is active!
  if (e.isComposing || e.keyCode === 229) {
    return
  }
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    triggerSend()
  }
}

function getMsgImages(msg: ChatMessage): string[] {
  if (!msg.parts) return []
  return msg.parts
    .filter((p) => p && p.type === 'image' && typeof p.url === 'string' && p.url)
    .map((p) => p.url as string)
}

function getMsgSources(msg: ChatMessage): Array<{ title: string; url: string; source: string }> {
  if (!msg.parts) return []
  return msg.parts
    .filter((p) => p && p.type === 'source' && typeof p.url === 'string' && p.url)
    .map((p) => ({
      title: String(p.title || '查看原帖'),
      url: String(p.url),
      source: String(p.source || '来源'),
    }))
}

async function processImageFile(file: File) {
  if (!file.type.startsWith('image/')) {
    showToast('仅支持发送 JPG / PNG / WebP / GIF 图片')
    return
  }
  if (pendingImages.value.length >= 3) {
    showToast('单次最多附带 3 张图片')
    return
  }
  uploadingImage.value = true
  try {
    const dataUrl = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result || ''))
      reader.onerror = () => reject(new Error('读取图片失败'))
      reader.readAsDataURL(file)
    })
    const savedUrl = await store.uploadImage(dataUrl, file.name)
    pendingImages.value.push(savedUrl)
  } catch (err: unknown) {
    showToast((err as { message?: string })?.message || '图片上传失败')
  } finally {
    uploadingImage.value = false
  }
}

function handleFileInputChange(e: Event) {
  const input = e.target as HTMLInputElement
  const files = input.files
  if (files && files.length > 0) {
    Array.from(files).slice(0, 3).forEach((f) => {
      processImageFile(f)
    })
  }
  input.value = ''
}

function handleComposerPaste(e: ClipboardEvent) {
  const items = e.clipboardData?.items
  if (!items) return
  for (const item of Array.from(items)) {
    if (item.type.startsWith('image/')) {
      const file = item.getAsFile()
      if (file) {
        e.preventDefault()
        processImageFile(file)
      }
    }
  }
}

function removePendingImage(idx: number) {
  pendingImages.value.splice(idx, 1)
}

async function triggerSend() {
  const text = draftText.value.trim()
  const imgs = [...pendingImages.value]
  if (!text && imgs.length === 0) return
  draftText.value = ''
  pendingImages.value = []
  await nextTick()
  if (textareaEl.value) {
    textareaEl.value.style.height = 'auto'
  }
  isNearBottom.value = true
  try {
    await store.sendMessage(
      text,
      () => {
        scrollToBottom(false)
      },
      imgs,
    )
  } catch (err: unknown) {
    const msg = (err as { message?: string })?.message || '发送失败，请稍后重试'
    showToast(msg)
  }
}

function shouldShowTimestamp(idx: number): boolean {
  if (idx === 0) return true
  const prev = store.messages[idx - 1]
  const curr = store.messages[idx]
  if (!prev || !curr) return false
  const diffMs = new Date(curr.created_at).getTime() - new Date(prev.created_at).getTime()
  return diffMs > 20 * 60 * 1000
}

function isLastInAssistantCluster(idx: number): boolean {
  const curr = store.messages[idx]
  const next = store.messages[idx + 1]
  if (!curr || curr.role !== 'assistant') return false
  if (!next || next.role !== 'assistant') return true
  return next.turn_id !== curr.turn_id
}

function isContinuationBubble(msg: ChatMessage, idx: number): boolean {
  const prev = store.messages[idx - 1]
  if (!prev) return false
  return prev.role === msg.role && prev.turn_id !== null && prev.turn_id === msg.turn_id
}

function formatTimeDivider(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  if (sameDay) return `${hh}:${mm}`
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hh}:${mm}`
}

async function handleIssueQQBindCode() {
  issuingBindCode.value = true
  try {
    const res = await store.issueQQBindCode()
    qqBindData.value = {
      code: res.code,
      command: res.command,
      expires_in_sec: res.expires_in_sec,
    }
    await store.loadSidebar(store.activeAgentId)
  } catch (err: unknown) {
    showToast((err as { message?: string })?.message || '生成绑定码失败')
  } finally {
    issuingBindCode.value = false
  }
}

async function copyQQBindCommand() {
  if (!qqBindData.value) return
  try {
    await navigator.clipboard.writeText(qqBindData.value.command)
    copiedBindCmd.value = true
    showToast(`已复制「${qqBindData.value.command}」，去手机 QQ 私聊发给林知夏即可`)
    window.setTimeout(() => {
      copiedBindCmd.value = false
    }, 2200)
  } catch {
    showToast(`请在手机 QQ 发送：${qqBindData.value.command}`)
  }
}

async function pollCrossChannelSync() {
  if (document.visibilityState !== 'visible') return
  try {
    const added = await store.syncLatestMessages()
    if (added > 0) {
      await scrollToBottom(false)
    }
    if (drawerOpen.value || qqBindData.value) {
      const wasBound = Boolean(store.sidebar?.qq_binding?.bound)
      await store.loadSidebar(store.activeAgentId)
      if (!wasBound && store.sidebar?.qq_binding?.bound) {
        qqBindData.value = null
        showToast('手机 QQ 绑定成功！现在双端共享同一条连续对话与记忆')
      }
    }
  } catch {
    // silent background sync
  }
}

async function handleLogout() {
  store.closeStream()
  await auth.logout()
  await router.push('/login')
}

onMounted(async () => {
  await store.loadAgents()
  await store.loadInitialConversation('zhixia')
  await scrollToBottom(true)
  await store.loadSidebar('zhixia')
  window.addEventListener('focus', pollCrossChannelSync)
  pollTimer = window.setInterval(pollCrossChannelSync, 6000)
})

onUnmounted(() => {
  window.removeEventListener('focus', pollCrossChannelSync)
  if (pollTimer) window.clearInterval(pollTimer)
  store.closeStream()
})
</script>

<template>
  <div class="companion-layout">
    <!-- Left Column: Contacts Roster (NO "New Chat" button by design!) -->
    <aside class="roster-sidebar">
      <div class="user-bar">
        <div class="user-identity">
          <div class="user-initial">
            {{ (auth.user?.display_name || auth.user?.username || 'U').slice(0, 1).toUpperCase() }}
          </div>
          <div class="user-names">
            <span class="u-name">{{ auth.user?.display_name || auth.user?.username }}</span>
            <span class="u-sub">@{{ auth.user?.username }}</span>
          </div>
        </div>

        <div class="user-actions">
          <button
            v-if="auth.isAdmin"
            type="button"
            class="admin-badge-btn"
            title="进入系统管理与透视控制台"
            @click="router.push('/admin')"
          >
            管理台 ↗
          </button>
          <button type="button" class="icon-btn" title="退出登录" @click="handleLogout">
            <LogOut :size="16" />
          </button>
        </div>
      </div>

      <div class="roster-section-label">
        <span>陪伴通讯录</span>
      </div>

      <div class="roster-list">
        <button
          v-for="ag in store.agents"
          :key="ag.id"
          type="button"
          :class="[
            'roster-item',
            {
              active: ag.id === store.activeAgentId && ag.status_mode === 'online',
              locked: ag.status_mode !== 'online',
            },
          ]"
          @click="handleSelectAgent(ag)"
        >
          <div class="avatar-wrap">
            <img
              v-if="ag.avatar_url"
              :src="ag.avatar_url"
              :alt="ag.display_name"
              class="roster-avatar"
            />
            <div v-else class="roster-avatar placeholder-avatar">
              {{ ag.display_name.slice(0, 1) }}
            </div>
            <span v-if="ag.status_mode === 'online'" class="online-dot"></span>
            <span v-else class="lock-dot">
              <Lock :size="10" />
            </span>
          </div>

          <div class="roster-info">
            <div class="roster-top-row">
              <span class="r-name">{{ ag.display_name }}</span>
              <span v-if="ag.status_mode !== 'online'" class="soon-pill">筹备中</span>
              <span v-else-if="ag.relationship" class="stage-mini">
                {{ stageLabelMap[ag.relationship.stage] || '熟络' }}
              </span>
            </div>
            <p class="r-preview">
              {{
                ag.status_mode === 'online'
                  ? ag.last_message_preview || ag.subtitle
                  : ag.subtitle
              }}
            </p>
          </div>
        </button>
      </div>

      <div class="roster-footer">
        <p>与每位角色仅保持唯一连续对话</p>
      </div>
    </aside>

    <!-- Center Column: Single Lifelong Conversation Timeline -->
    <section class="chat-stage">
      <!-- Liquid Glass Header -->
      <header class="chat-header">
        <div class="header-person">
          <img
            v-if="store.activeAgent?.avatar_url"
            :src="store.activeAgent.avatar_url"
            :alt="store.activeAgent.display_name"
            class="header-avatar"
          />
          <div class="header-titles">
            <div class="name-line">
              <h2>{{ store.activeAgent?.display_name || '林知夏' }}</h2>
              <span class="stage-pill">{{ currentStageLabel }}</span>
            </div>
            <div class="presence-line">
              <span
                :class="[
                  'presence-indicator',
                  { typing: store.livePresence !== 'idle' },
                ]"
              ></span>
              <span class="presence-text">{{ headerPresenceText }}</span>
            </div>
          </div>
        </div>

        <div class="header-controls">
          <button
            type="button"
            class="drawer-toggle-btn"
            :title="drawerOpen ? '收起侧记匣' : '展开知夏侧记匣'"
            @click="drawerOpen = !drawerOpen"
          >
            <PanelRightClose v-if="drawerOpen" :size="18" />
            <PanelRightOpen v-else :size="18" />
            <span>侧记匣</span>
          </button>
        </div>
      </header>

      <!-- Messages Timeline -->
      <div ref="scrollEl" class="timeline-scroll" @scroll="checkScrollPosition">
        <div class="timeline-inner">
          <div v-if="store.loadingHistory" class="history-loader">正在翻看更早的记录…</div>

          <div v-if="store.messages.length === 0 && !store.loadingHistory" class="welcome-card">
            <img
              :src="'/avatars/zhixia/zhixia-avatar-2-summer-sky.jpg'"
              alt="林知夏"
              class="welcome-avatar"
            />
            <h3>跟知夏打个招呼吧</h3>
            <p>
              二十一岁住在网线那头的造物少女。平时爱逛开源小玩意儿、看别人修老电器，闲下来翻翻公园拍鸟记录。随便聊点啥都行，不用端着。
            </p>
            <div class="quick-prompts">
              <button
                type="button"
                @click="draftText = '今天在忙啥好玩的呢'; triggerSend()"
              >
                今天在忙啥好玩的呢
              </button>
              <button
                type="button"
                @click="draftText = '盯了两小时代码日志眼睛都看花了，烦死'; triggerSend()"
              >
                盯了两小时日志烦死了
              </button>
              <button
                type="button"
                @click="draftText = '周末在家躺了一整天，啥正事也没干'; triggerSend()"
              >
                周末躺了一整天啥也没干
              </button>
            </div>
          </div>

          <template v-for="(msg, idx) in store.messages" :key="msg.id">
            <div v-if="shouldShowTimestamp(idx)" class="time-divider">
              <span>{{ formatTimeDivider(msg.created_at) }}</span>
            </div>

            <div
              :class="[
                'bubble-row',
                msg.role === 'user' ? 'is-user' : 'is-assistant',
                { continuation: isContinuationBubble(msg, idx) },
              ]"
            >
              <div v-if="msg.role === 'assistant'" class="row-avatar-slot">
                <img
                  v-if="isLastInAssistantCluster(idx) && store.activeAgent?.avatar_url"
                  :src="store.activeAgent.avatar_url"
                  alt="知夏"
                  class="msg-avatar"
                />
              </div>

              <div :class="['bubble-card', { streaming: msg.streaming }]">
                <div v-if="getMsgImages(msg).length" class="bubble-images">
                  <a
                    v-for="(imgUrl, iIdx) in getMsgImages(msg)"
                    :key="iIdx"
                    :href="imgUrl"
                    target="_blank"
                    rel="noopener noreferrer"
                    title="点击查看原图"
                  >
                    <img
                      :src="imgUrl"
                      alt="聊天图片"
                      class="bubble-img"
                    />
                  </a>
                </div>
                <span v-if="msg.content_text" class="bubble-text">{{ msg.content_text }}</span>
                <div v-if="getMsgSources(msg).length" class="source-links">
                  <a
                    v-for="(src, sIdx) in getMsgSources(msg)"
                    :key="sIdx"
                    :href="src.url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="source-chip"
                  >
                    <span class="src-site">{{ src.source }}</span>
                    <span class="src-title">{{ src.title }}</span>
                    <span>↗</span>
                  </a>
                </div>
                <span
                  v-if="
                    !isContinuationBubble(msg, idx) &&
                    (msg.source_channel === 'qq_official' || msg.source_channel === 'proactive')
                  "
                  class="channel-tag"
                >
                  {{ msg.source_channel === 'proactive' ? 'QQ 主动问候' : '来自手机 QQ' }}
                </span>
                <span v-if="msg.streaming && !msg.content_text" class="typing-dots">
                  <i></i><i></i><i></i>
                </span>
              </div>
            </div>
          </template>

          <div
            v-if="
              store.livePresence !== 'idle' &&
              !store.messages.some((m) => m.streaming)
            "
            class="bubble-row is-assistant typing-placeholder"
          >
            <div class="row-avatar-slot">
              <img
                v-if="store.activeAgent?.avatar_url"
                :src="store.activeAgent.avatar_url"
                alt="知夏"
                class="msg-avatar"
              />
            </div>
            <div class="bubble-card subtle-typing">
              <span class="typing-dots"><i></i><i></i><i></i></span>
            </div>
          </div>
        </div>
      </div>

      <!-- Non-hijacking floating unread pill when user scrolled up -->
      <button
        v-if="hasUnreadBelow"
        type="button"
        class="unread-float-pill"
        @click="scrollToBottom(true)"
      >
        <ArrowDown :size="14" />
        <span>知夏发来新消息</span>
      </button>

      <!-- Floating Capsule Composer -->
      <footer class="composer-area">
        <div v-if="pendingImages.length" class="pending-images-bar">
          <div v-for="(imgUrl, iIdx) in pendingImages" :key="imgUrl" class="pending-thumb">
            <img :src="imgUrl" alt="待发图片" />
            <button type="button" class="remove-img-btn" @click="removePendingImage(iIdx)">
              <X :size="11" />
            </button>
          </div>
        </div>
        <div class="composer-capsule">
          <input
            ref="fileInputEl"
            type="file"
            accept="image/jpeg,image/png,image/webp,image/gif"
            multiple
            style="display: none"
            @change="handleFileInputChange"
          />
          <div class="media-slots">
            <button
              type="button"
              class="slot-btn"
              :disabled="uploadingImage"
              title="发送图片给知夏看（也支持直接 Ctrl+V 粘贴截图）"
              @click="fileInputEl?.click()"
            >
              <ImageIcon :size="17" />
            </button>
            <button
              type="button"
              class="slot-btn"
              title="语音实时通话（Phase 2 多模态开放）"
              @click="showToast('情绪语音通话将在 Phase 2 开放')"
            >
              <Mic :size="17" />
            </button>
          </div>

          <textarea
            ref="textareaEl"
            v-model="draftText"
            rows="1"
            placeholder="跟知夏随便聊两句，或 Ctrl+V 贴张图给她看…（Enter 发送，Shift+Enter 换行）"
            @input="autoResizeInput"
            @keydown="handleComposerKeydown"
            @paste="handleComposerPaste"
          ></textarea>

          <button
            v-if="store.livePresence !== 'idle' && !draftText.trim() && !pendingImages.length"
            type="button"
            class="stop-btn"
            title="打断当前回复"
            @click="store.cancelActiveTurn()"
          >
            <Square :size="13" />
          </button>
          <button
            v-else
            type="button"
            class="send-btn"
            :disabled="!draftText.trim() && !pendingImages.length"
            title="发送"
            @click="triggerSend"
          >
            <Send :size="16" />
          </button>
        </div>
      </footer>
    </section>

    <!-- Right Collapsible Drawer: Diaries, Memories & Preferences -->
    <aside v-if="drawerOpen" class="companion-drawer">
      <div class="drawer-tabs">
        <button
          type="button"
          :class="['d-tab', { active: drawerTab === 'diaries' }]"
          @click="drawerTab = 'diaries'"
        >
          <BookOpen :size="14" />
          <span>她的随笔</span>
        </button>
        <button
          type="button"
          :class="['d-tab', { active: drawerTab === 'memories' }]"
          @click="drawerTab = 'memories'"
        >
          <Sparkles :size="14" />
          <span>记住的事</span>
        </button>
        <button
          type="button"
          :class="['d-tab', { active: drawerTab === 'prefs' }]"
          @click="drawerTab = 'prefs'"
        >
          <SlidersHorizontal :size="14" />
          <span>默契开关</span>
        </button>
      </div>

      <div class="drawer-body">
        <!-- Tab 1: Public Surfing Diaries -->
        <div v-if="drawerTab === 'diaries'" class="drawer-pane">
          <div class="persona-mini-card">
            <div class="pm-title">最近好奇的方向</div>
            <div class="curiosity-tags">
              <span
                v-for="(c, i) in store.sidebar?.inner_state.curiosities || []"
                :key="i"
                class="c-tag"
              >
                {{ c.topic }}
              </span>
            </div>
          </div>

          <div
            v-if="!store.sidebar?.public_diaries?.length"
            class="empty-box"
          >
            <p class="empty-title">今天还没写新的冲浪随笔</p>
            <p class="empty-desc">
              后台主动冲浪心跳（M1-4）开启后，她平时自己逛到的好玩帖子和私房吐槽都会记在这儿。管理员也可在「管理台」一键塞入测试随笔看她的反应变化。
            </p>
          </div>

          <article
            v-for="d in store.sidebar?.public_diaries || []"
            :key="d.id"
            class="diary-card"
          >
            <div class="diary-head">
              <h4>{{ d.topic }}</h4>
              <span>{{ formatTimeDivider(d.created_at) }}</span>
            </div>
            <p class="diary-take">{{ d.subjective_take }}</p>
            <p v-if="d.objective_notes" class="diary-note">{{ d.objective_notes }}</p>
          </article>
        </div>

        <!-- Tab 2: Grounded Memories -->
        <div v-else-if="drawerTab === 'memories'" class="drawer-pane">
          <div
            v-if="!store.sidebar?.memories?.length && !store.sidebar?.pending_hooks?.length"
            class="empty-box"
          >
            <p class="empty-title">长期记忆卡片匣</p>
            <p class="empty-desc">
              当前由完整对话轮次窗口承载短期记忆；M1-3 异步事实抽取接入后，她记住的关于你的事实、口误改口记录和未完话茬都会透明列在这里供你随时订正或遗忘。
            </p>
          </div>

          <div
            v-for="m in store.sidebar?.memories || []"
            :key="m.id"
            class="memory-card"
          >
            <span class="mem-scope">{{ m.scope }}</span>
            <div class="mem-main">{{ m.subject }} · {{ m.predicate }}：{{ m.value }}</div>
          </div>
        </div>

        <!-- Tab 3: Relationship & Proactive Preferences -->
        <div v-else class="drawer-pane">
          <div class="rel-status-card">
            <HeartHandshake :size="18" class="rel-icon" />
            <div>
              <div class="rel-title">
                当前默契：{{ currentStageLabel }}（{{
                  store.sidebar?.relationship.familiarity ?? 55
                }}/100）
              </div>
              <div
                v-if="store.sidebar?.relationship.mute_note"
                class="mute-note-tag"
              >
                小本本状态：{{ store.sidebar.relationship.mute_note }}
              </div>
            </div>
          </div>

          <!-- Mobile QQ Channel Binding Card -->
          <div v-if="store.sidebar?.qq_binding?.configured" class="qq-bind-card">
            <div class="qq-card-head">
              <div class="qq-head-left">
                <Smartphone :size="15" />
                <span>关联手机 QQ</span>
              </div>
              <span
                :class="[
                  'qq-ws-pill',
                  store.sidebar.qq_binding.bot_online ? 'is-online' : 'is-offline',
                ]"
              >
                {{ store.sidebar.qq_binding.bot_online ? '机器人在线' : '网关连接中' }}
              </span>
            </div>

            <template v-if="store.sidebar.qq_binding.bound && !qqBindData">
              <p class="qq-desc">
                已关联你的手机 QQ（<code>{{ store.sidebar.qq_binding.external_user_id_masked }}</code>）。你在手机 QQ 与网页端跟她聊的是同一条连续记忆，她也能在 QQ 上主动找你分享。
              </p>
              <button
                type="button"
                class="qq-ghost-btn"
                :disabled="issuingBindCode"
                @click="handleIssueQQBindCode"
              >
                换绑其他 QQ 号
              </button>
            </template>

            <template v-else>
              <p class="qq-desc">
                扫码加「{{ store.sidebar.qq_binding.bot_username }}」为 QQ 好友后，生成 6 位绑定暗号发给她，就能把手机 QQ 与当前网页账号打通成同一份记忆：
              </p>

              <div v-if="qqBindData" class="qq-code-box">
                <div class="qq-cmd-row">
                  <code class="qq-cmd-text">{{ qqBindData.command }}</code>
                  <button type="button" class="qq-copy-btn" @click="copyQQBindCommand">
                    <Check v-if="copiedBindCmd" :size="13" />
                    <Copy v-else :size="13" />
                    <span>{{ copiedBindCmd ? '已复制' : '复制指令' }}</span>
                  </button>
                </div>
                <div class="qq-code-hint">
                  在手机 QQ 私聊发送上方指令即可（10 分钟内有效，发送后自动同步）
                </div>
              </div>

              <button
                v-else
                type="button"
                class="qq-primary-btn"
                :disabled="issuingBindCode"
                @click="handleIssueQQBindCode"
              >
                {{ issuingBindCode ? '生成中…' : '生成 6 位 QQ 绑定暗号' }}
              </button>
            </template>
          </div>

          <div class="pref-list">
            <label class="pref-item">
              <div>
                <div class="p-name">允许她主动发消息分享</div>
                <div class="p-desc">关闭后她绝对安静不主动打扰（你也可以直接在聊天里跟她说“最近忙别找我”）</div>
              </div>
              <input
                type="checkbox"
                :checked="store.sidebar?.relationship.proactive_enabled ?? true"
                @change="
                  store.updatePreferences({
                    proactive_enabled: ($event.target as HTMLInputElement).checked,
                  })
                "
              />
            </label>

            <label class="pref-item">
              <div>
                <div class="p-name">随口提过大事的晚间轻问候</div>
                <div class="p-desc">开启时当晚 20:00–21:00 松弛时段轻轻关心一句，关掉则等你想说时自己开口</div>
              </div>
              <input
                type="checkbox"
                :checked="store.sidebar?.relationship.light_care_enabled ?? true"
                @change="
                  store.updatePreferences({
                    light_care_enabled: ($event.target as HTMLInputElement).checked,
                  })
                "
              />
            </label>

            <div class="quiet-box">
              <div class="p-name">夜间免打扰时段</div>
              <div class="p-desc">
                默认 {{ store.sidebar?.account_prefs.quiet_hours.start || '22:30' }} –
                {{ store.sidebar?.account_prefs.quiet_hours.end || '08:30' }} 不发日常主动消息
              </div>
            </div>
          </div>
        </div>
      </div>
    </aside>

    <!-- Gentle Glass Toast -->
    <Transition name="fade">
      <div v-if="toastText" class="glass-toast">
        {{ toastText }}
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.companion-layout {
  display: flex;
  height: 100vh;
  width: 100vw;
  overflow: hidden;
  background: var(--w-bg-canvas);
  color: var(--w-text-primary);
}

/* Left Roster Sidebar */
.roster-sidebar {
  width: 272px;
  flex-shrink: 0;
  background: var(--w-bg-sidebar);
  border-right: 1px solid var(--w-border-subtle);
  display: flex;
  flex-direction: column;
}

.user-bar {
  padding: 16px 16px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--w-border-subtle);
}

.user-identity {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.user-initial {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  background: #292524;
  color: #FAF8F5;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: 600;
  flex-shrink: 0;
}

.user-names {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.u-name {
  font-size: 13.5px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.u-sub {
  font-size: 11.5px;
  color: var(--w-text-muted);
}

.user-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.admin-badge-btn {
  padding: 4px 9px;
  border-radius: 8px;
  border: 1px solid rgba(28, 25, 23, 0.14);
  background: #1C1917;
  color: #F5F5F4;
  font-size: 11.5px;
  font-weight: 550;
  cursor: pointer;
  transition: opacity 0.15s;
}

.admin-badge-btn:hover {
  opacity: 0.88;
}

.icon-btn {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: none;
  background: transparent;
  color: var(--w-text-secondary);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.icon-btn:hover {
  background: var(--w-bg-hover);
  color: var(--w-text-primary);
}

.roster-section-label {
  padding: 14px 18px 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--w-text-muted);
  letter-spacing: 0.04em;
}

.roster-list {
  flex: 1;
  overflow-y: auto;
  padding: 0 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.roster-item {
  width: 100%;
  text-align: left;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 11px 12px;
  border: 1px solid transparent;
  border-radius: 14px;
  background: transparent;
  cursor: pointer;
  transition: all 0.16s ease;
}

.roster-item:hover {
  background: var(--w-bg-hover);
}

.roster-item.active {
  background: var(--w-bg-active);
  border-color: rgba(28, 25, 23, 0.06);
  box-shadow: 0 2px 8px rgba(28, 25, 23, 0.04);
}

.roster-item.locked {
  opacity: 0.62;
}

.avatar-wrap {
  position: relative;
  flex-shrink: 0;
}

.roster-avatar {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  object-fit: cover;
  display: block;
}

.placeholder-avatar {
  background: #DCD7CE;
  color: #57534E;
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: 600;
  font-size: 15px;
}

.online-dot {
  position: absolute;
  right: 1px;
  bottom: 1px;
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: var(--w-online-green);
  border: 2px solid #FFFFFF;
}

.lock-dot {
  position: absolute;
  right: -1px;
  bottom: -1px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #78716C;
  color: #FAF8F5;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1.5px solid var(--w-bg-sidebar);
}

.roster-info {
  min-width: 0;
  flex: 1;
}

.roster-top-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 3px;
}

.r-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--w-text-primary);
}

.soon-pill,
.stage-mini {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(28, 25, 23, 0.06);
  color: var(--w-text-secondary);
  flex-shrink: 0;
}

.stage-mini {
  background: var(--w-accent-soft);
  color: var(--w-accent);
  font-weight: 550;
}

.r-preview {
  margin: 0;
  font-size: 12px;
  color: var(--w-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.roster-footer {
  padding: 12px 16px;
  border-top: 1px solid var(--w-border-subtle);
  font-size: 11.5px;
  color: var(--w-text-muted);
  text-align: center;
}

.roster-footer p {
  margin: 0;
}

/* Center Chat Stage */
.chat-stage {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  position: relative;
  background: var(--w-bg-canvas);
}

.chat-header {
  height: 64px;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: var(--w-bg-glass);
  backdrop-filter: blur(20px) saturate(160%);
  border-bottom: 1px solid var(--w-border-subtle);
  z-index: 5;
}

.header-person {
  display: flex;
  align-items: center;
  gap: 12px;
}

.header-avatar {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  object-fit: cover;
}

.name-line {
  display: flex;
  align-items: center;
  gap: 8px;
}

.name-line h2 {
  margin: 0;
  font-size: 15.5px;
  font-weight: 650;
}

.stage-pill {
  font-size: 11px;
  padding: 1.5px 8px;
  border-radius: 999px;
  background: var(--w-accent-soft);
  color: var(--w-accent);
  font-weight: 600;
}

.presence-line {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 2px;
}

.presence-indicator {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--w-online-green);
}

.presence-indicator.typing {
  background: var(--w-accent);
  animation: pulseDot 1s infinite ease-in-out;
}

@keyframes pulseDot {
  0%,
  100% {
    transform: scale(0.9);
    opacity: 0.55;
  }
  50% {
    transform: scale(1.25);
    opacity: 1;
  }
}

.presence-text {
  font-size: 12px;
  color: var(--w-text-secondary);
}

.drawer-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  border-radius: 10px;
  border: 1px solid var(--w-border-subtle);
  background: rgba(255, 255, 255, 0.65);
  color: var(--w-text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s;
}

.drawer-toggle-btn:hover {
  background: #FFFFFF;
  color: var(--w-text-primary);
}

.timeline-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px 12px;
}

.timeline-inner {
  max-width: 760px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
}

.history-loader {
  text-align: center;
  font-size: 12px;
  color: var(--w-text-muted);
  padding: 8px 0 16px;
}

.welcome-card {
  margin: 44px auto 24px;
  max-width: 460px;
  text-align: center;
  padding: 28px 26px;
  border-radius: 22px;
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.9);
  box-shadow: 0 8px 28px rgba(28, 25, 23, 0.035);
}

.welcome-avatar {
  width: 68px;
  height: 68px;
  border-radius: 50%;
  object-fit: cover;
  margin-bottom: 10px;
  border: 2px solid #FFFFFF;
  box-shadow: 0 4px 12px rgba(28, 25, 23, 0.08);
}

.welcome-card h3 {
  margin: 0 0 8px;
  font-size: 17px;
}

.welcome-card p {
  margin: 0 0 18px;
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--w-text-secondary);
}

.quick-prompts {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.quick-prompts button {
  padding: 7px 13px;
  border-radius: 999px;
  border: 1px solid var(--w-border-strong);
  background: #FFFFFF;
  color: var(--w-text-primary);
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.15s;
}

.quick-prompts button:hover {
  border-color: var(--w-accent);
  color: var(--w-accent);
}

.time-divider {
  text-align: center;
  margin: 16px 0 12px;
}

.time-divider span {
  display: inline-block;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  color: var(--w-text-muted);
  background: rgba(28, 25, 23, 0.04);
}

.bubble-row {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  margin-top: 12px;
}

.bubble-row.continuation {
  margin-top: 5px;
}

.bubble-row.is-user {
  justify-content: flex-end;
}

.bubble-row.is-assistant {
  justify-content: flex-start;
}

.row-avatar-slot {
  width: 32px;
  height: 32px;
  flex-shrink: 0;
}

.msg-avatar {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  object-fit: cover;
  display: block;
}

.bubble-card {
  max-width: min(74%, 540px);
  padding: 10px 15px;
  font-size: 14.5px;
  line-height: 1.62;
  word-break: break-word;
  white-space: pre-wrap;
}

.is-assistant .bubble-card {
  background: var(--w-asst-bubble-bg);
  color: var(--w-asst-bubble-fg);
  border-radius: 18px 18px 18px 5px;
  border: 1px solid rgba(28, 25, 23, 0.055);
  box-shadow: 0 1px 3px rgba(28, 25, 23, 0.035);
}

.is-user .bubble-card {
  background: var(--w-user-bubble-bg);
  color: var(--w-user-bubble-fg);
  border-radius: 18px 18px 5px 18px;
}

.subtle-typing {
  padding: 12px 16px;
}

.typing-dots {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.typing-dots i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--w-text-muted);
  display: inline-block;
  animation: dotBounce 1.2s infinite ease-in-out;
}

.typing-dots i:nth-child(2) {
  animation-delay: 0.18s;
}

.typing-dots i:nth-child(3) {
  animation-delay: 0.36s;
}

@keyframes dotBounce {
  0%,
  80%,
  100% {
    transform: translateY(0);
    opacity: 0.4;
  }
  40% {
    transform: translateY(-4px);
    opacity: 1;
  }
}

.unread-float-pill {
  position: absolute;
  bottom: 86px;
  left: 50%;
  transform: translateX(-50%);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 14px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.8);
  background: rgba(28, 25, 23, 0.88);
  color: #FAF8F5;
  font-size: 12.5px;
  cursor: pointer;
  box-shadow: 0 6px 20px rgba(28, 25, 23, 0.18);
  z-index: 6;
}

/* Composer */
.composer-area {
  padding: 10px 24px 18px;
}

.composer-capsule {
  max-width: 760px;
  margin: 0 auto;
  display: flex;
  align-items: flex-end;
  gap: 8px;
  padding: 8px 10px 8px 12px;
  background: #FFFFFF;
  border: 1px solid var(--w-border-strong);
  border-radius: 22px;
  box-shadow: 0 6px 24px rgba(28, 25, 23, 0.045);
  transition: border-color 0.16s, box-shadow 0.16s;
}

.composer-capsule:focus-within {
  border-color: rgba(28, 25, 23, 0.32);
  box-shadow: 0 8px 28px rgba(28, 25, 23, 0.07);
}

.media-slots {
  display: flex;
  align-items: center;
  gap: 2px;
  padding-bottom: 3px;
}

.slot-btn {
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 50%;
  background: transparent;
  color: var(--w-text-muted);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  opacity: 0.65;
}

.slot-btn:hover {
  background: var(--w-bg-hover);
  opacity: 1;
}

.composer-capsule textarea {
  flex: 1;
  border: none;
  outline: none;
  resize: none;
  background: transparent;
  padding: 7px 4px;
  font-size: 14.5px;
  line-height: 1.5;
  color: var(--w-text-primary);
  max-height: 132px;
}

.send-btn,
.stop-btn {
  width: 36px;
  height: 36px;
  border-radius: 50%;
  border: none;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: all 0.15s;
}

.send-btn {
  background: var(--w-user-bubble-bg);
  color: var(--w-user-bubble-fg);
}

.send-btn:disabled {
  background: #E7E5E4;
  color: #A8A29E;
  cursor: not-allowed;
}

.stop-btn {
  background: rgba(194, 100, 68, 0.14);
  color: var(--w-accent);
}

/* Right Drawer */
.companion-drawer {
  width: 324px;
  flex-shrink: 0;
  background: var(--w-bg-drawer);
  border-left: 1px solid var(--w-border-subtle);
  display: flex;
  flex-direction: column;
}

.drawer-tabs {
  height: 64px;
  padding: 0 12px;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  align-items: center;
  gap: 4px;
  border-bottom: 1px solid var(--w-border-subtle);
}

.d-tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 7px 6px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--w-text-secondary);
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
}

.d-tab.active {
  background: #FFFFFF;
  color: var(--w-text-primary);
  box-shadow: 0 1px 3px rgba(28, 25, 23, 0.06);
}

.drawer-body {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
}

.drawer-pane {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.persona-mini-card,
.diary-card,
.memory-card,
.rel-status-card,
.pref-item,
.quiet-box {
  background: rgba(255, 255, 255, 0.78);
  border: 1px solid var(--w-border-subtle);
  border-radius: 14px;
  padding: 13px 14px;
}

.pm-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--w-text-secondary);
  margin-bottom: 8px;
}

.curiosity-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.c-tag {
  font-size: 11.5px;
  padding: 4px 9px;
  border-radius: 8px;
  background: var(--w-bg-canvas);
  color: var(--w-text-secondary);
}

.empty-box {
  padding: 20px 16px;
  border-radius: 14px;
  border: 1px dashed var(--w-border-strong);
  text-align: center;
}

.empty-title {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 600;
}

.empty-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--w-text-muted);
}

.diary-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 6px;
}

.diary-head h4 {
  margin: 0;
  font-size: 13.5px;
}

.diary-head span {
  font-size: 11px;
  color: var(--w-text-muted);
  flex-shrink: 0;
}

.diary-take {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--w-text-primary);
}

.diary-note {
  margin: 8px 0 0;
  padding-top: 8px;
  border-top: 1px solid var(--w-border-subtle);
  font-size: 11.5px;
  color: var(--w-text-muted);
}

.rel-status-card {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.rel-icon {
  color: var(--w-accent);
  flex-shrink: 0;
  margin-top: 2px;
}

.rel-title {
  font-size: 13.5px;
  font-weight: 600;
}

.mute-note-tag {
  margin-top: 5px;
  font-size: 11.5px;
  color: var(--w-accent);
}

.pref-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pref-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  cursor: pointer;
}

.p-name {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 3px;
}

.p-desc {
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--w-text-muted);
}

.channel-tag {
  display: block;
  margin-top: 4px;
  font-size: 10.5px;
  opacity: 0.66;
}

.bubble-images {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}

.bubble-img {
  max-width: 220px;
  max-height: 220px;
  border-radius: 10px;
  object-fit: cover;
  display: block;
}

.source-links {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 8px;
  padding-top: 7px;
  border-top: 1px solid rgba(28, 25, 23, 0.08);
}

.source-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 9px;
  border-radius: 8px;
  background: rgba(247, 245, 240, 0.9);
  border: 1px solid var(--w-border-subtle);
  color: var(--w-text-secondary);
  font-size: 11.5px;
  text-decoration: none;
  transition: background 0.14s, color 0.14s;
}

.source-chip:hover {
  background: #fff;
  color: var(--w-text-primary);
}

.src-site {
  font-weight: 600;
  color: var(--w-accent);
  flex-shrink: 0;
}

.src-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 260px;
}

.pending-images-bar {
  max-width: 780px;
  margin: 0 auto 8px;
  display: flex;
  gap: 8px;
}

.pending-thumb {
  position: relative;
  width: 58px;
  height: 58px;
  border-radius: 10px;
  overflow: hidden;
  border: 1px solid var(--w-border-strong);
  background: #fff;
}

.pending-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.remove-img-btn {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  border: none;
  background: rgba(28, 25, 23, 0.78);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.qq-bind-card {
  background: rgba(255, 255, 255, 0.84);
  border: 1px solid var(--w-border-subtle);
  border-radius: 14px;
  padding: 13px 14px;
  margin-bottom: 12px;
}

.qq-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.qq-head-left {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
}

.qq-ws-pill {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  font-weight: 550;
}

.qq-ws-pill.is-online {
  background: rgba(16, 185, 129, 0.14);
  color: #047857;
}

.qq-ws-pill.is-offline {
  background: rgba(245, 158, 11, 0.15);
  color: #b45309;
}

.qq-desc {
  margin: 0 0 10px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--w-text-secondary);
}

.qq-primary-btn,
.qq-ghost-btn {
  width: 100%;
  padding: 8px 12px;
  border-radius: 10px;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  transition: opacity 0.15s;
}

.qq-primary-btn {
  border: none;
  background: #1C1917;
  color: #FAF8F5;
}

.qq-ghost-btn {
  border: 1px solid var(--w-border-strong);
  background: transparent;
  color: var(--w-text-secondary);
}

.qq-primary-btn:hover,
.qq-ghost-btn:hover {
  opacity: 0.88;
}

.qq-code-box {
  background: var(--w-bg-canvas);
  border: 1px solid var(--w-border-strong);
  border-radius: 10px;
  padding: 10px;
}

.qq-cmd-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.qq-cmd-text {
  font-family: var(--font-mono);
  font-size: 14px;
  font-weight: 650;
  letter-spacing: 0.03em;
  color: var(--w-text-primary);
}

.qq-copy-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 9px;
  border-radius: 7px;
  border: 1px solid var(--w-border-strong);
  background: #fff;
  font-size: 11.5px;
  font-weight: 550;
  cursor: pointer;
}

.qq-code-hint {
  margin-top: 6px;
  font-size: 11px;
  color: var(--w-text-muted);
}

.glass-toast {
  position: fixed;
  top: 20px;
  left: 50%;
  transform: translateX(-50%);
  padding: 10px 18px;
  border-radius: 999px;
  background: rgba(28, 25, 23, 0.88);
  color: #FAF8F5;
  font-size: 13px;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.14);
  z-index: 50;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

@media (max-width: 960px) {
  .companion-drawer {
    display: none;
  }
  .roster-sidebar {
    width: 220px;
  }
}
</style>
