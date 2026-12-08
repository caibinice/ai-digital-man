# 知夏该从哪些 GitHub 项目借东西？八个候选的复审与取舍

**结论：Phase 1 不引入这八个项目中的任何一个完整框架。** 最接近知夏的 Aurabot 给了我们好用的失败用例，却没证明它的主动搭话让人更舒服；腾讯 botpy 的示例有参考价值，但不是当前 Webhook 集成的可靠起点；Mem0 有人在用，也有与我们需求正面冲突的纠错反例。唯一保留为**正式依赖候选**的是 Phase 3 的 three-vrm，而且要等知夏自己的模型通过试演再定。

这不意味着全部重写。**现在就借**三件事：主动阅读与外发分开、事实纠错保留原话、任务绑定接单的角色。前两件有上游的正反证据；最后一件是我们“一号一人”的产品约定。三件事都能放进已有的 FastAPI 单服务和 PostgreSQL，不需要为了借鉴再养一套系统。

复审日期：2026-12-05。本报告评的是[知夏的架构](architecture.md)、[业务流程](agent-flows.md)、[四阶段路线](roadmap.md)和[角色底稿](../personas/zhixia/SOUL.md)所需的能力，不是给八个项目排总榜。区别对待三种证据：**有人安装过**看下载、下游依赖和带具体版本的现场反馈；**某段机制能工作**看源码、测试和本机实验；**用起来好**看对照评测或目标用户实测。三个问题不能用同一种证据回答。

## 一、先筛项目：谁真的被用过，哪些数字没有说明力

| 候选 | 采用和维护的可核对信号 | 对知夏的裁决 |
| :--- | :--- | :--- |
| [Aurabot](https://github.com/aureth-labs/dsh-aurabot-qq) | 807 Star、149 Fork；仓库 2026-10-24 建立，[v1.3.2](https://github.com/aureth-labs/dsh-aurabot-qq/releases/tag/v1.3.2) 12-02 发布。已有私聊用户报出涉及实际时间、模型、版本的错误，不是只有演示；但观察期短，未找到能代表多用户长期满意度的数据。 | **只借门控和反例**；不采用 OneBot、主人权限模型或主动搭话引擎。 |
| [腾讯 botpy](https://github.com/tencent-connect/botpy) | 923 Star；[PyPI 的 qq-botpy 1.2.1](https://pypi.org/project/qq-botpy/1.2.1/) 发布于 2024-03-22，仓库最近推送为 2024-09-14。有人提问 Webhook 何时更新（[#219](https://github.com/tencent-connect/botpy/issues/219)）。 | **协议样例，不定为 SDK 依赖**。用当前官方文档和自己的机器人验收。 |
| [Mem0](https://github.com/mem0ai/mem0) | 70,081 Star；[Python 包 2.2.1](https://pypi.org/project/mem0ai/2.2.1/) 已发布；有独立团队把它与其他记忆系统放在同一套问答里比较，也有实际升级用户报告新旧事实并存。 | **仅离线候选对照**；不替代聊天历史、事实表或纠错链。 |
| [Generative Agents](https://github.com/joonspk-research/generative_agents) | 22,453 Star、3,139 Fork；有论文、人评和消融实验。仓库无 GitHub Release，最近推送为 2024-08-05；后续仍有用户报告运行原示例遇阻（[#177](https://github.com/joonspk-research/generative_agents/issues/177)）。 | **读论文和反思模型，不采用运行时**。科研影响力不是服务可维护性。 |
| [DSH 大肥鱼](https://github.com/QCYTSN/dsh-dafeiyu) | [npm 11 月下载统计](https://api.npmjs.org/downloads/point/2026-11-01:2026-11-30/dsh-dafeiyu)为 41,104 次；有 Windows 用户提供睡眠恢复后的具体版本和卡住状态（[#105](https://github.com/QCYTSN/dsh-dafeiyu/issues/105)）。[v0.1.23](https://github.com/QCYTSN/dsh-dafeiyu/releases/tag/v0.1.23) 发布于 2026-10-29。 | **借事件回放，不借桌宠宿主**；它解决的是状态呈现，不是长期陪伴。 |
| [Open-LLM-VTuber](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber) | [v1.2.1](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/releases/tag/v1.2.1) 的 Windows 安装包累计下载 16,873 次；有麦克风和长期记忆的实际用户反馈。最近一次仓库推送为 2026-05-15，晚于该 Release。 | **Phase 2 借队列和打断边界**；无证据支持直接承诺本项目的端到端延迟。 |
| [Project AIRI](https://github.com/moeru-ai/airi) | 52,076 Star；[v0.16.0](https://github.com/moeru-ai/airi/releases/tag/v0.16.0) 的 Windows 安装包累计下载 809 次；另有 iPhone Web 用户报告表情相对语音提前（[#3167](https://github.com/moeru-ai/airi/issues/3167)）。 | **Phase 3 借舞台控制的分工**；不复用整套应用、默认表情幅度或素材。 |
| [pixiv/three-vrm](https://github.com/pixiv/three-vrm) | 2,332 Star，比 AIRI 少很多；但[npm 11 月下载统计](https://api.npmjs.org/downloads/point/2026-11-01:2026-11-30/@pixiv/three-vrm)为 954,303 次，且 [AIRI 的舞台包实际声明了该依赖](https://github.com/moeru-ai/airi/blob/16b2131d8bececff2255aff90e336028b2ad259e/packages/stage-ui-three/package.json)。[v3.6.1](https://github.com/pixiv/three-vrm/releases/tag/v3.6.1) 于 2026-12-01 发布。 | **Phase 3 唯一的直接依赖候选**；适用 VRM，不等于普通 GLB、动作和写实表演都能直接复用。 |

数字是调研日的公开快照。npm 是 **2026 年 11 月整月、含 CI 和重复安装**的包下载；GitHub Release 是**指明的单个资产累计下载**，不是月活，两者不横比。Issue 表明至少有人碰到该场景，不代表缺陷发生率；已关闭的问题用来设计回归用例，不写成“最新版一定还坏”。没有留存数据也不等于没人用。

## 二、逐项评估：学什么，代价是什么，哪个反例能让我们放弃

### 1. Aurabot：最值得借的不是“让它主动”，而是“让它能不开口”

**证据。** [实际接线](https://github.com/aureth-labs/dsh-aurabot-qq/blob/c58e268d86facfa8bdc0927d2eded129dbb7b0c4/README.md)是 QQ → SnowLuma / OneBot v11 → DSH，不是腾讯官方机器人。[主动策略](https://github.com/aureth-labs/dsh-aurabot-qq/blob/c58e268d86facfa8bdc0927d2eded129dbb7b0c4/src/features/proactive-policy.js)和[对应测试](https://github.com/aureth-labs/dsh-aurabot-qq/blob/c58e268d86facfa8bdc0927d2eded129dbb7b0c4/test/proactive-policy.test.js)分开统计生成尝试和逻辑发言，处理预占、释放、结果不确定和重启；本机跑了这组测试，12/12 通过。真实反例更有参考价值：[#298](https://github.com/aureth-labs/dsh-aurabot-qq/issues/298) 的用户报告旧版把 16 分钟前的互动说成 22 小时未回；[#446](https://github.com/aureth-labs/dsh-aurabot-qq/issues/446) 报告主动搭话把同一私聊拆进不同宿主会话。两个报告都已关闭，它们说明**会发消息**与**能接着昨天的话说**是两件事。

| 特色 | 好在哪里 | 坏在哪里，对知夏怎么取舍 |
| :--- | :--- | :--- |
| 阅读、生成、外发分别计数 | 一次冲浪没有推送也算正常成果；请求超时不再盲目补发。 | 上游共享预算按主人设计，不是我们的多用户关系模型。只保留状态区别，用已有日记、发件箱和 `(account_id, agent_id)`；不用另建预算服务。 |
| 主动找话题、延后跟进 | 让“过两天想起你那件事”有实现途径。 | 一旦算错静默时长，就会像在责怪刚回过消息的人。只用知夏与该用户真实消息的时间戳，不用后台会话的活动时间；不复用上游提示词或发言频率。 |
| 向量检索失败退回关键词 | 外部服务慢时，用户仍能聊天。见[上游检索设计](https://github.com/aureth-labs/dsh-aurabot-qq/blob/c58e268d86facfa8bdc0927d2eded129dbb7b0c4/docs/EMBEDDING.md)。 | 退回关键词会漏掉“透透气”和“湿地观鸟”这类意思相近的说法。保留精确命中，没找到就自然追问，不让模型用猜测补齐。 |

**产品判断：** 测试证明重复结算和不确定投递有解，没有证明每天发几条最讨喜。给同一段关系安排一次停聊后私查、一次普通分享、一次明确提醒；如果知夏把用户没回普通分享当成取消提醒，或者把私查发给别人，宁可少发，也不采用这个策略。代码为 MIT，移植时另见[第三方说明](https://github.com/aureth-labs/dsh-aurabot-qq/blob/c58e268d86facfa8bdc0927d2eded129dbb7b0c4/THIRD-PARTY-NOTICES.md)。

### 2. 腾讯 botpy：代码样例是真的，能否按我们的方式上线是另一回事

**证据。** [单聊示例](https://github.com/tencent-connect/botpy/blob/e25f3e84bad7217357d8200a9d12939b58285b84/examples/demo_c2c_reply_text.py)用 `user_openid` 和当前消息的 `msg_id` 回复；[好友事件示例](https://github.com/tencent-connect/botpy/blob/e25f3e84bad7217357d8200a9d12939b58285b84/examples/demo_c2c_manage_event.py)里，好友欢迎语可以带 `event_id`，并区分用户关闭／恢复主动消息。[该版本的 Client](https://github.com/tencent-connect/botpy/blob/e25f3e84bad7217357d8200a9d12939b58285b84/botpy/client.py)走 WebSocket 网关；而[腾讯事件订阅文档](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html)另外定义了 HTTP 回调、验证和确认过程。前者不能验证后者，能发欢迎语也不能证明隔天能发提醒。

| 特色 | 利 | 弊与决定 |
| :--- | :--- | :--- |
| 官方 Python 事件与字段示例 | 能用最少依赖理解“对谁回、回复哪条消息”，还能看到客户端主动消息开关。 | 老示例本身不证明应用今天拥有哪些权限。字段作对照；通道走 FastAPI 的现有接口，不为跑老示例再养一个常驻进程。 |
| QQ 好友、被动消息、主动消息分流 | 正好对应“一号一人”：接单的机器人决定 `agent_id`，发件固定到它的渠道绑定。 | 用户是同一个人不代表两个机器人可互用地址或权限。不要跨应用猜测身份，也不要把平台接收请求写成用户已读。 |

**值得最早做的真机实验：** 同一个测试应用用固定正文验证四条路径：① 用户先说话，正常回复；② 加好友时的事件回复；③ 离开回复窗口，不带旧消息或好友事件，按当前应用获准能力尝试主动发送；④ 用户在 QQ 端关闭主动消息。对比平台返回、手机实收和站内记录。不需要调用 DeepSeek。**第三项若不成立，首版仍能做 Web 主动收件箱＋QQ 被动聊天，但不宣传 QQ 定时提醒必达。** 本次没有拿测试号发消息。[代码许可](https://github.com/tencent-connect/botpy/blob/e25f3e84bad7217357d8200a9d12939b58285b84/LICENSE)：MIT。

### 3. Mem0：有采用，也有反证，不该因为热门就让它决定哪条记忆是真的

**效果证据不能混用。** [ProsusAI 的 MemEval 同场对照](https://github.com/ProsusAI/MemEval/blob/807ae6d7d8a5b76f6fe964d5a581d96c036e2ac4/README.md)在其 LoCoMo 实验中用 10 段对话、1,986 个问答、同一回答模型 gpt-4.1-mini：Mem0 的词元 F1 为 **0.344**、报告 token 用量 **3.0M**，全量上下文为 **0.542 / 37.5M**。在这套设置下，Mem0 省了很多 token，也丢了一部分回答质量。作者特别提示时间戳问题可能压低了时间题成绩。该团队也在评自己提出的系统；这不是无利益关系的最终排名，更不能当成当前 OSS + DeepSeek + 中文私聊的得分。[Mem0 自己的评测说明](https://mem0.ai/research)是另一套配置，不拼表比较。

| 特色 | 利 | 弊与决定 |
| :--- | :--- | :--- |
| 回合后抽取、去重 | 减少历史注入，长聊后仍可检索。 | [快照中的 Python 写入路径](https://github.com/mem0ai/mem0/blob/cae3d8cda89437863e047a311688d7f44cceef60/mem0/memory/main.py)可见去重和 ADD，另有显式更新／删除 API；**有更新 API 不等于聊天抽取会自动更正旧事实**。[#4956](https://github.com/mem0ai/mem0/issues/4956) 中有用户报告可变属性新旧并存。口误、搬家、遗忘继续由我们的来源和有效期决定。 |
| 用户／角色范围、pgvector 与词项检索 | 数据结构和现有 Postgres 接近，便于同题比较。[范围测试](https://github.com/mem0ai/mem0/blob/cae3d8cda89437863e047a311688d7f44cceef60/tests/memory/test_session_scope.py)还检查组合键碰撞。 | [pgvector 实现](https://github.com/mem0ai/mem0/blob/cae3d8cda89437863e047a311688d7f44cceef60/mem0/vector_stores/pgvector.py)用 PostgreSQL 的 `simple` 配置检索预处理文本，不等于中文分词、混合召回和隔离条件已经为我们调好。按用户与角色先过滤，再排候选。 |
| 用检索结果辅助生成 | 能把“没找着证据”和“拿到证据但说错”分开排查。 | 把自家事实表与另一个抽取器双写，将出现两套“真相”。仅在独立测试数据上跑，输出候选 ID，对照失败就移出候选，不做数据迁移。 |

**我们的取舍：** 不为选型先搭完整 Mem0。先让“最近原话＋本地词项”成为便宜基线，再与自有混合检索比较；只有确实缺召回时，才值得增加 Mem0 这第三组。测试至少包含“苏州上班，不是住苏州”“以前真住过常州”“常州是口误”“这件事别记了”以及同账号双角色干扰。对错主要看有效事实和原话，不看模型夸得多自然。[代码许可](https://github.com/mem0ai/mem0/blob/cae3d8cda89437863e047a311688d7f44cceef60/LICENSE)：Apache-2.0。

### 4. Generative Agents：有人的实验支持反思，不支持给知夏装一个小镇

**效果证据。** [原论文第 6、7 节](https://arxiv.org/html/2304.03442)中，100 位参与者比较不同架构与人类撰写的访谈回答；另一个实验让 25 个角色在模拟小镇活动两个游戏日。作者报告完整架构在可信感评价中较好，同时记录了角色给回忆添细节、把没发生的事说成发生过。它验证的是**模拟角色在特定任务下是否可信**，不是用户连续一个月是否愿意收知夏的消息。仓库 [#141](https://github.com/joonspk-research/generative_agents/issues/141) 也留下了复跑成本的一个迹象：有用户连很短的模拟都遇到 token 上限。

| 特色 | 利 | 弊与决定 |
| :--- | :--- | :--- |
| 综合相关性、新近性、重要性检索 | [检索实现](https://github.com/joonspk-research/generative_agents/blob/fe05a71d3e4ed7d10bf68aa4eda6dd995ec070f4/reverie/backend_server/persona/cognitive_modules/retrieve.py)说明为什么昨天的闲聊和去年的重要事件不应只按日期排序。 | “重要”不等于“仍有效”。旧地址再重要也不能覆盖新地址。先过滤失效事实，再谈排序；不搬它的权重。 |
| 从记忆生成带证据的印象 | [反思实现](https://github.com/joonspk-research/generative_agents/blob/fe05a71d3e4ed7d10bf68aa4eda6dd995ec070f4/reverie/backend_server/persona/cognitive_modules/reflect.py)将推论连回来源，适合解释知夏为什么觉得某人偏爱修旧物。 | 一条猜测被反复总结，很容易像事实。印象要标成推断、带证据，只在该关系里使用，不能改写 `SOUL.md`。 |
| 把日计划拆成小时活动 | [计划分解](https://github.com/joonspk-research/generative_agents/blob/fe05a71d3e4ed7d10bf68aa4eda6dd995ec070f4/reverie/backend_server/persona/cognitive_modules/plan.py)适合连续运行的仿真。 | 对偶尔发一条消息的陪伴产品，逐小时推演既占调用又制造虚构日程。**整段剔除**。只记录真正完成的阅读；队列里“今晚要读”不是“今天读过”。 |

**最低成本的检验：** 用完全相同的历史生成两版跨天回复，一版带有来源的关系印象，一版只带原话。让试聊者在不知道是哪一版的情况下选“更像知夏、且没有乱认往事”的一句。如果加反思只让回答更笃定，没有更准确，就不为这条关系生成夜间反思。[代码许可](https://github.com/joonspk-research/generative_agents/blob/fe05a71d3e4ed7d10bf68aa4eda6dd995ec070f4/LICENSE)：Apache-2.0。

### 5. DSH 大肥鱼：状态归并值得学，桌面常驻不值得抢在文字体验前面

**证据。** [状态归并器](https://github.com/QCYTSN/dsh-dafeiyu/blob/084323845ab82b68d5388d5c638bec09d8544a8a/src/companion-reducer.js)和[上游测试](https://github.com/QCYTSN/dsh-dafeiyu/blob/084323845ab82b68d5388d5c638bec09d8544a8a/test/reducer.test.js)把一串事件合成稳定的展示状态，本机跑通 **21/21**。这并非多余抽象：[#6](https://github.com/QCYTSN/dsh-dafeiyu/issues/6) 的用户曾拿实际事件回放，发现角色本在等人确认，却一直显示在工作；[#105](https://github.com/QCYTSN/dsh-dafeiyu/issues/105) 则报告 Windows 从睡眠恢复后，界面停在“思考中”，实际没有任务。前者已关闭，后者在调研快照中仍开着。

| 特色 | 利 | 弊与决定 |
| :--- | :--- | :--- |
| 按事件归并，而非每个 token 切状态 | 可把五十个文本片段显示为一次连续思考。没有模型和桌宠也能回放测试。 | 漏掉结束事件，错误状态就可能一直保留。只借语义和回放；网页重连读取当前任务快照，不靠重播动画猜正在干什么。 |
| 原生悬浮窗、持续外显 | 桌面上一眼看到角色状态，后续有价值。 | 平台适配、休眠恢复、鼠标穿透都是独立成本；和“会不会接昨天的话”没有关系。首版不做，第三阶段先验证 Web 舞台。 |

这个项目不是记忆后端。即使将来做桌宠，也只共享知夏的状态协议，不依赖 DSH 的工具名、宿主进度或鲸鱼形象。[代码许可](https://github.com/QCYTSN/dsh-dafeiyu/blob/084323845ab82b68d5388d5c638bec09d8544a8a/LICENSE)为 MIT；[不同素材的说明](https://github.com/QCYTSN/dsh-dafeiyu/blob/084323845ab82b68d5388d5c638bec09d8544a8a/ASSET_LICENSE.md)另列。

### 6. Open-LLM-VTuber：队列能用；“服务器不说了”和“用户听不见了”有距离

**证据。** [TTS 队列](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/src/open_llm_vtuber/conversations/tts_manager.py)给片段编号，[打断处理](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/src/open_llm_vtuber/conversations/conversation_handler.py)接受 `heard_response`，尝试取消会话任务并把已听部分送回引擎。我们用上游队列方法做了一个小实验：人为让 B 比 A 先完成，B 没被提前发出，A 到达后按 A、B 发出。反向实验也有价值：**单独调用队列的 `clear()`，已在执行的模拟生产任务仍在运行**。这不是“整个 VTuber 都打断失败”；外层还会取消会话任务，前端也有自己的播放状态。

| 特色 | 利 | 弊与决定 |
| :--- | :--- | :--- |
| 并行合成、有序交付 | 不必等整段回答合成完，句序也不会颠倒。 | 第一段迟到时，后面的快段也得等；发到前端不等于播放。借段序，单独观察首段开口延迟，别用总合成耗时替代。 |
| 打断并区分已听／未听 | 用户插嘴后，知夏不会把没说出口的后半句当作共同经历。 | 清服务端队列并不能撤回浏览器已缓冲的音频。播放器先停，服务端取消旧轮，接收端按 `turn_id` 丢弃迟到片段；明确提醒以用户确认的时间建单。 |
| 图像、麦克风、Live2D 一体演示 | 可以参考[多模态产品交互](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/README.CN.md)。 | 环境影响很大，[#24](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/issues/24) 有浏览器已给麦克风权限却没有正常交互的反馈；[#256](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/issues/256) 也有人单独寻求长期记忆方案。图片仍挂在自己的会话，Live2D 和它的历史存储都不迁入。 |

**适用范围：** 连续抢话先在 Web 自有播放器测；QQ 的语音消息是另一种交互，不许诺能停止用户 QQ 客户端正在播放的语音条。本机实验未接麦克风、扬声器或云 TTS，不能据此声称已做到 150ms。[代码许可](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/LICENSE)是 MIT，[Live2D 示例模型](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber/blob/992309c0aa19845960228f880013d4685fde93b5/LICENSE-Live2D.md)另有条款。

### 7. Project AIRI：借嘴部控制权，不借默认表情，也不把舞台当大脑

**证据。** [VRM 口型](https://github.com/moeru-ai/airi/blob/16b2131d8bececff2255aff90e336028b2ad259e/packages/stage-ui-three/src/composables/vrm/lip-sync.ts)按元音映射权重，[情绪控制](https://github.com/moeru-ai/airi/blob/16b2131d8bececff2255aff90e336028b2ad259e/packages/stage-ui-three/src/composables/vrm/expression.ts)避开别的控制器负责的通道。[口型测试](https://github.com/moeru-ai/airi/blob/16b2131d8bececff2255aff90e336028b2ad259e/packages/stage-ui-three/src/composables/vrm/lip-sync.test.ts)检查“没接管过嘴就别清零”“说完才释放嘴型”和“接到实际播放混音”。这是我们读到的上游测试，不是本次真机实测。实际用户也给了反证：[#590](https://github.com/moeru-ai/airi/issues/590) 报告表情过猛；[#3167](https://github.com/moeru-ai/airi/issues/3167) 的 iPhone 用户报告夸张表情比 TTS 早约四秒。后一个是个案，并非 AIRI 的统一延迟。

| 特色 | 利 | 弊与决定 |
| :--- | :--- | :--- |
| 按播放音频驱动嘴型，停止时只释放嘴部 | 笑容、眨眼和说话可以共存；比按服务器“开始合成”事件张嘴更贴近用户看到的时间。 | 元音权重不是精准中文音素同步；表情过冲也可能来自模型自身。优先使用已有时间戳的音频，没有再用音频分析，幅度按知夏的模型调。 |
| 把情绪、口型、动作拆成独立控制器 | 避免“打断一句话，整张脸回到空白”。 | 复制整个应用会带入我们不需要的运行时和状态。Vue 舞台只吃少量动作意图；关系、日记和台词仍由单服务决定。 |

**是否采用看脸而不是看 Star：** 同一模型、同一段中文录音做“微笑→说话→眨眼→半句被打断”。和简单音量开合嘴的基线做不标名称的对比；如果改进版更抖、嘴停了笑也消失，保留简单版。[代码许可](https://github.com/moeru-ai/airi/blob/16b2131d8bececff2255aff90e336028b2ad259e/LICENSE)：MIT，此处不取模型和声音。

### 8. three-vrm：八个里最像工程依赖的一个，原因是下游使用而非排名

**证据。** 除 npm 统计和 AIRI 的依赖声明外，[模型加载示例](https://github.com/pixiv/three-vrm/blob/6282b176be7b1b7219c6567474dcac420915ecf8/packages/three-vrm/README.md)与[表情管理器](https://github.com/pixiv/three-vrm/blob/6282b176be7b1b7219c6567474dcac420915ecf8/packages/three-vrm-core/src/expressions/VRMExpressionManager.ts)给出明确边界。本机用发行包 `@pixiv/three-vrm@3.6.1` 验证：已注册的 `aa` 写入 0.7 后读回 0.7；写入不存在的名字，读回是 `null`；只清嘴型能保留笑容，全量 `resetValues()` 则把笑容也清掉。这里没有读取角色文件或做 GPU 渲染。

| 特色 | 利 | 弊与决定 |
| :--- | :--- | :--- |
| Three.js 加载 VRM，按角色表情设置权重 | 可以在 Vue 中直接接现成库，不必自造 VRM 解析器。这是本次最明确的“直接复用”。 | 模型缺表情时，程序运行正常也可能看不出动作；加载后先列实际表情做映射。普通 GLB 不保证有 VRM 骨骼、表情或人体语义。 |
| 骨骼运动与动画叠加 | 有机会复用已有动作资产。 | [#1176](https://github.com/pixiv/three-vrm/issues/1176) 有具体 Mixamo 资源腿部旋转异常的报告，[#1666](https://github.com/pixiv/three-vrm/issues/1666) 记录过叠加动画引起整体漂浮。两件事都说明“文件能打开”不等于“表演自然”，不能用示例模型替知夏验收。 |

**决定条件：** Phase 3 先在目标设备给知夏实际有使用权的 VRM 试演张嘴、眨眼、转头和一段动作；打断时目光和笑容继续，低帧率时语音不能与嘴脱节。若最后选的是带自定义表情的写实 GLB，就复用 Three.js 舞台和动作协议，不强行套 VRM。[代码许可](https://github.com/pixiv/three-vrm/blob/6282b176be7b1b7219c6567474dcac420915ecf8/LICENSE)为 MIT，模型和动作分别核对。

## 三、本次实际验证了什么

| 对象与固定版本 | 我在本机怎么测 | 结果能证明什么／没有证明什么 |
| :--- | :--- | :--- |
| Aurabot `c58e268d` | Node 24.14.1，在独立研究目录运行上游 `node --test test/proactive-policy.test.js`；测试用临时目录，不连 QQ。 | 12/12 通过，含预占结算、重复气泡、结果不确定、重启等；不是用户留存或主动消息实收测试。 |
| 大肥鱼 `08432384` | 同一 Node 环境运行 `node --test test/reducer.test.js`，输入事件序列，不启动桌面窗口。 | 21/21 通过；说明受测事件归并可重现，不验证 Windows 休眠、置顶或真实桌面观感。 |
| Open-LLM-VTuber `992309c0` | Python 3.14.5，单独载入未修改的 `TTSTaskManager` 类，用内存队列和模拟发送器控制到达顺序，另挂一个模拟的未完成任务后调用 `clear()`。 | B 先到仍按 A、B 发；单独清队列没有取消该模拟任务。没有加载完整应用或测试真实声音。 |
| three-vrm `3.6.1` ＋ Three.js `0.181.2` | 直接使用发布包，在 Node 注册嘴型／笑容并分别清零；不依赖浏览器或示例模型。 | 确认缺失表情和释放通道的 API 行为；没有验证中文口型、帧率和写实程度。 |

另外四个的依据分别是：botpy 的官方文档、源码和现场反馈；Mem0 的源码、用户反馈及第三方公开评测；Generative Agents 的论文和原型源码；AIRI 的控制器、上游测试和用户反馈。这四个**没有在本机运行完整产品**。上述实验均未读取项目凭据、未调用付费模型、未向 QQ 用户发消息。

## 四、真正值得投入的下一步：低成本验证，失败就少做一层

| 顺序 | 对照怎么做 | 什么情况就停 |
| :--- | :--- | :--- |
| **1 · QQ 可达性**（M1-5 的摸底前置） | 一款已配置的官方机器人、一位体验用户、固定正文；分别记录被动回复、好友事件、窗口外主动、用户关闭后的结果。 | 如果只有前两者成功，就不要用“欢迎语发出来了”解释主动能力；保留 Web 收件箱。 |
| **2 · 中文记忆**（M1-3） | 建议先写 24 个跨天问题，分六组：口误、事实变化、遗忘、专有词、语义相近、双用户双角色。固定 DeepSeek 配置与输入预算，比较“最近原话＋词项”“自有混合检索”，需要时才加 Mem0。分别记有效证据是否进前五、最终答对与否、耗时和调用量。 | 串角色或捡回已撤销事实，直接判该方案不合格；若自有方案已够，且第三组没有稳定增益，不引入 Mem0。24 题是第一轮找错，不用来宣传模型准确率。 |
| **3 · 主动陪伴体验**（M1-4） | 先内测一周，只问两个具体问题：“哪条你愿意收到？”“哪条就算内容没错，也不该在那时发？”记录来源、时机和用户反馈，不把“没回复”直接当作讨厌。 | 如果分享主要靠反复催问、拿错用户的经历或擅自追踪大事，缩减轻关怀和触发条件，不靠增加推送次数挽救。 |
| **4 · 语音与 3D**（Phase 2/3） | 同一段中文录音，包含停顿、微笑和插话。分别测本地察觉插话到停音、首段开口、旧轮音频有无漏播；固定同一模型再盲看简单口型与分通道口型。 | 停音超过蓝图目标或仍漏播旧轮，就先修播放，不装 3D 掩盖；模型少表情、重定向不自然则先换映射或动作，不换整个后端。 |

**最终取舍：不把“别人实现过”当成“知夏需要”。** 暂不采用的包括 OneBot 作为公版通道、完整 Mem0 写入链、逐小时小镇模拟、DSH 桌面宿主、整套 Live2D 或 AIRI 应用。留下的东西都能独立验证：一条约定从谁的号发、一张记忆卡为什么仍有效、一段话到底被用户听到哪里，以及停嘴后脸上是否还保留着刚才的笑。
