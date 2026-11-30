# 多 agent 协作写小说

一套可运行、可审计的**多 agent 小说创作流水线**：先用模式卡把故事结构推演到场景卡，再让每个角色由独立 agent 扮演，主控按互动决定谁开口，主写把已采用的事件组织成正文，独立复核检查事实与逐字纪律。可核验的来源会明确标出；没有证据的文字不强行归因。

- **在线回放**：https://yubi233.github.io/mul-agent-novel/
- **源码仓库**：https://github.com/yubi233/mul-agent-novel

[**打开在线回放**](https://yubi233.github.io/mul-agent-novel/) · [源码](https://github.com/yubi233/mul-agent-novel) · [本仓库的回放说明](#公开回放与交付证据)

> **关于演示内容**：精选档案包括同人二创项目和合成联调用例，仅作技术演示，非商业用途。

---

## 它解决什么问题

让多个 agent 合写一段小说，最容易出三种烂尾：

1. **角色失真**——每个 agent 只拿到自己那一拍的任务，写出来的是「短、冷、宣告式」的台词，不是人话。
2. **越权**——角色 A 知道了他不该知道的事；某个 agent 顺手替别人决定了胜负、伤势、去留。
3. **无法归因**——最后一段正文到底谁写的？改坏了哪一步？无从追查。

这套流水线针对这三点，给出的是**机制**，不是提示词玄学：

| 问题 | 机制 |
|---|---|
| 角色失真 | 一角色一上下文；给的是完整处境、本人记忆与关系，不是「本拍写两句」；主控只给 `direction`（意图＋结果约束），行为由角色本人写，主控**不得改写** |
| 越权 | 事实带授权名单（`known_by` / `share_with`），事件带可见范围（`visible_to`）；建运行即校验，组装输入按白名单重新装配，角色请求不带工具、不继承主控会话 |
| 无法归因 | 回放区分角色原话、主控裁定、主写组织、作者预置与未知；历史文字匹配不是批准证据，也不把缺证文字默认算给主控 |

## 两段流水线

```
① 剧情推演                              ② 多 agent 协作起草
设定源 → 主线 → 剧集支线                 场景卡 → project.json
        ↓ 模式卡检索（167 张 / F·M 标签）        ↓
     单元卡（时间·事实·状态）               主控 ⇄ 角色×N（串行，各自独立上下文）
        ↓                                      ↓ 已采用事件
     场景卡（目标·事件链·知情差）            主写（连续正文）
        ↓                                      ↓
     [人工审批：唯一门禁]                    复核 → 分段 → 定稿
```

### ① 剧情推演

长线先定三件事（主线概括、3–5 条支线、超凡体系），**不拆章**。再用 `data/cards` 的 167 张通用模式卡把结构落到单元卡与场景卡：

```bash
python3 tools/find_card.py stats                       # 看库分布
python3 tools/find_card.py search --function F3 --limit 5
python3 tools/find_card.py search --function F2 --mechanism M2
python3 tools/find_card.py show P-001                  # 回读四拍
```

每张卡给的是可复用的因果结构：`trigger_context`（什么处境才成立）、`obstacle`（必须存在的阻力）、`reversal`（局面怎么翻）、`payoff`（读者拿到什么）、`cost_boundary`（**使用边界**，越界即失真）、`anti_patterns`（写成什么样就是失败）、`migration`（能迁到哪些场景）。

**检索结果是候选面，不是适配裁定**——命中前必须回读四拍与反模式。

### ② 多 agent 协作起草

```bash
cd workbench
python3 tools/server_control.py ensure --port 8765     # 拉起工作台
python3 tools/run_project.py --project project.json --step      # 先单步验调度
python3 tools/run_project.py --project project.json --out draft.md
```

浏览器打开 `http://127.0.0.1:8765`，可逐 agent 看实际输入、原始响应、采用链。

## 大纲回填与继续推演

写完一个单元，把「实际写了什么」流回大纲，再据差异推下一单元——这是续写不跑偏的唯一机制：

```bash
python3 tools/outline.py fill --outline outline.json --run <run.json> --unit U1
python3 tools/outline.py diff --outline outline.json
python3 tools/outline.py next --outline outline.json --units 2
```

```
outline.json ──推进演──> 单元卡 ──拆场景──> project.json
     ↑                                          │
     └── fill（回填） ←── 运行记录 ←── 工作台起草 ←┘
              │
              └── diff 找出 gaps + carried ──> next 推下一单元
```

**回填只记录，不改计划。** 计划层与回填层分开存，`fill` 不触碰 `units`（有测试钉住）。于是「当初打算写什么」和「实际写出什么」始终可比——`diff` 用 `✓ done` / `≠ drift` / `· missing` 标出每个单元的状态。

偏差不是错误，是下一次推演的输入。最有价值的一条是 `open_threads`：**没落位的给定句就是没兑现的扣留**，`next` 会自动 `carried` 到下一个单元，逼你处理而不是假装忘了。

`drift` 还能抓出：角色轮明显少于场景数推算（戏没榨干）、有正文但未复核（回流前须补复核）、复核退回。

`next` 产出的只是空壳草案（goal / conflict / stake / carried），必须由你填。填的时候先读 gaps、carried 必须有着落、缺的设定进 `open_questions`。

## 公开回放与交付证据

`site/data/demos/` 随仓库保留 6 份脱敏运行档案，按证据强弱分四类：1 份走完版本化门禁的**已批准**稿（火影试验场 N03-B1，3880 字）；1 份**历史 · 复核通过**（斗罗奶龙 B1）；3 份**历史 · 复核退回**（一碗凉粉首跑 1830 字，以及斗罗奶龙 B1 v2、B2–B4 连写）；1 份原样保留的**失败记录** `9244fb15`——69 项任务、34 个角色轮、95 条事件，最后一项调度任务失败，没有批准稿。历史稿按当时原样展示并标明「当时的复核结果不等于当前批准」，后补的文字不作为运行产物。

线上地址 <https://yubi233.github.io/mul-agent-novel/>；Pages 由 `main` 分支 `site/**` 变更触发部署，根目录 `index.html` 跳到 `/site/`。

- 自动播放每 **5 秒**前进一步，也可单步或点击时间轴。已批准的档案优先，失败记录排最后；同组内按运行时间从新到旧排列。
- 已批准稿带主写、同版复核、分段（如有）与最终哈希；历史稿保留当时的通过或退回标签，不冒充批准稿。正文颜色连接到实际任务：角色原话、主控裁定和主写组织各自区分；歧义保持中性。历史匹配与给定句证据都不等于文学作者证明。
- 点击任一任务可读完整系统指令、消息正文、模型原始响应、结构化结果、采用事件、用量与错误／重试记录。运行详情另有项目、原始事件和复核记录。输入中的私卡、内心候选或中间稿是运行留档，不代表被采用或批准。这里只还原工作台实际留存的数据，不补造 HTTP 请求头或传输封包。
- 公开数据兼容旧版字段（含 `systems.json` 与 `input.system_ref`），再加完整消息和批准链。扩展记录只用于这六份明确选中的样本；凭据在导出时移除，其余不按字段类别删减。

已有回放直接使用随仓库发布的 `site/data/demos/`。要重新导出，先准备与发布清单中哈希对应的原始运行记录，再从仓库根目录生成到预览目录：

```bash
python3 tools/export_demos.py --runs /path/to/original-runs \
  --runs /path/to/older-archives --out /path/to/replay-preview
```

`--runs` 可重复传入，`--out` 必须与输入目录分开。脚本按完整 ID 和原件哈希取样；缺件或哈希不符会在写出前停止，不把以前的公开包当原始运行。可用 `--credential-list` 指定逐行存放已知凭据值的私有文件，切勿提交该文件。导出不部署；发布前先核对预览和凭据检查结果。

## 目录

```
skills/multi-agent-novel/
  SKILL.md                         # 工作流总纲（可作为 agent skill 直接加载）
  references/character-card-template.md   # 角色卡模板：七字段 + 投放纪律
  references/unit-card-template.md        # 单元卡 / 场景卡模板
data/cards/
  cards.json                       # 167 张通用模式卡
  index.json                       # F1–F6 / M1–M9 检索索引
tools/
  outline.py                       # 大纲：建立／回填／继续推演
  find_card.py                     # 模式卡检索
  sanitize_cards.py                # 内部卡库 → 通用卡库的脱敏转换器
  export_demos.py                  # 运行记录 → 静态回放数据
workbench/                         # 串行创作工作台（Python 标准库，零依赖）
site/                              # GitHub Pages 回放页
```

## 接入自己的模型

**模型和网关必须自己指定，没有通用默认值。** 这两项取决于你用哪家服务，程序不替你猜：缺 `STORY_ENDPOINT` 或 `STORY_MODEL` 时，创建真实运行会直接报错并说明缺什么，不会对着一个不存在的本地端口发请求。

工作台按 **Anthropic Messages**（`POST {STORY_ENDPOINT}/v1/messages`）或 **OpenAI Chat Completions**（`STORY_PROTOCOL=openai`）发请求，任何兼容该协议的端点都能接。

```bash
export STORY_ENDPOINT=https://your-gateway.example.com   # 你自己的网关，必填
export STORY_MODEL=your-model-name                       # 网关里实际存在的模型名，必填
export STORY_PROTOCOL=openai                             # 或 anthropic（默认）
export STORY_API_KEY=...                                 # 远端通常必填
export STORY_ALLOW_REMOTE=1                              # 仅在连非 loopback 端点时需要
cd workbench && python3 tools/server_control.py ensure --port 8765
```

启动日志会回读「模型 · 端点 · 凭据已配置」，`GET /api/config` 的 `model_configured` / `config_error` 也能确认。只跑演示或 dry 演练时不需要这些配置。

一个运行内**所有岗位共用一个模型**；只有输出预算可按岗位覆盖（`STORY_TOKENS_WRITER` 等）。完整变量表与常见故障见 [`workbench/README.md`](workbench/README.md)。

## 测试

```bash
(cd workbench && python3 -m unittest discover -s tests)  # 工作台
python3 -m unittest discover -s tests                     # 大纲回填、公开回放导出
```

工作台覆盖：项目校验、事实权限、输入装配隔离、预检、行为分工、设定交代岗、分段岗、内心落位、文风层、两种协议、来源归因、服务端。
大纲覆盖：回填不改计划、给定句落位核验、偏差检出、扣留项继承、序号连续性、CLI 全链路。

## 如实边界

- **尚无经有效 A/B 证明的质量提升。** 公开档案展示运行过程及现有证据，不代表多 agent 一定写得更好。
- 隔离靠工具投放层（干净子会话／独立请求／白名单装配），不能靠「忘掉秘密」的提示词代替权限限制。宿主无法限制继承时，隔离未保证。
- 自然语言里隐含的泄密、新事实、错误标注仍需主控与复核判断，不能承诺模型绝不推断或编造。
- 复核是语义检查，不代替机器门禁与人工验收。
- 归因覆盖率不是质量分：低归因说明主写做了较多组织与过渡，不代表写坏了。

## 许可

代码与文档 [MIT](LICENSE)。演示正文为同人二创，仅作技术展示，非商业用途，相关原作权利归各自作者与权利方所有。
