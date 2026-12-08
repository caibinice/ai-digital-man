# 技术架构、数据模型与多模态协议

[返回首页](../README.md) · [认知与业务流程](agent-flows.md) · [实施路线图](roadmap.md) · [知夏灵魂设定](../personas/zhixia/SOUL.md)

---

## 1. 总体运行架构

首版保持**单一 Python/FastAPI 应用服务 + PostgreSQL (`pgvector`)** 的干净拓扑：同一个服务既托管 Vue 构建后的静态页面、SSE 流式对话与 QQ Webhook，也在后台运行数字人的动态生物钟心跳（冲浪、抽记忆、夜间自省、主动关怀）。不引入 Redis、Celery 或复杂微服务；未来接入高并发实时语音流时，仅通过环境变量 `APP_ROLE=all | web | worker` 将同一套代码拆分为前台与后台两个进程即可。

```mermaid
flowchart TB
    subgraph Clients["交互入口与伴侣外壳"]
        Web["Web 主控台（Vue 3）<br/>流式对话 · 记忆面板 · 日记 · 3D 舞台"]
        QQBot["QQ 官方机器人（手机主力）<br/>单聊 C2C · 最多 20 人内邀（企业主体可公开）"]
        Pet["3D 桌面伴侣（Phase 3 Tauri 透明壳）<br/>实时同步后台状态（类大肥鱼）"]
    end

    subgraph App["单一 Python / FastAPI 核心服务"]
        GW["渠道与实时网关<br/>会话鉴权 · QQ Ed25519 验签 · SSE / WebSocket"]
        Orch["对话与多模态编排器<br/>上下文组装 · 限域混合检索 · 抢话打断"]
        Presence["实时状态机（Presence Reducer）<br/>idle / browsing / thinking / speaking / sleeping"]
        Loop["后台数字生命心跳（SKIP LOCKED 租约调度）<br/>公开冲浪 · 停聊余温私查 · 话茬回访 · 夜间反思"]
        Gate["SocialPacingGate 社交分寸门控<br/>投递前重查开关 · 免打扰 · 未回退避 · 防重发发件箱"]
        Tools["只读信息源插件（RSS / 中文搜索 / 正文提取）"]
    end

    subgraph Data["本地 / 私有持久化"]
        PG[("PostgreSQL 16 + pgvector<br/>原话 · 时序事实 · 关系边 · 公私日记 · 任务表")]
        Blob[("私有媒体目录 BlobStore<br/>图片 · 语音 · 3D 资产")]
    end

    subgraph Providers["外部模型 API（按能力解耦）"]
        LLM["文本推理/抽取：DeepSeek V3 · GLM"]
        Emb["向量编码：智谱 Embedding-3 / 硅基流动 bge-m3"]
        VLM["视觉理解（P2）：GLM-4V / Qwen-VL"]
        Audio["语音（P2）：SenseVoice 情绪识别 + 流式 TTS"]
    end

    Web & Pet <-->|"HTTP + SSE / WS"| GW
    QQBot <-->|"Webhook / WS"| GW
    GW --> Orch
    Orch <--> Presence
    Loop --> Presence
    Orch <--> PG
    Orch --> LLM & Emb & VLM & Audio
    Loop <--> PG
    Loop --> Tools & LLM & Emb
    Loop --> Gate
    Gate --> GW
    Orch & GW <--> Blob
```

### 核心模块边界

| 模块 | 职责 | 硬性安全与体验边界 |
| :--- | :--- | :--- |
| `channels` | Web 登录会话、QQ 官方单聊事件接入与回执追踪 | 归属用户由服务端登录态或 QQ 验证后的 `user_openid` 决定，绝不信任客户端自报 ID |
| `persona` & `presence` | 按 `personas/<agent_id>/SOUL.md` 切片加载核心人设与当前熟悉度档位、维护各角色独立情绪/精力/状态 | 正例仅作语气示范（严禁当作今日真事复述），不注入反例；聊天绝不覆写 `SOUL.md` |
| `memory` | 五层记忆的写入、时序演进、口误纠错、遗忘与限域混合召回 | **同库按 `(account_id, agent_id)` 严格逻辑隔离**，同时保留该角色自身的公开设定与见闻（`account_id IS NULL`） |
| `life_loop` & `tools` | 后台定时唤醒、读取 RSS / 中文搜索、撰写冲浪日记与夜间反思 | 搜索与网页读取工具**严格只读、不持有渠道发送凭据**；外部网页内容一律视为不可信文本 |
| `social_gate` | 评估主动消息是否值得发、何时发、发往哪个渠道 | 模型只负责起草内容，**是否允许外发由确定性代码拍板**，投递前最后一秒必须重查用户开关 |
| `providers` & `avatar` | 外部模型统一适配、音画分句流控、3D 动作与口型事件下发 | 某项外部能力故障只降级对应模态（如 TTS 失败仍推文字，向量超时退回关键词），不阻塞主对话 |

---

## 2. 技术栈与外部能力端口

| 层级 | 选定方案 | 设计取舍说明 |
| :--- | :--- | :--- |
| **后端框架** | Python 3.12 + FastAPI + Uvicorn + Pydantic v2 + SQLAlchemy 2 (Async) + `psycopg` + Alembic（`uv` 锁依赖） | 异步 I/O 贯通数据库与外部模型流式调用；后续对接音频流处理、正文清洗与数字人工具链零语言断层 |
| **前端与桌面** | Vue 3 + TypeScript + Vite；Phase 3 引入 Three.js + `@pixiv/three-vrm`；可选 Tauri v2 桌面壳 | 构建产物由 FastAPI 同源托管，平时开发/部署无需常驻 Node 进程；抽离 `/stage` 透明路由方便一源双端 |
| **主存储与检索** | PostgreSQL 16 + `pgvector` + 应用层中文分词词项（`search_terms` GIN 索引） | 同时承担关系事务、向量近似检索与 `FOR UPDATE SKIP LOCKED` 持久任务队列，省去独立消息队列 |
| **文本与向量 API** | 对话/抽取主路 **DeepSeek**（备选 **GLM**）；向量编码调 **GLM `embedding-3` / 硅基流动 `BAAI/bge-m3`** | 不在轻量云主机进程内加载重型 PyTorch 模型，保持服务内存占用在 200MB 量级 |
| **冲浪信息源** | 标准 RSS / RSSHub + 博查（BochaAI）/ Tavily 中文搜索 API + `trafilatura` 正文提取 | 优先走零成本高质量订阅源，对话延伸好奇词再走搜索 API 并回原网页核对正文 |
| **多模态与语音（P2）** | 视觉 `GLM-4V`；识别 `SenseVoice-Small`（保留笑声/叹气等副语言标签）；流式情感 TTS（`GLM-TTS` / `CosyVoice` / `IndexTTS`） | 解决传统纯文本 ASR 丢失语气情绪的痛点；按短句流式合成压低首音等待 |

---

## 3. 核心数据库表契约（精简务实版）

不建繁琐的审批后台表，仅用清晰的归属字段（`account_id` + `visibility`）、唯一幂等键和有效期时间线守住多用户隔离与记忆准确性底线。所有时间戳存 UTC，作息与静默窗口按用户时区计算。

### 3.1 身份、多角色注册与会话层

| 表名 | 核心字段与唯一约束 | 用途与多角色隔离说明 |
| :--- | :--- | :--- |
| `agents` & `persona_versions` | `agents(id PK, display_name, persona_line, voice_profile_json, avatar_asset_json, qq_app_id UNIQUE, is_active)`<br/>`persona_versions(id, agent_id, version, soul_markdown, core_slice, examples_json, diary_slice, is_active)` | **一号一角色固定映射**：每个角色拥有独立 `personas/<agent_id>/SOUL.md`、独立音色/3D 资产与独立 QQ 机器人入口（`qq_app_id`），不在同一聊天框内中途变身换人 |
| `accounts` & `auth_sessions` | `accounts(id, username UNIQUE, password_hash, role['admin'\|'member'], timezone, quiet_hours_json, global_mute)`<br/>`auth_sessions(id, account_id, token_hash UNIQUE, csrf_secret, expires_at, revoked_at)` | 注册登录与 30 天滑动续期 `HttpOnly` Cookie 免登；预置 `admin` 角色访问 `/admin` 管理中心 |
| `channel_bindings` | `id, account_id, agent_id, platform('qq_official'\|'web'), app_id, external_user_id, is_active`；`(platform, app_id, external_user_id)` 唯一 | **入口固定认人**：QQ 机器人按 `app_id` 固定对应唯一 `agent_id`；谁收到的消息就由谁回，谁答应的提醒仍从谁的号发出 |
| `conversations`, `turns` & `messages` | `conversations(id, account_id, agent_id, next_seq, rolling_summary)` **UNIQUE `(account_id, agent_id)`**<br/>`messages(id, conversation_id, turn_id, seq, role, source_channel, content_text, parts_json)` | **真人模拟单关系唯一对话框**：禁开多会话，同一用户与同一角色终身共享唯一连续对话流（按 `before_seq` 游标分页） |

### 3.2 五层认知与双重防串戏记忆层（防跨用户 + 防跨角色破次元壁）

| 表名 | 核心字段与唯一约束 | 关键隔离与演进逻辑 |
| :--- | :--- | :--- |
| `agent_inner_state` | `agent_id(PK), activity, mood, energy(0-100), public_curiosities_json, updated_at` | 每个角色各自独立的作息、心情与公共好奇心演化，不同角色过着完全平行的生活 |
| `agent_diaries` | `id, agent_id, account_id(可空), visibility('public'\|'private'), entry_type('surf'\|'post_chat'\|'reflection'), topic, source_urls_json, objective_notes, subjective_take, embedding(vector), created_at` | **双重隔离约束**：读取时强制限定 `agent_id = :aid AND (visibility = 'public' OR account_id = :uid)`——既听不到别人的私事，也听不到另一位角色的日记 |
| `relationship_states` | `(account_id, agent_id)` 联合主键，`familiarity(0-100), stage('acquaintance'\|'friend'\|'confidant'), proactive_enabled(默认 true), light_care_enabled(默认 true), mute_note(可空), shared_jokes_json, portrait_reflection, unanswered_proactive_count, last_user_msg_at, last_proactive_at` | **按“用户 × 角色”独立维护关系**：包含独立熟悉度、深层印象、主动开关与晚间轻关怀开关；`mute_note` 记录被喊停原因（如“用户说忙，正假装自闭”），支撑恢复对话时的俏皮接话 |
| `pending_hooks` | `id, account_id, agent_id, source_msg_id, kind('explicit_reminder'\|'light_care'\|'unfinished_topic'), summary, due_at, expires_at, status('pending'\|'done'\|'cancelled'\|'expired')` | 严格绑定 `(account_id, agent_id)`；跟角色 A 提过的日程，角色 B 绝不知情也不会越界回访 |
| `memory_facts` | `id, account_id(可空), agent_id, scope('SELF_LORE'\|'SELF_DISCOVERY'\|'USER_FACT'\|'SHARED_EPISODE'), subject, predicate, value, confidence, source_msg_id(可空), source_diary_id(可空), valid_from, valid_to, status('active'\|'corrected'\|'retracted'), supersedes_id, search_terms, embedding(vector)` | **同库严格逻辑隔离**：查询条件固定为 `agent_id = :aid AND (account_id = :uid OR (account_id IS NULL AND scope IN ('SELF_LORE', 'SELF_DISCOVERY')))`；聊天抽取回指 `source_msg_id`，公开冲浪沉淀新知回指 `source_diary_id` |
| `memory_edges` | `id, account_id, agent_id, src_entity, relation, dst_entity, valid_from, valid_to, source_fact_id` | 同样严格限定在 `(account_id, agent_id)` 作用域内 |

### 3.3 后台调度与可靠投递层

| 表名 | 核心字段与唯一约束 | 可靠性保障 |
| :--- | :--- | :--- |
| `scheduled_jobs` | `id, job_key(活跃唯一), agent_id, account_id(可空), job_type('extract_turn'\|'public_surf'\|'post_chat_curiosity'\|'check_hooks'\|'nightly_reflect'), payload_json, due_at, lease_owner, lease_until, attempts, status` | **任务排队即锁定 `agent_id`**；对 `job_key` 仅在 `status IN ('pending','running')` 上建部分唯一索引，使同一会话当次热聊防抖合并、完成后下周聊新话题可再次创建 |
| `outbox_deliveries` | `id, dedupe_key(唯一), account_id, agent_id, channel_binding_id(可空), reason_tag('surf_share'\|'light_care'\|'explicit_reminder'), source_ids_json, channel, content_text, status('inbox_only'\|'pending'\|'accepted'\|'unknown'\|'suppressed'\|'cancelled'), error_code, created_at` | 明确绑定目标 `agent_id` 与具体 `channel_binding_id`（发往对应角色的 QQ 绑定）；超时记 `unknown` 绝不盲目重发 |

---

## 4. 关键接口与 QQ 官方机器人适配规则

### 4.1 Web 核心接口（完整路由详见 [M1 实现规格书](m1-implementation-spec.md)）
- `POST /api/v1/auth/register|login|logout` & `GET /api/v1/auth/me`：注册登录、30 天 `HttpOnly` Cookie 免登自检与 CSRF 令牌获取。
- `GET /api/v1/conversations/{agent_id}/messages` & `POST /api/v1/conversations/{agent_id}/turns`：按角色定位唯一连续对话框（无多会话 ID），提交输入并通过 `GET /api/v1/turns/{id}/stream`（SSE）流式推送分气泡事件与角色状态；支持 `POST /api/v1/turns/{id}/cancel` 打断。
- `GET / PATCH / DELETE /api/v1/memories`：查看记忆卡片及原话依据，支持一键纠正或彻底遗忘；`/api/v1/admin/*` 专供管理员查看 Turn 上下文透视镜、SOUL 切片预览与全局熔断开关。

### 4.2 QQ 官方单聊（`bot.q.qq.com`）工程适配
1. **接入范围清晰**：个人实名开发者可在 QQ 开放平台配置最多 **20 个内部体验 QQ 号**直接单聊与收主动消息（满足自己与朋友日常使用）；未来如需向全网陌生人公开推广，再升级企业主体。支持本地 WebSocket 沙箱调试与云端 `POST /api/webhooks/qq`（`Ed25519` 签名校验）双模式。
2. **真人多气泡节奏、去书面标点后处理与外链/敏感词降级**：
   - **支持“一会一句”多气泡连发（`||` 分段协议）**：单聊被动回复允许 60 分钟内最多 4 次回复。模型输出支持用 `||` 将回复拆成 **1～3 条短气泡**（代码强制封顶 ≤3 条以留足安全余量，携带递增 `msg_seq` 并间隔 `0.8s～1.5s` 模拟真人打字停顿）；离开回复窗口的后台主动消息则保持 **1 条精炼气泡**。
   - **轻量网感后处理（IM Text Sanitizer）**：投递前代码自动清理大模型偶发残余的破折号 `——`（转为空格或短逗号）与普通多字短句末尾多余的句号 `。`（保留 `。。。` 省略感、问号、叹号与颜文字，以及单字冷淡 `哦。`）。
   - **外链与俏皮口癖防吞兜底**：主动分享默认生成脱离外链也可读的口语内容；仅遇 `304003 URL_NOT_ALLOWED` 才剥离 URL 补发一次，若俏皮口头禅（如 `牛X` / `tm`）偶发触发平台内容拦截码，自动做温和同义词替换重试一次；网络超时记 `unknown` 绝不盲目重发。

---

## 5. 多模态与 3D 仿真动作协议（P2 & P3）

语音与 3D 外壳共享同一个对话大脑，通过 WebSocket（`/ws/v1/live`）传输双向音频与轻量控制帧，绝不让 3D 渲染反向污染记忆逻辑：

1. **五层骨骼与表情叠加（`AvatarStreamProtocol`）**：
   - **Layer 0 生理底噪（前端本地）**：自然呼吸起伏、随机眨眼、轻微头部微动，零网络请求。
   - **Layer 1 伴侣活动态（`presence.state`）**：同步映射后台状态（`idle` 待机、`listening` 微前倾倾听、`thinking` 托腮、`browsing` 翻看资料、`sleeping` 夜间休眠）。
   - **Layer 2 语义神态手势（`avatar.cue`）**：随分句下发白名单动作与表情权重（`nod` 点头、`tilt_head` 歪头、`wave` 挥手、`happy / empathetic / amused` 微表情平滑过渡）。
   - **Layer 3 音频时钟锁定口型**：严格对齐浏览器 `AudioContext.currentTime`，优先采用 TTS 音素时标，无时标时采用前端 WASM MFCC 实时频谱解算驱动 `aa / ih / ou / ee / oh` 五元音 BlendShape，摒弃生硬的音量大小张嘴。
   - **Layer 4 视线跟随 IK 与触摸交互**：眼球与头部 IK 平滑追踪指针/镜头；点击头/肩/手部在 `<50ms` 内触发本地物理与表情反馈，并可选回传语义互动事件。
2. **毫秒级抢话打断（Barge-in）**：本地 VAD 检测到用户插话时，前端 `<100ms` 立即停播音频并归零口型，同时发送 `turn.interrupt` 废弃旧 `playback_id`，迟到的旧音频包一律丢弃。
3. **渲染分级路线**：主线采用 **Three.js + VRM 1.0 / ARKit 52 表情 GLB 模型**（无需服务器 GPU，且可直接用 Tauri v2 打包为透明桌面伴侣）；若后续追求毛孔级真人写实近景，复用同一套动作协议切换至独立 GPU 节点的 **UE5 MetaHuman + Pixel Streaming**。
