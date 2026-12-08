<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import {
  Activity,
  Cpu,
  Eye,
  Users,
  ArrowLeft,
  RefreshCw,
  ShieldAlert,
  Play,
  BookPlus,
  Send,
  KeyRound,
  Ban,
  CheckCircle2,
  Copy,
} from 'lucide-vue-next'
import { apiRequest } from '../api/client'

const router = useRouter()

const activeTab = ref<'overview' | 'soul' | 'inspector' | 'users'>('overview')
const statusMsg = ref('')

// Overview state
interface OverviewData {
  database_dialect: string
  settings: {
    proactive_global_enabled: boolean
    active_provider: 'deepseek' | 'mock'
    active_model: string
    qq_bot_configured: boolean
    qq_bot_app_id: string | null
    deepseek_search_enabled?: boolean
    rate_limits: {
      private_per_minute: number
      private_per_hour: number
      group_per_minute: number
      group_per_hour: number
      admin_exempt: boolean
    }
  }
  rate_limit_stats?: {
    blocked_private_count: number
    blocked_group_count: number
    active_buckets: number
  }
  qq_gateway: {
    configured: boolean
    app_id: string | null
    agent_id: string
    connected: boolean
    bot_id: string | null
    bot_username: string | null
    session_id: string | null
    online_since: string | null
    last_heartbeat_at: string | null
    last_event_at: string | null
    last_error: string | null
  }
  deepseek_probe: {
    ok: boolean
    configured_model: string
    available_models: string[]
    message: string
  }
  metrics: {
    users_count: number
    turns_count: number
    messages_count: number
    total_input_tokens: number
    total_output_tokens: number
    pending_jobs_count: number
    qq_bindings_count?: number
    qq_groups_count?: number
  }
}

const overview = ref<OverviewData | null>(null)
const probing = ref(false)
const surfingNow = ref(false)
const savingLimits = ref(false)
const rlForm = ref({
  private_per_minute: 8,
  private_per_hour: 60,
  group_per_minute: 6,
  group_per_hour: 40,
  admin_exempt: false,
})
const proactiveTestText = ref('刚瞎逛看到个挺有意思的帖子 突然想起来你这会儿应该还没睡吧')
const pushingQQ = ref(false)

// SOUL Studio state
const previewText = ref('调一个诡异的并发问题盯了快两小时日志，眼睛都看花了还是没抓到根因，烦死')
const previewStage = ref<'acquaintance' | 'friend' | 'confidant'>('friend')
const previewHasDiary = ref(false)
const previewHooks = ref(0)
const previewMuted = ref(false)
const previewRawReply = ref(
  '死盯这么久——脑子早木了，越看越漏。 || 先不管了 聊个屁工作。',
)
const previewResult = ref<{
  selected_examples: Array<{ tag: string; label: string; text: string }>
  estimated_system_tokens: number
  assembled_system_prompt: string
  sanitized_bubbles_preview: string[]
} | null>(null)

// Turn Inspector state
interface TurnSummary {
  id: string
  username: string
  agent_id: string
  status: string
  provider_name: string
  model_id: string
  familiarity_stage: string
  selected_tags: Array<{ tag: string; label: string }>
  bubble_count: number
  input_tokens: number
  output_tokens: number
  ttft_ms: number | null
  created_at: string
}

interface TurnDetail {
  id: string
  username: string
  status: string
  provider_name: string
  model_id: string
  user_input: string
  input_tokens: number
  output_tokens: number
  ttft_ms: number | null
  error_message: string | null
  debug: {
    familiarity_stage?: string
    selected_tags?: Array<{ tag: string; label: string }>
    assembled_messages?: Array<{ role: string; content: string }>
    agent_trace?: Array<{
      tool: string
      args: Record<string, unknown>
      ok: boolean
      latency_ms: number
      result_preview: string
    }>
    raw_output?: string
    sanitized_bubbles?: string[]
  }
}

const turns = ref<TurnSummary[]>([])
const selectedTurn = ref<TurnDetail | null>(null)

// Users, Groups & Access Control state
interface EntityPolicy {
  approved: boolean
  blacklisted: boolean
  blacklist_reason: string
  note: string
  per_minute: number | null
  per_hour: number | null
}

interface AdminUserRow {
  id: string
  username: string
  display_name: string
  role: string
  qq_bound?: boolean
  qq_openid_masked?: string | null
  turns_count: number
  created_at: string
  policy: EntityPolicy
  zhixia_relationship: {
    stage: 'acquaintance' | 'friend' | 'confidant'
    familiarity: number
    proactive_enabled: boolean
    light_care_enabled: boolean
    mute_note: string | null
  } | null
}

interface AdminGroupRow {
  id: string
  username: string
  display_name: string
  group_openid: string | null
  group_openid_masked: string | null
  turns_count: number
  created_at: string
  policy: EntityPolicy
}

const users = ref<AdminUserRow[]>([])
const groups = ref<AdminGroupRow[]>([])
const accessPolicies = ref({
  require_group_activation: true,
  require_private_whitelist: false,
})
const groupCodeLabel = ref('')
const issuedGroupCode = ref<{ code: string; command: string; label: string } | null>(null)
const issuingGroupCode = ref(false)
const entityDrafts = ref<
  Record<string, { note: string; per_minute: string | number; per_hour: string | number }>
>({})
const targetGroupPushId = ref('')
const groupPushText = ref('')
const pushingGroup = ref(false)
const groupPushResult = ref<{ ok: boolean; title: string; detail: string } | null>(null)

function flash(msg: string) {
  statusMsg.value = msg
  window.setTimeout(() => {
    if (statusMsg.value === msg) statusMsg.value = ''
  }, 2600)
}

async function loadOverview() {
  overview.value = await apiRequest<OverviewData>('/api/v1/admin/overview')
  if (overview.value?.settings?.rate_limits) {
    rlForm.value = { ...overview.value.settings.rate_limits }
  }
}

async function saveRateLimits() {
  savingLimits.value = true
  try {
    await updateSetting({ rate_limits: { ...rlForm.value } })
    flash('私聊与群聊限流策略已保存并即时生效')
  } finally {
    savingLimits.value = false
  }
}

async function handleReprobe() {
  probing.value = true
  try {
    const res = await apiRequest<OverviewData['deepseek_probe']>('/api/v1/admin/probe-model', {
      method: 'POST',
    })
    if (overview.value) overview.value.deepseek_probe = res
    flash(res.message)
  } finally {
    probing.value = false
  }
}

async function updateSetting(patch: Record<string, unknown>) {
  await apiRequest('/api/v1/admin/settings', {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
  await loadOverview()
  flash('配置已即时生效')
}

async function triggerLiveSurfNow() {
  surfingNow.value = true
  try {
    const res = await apiRequest<{
      ok: boolean
      diary: { id: string; topic: string; subjective_take: string }
    }>('/api/v1/admin/life-loop/surf-now', {
      method: 'POST',
      body: JSON.stringify({ agent_id: 'zhixia' }),
    })
    flash(`冲浪完成！新随笔：《${res.diary.topic}》`)
  } catch (err: unknown) {
    flash((err as { message?: string })?.message || '实时冲浪失败，请稍后重试')
  } finally {
    surfingNow.value = false
  }
}

async function sendTestProactiveQQ() {
  if (!proactiveTestText.value.trim()) return
  pushingQQ.value = true
  try {
    const res = await apiRequest<{
      ok: boolean
      status: string
      reason?: string
      message?: string
    }>('/api/v1/admin/qq/test-proactive', {
      method: 'POST',
      body: JSON.stringify({ text: proactiveTestText.value.trim() }),
    })
    if (res.ok) {
      flash('主动 QQ 消息已免窗口期直推成功，并已同步写入唯一连续对话！')
      await loadOverview()
    } else {
      flash(`未投递：${res.reason || res.message || res.status}`)
    }
  } catch (err: unknown) {
    flash((err as { message?: string })?.message || '主动推送测试失败')
  } finally {
    pushingQQ.value = false
  }
}

async function runSlicePreview() {
  previewResult.value = await apiRequest('/api/v1/admin/personas/zhixia/preview-slice', {
    method: 'POST',
    body: JSON.stringify({
      user_text: previewText.value,
      familiarity_stage: previewStage.value,
      has_today_diary: previewHasDiary.value,
      pending_hooks_count: previewHooks.value,
      is_currently_muted: previewMuted.value,
      raw_reply_sample: previewRawReply.value,
    }),
  })
}

async function loadTurns() {
  const res = await apiRequest<{ turns: TurnSummary[] }>('/api/v1/admin/turns?limit=35')
  turns.value = res.turns
  if (turns.value.length > 0 && !selectedTurn.value) {
    await selectTurn(turns.value[0].id)
  }
}

async function selectTurn(turnId: string) {
  selectedTurn.value = await apiRequest<TurnDetail>(`/api/v1/admin/turns/${turnId}`)
}

async function loadUsers() {
  const res = await apiRequest<{
    access_policies: { require_group_activation: boolean; require_private_whitelist: boolean }
    users: AdminUserRow[]
    groups: AdminGroupRow[]
  }>('/api/v1/admin/users')
  accessPolicies.value = res.access_policies
  users.value = res.users
  groups.value = res.groups
  const drafts: Record<string, { note: string; per_minute: string; per_hour: string }> = {}
  for (const u of res.users) {
    drafts[u.id] = {
      note: u.policy.note || '',
      per_minute: u.policy.per_minute === null ? '' : String(u.policy.per_minute),
      per_hour: u.policy.per_hour === null ? '' : String(u.policy.per_hour),
    }
  }
  for (const g of res.groups) {
    drafts[g.id] = {
      note: g.display_name || g.policy.note || '',
      per_minute: g.policy.per_minute === null ? '' : String(g.policy.per_minute),
      per_hour: g.policy.per_hour === null ? '' : String(g.policy.per_hour),
    }
  }
  entityDrafts.value = drafts
  if (!targetGroupPushId.value && res.groups.length > 0) {
    targetGroupPushId.value = res.groups[0].id
  }
}

async function sendGroupProactive(autoGenerate = false) {
  if (!targetGroupPushId.value) {
    flash('请先选择一个已激活的 QQ 群')
    return
  }
  if (!autoGenerate && !groupPushText.value.trim()) {
    flash('请输入要发送到群里的消息，或直接点「让知夏自己找个乐子发群里」')
    return
  }
  pushingGroup.value = true
  groupPushResult.value = null
  try {
    const res = await apiRequest<{
      ok: boolean
      sent_text: string
      used_reply_window?: boolean
      status: string
      reason?: string
      message?: string
      error_code?: string
    }>('/api/v1/admin/qq/group-proactive', {
      method: 'POST',
      body: JSON.stringify({
        account_id: targetGroupPushId.value,
        text: autoGenerate ? '' : groupPushText.value.trim(),
        auto_generate: autoGenerate,
      }),
    })
    if (res.ok) {
      const modeTag = res.used_reply_window ? '被动追发通道（复用 4.5 分钟内 @ 消息）' : '群主动推送通道'
      groupPushResult.value = {
        ok: true,
        title: `已成功发进群 · ${modeTag}`,
        detail: res.sent_text,
      }
      flash('群消息已成功发出！')
      if (!autoGenerate) groupPushText.value = ''
    } else {
      groupPushResult.value = {
        ok: false,
        title: `未能发出（${res.error_code || res.status}）`,
        detail: res.reason || res.message || '腾讯接口拒绝了本次发送',
      }
    }
  } catch (err: unknown) {
    groupPushResult.value = {
      ok: false,
      title: '发送请求失败',
      detail: (err as { message?: string })?.message || '请稍后重试',
    }
  } finally {
    pushingGroup.value = false
  }
}

async function patchAccessSwitches(patch: Partial<typeof accessPolicies.value>) {
  const res = await apiRequest<{ access_policies: typeof accessPolicies.value }>(
    '/api/v1/admin/access-policies',
    {
      method: 'PATCH',
      body: JSON.stringify(patch),
    },
  )
  accessPolicies.value = res.access_policies
  flash('准入控制策略已更新并即时生效')
}

async function handleIssueGroupCode() {
  issuingGroupCode.value = true
  try {
    const res = await apiRequest<{ code: string; command: string; label: string }>(
      '/api/v1/admin/qq/group-activation-code',
      {
        method: 'POST',
        body: JSON.stringify({ label: groupCodeLabel.value.trim() }),
      },
    )
    issuedGroupCode.value = res
    groupCodeLabel.value = ''
    flash(`已生成群激活指令：${res.command}（10 分钟内有效）`)
  } finally {
    issuingGroupCode.value = false
  }
}

async function copyGroupCmd() {
  if (!issuedGroupCode.value) return
  try {
    await navigator.clipboard.writeText(issuedGroupCode.value.command)
    flash(`已复制「${issuedGroupCode.value.command}」，去 QQ 群里 @林知夏 发送即可解锁`)
  } catch {
    flash(`请在 QQ 群里 @林知夏 发送：${issuedGroupCode.value.command}`)
  }
}

async function saveEntityLimitsAndNote(accountId: string) {
  const d = entityDrafts.value[accountId]
  if (!d) return
  const pmRaw = String(d.per_minute ?? '').trim()
  const phRaw = String(d.per_hour ?? '').trim()
  const pm = pmRaw === '' ? null : Math.max(0, Math.floor(Number(pmRaw)))
  const ph = phRaw === '' ? null : Math.max(0, Math.floor(Number(phRaw)))
  try {
    await apiRequest(`/api/v1/admin/entities/${accountId}/policy`, {
      method: 'PATCH',
      body: JSON.stringify({
        note: String(d.note ?? '').trim(),
        per_minute: pm === null || Number.isNaN(pm) ? null : pm,
        per_hour: ph === null || Number.isNaN(ph) ? null : ph,
      }),
    })
    await loadUsers()
    flash('独立限流与备注已保存并即时生效')
  } catch (err: unknown) {
    flash((err as { message?: string })?.message || '保存失败，请检查输入')
  }
}

async function toggleEntityApproval(accountId: string, approved: boolean) {
  await apiRequest(`/api/v1/admin/entities/${accountId}/policy`, {
    method: 'PATCH',
    body: JSON.stringify({ approved }),
  })
  await loadUsers()
  flash(approved ? '已批准该对象对话权限' : '已撤销授权（需重新激活）')
}

async function toggleEntityBlacklist(accountId: string, blacklisted: boolean) {
  await apiRequest(`/api/v1/admin/entities/${accountId}/policy`, {
    method: 'PATCH',
    body: JSON.stringify({
      blacklisted,
      blacklist_reason: blacklisted ? '管理员手动拉黑' : '',
    }),
  })
  await loadUsers()
  flash(blacklisted ? '已拉黑，后续消息将静默拦截（零 Token 消耗）' : '已解除拉黑')
}

async function changeUserStage(accountId: string, stage: string) {
  await apiRequest(`/api/v1/admin/users/${accountId}/relationship`, {
    method: 'PATCH',
    body: JSON.stringify({ agent_id: 'zhixia', stage }),
  })
  await loadUsers()
  flash(`已切换关系档位至 ${stage}`)
}

function switchTab(tab: typeof activeTab.value) {
  activeTab.value = tab
  if (tab === 'overview') loadOverview()
  if (tab === 'soul' && !previewResult.value) runSlicePreview()
  if (tab === 'inspector') loadTurns()
  if (tab === 'users') loadUsers()
}

onMounted(() => {
  loadOverview()
})
</script>

<template>
  <div class="admin-shell">
    <!-- Linear Precision Dark Sidebar -->
    <aside class="admin-nav">
      <div class="admin-brand">
        <span class="dot-live"></span>
        <div>
          <div class="ab-title">DigitalMan Studio</div>
          <div class="ab-sub">M1 Cognitive Console</div>
        </div>
      </div>

      <nav class="nav-links">
        <button
          type="button"
          :class="['nav-item', { active: activeTab === 'overview' }]"
          @click="switchTab('overview')"
        >
          <Activity :size="16" />
          <span>运行总览 & 熔断开关</span>
        </button>
        <button
          type="button"
          :class="['nav-item', { active: activeTab === 'soul' }]"
          @click="switchTab('soul')"
        >
          <Cpu :size="16" />
          <span>SOUL 切片演练台</span>
        </button>
        <button
          type="button"
          :class="['nav-item', { active: activeTab === 'inspector' }]"
          @click="switchTab('inspector')"
        >
          <Eye :size="16" />
          <span>Turn 对话透视镜</span>
        </button>
        <button
          type="button"
          :class="['nav-item', { active: activeTab === 'users' }]"
          @click="switchTab('users')"
        >
          <Users :size="16" />
          <span>用户、群聊与风控</span>
        </button>
      </nav>

      <div class="nav-bottom">
        <button type="button" class="back-chat-btn" @click="router.push('/')">
          <ArrowLeft :size="15" />
          <span>返回知夏对话窗</span>
        </button>
      </div>
    </aside>

    <!-- Main Content Area -->
    <main class="admin-main">
      <div v-if="statusMsg" class="dark-toast">{{ statusMsg }}</div>

      <!-- TAB 1: OVERVIEW -->
      <section v-if="activeTab === 'overview' && overview" class="pane">
        <header class="pane-header">
          <div>
            <h1>系统运行总览</h1>
            <p>监控外部模型连通性、实时 Token 消耗及全局主动推送总闸门</p>
          </div>
          <button type="button" class="ghost-btn" :disabled="probing" @click="handleReprobe">
            <RefreshCw :size="14" />
            <span>{{ probing ? '探测中…' : '重新探测模型' }}</span>
          </button>
        </header>

        <div class="metric-grid">
          <div class="metric-card">
            <span class="m-label">注册账号</span>
            <strong class="m-val tabular-nums">{{ overview.metrics.users_count }}</strong>
          </div>
          <div class="metric-card">
            <span class="m-label">累计对话回合</span>
            <strong class="m-val tabular-nums">{{ overview.metrics.turns_count }}</strong>
          </div>
          <div class="metric-card">
            <span class="m-label">落库短气泡数</span>
            <strong class="m-val tabular-nums">{{ overview.metrics.messages_count }}</strong>
          </div>
          <div class="metric-card">
            <span class="m-label">输入 / 输出 Tokens</span>
            <strong class="m-val tabular-nums">
              {{ overview.metrics.total_input_tokens }} / {{ overview.metrics.total_output_tokens }}
            </strong>
          </div>
        </div>

        <div class="panel-grid">
          <!-- Model Routing Card -->
          <div class="dark-card">
            <div class="card-title-row">
              <h3>模型推理路由</h3>
              <span :class="['status-badge', overview.deepseek_probe.ok ? 'ok' : 'warn']">
                {{ overview.deepseek_probe.ok ? 'DeepSeek 已连通' : '离线 / 待检查' }}
              </span>
            </div>
            <p class="probe-msg">{{ overview.deepseek_probe.message }}</p>

            <div class="control-row">
              <label>当前激活引擎</label>
              <select
                :value="overview.settings.active_provider"
                @change="
                  updateSetting({
                    active_provider: ($event.target as HTMLSelectElement).value,
                  })
                "
              >
                <option value="deepseek">DeepSeek 在线 API</option>
                <option value="mock">Deterministic Mock（离线零费用）</option>
              </select>
            </div>

            <div class="control-row">
              <label>模型 ID</label>
              <select
                :value="overview.settings.active_model"
                @change="
                  updateSetting({
                    active_model: ($event.target as HTMLSelectElement).value,
                  })
                "
              >
                <option
                  v-for="m in overview.deepseek_probe.available_models.length
                    ? overview.deepseek_probe.available_models
                    : ['deepseek-flash', 'deepseek-v4-pro']"
                  :key="m"
                  :value="m"
                >
                  {{ m }}
                </option>
              </select>
            </div>
          </div>

          <!-- Safety Kill Switch & Quick Diary Seeder -->
          <div class="dark-card">
            <div class="card-title-row">
              <h3>全局控制闸门 & 测试辅助</h3>
              <ShieldAlert :size="16" class="amber-icon" />
            </div>

            <div class="kill-switch-row">
              <div>
                <div class="ks-title">PROACTIVE_GLOBAL_ENABLED（全局主动外发总开关）</div>
                <div class="ks-desc">关闭后立即切断所有角色的后台主动推送，不影响正常手动聊天</div>
              </div>
              <input
                type="checkbox"
                :checked="overview.settings.proactive_global_enabled"
                @change="
                  updateSetting({
                    proactive_global_enabled: ($event.target as HTMLInputElement).checked,
                  })
                "
              />
            </div>

            <div class="meta-kv">
              <span>存储方言：<code class="tabular-nums">{{ overview.database_dialect }}</code></span>
              <span>
                QQ 机器人凭据：
                <code class="tabular-nums">
                  {{
                    overview.settings.qq_bot_configured
                      ? `已配置 (${overview.settings.qq_bot_app_id})`
                      : '未配置'
                  }}
                </code>
              </span>
            </div>

            <button
              type="button"
              class="action-btn"
              :disabled="surfingNow"
              @click="triggerLiveSurfNow"
            >
              <BookPlus :size="15" />
              <span>
                {{
                  surfingNow
                    ? '知夏正在实时上网瞎逛并写随笔…'
                    : '让知夏立刻上网逛一圈（随机抓取今日真实新闻/科技帖写新随笔）'
                }}
              </span>
            </button>
          </div>
        </div>

        <!-- QQ Official Bot Live WebSocket Gateway Card -->
        <div class="dark-card">
          <div class="card-title-row">
            <h3>腾讯 QQ 官方机器人 WebSocket 长连接网关</h3>
            <span :class="['status-badge', overview.qq_gateway?.connected ? 'ok' : 'warn']">
              {{
                overview.qq_gateway?.connected
                  ? `在线 · ${overview.qq_gateway.bot_username || '林知夏'}`
                  : '未连接 / 重连中'
              }}
            </span>
          </div>

          <div class="meta-kv" style="margin-top: 4px; flex-wrap: wrap; gap: 12px">
            <span>AppID：<code class="tabular-nums">{{ overview.qq_gateway?.app_id || '-' }}</code></span>
            <span>Bot ID：<code class="tabular-nums">{{ overview.qq_gateway?.bot_id || '-' }}</code></span>
            <span>Session：<code class="tabular-nums">{{ overview.qq_gateway?.session_id || '-' }}</code></span>
            <span>
              已绑定 QQ 好友：<code class="tabular-nums">{{ overview.metrics.qq_bindings_count ?? 0 }}</code>
            </span>
            <span>
              已接入 QQ 群：<code class="tabular-nums">{{ overview.metrics.qq_groups_count ?? 0 }}</code>
            </span>
          </div>

          <p v-if="overview.qq_gateway?.last_error" class="warn-text" style="font-size: 12px; margin: 10px 0 0">
            最近网关异常：{{ overview.qq_gateway.last_error }}
          </p>

          <div class="studio-row" style="margin-top: 14px; align-items: flex-end">
            <label class="s-field grow">
              <span>免窗口期 QQ 主动消息测试（将发送给当前管理员已绑定的手机 QQ，并落库进唯一连续会话）</span>
              <input v-model="proactiveTestText" type="text" />
            </label>
            <button
              type="button"
              class="primary-dark-btn"
              style="height: 35px"
              :disabled="pushingQQ"
              @click="sendTestProactiveQQ"
            >
              <Send :size="13" />
              <span>{{ pushingQQ ? '推送中…' : '发送主动 QQ 测试' }}</span>
            </button>
          </div>
        </div>

        <!-- Per-Minute & Per-Hour Rate Limits (Private vs QQ Group) -->
        <div class="dark-card">
          <div class="card-title-row">
            <h3>对话频次与额度限流保护（私聊 / QQ 群聊分控）</h3>
            <span class="status-badge ok tabular-nums">
              已拦截：私聊 {{ overview.rate_limit_stats?.blocked_private_count ?? 0 }} 次 · 群聊
              {{ overview.rate_limit_stats?.blocked_group_count ?? 0 }} 次
            </span>
          </div>
          <p class="probe-msg">
            填 <code>0</code> 表示不限制。触发超限时直接拦截、零消耗 DeepSeek Token；QQ 端每个冷却窗口最多回 1 句软提示防刷屏。
          </p>

          <div class="rl-grid">
            <label class="s-field">
              <span>个人私聊 / Web（每分钟最多回复次数）</span>
              <input v-model.number="rlForm.private_per_minute" type="number" min="0" max="1000" />
            </label>
            <label class="s-field">
              <span>个人私聊 / Web（每小时最多回复次数）</span>
              <input v-model.number="rlForm.private_per_hour" type="number" min="0" max="5000" />
            </label>
            <label class="s-field">
              <span>QQ 群聊 @ 回复（每群每分钟上限）</span>
              <input v-model.number="rlForm.group_per_minute" type="number" min="0" max="1000" />
            </label>
            <label class="s-field">
              <span>QQ 群聊 @ 回复（每群每小时上限）</span>
              <input v-model.number="rlForm.group_per_hour" type="number" min="0" max="5000" />
            </label>
          </div>

          <div class="control-row" style="margin-top: 14px">
            <label style="display: flex; align-items: center; gap: 8px; cursor: pointer">
              <input v-model="rlForm.admin_exempt" type="checkbox" />
              <span>管理员账号（@admin）豁免个人私聊限流</span>
            </label>
            <button
              type="button"
              class="primary-dark-btn"
              :disabled="savingLimits"
              @click="saveRateLimits"
            >
              <span>{{ savingLimits ? '保存中…' : '保存限流策略' }}</span>
            </button>
          </div>
        </div>
      </section>

      <!-- TAB 2: SOUL STUDIO -->
      <section v-else-if="activeTab === 'soul'" class="pane">
        <header class="pane-header">
          <div>
            <h1>SOUL.md 切片与标点清洗演练台</h1>
            <p>实时验证“关系/事实前置过滤 → 正例挑选 → 多气泡去书面标点”完整流水线</p>
          </div>
          <button type="button" class="primary-dark-btn" @click="runSlicePreview">
            <Play :size="14" />
            <span>执行切片预览</span>
          </button>
        </header>

        <div class="studio-controls dark-card">
          <div class="studio-row">
            <label class="s-field grow">
              <span>模拟用户输入语句</span>
              <input v-model="previewText" type="text" />
            </label>
            <label class="s-field">
              <span>熟悉度阶段</span>
              <select v-model="previewStage">
                <option value="acquaintance">acquaintance（初识：屏蔽伪脏话）</option>
                <option value="friend">friend（熟络：释放鲜活口癖）</option>
                <option value="confidant">confidant（老友）</option>
              </select>
            </label>
          </div>

          <div class="studio-checks">
            <label><input v-model="previewHasDiary" type="checkbox" /> 今日已有冲浪随笔</label>
            <label><input v-model="previewMuted" type="checkbox" /> 当前处于被喊停“假装自闭”态</label>
            <label>
              未完话茬数：
              <input v-model.number="previewHooks" type="number" min="0" max="5" class="mini-num" />
            </label>
          </div>

          <label class="s-field">
            <span>测试 IMTextSanitizer 清洗效果（输入含 `||`、`——` 或句尾 `。` 的模型原始输出）</span>
            <input v-model="previewRawReply" type="text" />
          </label>
        </div>

        <div v-if="previewResult" class="studio-output-grid">
          <div class="dark-card">
            <h3>
              命中的 `✅` 正例（{{ previewResult.selected_examples.length }} 条 · 零反例泄露）
            </h3>
            <div v-if="previewResult.selected_examples.length === 0" class="muted-note">
              当前关系/事实前提下未注入任何样本（避免错误暗示，直接由 CORE 规则作答）
            </div>
            <div
              v-for="ex in previewResult.selected_examples"
              :key="ex.tag"
              class="code-box"
            >
              <div class="tag-chip">[tag:{{ ex.tag }}] {{ ex.label }}</div>
              <pre>{{ ex.text }}</pre>
            </div>

            <h3 style="margin-top: 16px">IMTextSanitizer 拆气泡与去标点预览</h3>
            <div class="bubble-preview-list">
              <div
                v-for="(b, idx) in previewResult.sanitized_bubbles_preview"
                :key="idx"
                class="preview-bubble"
              >
                <span class="b-idx">#{{ idx + 1 }}</span>
                <span>{{ b }}</span>
              </div>
            </div>
          </div>

          <div class="dark-card">
            <h3>
              最终组装 System Prompt（预估
              <span class="tabular-nums">{{ previewResult.estimated_system_tokens }}</span>
              tokens）
            </h3>
            <pre class="prompt-pre">{{ previewResult.assembled_system_prompt }}</pre>
          </div>
        </div>
      </section>

      <!-- TAB 3: TURN INSPECTOR -->
      <section v-else-if="activeTab === 'inspector'" class="pane inspector-pane">
        <header class="pane-header">
          <div>
            <h1>Turn Inspector 对话上下文透视镜</h1>
            <p>逐轮核查实际发给 DeepSeek 的完整提示词原文、首字延迟、原始输出与拆气泡结果</p>
          </div>
          <button type="button" class="ghost-btn" @click="loadTurns">
            <RefreshCw :size="14" />
            <span>刷新列表</span>
          </button>
        </header>

        <div class="inspector-split">
          <div class="turn-list dark-card">
            <div v-if="turns.length === 0" class="muted-note">暂无对话回合记录</div>
            <button
              v-for="t in turns"
              :key="t.id"
              type="button"
              :class="['turn-item', { active: selectedTurn?.id === t.id }]"
              @click="selectTurn(t.id)"
            >
              <div class="ti-top">
                <span :class="['st-dot', t.status]"></span>
                <span class="ti-user">@{{ t.username }}</span>
                <span class="ti-stage">{{ t.familiarity_stage }}</span>
                <span class="ti-ttft tabular-nums">
                  {{ t.ttft_ms ? `${t.ttft_ms}ms` : '-' }}
                </span>
              </div>
              <div class="ti-sub tabular-nums">
                {{ t.model_id }} · {{ t.bubble_count }} 气泡 · {{ t.input_tokens }}→{{
                  t.output_tokens
                }}
                tok
              </div>
            </button>
          </div>

          <div v-if="selectedTurn" class="turn-detail dark-card">
            <div class="td-meta-bar tabular-nums">
              <span>状态：<strong>{{ selectedTurn.status }}</strong></span>
              <span>模型：<strong>{{ selectedTurn.provider_name }} / {{ selectedTurn.model_id }}</strong></span>
              <span>TTFT：<strong>{{ selectedTurn.ttft_ms ?? '-' }} ms</strong></span>
              <span>Tokens：<strong>{{ selectedTurn.input_tokens }} in / {{ selectedTurn.output_tokens }} out</strong></span>
            </div>

            <div class="td-block">
              <h4>用户输入 & 选中正例标签</h4>
              <div class="code-box">
                <div><strong>输入：</strong>{{ selectedTurn.user_input }}</div>
                <div style="margin-top: 6px">
                  <strong>命中正例：</strong>
                  <span
                    v-for="tg in selectedTurn.debug?.selected_tags || []"
                    :key="tg.tag"
                    class="tag-chip"
                  >
                    {{ tg.tag }}
                  </span>
                  <span v-if="!selectedTurn.debug?.selected_tags?.length" class="muted-inline">
                    0 条（纯 CORE 驱动）
                  </span>
                </div>
              </div>
            </div>

            <div
              v-if="selectedTurn.debug?.agent_trace?.length"
              class="td-block"
            >
              <h4>LangGraph Agent 自主工具调用轨迹（{{ selectedTurn.debug.agent_trace.length }} 次调用）</h4>
              <div class="bubble-preview-list">
                <div
                  v-for="(tr, idx) in selectedTurn.debug.agent_trace"
                  :key="idx"
                  class="code-box"
                >
                  <div style="margin-bottom: 4px">
                    <span class="tag-chip">{{ tr.tool }}</span>
                    <span class="muted-inline tabular-nums">{{ tr.latency_ms }} ms · {{ tr.ok ? '成功' : '异常' }}</span>
                  </div>
                  <div class="muted-inline">参数：{{ JSON.stringify(tr.args) }}</div>
                  <div style="margin-top: 4px">结果预览：{{ tr.result_preview }}</div>
                </div>
              </div>
            </div>

            <div class="td-compare">
              <div class="td-block">
                <h4>模型原始未清洗返回（Raw Output）</h4>
                <pre class="code-box">{{ selectedTurn.debug?.raw_output || '(空)' }}</pre>
              </div>
              <div class="td-block">
                <h4>清洗并落库的最终短气泡（Sanitized Bubbles）</h4>
                <div class="bubble-preview-list">
                  <div
                    v-for="(b, i) in selectedTurn.debug?.sanitized_bubbles || []"
                    :key="i"
                    class="preview-bubble"
                  >
                    <span class="b-idx">#{{ i + 1 }}</span>
                    <span>{{ b }}</span>
                  </div>
                </div>
              </div>
            </div>

            <div class="td-block">
              <h4>实际发送给模型的完整 Messages 快照</h4>
              <pre class="prompt-pre">{{
                JSON.stringify(selectedTurn.debug?.assembled_messages || [], null, 2)
              }}</pre>
            </div>
          </div>
        </div>
      </section>

      <!-- TAB 4: USERS, GROUPS & ACCESS CONTROL -->
      <section v-else-if="activeTab === 'users'" class="pane">
        <header class="pane-header">
          <div>
            <h1>用户、QQ 群聊准入与独立风控台</h1>
            <p>
              管理已接入的 QQ 群与个人好友：生成 6 位群激活暗号、单独配置每分钟/每小时限流、或一键拉黑/解封
            </p>
          </div>
          <button type="button" class="ghost-btn" @click="loadUsers">
            <RefreshCw :size="14" />
            <span>刷新列表</span>
          </button>
        </header>

        <!-- Access Control Switches & 6-Digit Group Activation Code -->
        <div class="panel-grid">
          <div class="dark-card">
            <h3>准入防刷总开关</h3>
            <div class="kill-switch-row" style="margin-bottom: 10px">
              <div>
                <div class="ks-title">群聊必须通过 6 位激活码授权（强烈推荐开启）</div>
                <div class="ks-desc">
                  开启后，陌生群就算拉进机器人疯狂 @她，也零调用 DeepSeek，必须发送管理员签发的「激活 6位数字」才解锁
                </div>
              </div>
              <input
                type="checkbox"
                :checked="accessPolicies.require_group_activation"
                @change="
                  patchAccessSwitches({
                    require_group_activation: ($event.target as HTMLInputElement).checked,
                  })
                "
              />
            </div>

            <div class="kill-switch-row">
              <div>
                <div class="ks-title">QQ 私聊启用白名单准入（公开私聊时建议开启）</div>
                <div class="ks-desc">
                  开启后，仅已用网页绑定码绑定或管理员手动批准的 QQ 好友可对话，陌生人零消耗额度
                </div>
              </div>
              <input
                type="checkbox"
                :checked="accessPolicies.require_private_whitelist"
                @change="
                  patchAccessSwitches({
                    require_private_whitelist: ($event.target as HTMLInputElement).checked,
                  })
                "
              />
            </div>
          </div>

          <div class="dark-card">
            <h3>生成 6 位 QQ 群激活码（防乱拉群）</h3>
            <p class="probe-msg">
              签发一次性激活暗号，在你想开放的 QQ 群里 <code>@林知夏 激活 XXXXXX</code> 即可解锁并自动写入群备注名。
            </p>
            <div class="studio-row" style="align-items: flex-end">
              <label class="s-field grow">
                <span>群备注名（选填，方便后台识别是哪个群）</span>
                <input
                  v-model="groupCodeLabel"
                  type="text"
                  placeholder="例如：常州吹水群 / 大学宿舍群"
                />
              </label>
              <button
                type="button"
                class="primary-dark-btn"
                style="height: 35px"
                :disabled="issuingGroupCode"
                @click="handleIssueGroupCode"
              >
                <KeyRound :size="14" />
                <span>{{ issuingGroupCode ? '生成中…' : '生成群激活码' }}</span>
              </button>
            </div>

            <div v-if="issuedGroupCode" class="group-code-banner">
              <div>
                <span class="muted-inline">在群里 @林知夏 发送：</span>
                <code class="g-code-val">{{ issuedGroupCode.command }}</code>
                <span v-if="issuedGroupCode.label" class="tag-chip" style="margin-left: 8px">
                  {{ issuedGroupCode.label }}
                </span>
              </div>
              <button type="button" class="ghost-btn" @click="copyGroupCmd">
                <Copy :size="13" />
                <span>复制指令</span>
              </button>
            </div>
          </div>
        </div>

        <!-- QQ Groups Management Table -->
        <div class="dark-card">
          <div class="card-title-row">
            <h3>已接入 QQ 群聊管理（{{ groups.length }} 个群）</h3>
            <span class="muted-inline">独立限流留空表示跟随全局默认，填 0 表示不限制</span>
          </div>

          <div v-if="groups.length === 0" class="muted-note" style="padding: 8px 0">
            暂未有 QQ 群接入。把林知夏拉进群并 @她 发送「激活 6位数字」后，该群会自动出现在这里。
          </div>

          <table v-else class="dark-table">
            <thead>
              <tr>
                <th>群备注 / OpenID</th>
                <th>状态</th>
                <th>回合数</th>
                <th>独立限流（每分钟 / 每小时）</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="g in groups" :key="g.id">
                <td>
                  <div class="inline-edit-col">
                    <input
                      v-if="entityDrafts[g.id]"
                      v-model="entityDrafts[g.id].note"
                      type="text"
                      class="dark-mini-input note-w"
                      placeholder="群备注名"
                    />
                    <span class="muted-inline tabular-nums">{{ g.group_openid_masked || g.username }}</span>
                  </div>
                </td>
                <td>
                  <span v-if="g.policy.blacklisted" class="status-badge danger">已拉黑</span>
                  <span v-else-if="g.policy.approved" class="status-badge ok">已激活</span>
                  <span v-else class="status-badge warn">待激活</span>
                </td>
                <td class="tabular-nums">{{ g.turns_count }}</td>
                <td>
                  <div v-if="entityDrafts[g.id]" class="limit-edit-row">
                    <input
                      v-model="entityDrafts[g.id].per_minute"
                      type="number"
                      min="0"
                      placeholder="默认"
                      class="dark-mini-input num-w"
                    />
                    <span class="muted-inline">/</span>
                    <input
                      v-model="entityDrafts[g.id].per_hour"
                      type="number"
                      min="0"
                      placeholder="默认"
                      class="dark-mini-input num-w"
                    />
                    <button
                      type="button"
                      class="mini-action-btn"
                      @click="saveEntityLimitsAndNote(g.id)"
                    >
                      保存
                    </button>
                  </div>
                </td>
                <td>
                  <div class="ops-row">
                    <button
                      type="button"
                      class="mini-action-btn"
                      @click="toggleEntityApproval(g.id, !g.policy.approved)"
                    >
                      <CheckCircle2 :size="12" />
                      <span>{{ g.policy.approved ? '撤权' : '批准' }}</span>
                    </button>
                    <button
                      type="button"
                      :class="['mini-action-btn', g.policy.blacklisted ? 'ok-btn' : 'danger-btn']"
                      @click="toggleEntityBlacklist(g.id, !g.policy.blacklisted)"
                    >
                      <Ban :size="12" />
                      <span>{{ g.policy.blacklisted ? '解除拉黑' : '拉黑群' }}</span>
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>

          <!-- QQ Group Proactive Push Panel -->
          <div v-if="groups.length > 0" class="group-push-panel">
            <div class="card-title-row" style="margin-bottom: 6px">
              <strong style="font-size: 13px">向已激活 QQ 群发消息（支持自动复用 4.5 分钟内 @ 追发通道）</strong>
              <span class="muted-inline">
                若该群 4.5 分钟内有人 @过林知夏，将自动走被动追发通道发进群，绕开个人号群主动权限限制
              </span>
            </div>
            <div class="studio-row" style="align-items: flex-end">
              <label class="s-field">
                <span>目标群聊</span>
                <select v-model="targetGroupPushId" class="dark-select">
                  <option v-for="g in groups" :key="g.id" :value="g.id">
                    {{ g.display_name }} ({{ g.policy.approved ? '已激活' : '待激活' }})
                  </option>
                </select>
              </label>
              <label class="s-field grow">
                <span>自定义群开场白（或留空直接点右侧让知夏自己冲浪现写）</span>
                <input
                  v-model="groupPushText"
                  type="text"
                  placeholder="例如：大家下午摸鱼呢吗 刚刷到个笑死我的瓜 👀"
                />
              </label>
              <button
                type="button"
                class="ghost-btn"
                style="height: 35px"
                :disabled="pushingGroup"
                @click="sendGroupProactive(false)"
              >
                <Send :size="13" />
                <span>发送指定文案</span>
              </button>
              <button
                type="button"
                class="primary-dark-btn"
                style="height: 35px"
                :disabled="pushingGroup"
                @click="sendGroupProactive(true)"
              >
                <span>{{ pushingGroup ? '生成并发送中…' : '让知夏自己找乐子发群里' }}</span>
              </button>
            </div>

            <div
              v-if="groupPushResult"
              :class="['group-push-result', groupPushResult.ok ? 'is-ok' : 'is-err']"
            >
              <strong>{{ groupPushResult.title }}</strong>
              <p>{{ groupPushResult.detail }}</p>
            </div>
          </div>
        </div>

        <!-- Individual Users & QQ Friends Table -->
        <div class="dark-card">
          <div class="card-title-row">
            <h3>个人用户与 QQ 好友管理（{{ users.length }} 人）</h3>
            <span class="muted-inline">可单独设置每位用户的每分钟/每小时限流，或一键拉黑</span>
          </div>
          <table class="dark-table">
            <thead>
              <tr>
                <th>账号 / QQ 绑定</th>
                <th>状态</th>
                <th>熟悉度档位</th>
                <th>独立限流（每分钟 / 每小时）</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="u in users" :key="u.id">
                <td>
                  <div class="inline-edit-col">
                    <span class="tabular-nums">
                      @{{ u.username }}
                      <span :class="['role-chip', u.role]" style="margin-left: 4px">{{ u.role }}</span>
                      <span v-if="u.qq_bound" class="tag-chip" style="margin-left: 6px">QQ 已绑</span>
                    </span>
                    <span class="muted-inline tabular-nums">
                      {{ u.display_name }}
                      <template v-if="u.qq_openid_masked"> · {{ u.qq_openid_masked }}</template>
                      · {{ u.turns_count }} 回合
                    </span>
                  </div>
                </td>
                <td>
                  <span v-if="u.policy.blacklisted" class="status-badge danger">已拉黑</span>
                  <span v-else class="status-badge ok">正常</span>
                </td>
                <td>
                  <select
                    v-if="u.zhixia_relationship"
                    :value="u.zhixia_relationship.stage"
                    class="dark-select"
                    @change="
                      changeUserStage(u.id, ($event.target as HTMLSelectElement).value)
                    "
                  >
                    <option value="acquaintance">初识</option>
                    <option value="friend">熟络</option>
                    <option value="confidant">老友</option>
                  </select>
                  <span v-else class="muted-inline">未初始化</span>
                </td>
                <td>
                  <div v-if="entityDrafts[u.id]" class="limit-edit-row">
                    <input
                      v-model="entityDrafts[u.id].per_minute"
                      type="number"
                      min="0"
                      placeholder="默认"
                      class="dark-mini-input num-w"
                    />
                    <span class="muted-inline">/</span>
                    <input
                      v-model="entityDrafts[u.id].per_hour"
                      type="number"
                      min="0"
                      placeholder="默认"
                      class="dark-mini-input num-w"
                    />
                    <button
                      type="button"
                      class="mini-action-btn"
                      @click="saveEntityLimitsAndNote(u.id)"
                    >
                      保存
                    </button>
                  </div>
                </td>
                <td>
                  <div class="ops-row">
                    <button
                      v-if="u.role !== 'admin' && accessPolicies.require_private_whitelist"
                      type="button"
                      class="mini-action-btn"
                      @click="toggleEntityApproval(u.id, !u.policy.approved)"
                    >
                      <span>{{ u.policy.approved ? '移出白名单' : '加白名单' }}</span>
                    </button>
                    <button
                      v-if="u.role !== 'admin'"
                      type="button"
                      :class="['mini-action-btn', u.policy.blacklisted ? 'ok-btn' : 'danger-btn']"
                      @click="toggleEntityBlacklist(u.id, !u.policy.blacklisted)"
                    >
                      <Ban :size="12" />
                      <span>{{ u.policy.blacklisted ? '解除拉黑' : '拉黑' }}</span>
                    </button>
                    <span v-else class="muted-inline">管理员</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </main>
  </div>
</template>

<style scoped>
.admin-shell {
  display: flex;
  height: 100vh;
  width: 100vw;
  background: var(--d-bg-root);
  color: var(--d-text-primary);
  overflow: hidden;
}

.admin-nav {
  width: 244px;
  flex-shrink: 0;
  background: var(--d-bg-sidebar);
  border-right: 1px solid var(--d-border);
  display: flex;
  flex-direction: column;
  padding: 18px 12px;
}

.admin-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 10px 18px;
  border-bottom: 1px solid var(--d-border);
  margin-bottom: 14px;
}

.dot-live {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--d-emerald);
  box-shadow: 0 0 10px var(--d-emerald);
}

.ab-title {
  font-size: 14px;
  font-weight: 650;
  letter-spacing: -0.01em;
}

.ab-sub {
  font-size: 11px;
  color: var(--d-text-muted);
}

.nav-links {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1;
}

.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--d-text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  text-align: left;
}

.nav-item:hover {
  background: var(--d-bg-hover);
  color: var(--d-text-primary);
}

.nav-item.active {
  background: var(--d-bg-elevated);
  color: var(--d-text-primary);
  border: 1px solid var(--d-border-bright);
}

.nav-bottom {
  padding-top: 12px;
  border-top: 1px solid var(--d-border);
}

.back-chat-btn {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid var(--d-border-bright);
  background: var(--d-bg-panel);
  color: var(--d-text-primary);
  font-size: 12.5px;
  cursor: pointer;
}

.back-chat-btn:hover {
  background: var(--d-bg-elevated);
}

.admin-main {
  flex: 1;
  overflow-y: auto;
  padding: 26px 32px;
  position: relative;
}

.dark-toast {
  position: fixed;
  top: 18px;
  right: 28px;
  padding: 9px 16px;
  border-radius: 8px;
  background: var(--d-bg-elevated);
  border: 1px solid var(--d-emerald);
  color: var(--d-text-primary);
  font-size: 12.5px;
  z-index: 40;
}

.pane {
  max-width: 1220px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.pane-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.pane-header h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 650;
}

.pane-header p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--d-text-secondary);
}

.ghost-btn,
.primary-dark-btn,
.action-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 8px 13px;
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
}

.ghost-btn {
  background: var(--d-bg-panel);
  border: 1px solid var(--d-border-bright);
  color: var(--d-text-primary);
}

.primary-dark-btn {
  background: #F3F4F6;
  border: none;
  color: #0A0B0D;
}

.action-btn {
  margin-top: 12px;
  width: 100%;
  justify-content: center;
  background: rgba(56, 189, 248, 0.1);
  border: 1px solid rgba(56, 189, 248, 0.3);
  color: var(--d-blue);
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
}

.metric-card,
.dark-card {
  background: var(--d-bg-panel);
  border: 1px solid var(--d-border);
  border-radius: 12px;
  padding: 16px 18px;
}

.m-label {
  display: block;
  font-size: 12px;
  color: var(--d-text-secondary);
  margin-bottom: 6px;
}

.m-val {
  font-size: 22px;
  font-weight: 650;
}

.panel-grid,
.studio-output-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}

.rl-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
}

.card-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.dark-card h3 {
  margin: 0 0 10px;
  font-size: 14px;
  font-weight: 600;
}

.status-badge {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
}

.status-badge.ok {
  background: rgba(16, 185, 129, 0.14);
  color: var(--d-emerald);
}

.status-badge.warn {
  background: rgba(245, 158, 11, 0.14);
  color: var(--d-amber);
}

.status-badge.danger {
  background: rgba(244, 63, 94, 0.16);
  color: #fb7185;
}

.group-code-banner {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 9px;
  background: #0b0d11;
  border: 1px solid var(--d-border-bright);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.g-code-val {
  font-family: var(--font-mono);
  font-size: 14px;
  font-weight: 650;
  color: var(--d-emerald);
}

.inline-edit-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.limit-edit-row,
.ops-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.dark-mini-input {
  background: var(--d-bg-elevated);
  border: 1px solid var(--d-border-bright);
  color: var(--d-text-primary);
  padding: 5px 8px;
  border-radius: 6px;
  font-size: 12px;
  outline: none;
}

.dark-mini-input.num-w {
  width: 60px;
}

.dark-mini-input.note-w {
  width: 148px;
}

.mini-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 9px;
  border-radius: 6px;
  border: 1px solid var(--d-border-bright);
  background: var(--d-bg-elevated);
  color: var(--d-text-primary);
  font-size: 11.5px;
  cursor: pointer;
}

.mini-action-btn:hover {
  background: var(--d-bg-hover);
}

.mini-action-btn.danger-btn {
  border-color: rgba(244, 63, 94, 0.4);
  color: #fb7185;
}

.mini-action-btn.ok-btn {
  border-color: rgba(16, 185, 129, 0.4);
  color: var(--d-emerald);
}

.group-push-panel {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--d-border);
}

.group-push-result {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12.5px;
  line-height: 1.5;
}

.group-push-result strong {
  display: block;
  margin-bottom: 3px;
}

.group-push-result p {
  margin: 0;
  color: var(--d-text-secondary);
}

.group-push-result.is-ok {
  background: rgba(16, 185, 129, 0.1);
  border: 1px solid rgba(16, 185, 129, 0.32);
  color: var(--d-emerald);
}

.group-push-result.is-err {
  background: rgba(244, 63, 94, 0.1);
  border: 1px solid rgba(244, 63, 94, 0.35);
  color: #fb7185;
}

.probe-msg {
  margin: 0 0 14px;
  font-size: 12.5px;
  color: var(--d-text-secondary);
}

.control-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 10px;
  font-size: 13px;
}

.control-row select,
.s-field input,
.s-field select,
.dark-select {
  background: var(--d-bg-elevated);
  border: 1px solid var(--d-border-bright);
  color: var(--d-text-primary);
  padding: 7px 10px;
  border-radius: 7px;
  font-size: 12.5px;
  outline: none;
}

.kill-switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 10px 12px;
  background: var(--d-bg-elevated);
  border-radius: 9px;
}

.ks-title {
  font-size: 12.5px;
  font-weight: 600;
}

.ks-desc {
  font-size: 11.5px;
  color: var(--d-text-secondary);
  margin-top: 2px;
}

.meta-kv {
  display: flex;
  justify-content: space-between;
  margin-top: 12px;
  font-size: 12px;
  color: var(--d-text-secondary);
}

.studio-controls {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.studio-row {
  display: flex;
  gap: 12px;
}

.s-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12px;
  color: var(--d-text-secondary);
}

.s-field.grow {
  flex: 1;
}

.studio-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  font-size: 12.5px;
  color: var(--d-text-secondary);
}

.mini-num {
  width: 52px;
  background: var(--d-bg-elevated);
  border: 1px solid var(--d-border-bright);
  color: var(--d-text-primary);
  border-radius: 6px;
  padding: 2px 6px;
}

.code-box,
.prompt-pre {
  background: #0B0D11;
  border: 1px solid var(--d-border);
  border-radius: 8px;
  padding: 10px 12px;
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  margin: 8px 0 0;
}

.prompt-pre {
  max-height: 430px;
  overflow-y: auto;
}

.tag-chip {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(16, 185, 129, 0.14);
  color: var(--d-emerald);
  font-family: var(--font-mono);
  font-size: 11px;
  margin-right: 6px;
}

.bubble-preview-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
}

.preview-bubble {
  display: flex;
  gap: 8px;
  padding: 8px 11px;
  border-radius: 8px;
  background: var(--d-bg-elevated);
  font-size: 13px;
}

.b-idx {
  color: var(--d-emerald);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

/* Inspector */
.inspector-split {
  display: grid;
  grid-template-columns: 310px 1fr;
  gap: 16px;
  align-items: start;
}

.turn-list {
  max-height: calc(100vh - 150px);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px;
}

.turn-item {
  text-align: left;
  padding: 10px 11px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--d-text-primary);
  cursor: pointer;
}

.turn-item:hover {
  background: var(--d-bg-hover);
}

.turn-item.active {
  background: var(--d-bg-elevated);
  border-color: var(--d-border-bright);
}

.ti-top {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12.5px;
  margin-bottom: 4px;
}

.st-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--d-emerald);
}

.st-dot.cancelled {
  background: var(--d-amber);
}

.st-dot.failed {
  background: var(--d-coral);
}

.ti-stage {
  font-size: 11px;
  color: var(--d-text-secondary);
}

.ti-ttft {
  margin-left: auto;
  font-size: 11px;
  color: var(--d-emerald);
}

.ti-sub {
  font-size: 11px;
  color: var(--d-text-muted);
}

.td-meta-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  font-size: 12px;
  color: var(--d-text-secondary);
  padding-bottom: 12px;
  border-bottom: 1px solid var(--d-border);
}

.td-block {
  margin-top: 14px;
}

.td-block h4 {
  margin: 0;
  font-size: 12.5px;
  color: var(--d-text-secondary);
}

.td-compare {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.dark-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.dark-table th,
.dark-table td {
  padding: 10px 12px;
  text-align: left;
  border-bottom: 1px solid var(--d-border);
}

.dark-table th {
  color: var(--d-text-secondary);
  font-weight: 500;
  font-size: 12px;
}

.role-chip {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 5px;
  background: var(--d-bg-elevated);
}

.role-chip.admin {
  color: var(--d-amber);
}

.ok-text {
  color: var(--d-emerald);
}

.warn-text,
.amber-icon {
  color: var(--d-amber);
}

.muted-note,
.muted-inline {
  font-size: 12px;
  color: var(--d-text-muted);
}
</style>
