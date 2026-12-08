import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { apiRequest } from '../api/client'

export interface AgentPresence {
  activity: string
  mood: string
  energy: number
  status_note: string
}

export interface AgentRelationship {
  stage: 'acquaintance' | 'friend' | 'confidant'
  familiarity: number
  proactive_enabled: boolean
  light_care_enabled: boolean
  mute_note: string | null
  portrait_reflection?: string | null
}

export interface AgentItem {
  id: string
  display_name: string
  subtitle: string
  persona_line: string
  avatar_url: string
  status_mode: 'online' | 'coming_soon' | 'disabled'
  presence: AgentPresence | null
  relationship: AgentRelationship | null
  last_message_preview: string
  last_message_at: string | null
}

export interface ChatMessage {
  id: string
  turn_id: string | null
  seq: number
  role: 'user' | 'assistant'
  source_channel: string
  content_text: string
  parts?: Array<{ type: string; text?: string; url?: string; title?: string; source?: string }>
  created_at: string
  streaming?: boolean
}

export interface SidebarData {
  inner_state: AgentPresence & { curiosities: Array<{ topic: string; weight: number }> }
  relationship: AgentRelationship
  account_prefs: {
    timezone: string
    quiet_hours: { start: string; end: string }
    global_mute: boolean
  }
  qq_binding?: {
    configured: boolean
    bot_online: boolean
    bot_username: string
    app_id: string | null
    bound: boolean
    external_user_id_masked: string | null
    bound_at: string | null
  }
  public_diaries: Array<{
    id: string
    topic: string
    objective_notes: string
    subjective_take: string
    created_at: string
  }>
  memories: Array<{
    id: string
    scope: string
    subject: string
    predicate: string
    value: string
    created_at: string
  }>
  pending_hooks: Array<{
    id: string
    kind: string
    summary: string
    due_at: string | null
  }>
}

export const useCompanionStore = defineStore('companion', () => {
  const agents = ref<AgentItem[]>([])
  const activeAgentId = ref<string>('zhixia')
  const messages = ref<ChatMessage[]>([])
  const hasMoreHistory = ref(false)
  const loadingHistory = ref(false)
  const livePresence = ref<'idle' | 'thinking' | 'searching' | 'typing'>('idle')
  const activeTurnId = ref<string | null>(null)
  const sidebar = ref<SidebarData | null>(null)

  let activeEventSource: EventSource | null = null

  const activeAgent = computed(
    () => agents.value.find((a) => a.id === activeAgentId.value) || null,
  )

  async function loadAgents(): Promise<void> {
    const res = await apiRequest<{ agents: AgentItem[] }>('/api/v1/agents')
    agents.value = res.agents
  }

  async function loadInitialConversation(agentId = 'zhixia'): Promise<void> {
    closeStream()
    activeAgentId.value = agentId
    loadingHistory.value = true
    try {
      const res = await apiRequest<{
        has_more: boolean
        messages: ChatMessage[]
        presence: AgentPresence
        relationship: AgentRelationship
      }>(`/api/v1/conversations/${agentId}/messages?limit=30`)
      messages.value = res.messages
      hasMoreHistory.value = res.has_more
      const ag = agents.value.find((a) => a.id === agentId)
      if (ag) {
        ag.presence = res.presence
        ag.relationship = res.relationship
      }
    } finally {
      loadingHistory.value = false
    }
  }

  async function loadOlderMessages(): Promise<number> {
    if (!hasMoreHistory.value || loadingHistory.value || messages.value.length === 0) {
      return 0
    }
    const firstReal = messages.value.find((m) => m.seq > 0)
    if (!firstReal) return 0
    loadingHistory.value = true
    try {
      const res = await apiRequest<{ has_more: boolean; messages: ChatMessage[] }>(
        `/api/v1/conversations/${activeAgentId.value}/messages?before_seq=${firstReal.seq}&limit=30`,
      )
      hasMoreHistory.value = res.has_more
      if (res.messages.length > 0) {
        messages.value = [...res.messages, ...messages.value]
      }
      return res.messages.length
    } finally {
      loadingHistory.value = false
    }
  }

  async function loadSidebar(agentId = activeAgentId.value): Promise<void> {
    sidebar.value = await apiRequest<SidebarData>(`/api/v1/companion/${agentId}/sidebar`)
  }

  async function issueQQBindCode(): Promise<{
    code: string
    command: string
    expires_in_sec: number
    bot_online: boolean
    bot_username: string
  }> {
    return await apiRequest(`/api/v1/companion/${activeAgentId.value}/qq-bind-code`, {
      method: 'POST',
    })
  }

  async function syncLatestMessages(): Promise<number> {
    if (livePresence.value !== 'idle' || loadingHistory.value) return 0
    const res = await apiRequest<{
      has_more: boolean
      messages: ChatMessage[]
      presence: AgentPresence
      relationship: AgentRelationship
    }>(`/api/v1/conversations/${activeAgentId.value}/messages?limit=30`)

    const existingIds = new Set(messages.value.map((m) => m.id))
    const incoming = res.messages.filter((m) => !existingIds.has(m.id))
    if (incoming.length > 0) {
      messages.value = [...messages.value, ...incoming].sort((a, b) => a.seq - b.seq)
      const lastMsg = messages.value[messages.value.length - 1]
      if (lastMsg) updateRosterPreview(lastMsg.content_text)
    }
    const ag = agents.value.find((a) => a.id === activeAgentId.value)
    if (ag) {
      ag.presence = res.presence
      ag.relationship = res.relationship
    }
    return incoming.length
  }

  async function updatePreferences(patch: {
    proactive_enabled?: boolean
    light_care_enabled?: boolean
    global_mute?: boolean
    quiet_start?: string
    quiet_end?: string
  }): Promise<void> {
    const res = await apiRequest<{
      relationship: AgentRelationship
      account_prefs: SidebarData['account_prefs']
    }>(`/api/v1/companion/${activeAgentId.value}/preferences`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    })
    if (sidebar.value) {
      sidebar.value.relationship = res.relationship
      sidebar.value.account_prefs = res.account_prefs
    }
    const ag = agents.value.find((a) => a.id === activeAgentId.value)
    if (ag) {
      ag.relationship = res.relationship
    }
  }

  function closeStream(): void {
    if (activeEventSource) {
      activeEventSource.close()
      activeEventSource = null
    }
    // Remove any unfinished transient streaming draft bubble on interrupt
    messages.value = messages.value.filter((m) => !m.streaming)
    livePresence.value = 'idle'
    activeTurnId.value = null
  }

  async function uploadImage(dataUrl: string, filename = ''): Promise<string> {
    const res = await apiRequest<{ ok: boolean; url: string }>('/api/v1/uploads/image', {
      method: 'POST',
      body: JSON.stringify({ data_url: dataUrl, filename }),
    })
    return res.url
  }

  async function sendMessage(
    text: string,
    onBubbleEvent?: () => void,
    imageUrls: string[] = [],
  ): Promise<void> {
    const trimmed = text.trim()
    if (!trimmed && imageUrls.length === 0) return

    // Barge-in: close any previous SSE stream & clean unfinished draft bubble immediately on client
    closeStream()

    const clientMsgId = `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`
    const res = await apiRequest<{
      turn_id: string
      user_message: ChatMessage
      stream_url: string
    }>(`/api/v1/conversations/${activeAgentId.value}/turns`, {
      method: 'POST',
      body: JSON.stringify({
        client_msg_id: clientMsgId,
        text: trimmed,
        image_urls: imageUrls,
      }),
    })

    if (!messages.value.some((m) => m.id === res.user_message.id)) {
      messages.value.push(res.user_message)
    }
    updateRosterPreview(trimmed || '[图片]')
    onBubbleEvent?.()

    activeTurnId.value = res.turn_id
    livePresence.value = 'thinking'

    const es = new EventSource(res.stream_url, { withCredentials: true })
    activeEventSource = es

    const draftIdFor = (idx: number) => `draft-${res.turn_id}-${idx}`

    es.addEventListener('turn.started', () => {
      livePresence.value = 'thinking'
    })

    es.addEventListener('presence.changed', (ev) => {
      try {
        const d = JSON.parse((ev as MessageEvent).data)
        if (
          d.presence === 'typing' ||
          d.presence === 'thinking' ||
          d.presence === 'searching' ||
          d.presence === 'idle'
        ) {
          livePresence.value = d.presence
        }
      } catch {
        // ignore
      }
    })

    es.addEventListener('bubble.started', (ev) => {
      livePresence.value = 'typing'
      const d = JSON.parse((ev as MessageEvent).data)
      const draftId = draftIdFor(d.bubble_index)
      if (!messages.value.some((m) => m.id === draftId)) {
        messages.value.push({
          id: draftId,
          turn_id: res.turn_id,
          seq: -1,
          role: 'assistant',
          source_channel: 'web',
          content_text: '',
          created_at: new Date().toISOString(),
          streaming: true,
        })
        onBubbleEvent?.()
      }
    })

    es.addEventListener('bubble.delta', (ev) => {
      livePresence.value = 'typing'
      const d = JSON.parse((ev as MessageEvent).data)
      const draftId = draftIdFor(d.bubble_index)
      let target = messages.value.find((m) => m.id === draftId)
      if (!target) {
        target = {
          id: draftId,
          turn_id: res.turn_id,
          seq: -1,
          role: 'assistant',
          source_channel: 'web',
          content_text: '',
          created_at: new Date().toISOString(),
          streaming: true,
        }
        messages.value.push(target)
      }
      target.content_text += d.delta || ''
      onBubbleEvent?.()
    })

    es.addEventListener('bubble.completed', (ev) => {
      const d = JSON.parse((ev as MessageEvent).data)
      const committed: ChatMessage = d.message
      const draftId = draftIdFor(d.bubble_index)
      const idx = messages.value.findIndex((m) => m.id === draftId || m.id === committed.id)
      if (idx >= 0) {
        messages.value[idx] = committed
      } else {
        messages.value.push(committed)
      }
      updateRosterPreview(committed.content_text)
      onBubbleEvent?.()
    })

    const finishStream = () => {
      closeStream()
      loadAgents().catch(() => {})
      if (sidebar.value) {
        loadSidebar().catch(() => {})
      }
    }

    es.addEventListener('turn.completed', finishStream)
    es.addEventListener('turn.cancelled', finishStream)
    es.addEventListener('turn.failed', (ev) => {
      try {
        const d = JSON.parse((ev as MessageEvent).data)
        messages.value.push({
          id: `err-${Date.now()}`,
          turn_id: res.turn_id,
          seq: -2,
          role: 'assistant',
          source_channel: 'system',
          content_text: `（连接出了点小状况：${d.message || '请求未完成'}）`,
          created_at: new Date().toISOString(),
        })
      } catch {
        // ignore
      }
      finishStream()
    })

    es.onerror = () => {
      if (es.readyState === EventSource.CLOSED) {
        finishStream()
      }
    }
  }

  async function cancelActiveTurn(): Promise<void> {
    const tid = activeTurnId.value
    if (!tid) return
    closeStream()
    try {
      await apiRequest(`/api/v1/turns/${tid}/cancel`, { method: 'POST' })
    } catch {
      // ignore
    }
  }

  function updateRosterPreview(text: string): void {
    const ag = agents.value.find((a) => a.id === activeAgentId.value)
    if (ag) {
      ag.last_message_preview = text
      ag.last_message_at = new Date().toISOString()
    }
  }

  return {
    agents,
    activeAgentId,
    activeAgent,
    messages,
    hasMoreHistory,
    loadingHistory,
    livePresence,
    activeTurnId,
    sidebar,
    loadAgents,
    loadInitialConversation,
    loadOlderMessages,
    loadSidebar,
    issueQQBindCode,
    syncLatestMessages,
    updatePreferences,
    uploadImage,
    sendMessage,
    cancelActiveTurn,
    closeStream,
  }
})
