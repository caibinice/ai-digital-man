# M1 工程实现规格说明书（Implementation Spec）

> **文档状态**：编码前评审稿（2026-12-07），尚未编写业务代码。  
> **对齐基线**：[总体架构](architecture.md) · [认知与业务流程](agent-flows.md) · [四阶段路线图](roadmap.md) · [林知夏 SOUL v1.2.0](../personas/zhixia/SOUL.md) · [开源项目复审](github-projects-and-reuse.md)

---

## 1. 本轮目标与“一步到位、零返工”设计准则

本规格用于指导 **第一阶段核心底座与首轮完整对话切片（`M1-1 + M1-2`，并一步建齐后续扩展骨架）** 的工程实现，确保后续接记忆（`M1-3`）、后台冲浪（`M1-4`）、QQ WebSocket（`M1-5`）及多模态/3D（`P2/P3`）时**无需重构目录、无需改表拆外键、无需推翻前端布局**。

### 核心业务与交互铁律
1. **真人模拟，单关系唯一对话框**：这不是 ChatGPT 式的问答工具，**严禁提供“新建会话 / 多历史会话列表”**。同一个登录用户与同一个角色在全生命周期内**有且仅有一个连续对话框**（数据库唯一约束 `UNIQUE (account_id, agent_id)`）。
2. **预留角色切换位，首版仅开放「林知夏」**：左侧为类似微信/QQ 的**角色好友通讯录**，默认选中在线的「林知夏」；下方展示 1～2 个置灰锁定的筹备角色卡片（`敬请期待`），从 UI 布局、路由参数到后端接口全部原生按 `agent_id` 驱动，绝不在前端写死单角色全局变量。
3. **注册登录 + 持久化 Cookie 免登录**：所有对话与管理功能均须登录访问。采用服务端会话表 + `HttpOnly` 持久 Cookie（默认 30 天滑动续期，关浏览器重开免登录）；开发环境幂等预置管理员账号 `admin`（本地开发默认口令由配置注入，数据库仅存 `Argon2id` 哈希）。
4. **前台陪伴空间与后台管理中心双视觉隔离**：
   - **前台对话页（`/`）**：采用 **Claude Warm Minimalism + Apple Liquid Glass** 温润生活感设计，完全隐藏一切工程参数，专注拟真聊天、看角色随笔与管理共同记忆；
   - **后台管理页（`/admin`，仅 `admin` 角色可入）**：采用 **Linear Refined Dark Mode** 高密度精密暗色风格，承载角色 `SOUL.md` 切片预览、每轮 Prompt 上下文透视镜（Turn Inspector）、模型配置探测、任务队列与全局主动推送熔断开关。

---

## 2. 仓库工程目录结构（一次定型）

```text
ai-digital-man/
├── personas/
│   └── zhixia/
│       ├── SOUL.md                 # 知夏灵魂底稿（含 CORE / EXAMPLES / DIARY_RULES 切片标记）
│       └── avatars/                # 角色头像静态资源
├── server/                         # Python 3.12 + FastAPI 项目根目录
│   ├── pyproject.toml              # uv 依赖声明与 pytest/ruff 配置
│   ├── uv.lock                     # 锁文件
│   ├── alembic.ini                 # 数据库迁移配置
│   ├── alembic/                    # 迁移脚本（0001 一次性建齐核心扩展表结构）
│   ├── app/
│   │   ├── main.py                 # FastAPI 入口、lifespan 管理、静态前端托管与 SPA 回退
│   │   ├── core/
│   │   │   ├── config.py           # Settings（支持环境变量/.env，本地开发可选读取 credentials.md）
│   │   │   ├── db.py               # AsyncEngine / AsyncSession 工厂
│   │   │   ├── security.py         # Argon2id 密码哈希、Cookie Session 鉴权、CSRF 校验、Admin 守卫
│   │   │   └── logging.py          # 结构化日志与 trace_id 上下文
│   │   ├── models/                 # SQLAlchemy 2.0 Mapped 实体（预埋完整五层认知与调度表）
│   │   ├── persona/
│   │   │   ├── loader.py           # SOUL.md 解析器（YAML 头 + 三大区块切片 + 样本标签索引）
│   │   │   ├── selector.py         # 零延迟意图规则匹配器（按用户输入选 0~2 条正例，不发反例）
│   │   │   └── sanitizer.py        # IMTextSanitizer（|| 多气泡切分、剔除破折号与句尾多余句号）
│   │   ├── providers/
│   │   │   ├── base.py             # ChatModelPort / EmbeddingPort Protocol 定义
│   │   │   ├── deepseek.py         # OpenAI 兼容异步流式适配器（含启动模型可用性探测）
│   │   │   └── mock.py             # 离线确定性流式模拟器（供无 Key 启动与自动化测试）
│   │   ├── dialogue/
│   │   │   ├── service.py          # 单会话串行锁、上下文预算组装、流式分气泡广播、取消控制
│   │   │   └── events.py           # TurnStreamHub（内存事件缓冲 + SSE 断线重连序号续传）
│   │   ├── memory/                 # 记忆服务接口（M1-2 提供工作记忆读写，M1-3 填充异步抽取与混合检索）
│   │   ├── life_loop/              # 后台调度接口（M1-2 提供状态快照，M1-4 填充冲浪与门控）
│   │   ├── channels/               # 渠道适配层（Web 原生接入；预留 M1-5 QQ WebSocket 长连接协程槽位）
│   │   └── api/
│   │       ├── auth.py             # 注册、登录、登出、当前会话信息
│   │       ├── chat.py             # 角色列表、唯一对话框历史游标加载、发消息、SSE 流、打断
│   │       ├── companion.py        # 右侧抽屉：公开随笔、记忆查看与联系偏好接口
│   │       └── admin.py            # 仅 admin：系统总览、SOUL 切片演练、Turn 上下文透视、全局熔断
│   └── tests/                      # pytest 异步集成测试集（独立测试库）
├── web/                            # Vue 3 + TypeScript + Vite 前端工程
│   ├── package.json
│   ├── vite.config.ts              # 开发期代理 /api 到 127.0.0.1:8000
│   └── src/
│       ├── styles/
│       │   ├── tokens.css          # 双主题 CSS 变量体系（Warm Companion vs Linear Admin Dark）
│       │   └── reset.css
│       ├── router/                 # 登录守卫、`/` 伴侣页、`/admin/*` 管理后台、预留 `/stage` 3D 透明页
│       ├── stores/                 # Pinia：authStore, companionStore（按 agentId 索引）, adminStore
│       ├── api/                    # 统一 fetch 封装（自动带 credentials: 'include' 与 CSRF 头）
│       ├── views/
│       │   ├── AuthView.vue        # 登录 / 注册页（温润极简卡片）
│       │   ├── CompanionView.vue   # 前台三栏主界面（角色通讯录 + 唯一 IM 对话窗 + 随笔/记忆侧匣）
│       │   └── admin/              # 后台暗色管理视图（Overview / Personas / TurnInspector / Jobs / Users）
│       └── components/             # 聊天气泡组、打字呼吸指示器、角色卡片、抽屉面板等
└── deploy/
    └── compose.local.yml           # 本地一键启动 pgvector/pgvector:pg16
```

---

## 3. 数据库表结构与一步到位扩展设计

通过 Alembic 首版迁移建立核心表。为避免后续阶段改表重构，消息表从第一天即支持**“多气泡片段 + 多模态附件槽位”**，会话表强制执行**“一用户对一角色唯一对话框”**。

### 3.1 账号、持久免登会话与角色表

1. **`accounts`（用户表）**
   - `id` (`UUID`, PK), `username` (`VARCHAR(64)`, UNIQUE, 索引), `password_hash` (`TEXT`, Argon2id), `display_name` (`VARCHAR(64)`), `role` (`VARCHAR(16)`: `'admin' | 'member'`, 默认 `'member'`), `timezone` (`VARCHAR(64)`, 默认 `'Asia/Shanghai'`), `quiet_hours_json` (`JSONB`, 默认 `{"start":"22:30","end":"08:30"}`), `global_mute` (`BOOL`, 默认 `false`), `is_active` (`BOOL`, 默认 `true`), `created_at` (`TIMESTAMPTZ`).
   - **管理员种子初始化**：应用启动或执行 `python -m app.cli seed` 时，若 `username='admin'` 不存在，使用环境变量 `BOOTSTRAP_ADMIN_PASSWORD`（本地开发 `.env` 默认提供 `abcd1234!`，生产环境必须显式配置强口令）创建 `role='admin'` 账号；已存在则不覆盖用户改过的密码。
2. **`auth_sessions`（Cookie 免登录会话表）**
   - `id` (`UUID`, PK), `account_id` (`UUID`, FK), `token_hash` (`CHAR(64)`, UNIQUE, SHA-256 哈希，不存明文 token), `csrf_secret` (`VARCHAR(64)`), `user_agent` (`TEXT`), `ip_addr` (`VARCHAR(64)`), `expires_at` (`TIMESTAMPTZ`), `last_seen_at` (`TIMESTAMPTZ`), `revoked_at` (`TIMESTAMPTZ`, 可空).
   - **免登录机制**：登录默认签发 30 天有效期 `HttpOnly; SameSite=Lax; Path=/` Cookie（键名 `adm_session`）；每次距上次活跃超过 24 小时访问时自动顺延 30 天，实现无感常驻登录；登出或禁用账号即刻置 `revoked_at` 失效。
3. **`agents` & `persona_versions`（角色与灵魂快照表）**
   - `agents`: `id` (`VARCHAR(32)` PK，如 `'zhixia'`), `display_name`, `subtitle`, `avatar_url`, `status_mode` (`'online' | 'coming_soon' | 'disabled'`), `sort_order` (`INT`), `qq_app_id` (可空, UNIQUE), `voice_profile_json` (`JSONB`), `avatar_3d_json` (`JSONB`).
     *(注：启动时自动注册在线的 `'zhixia'`，并可配置 1～2 条 `status_mode='coming_soon'` 占位角色以支撑前端角色切换栏渲染，后端拒绝向未开放角色发消息并返回 `403 AGENT_NOT_OPEN`。)*
   - `persona_versions`: `id` (`UUID` PK), `agent_id` (FK), `version` (`VARCHAR(32)`), `soul_hash` (`CHAR(64)`), `raw_markdown` (`TEXT`), `core_slice` (`TEXT`), `familiarity_slices_json` (`JSONB`), `examples_json` (`JSONB`), `diary_slice` (`TEXT`), `is_active` (`BOOL`), `created_at`.

### 3.2 唯一连续对话与多气泡消息表（核心防重构点）

4. **`conversations`（用户 × 角色唯一连续对话表）**
   - `id` (`UUID` PK), `account_id` (`UUID` FK), `agent_id` (`VARCHAR(32)` FK), `next_seq` (`BIGINT`, 默认 `1`, 用于原子分配消息递增序号), `rolling_summary` (`TEXT`, 可空), `summary_upto_seq` (`BIGINT`, 默认 `0`), `last_message_at` (`TIMESTAMPTZ`), `last_message_preview` (`VARCHAR(200)`), `created_at` (`TIMESTAMPTZ`).
   - **唯一性铁律**：**`UNIQUE (account_id, agent_id)`** —— 从数据库底层封死“同一用户对同一角色创建第二个会话”的可能！首次点开知夏时按 `INSERT ... ON CONFLICT DO NOTHING` 获取该唯一对话框。
5. **`turns` & `messages`（回合追踪与消息表）**
   - `turns`（用于对话状态、打断及后台 Turn Inspector 透视）：
     `id` (`UUID` PK), `conversation_id` (`UUID` FK), `account_id`, `agent_id`, `client_msg_id` (`VARCHAR(64)`), `user_message_id` (`UUID`), `status` (`'running' | 'completed' | 'cancelled' | 'failed'`), `persona_version` (`VARCHAR(32)`), `provider_name` (`VARCHAR(32)`), `model_id` (`VARCHAR(64)`), `prompt_debug_json` (`JSONB`, 完整保存本轮实际发送的 `assembled_messages` 原文、命中标签、熟悉度档位、召回记忆 ID、模型 `raw_output` 原文、清洗后气泡、输入/输出 token 数与首字延迟 TTFT，支撑 `/admin` 透视镜原样还原), `error_message` (`TEXT`, 可空), `created_at`, `completed_at`；**`UNIQUE (conversation_id, client_msg_id)`**（同键重试直接返回原回合，不误判成新消息打断自己）。
   - `messages`（实际展示在对话框中的每一条气泡）：
     `id` (`UUID` PK), `conversation_id` (`UUID` FK), `turn_id` (`UUID` FK, 可空，主动推送消息可关联 `delivery_id`), `seq` (`BIGINT`), `role` (`'user' | 'assistant'`), `source_channel` (`'web' | 'qq_official' | 'proactive'`), `content_text` (`TEXT`), `parts_json` (`JSONB`, 默认 `[{"type":"text","text":"..."}]`, **预留 P2 图片/语音与 P3 动作标记扩展，无需后续改表**), `emotion_tags` (`JSONB`, 预留 P2 SenseVoice 标签), `is_retracted` (`BOOL`, 默认 `false`), `created_at` (`TIMESTAMPTZ`).
   - **高性能游标分页索引**：**`UNIQUE (conversation_id, seq)`**。前端打开聊天窗默认拉取最新 30 条（`ORDER BY seq DESC LIMIT 30` 后正序渲染），向上滚动传 `before_seq` 毫秒级翻页，哪怕聊满 10 万条也不卡顿。
   - **多气泡存储语义**：当知夏在一轮回复中输出 `死盯这么久脑子早木了，越看越漏 || 先不管了 聊个屁工作` 时，后端将其拆分为**同一 `turn_id` 下连续递增 `seq` 的 2 条独立 `assistant` message 行**！这样刷新页面、向上翻历史以及和 QQ 同步时，永远保持真实的“两句独立短气泡”外观。

### 3.3 预埋渠道、认知与调度表（M1-1 同批建表，M1-3～M1-5 填充逻辑）
同步按 [architecture.md](architecture.md) 一次性建好：
- `channel_bindings`（预留 QQ 官方 `app_id + external_user_id` 映射，M1-2 无需做绑定页面）；
- `agent_inner_state`、`agent_diaries`、`relationship_states`（含 `familiarity`, `stage`, `proactive_enabled`, `light_care_enabled`, `mute_note`）、`pending_hooks`；
- `memory_facts`（`source_msg_id` 与 `source_diary_id` 均设为可空外键：聊天抽取回指 `source_msg_id`，角色冲浪沉淀的 `SELF_DISCOVERY` 事实回指 `source_diary_id`；`M1-2` 先聚焦 DeepSeek 对话与离线 Mock，真实外部 Embedding API 与 GLM 备选随 `M1-3` 检索一并接通验收）与 `memory_edges`；
- `scheduled_jobs`：**防抖唯一索引仅建在活跃任务上** `CREATE UNIQUE INDEX uq_active_job_key ON scheduled_jobs(job_key) WHERE status IN ('pending', 'running')`——确保 `post_chat:{conversation_id}` 在同一轮热聊期内自动合并顺延，而任务完成后（`done`）下周同一对话聊新话题仍可正常新建；
- `outbox_deliveries` 及全局运行时配置表 `system_settings`。

---

## 4. 知夏灵魂切片、流式多气泡与标点清洗规格

### 4.1 `SOUL.md` 解析与按需组装（`app/persona/`）
1. **启动期解析校验**：读取 `personas/zhixia/SOUL.md`，提取 YAML 头、区块 `<!-- [SLICE:CORE:START]..[END] -->`（并将其中的第四节拆成 `acquaintance / friend / confidant` 三个字典项）、区块 `<!-- [SLICE:EXAMPLES:START]..[END] -->`（按 `[tag:xxx]` 解析，**严格丢弃 `❌ 反例` 行，只提取 `✅ 知夏` 后的台词**）以及 `[SLICE:DIARY_RULES]`。若标记残缺，启动直接报错拒绝带病运行。
2. **每轮零延迟正例挑选（`selector.py`：先验关系与事实前提，再弹性匹配；不合适宁给 0 条）**：
   - **第一步：关系与事实前置过滤（防样本与当前状态打架）**：
     - 当 `stage == 'acquaintance'`（初识）时，**自动屏蔽含熟人伪脏话/傲娇口吻的样本**（`[tag:fatigue]`、`[tag:pushback]`、`[tag:light_care_and_mute]`），直接依靠 `CORE` 初识规则清爽作答，避免新用户第一句说累就被喂“聊个屁工作”；
     - `[tag:idle_chat]`（修收音机示范）**仅在本轮确实检索到今日 `agent_diaries` 时**才允许候选；当天无日记时给 `0` 条，绝不勾引模型空口编见闻；
     - `[tag:memory_followup]`（报喜追问）**仅在当前存在 `pending_hooks` 未完事项时**才允许候选（1 件取单事项变体，≥2 件取多事项确认变体）。
   - **第二步：弹性词组共现匹配（拒绝脆弱的连续字面子串，并用 `SOUL.md` 原句做单测回归）**：
     - 纠错（如 `(不是|打错|嘴瓢|记错|弄错)` 或 `(上班.*不在|在.*不是)`）→ `[tag:correction]`
     - 虚构同游试探（如 `(记得|上次).*(咱俩|我们|陪我).*(一起|一块|去)`）→ `[tag:grounding]`
     - 忙/免打扰（如 `(别.*找我|先别.*发|忙疯|勿扰)`）→ `[tag:light_care_and_mute]`
     - 疲惫卡壳（如 `(累|烦死|看花|头大|卡壳|搞不定|盯了.*小时)`）→ `[tag:fatigue]`
     - 冲动消费（如 `(想买|想花.*买|剁手)` 或 `(几千|八千|旗舰).*(买|入)`）→ `[tag:pushback]`
     - 报喜完结（如 `(搞定|全通了|通了|成了|弄好)`）→ `[tag:memory_followup]`
     - 放空无事（如 `(躺了.*天|啥.*没干|无聊)`）→ `[tag:idle_blank]`
     - 问近况见闻（如 `(在干嘛|看啥|忙啥|好玩)`）→ `[tag:idle_chat]`
     - 未命中任何前提与特征时直接注入 **`0` 条正例**，不强凑无关样本。
3. **系统提示词拼装与“按完整轮次计”的工作记忆窗口**：
   - 知夏 `CORE` 主体 + 当前 `(account_id, agent_id)` 对应的**唯一 1 条熟悉度描述**；
   - 当前时间（用户时区）、知夏 `InnerState`、若 `proactive_enabled=false` 且有 `mute_note` 则注入暂停备注；
   - `0～2` 条通过前置校验的 `✅` 语气样本；
   - 长期与摘要槽位：注入 `rolling_summary`（覆盖 `seq <= summary_upto_seq` 的早期历史）及 M1-3 命中的有效事实/日记；
   - **短期原话窗口（按完整对话轮次 `turn` 计，而非按展示气泡截断）**：从 `seq > summary_upto_seq` 中读取**最近 10～12 个完整回合**的所有已落库气泡（受短期窗口约 `2,000 tokens` 预算封顶，同一 `turn_id` 的多条气泡同进同出，避免因知夏拆 3 个气泡导致短期记忆缩水成 4 轮）。当未摘要历史累计超 20 轮时，后台异步将最早 10 轮增量合入 `rolling_summary` 并推进 `summary_upto_seq`（摘要失败则不推进 `summary_upto_seq`，绝不丢原话）。

### 4.2 流式 `||` 多气泡切分与 `IMTextSanitizer`（`sanitizer.py`）
为消除大模型残余书面味并实现“一会一句”：
1. **流式分段器**：消费 DeepSeek SSE delta 流，识别 `||`（或模型偶发输出的连续空行 `\n\n` 当单段已超 25 字时）作为气泡边界，**单轮最多拆为 3 个气泡**（超过第 3 段后的 `||` 自动替换为空格并入第 3 个气泡）。
2. **单气泡后处理清洗规则**：
   - 将中文破折号 `——` 或 `--` 替换为逗号 `，` 或单个空格；
   - 若气泡正文长度 > 3 个字符，且末尾以单个句号 `。` 结尾（**非** `。。。` / `...` 连续省略点），自动剥离末尾这一个多余的 `。`（而单字如 `哦。`、`行。` 原样保留冷淡语气！）；
   - 剥离首尾多余空白与意外包裹的成对引号。

---

## 5. API 与实时事件流契约

所有 `/api/v1/*` 接口返回统一 JSON 错误体：`{"error": {"code": "...", "message": "...", "trace_id": "..."}}`。登录前接口（`register / login`）校验同源 `Origin`；已登录态的所有写接口强制同时校验 `Origin` 与 `X-CSRF-Token` 请求头。

### 5.1 认证与会话（`/api/v1/auth`）
- `POST /api/v1/auth/register`：注册普通用户（`role='member'`），自动建立持久登录 Cookie 并初始化其与 `zhixia` 的唯一会话。
- `POST /api/v1/auth/login`：支持用户名密码登录（`remember_me` 默认 `true`，30 天免登 Cookie），返回当前用户信息与 `csrf_token`。
- `POST /api/v1/auth/logout`：吊销服务端 `auth_sessions` 记录并清除 Cookie。
- `GET /api/v1/auth/me`：页面初始化自检接口；Cookie 有效则直接返回用户信息与 `csrf_token` 进入主界面，未登录返回 `401` 跳转登录页。

### 5.2 伴侣对话空间（`/api/v1/companion`）
- `GET /api/v1/agents`：返回角色通讯录列表（含 `zhixia` 在线状态、副标题、当前唯一会话未读数与最后一条消息预览，以及 `coming_soon` 锁定角色列表）。
- `GET /api/v1/conversations/{agent_id}/messages?before_seq=&limit=30`：获取与指定角色的唯一对话历史（若首次访问已开放角色则自动初始化空对话），返回 `{conversation_id, agent_presence, has_more, messages: [...]}`。
- `POST /api/v1/conversations/{agent_id}/turns`：发送用户消息 `{client_msg_id, text}`，幂等落库用户气泡并异步启动生成协程，立即返回 `202 {turn_id, user_message, stream_url}`。
  - **插话打断与有效历史三准则**：① 相同 `(conversation_id, client_msg_id)` 的网络重试直接返回原 `turn_id`，绝不打断自身；② 若存在不同 `client_msg_id` 的上一轮仍在生成或处于多气泡间隔等待中，自动将旧回合置为 `cancelled`——**用户已发原话全部保留，知夏仅承认已完成并落库的气泡，等待中或未吐完的半截草稿直接丢弃不当作说过**；③ 后台记忆抽取任务按会话消息 `seq` 顺序串行消费，确保插话纠错（如“嘴瓢，是苏州不是常州”）永远覆盖前序旧说法，不因异步完成先后而翻回旧值。
- `GET /api/v1/turns/{turn_id}/stream`（SSE 事件流，支持 `Last-Event-ID`）：
  依次推送细粒度多气泡事件，前端体验如真人正在逐句打字发出：
  - `turn.started`：`{"turn_id": "...", "presence": "thinking"}`
  - `bubble.started`：`{"bubble_index": 0, "presence": "typing"}`
  - `bubble.delta`：`{"bubble_index": 0, "delta": "死盯这么久脑子早木了"}`
  - `bubble.completed`：`{"bubble_index": 0, "message": {id, seq, content_text, created_at}}`（此时已经过 `IMTextSanitizer` 清洗落库；若后续还有第 2 个气泡，服务端自然停顿 `600ms` 显示“对方正在输入…”后再推 `bubble.started(1)`！）
  - `turn.completed` / `turn.cancelled` / `turn.failed`
- `POST /api/v1/turns/{turn_id}/cancel`：手动中止当前回合（仅保留已完成的短气泡或已展示前半截）。
- `GET /api/v1/companion/{agent_id}/sidebar` & `PATCH /api/v1/companion/{agent_id}/preferences`：读取右侧抽屉数据（公开随笔、已记住的事实卡片、免打扰与 `light_care_enabled` 开关）。

### 5.3 管理员后台（`/api/v1/admin/*`，强制 `role == 'admin'`，否则 `403`）
- `GET /api/v1/admin/overview`：数据库健康、外部模型连通探测结果（启动或点按探测 DeepSeek `/models`，若配置的 `model` 名不存在则明确提示可用模型列表）、注册用户数、今日回合与 Token 统计、全局主动开关状态。
- `PATCH /api/v1/admin/settings`：一键切换 `proactive_global_enabled` 总闸门、在线切换主用模型配置（如 `mock` vs `deepseek` 及模型 ID）。
- `GET /api/v1/admin/personas` & `POST /api/v1/admin/personas/{agent_id}/preview-slice`：查看所有角色及 `SOUL.md` 版本；输入任意测试句，实时预览 `selector` 选中的正例标签、最终拼出的 System Prompt 以及 `IMTextSanitizer` 清洗效果。
- `GET /api/v1/admin/turns` & `GET /api/v1/admin/turns/{turn_id}`：**Turn Inspector 上下文透视镜**——逐轮检查实际发给大模型的组装上下文、首字耗时、原始未清洗输出 vs 清洗后多气泡结果。
- `GET /api/v1/admin/users`：查看用户列表、状态及后续 QQ 绑定情况。

---

## 6. 前端视觉与交互规范（杜绝 AI 廉价模板感）

严格吸收 **Claude Warm Minimalism / Apple Liquid Glass（前台）** 与 **Linear Dark Mode（后台）** 的视觉纪律，禁止使用廉价蓝紫霓虹渐变、粗糙大阴影和千篇一律的 Bootstrap/Element 默认后台感：

### 6.1 前台伴侣对话页（`/` — 温润日常质感）
- **色彩与字体体系（Warm Daylight Tokens）**：
  - 画布主背景：`#F7F5F0`（温润米宣纸色，久看不累眼）；侧栏底色：`#EFECE6`；
  - 浮层与顶栏：`rgba(250, 248, 245, 0.78)` 配合 `backdrop-filter: blur(20px) saturate(150%)` 与 `1px solid rgba(28, 25, 23, 0.07)` 极细柔边；
  - 知夏气泡：`#FFFFFF`（极轻柔投影 `0 1px 2px rgba(0,0,0,0.04)`，圆角 `18px 18px 18px 4px`）；用户气泡：`#292524` 暖深炭底配 `#FAF8F5` 暖白字（或柔和鼠尾草绿 `#DCE6DF` 配深墨字，沉稳不刺眼）；
  - 字体：中文优先 `'PingFang SC', 'HarmonyOS Sans SC', 'Microsoft YaHei UI', sans-serif`，行高 `1.62`，字距微松。
- **三栏拟真 IM 布局（桌面端三栏，手机窄屏自动折叠为单栏推拉）**：
  1. **左侧「陪伴通讯录」（宽 `268px`）**：
     - 顶部：当前登录用户头像、昵称、登出按钮（若为 `admin`，显示一枚精致克制的暗色徽章入口 `管理台 ↗`）；
     - 中部列表：激活态的「林知夏」卡片（耳机少女圆头像 + 柔和绿点 + 状态副文案 + 最后一句消息预览），下方渲染置灰带小锁图标的预留角色卡（悬停提示 `新角色筹备中，敬请期待`，点击弹出轻量 Toast 不跳转，彻底验证多角色列表结构，**全页无任何“新建会话”按钮**）。
  2. **中间「唯一连续对话窗」（自适应主区，内容区最大阅读宽 `780px` 居中留白）**：
     - 毛玻璃顶栏：知夏头像、名字与实时灵动状态（平时显示 `在线 · 闲逛中`，思考/打字间隙平滑切换为呼吸态 `对方正在输入…`）；右侧一个图标按钮开关右侧抽屉；
     - 消息流：按自然时间跨度（相隔超 20 分钟）居中插入极简时间条（如 `周日 21:14`）；同一轮连发的 2～3 条短气泡紧凑排列，仅最后一条左侧对齐头像。**防抢滚动条体验约束**：仅当用户视图原本处于底部附近（距底 `< 60px`）时才随新气泡自动滚到底；若用户正在向上翻阅旧记录，新气泡到达仅展示轻量浮标 `↓ 有新消息`，绝不强行拽回底部；
     - 底部悬浮胶囊输入栏：支持 `Enter` 发送、`Shift+Enter` 换行，**必须检查 `!event.isComposing` 防止中文输入法按回车选词/上屏英文时误把半截句子发出去**；左侧预留 P2 图片/语音禁用占位小图标（置灰提示 `Phase 2 开放`）。
  3. **右侧「知夏侧记与默契匣」（宽 `320px` 可折叠抽屉）**：
     - 展示知夏人设小卡、公开冲浪随笔流（M1-2 展示空态引导文案，M1-4 自动流入真实随笔）、她记住的事（M1-3 点亮卡片纠错）以及你的免打扰时段与“晚间轻问候”开关。

### 6.2 后台管理中心（`/admin` — Linear 精密暗色系）
- **色彩与排版体系（Precision Dark Tokens）**：
  - 背景层级：`#0A0B0D`（底画布）→ `#111317`（侧栏与卡片面）→ `#181B20`（悬浮高亮），分割线统一 `1px solid rgba(255, 255, 255, 0.07)`；
  - 文字与点缀：主文字 `#F3F4F6`，次要文字 `#8A8F98`，状态主色采用克制的翡翠绿 `#10B981`（在线/健康）、琥珀黄 `#F59E0B`（Mock/降级）、珊瑚红 `#EF4444`（熔断/错误）；所有耗时、Token、序号均启用 `font-variant-numeric: tabular-nums` 与等宽字体 `JetBrains Mono`。
- **四大实用面板**：
  1. **系统总览与全局开关**：一眼看清当前走的是真实 DeepSeek 还是离线 Mock、模型探测状态、一键暂停全部后台主动任务；
  2. **角色与 `SOUL.md` 切片演练台**：粘贴一句测试话（如*“盯了两小时日志烦死了”*），当场看到选中的 `[tag:fatigue]` 正例、组装后的完整提示词与 Token 估算；
  3. **Turn Inspector 对话透视镜**：点击任意一轮对话，左右对照看「发给 DeepSeek 的上下文」、「模型原始返回」与「`||` 拆气泡及去句号清洗后的最终气泡」；
  4. **用户与任务监控**：查看当前注册账号及后台任务列表。

---

## 7. 本地配置兼容与验证验收标准

### 7.1 凭据安全读取约定
- 代码仓库只提交 `.env.example`（不含任何真实密钥）。
- 在本地开发模式下（`APP_ENV=local`），`config.py` 优先读取环境变量与 `.env`；若未设置 `DEEPSEEK_API_KEY`，可按只读方式兼容解析本地已忽略的 `../credentials.md` 中的 `[deepseek.api]` 配置段，并**在启动时自动请求一次 `/models` 校验配置的 `model` 名称是否有效**（例如若配置的测试模型 ID 在当前 API 账号不可用，控制台与 `/admin` 清晰列出该 Key 实际可用的模型名如 `deepseek-chat`，绝不给出莫名其妙的 500 白屏）。
- 单元测试（`pytest`）强制使用隔离测试库与内置 `DeterministicMockProvider`，零外部网络依赖、零扣费。

### 7.2 本轮编码完成后的逐项验收标准
1. **一键迁移与单进程运行**：`alembic upgrade head` 空库一次通过；启动单个 Uvicorn 进程访问 `http://127.0.0.1:8000` 直接展示前端界面。
2. **认证与 Cookie 免登录闭环**：
   - 使用预置 `admin` 账号登录成功，关闭标签页或刷新页面直接免登录进入主界面；普通新注册账号访问 `/admin` 或 `/api/v1/admin/*` 均被严格拦截（`403`）。
3. **唯一会话与角色通讯录验证**：
   - 注册用户 A 登录，界面无任何“新建会话”入口；发送消息、刷新页面、登出再登，始终接续同一条连续对话流；数据库层尝试插入同 `(account_id, 'zhixia')` 第二行触发唯一约束拒绝；点击预留未开放角色弹出温和提示且后端拦截写入。
4. **知夏真连对话、多气泡、插话与差异化回应验证**：
   - 以 `README.md` 跨天故事为验收骨架（不背固定台词）：验证“有今日日记 vs 空日记”下问*“今天看啥了”*的真实差异、“新注册初识账号 vs 熟络账号”下说*“累死了”*的分寸差异（初识不飙伪脏话），以及知夏刚发完第 1 个气泡、等待第 2 个气泡期间用户直接插话纠正工作地时的干净打断表现；
   - 验证中文输入法回车选词不误发、上翻旧消息不被新气泡强拉到底部；
   - 在 `/admin` 的 **Turn Inspector** 中可原样查看本轮实际发送给 DeepSeek 的完整提示词原文、模型原始返回与清洗后气泡（零 `❌` 反例泄露）。
