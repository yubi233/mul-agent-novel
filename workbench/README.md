# 串行创作室

一套独立的 HTML5 小说多 agent 工作台。主控根据实际回应决定下一位，角色只拿到本人获准上下文。作者可以查看每次真实请求、原始输出、采用结果与最终正文。

## 启动

```bash
python3 tools/server_control.py ensure --port 8765   # 没开就拉起，已开就复用
```

浏览器打开 `http://127.0.0.1:8765`。也可直接 `python3 server.py --port 8765` 前台运行；后台运行时日志在 `data/server.log`，停用 `python3 tools/server_control.py stop --port 8765`。无需安装前后端依赖；Python 3 标准库提供服务，前端为原生 HTML5 / CSS / JavaScript。前端为原生 HTML5 / CSS / JavaScript，无构建步骤。

## 三种模式

- **演示模式**：使用预录的“叫破姓名”示例，逐步演示主控 → 角色 → 主控 → 下一角色 → 主写 → 复核。明确标为 demo-scripted，不发送模型请求、不用于证明文学质量。为了保持示例内容一致，演示模式使用原始示例项目，仅允许修改运行标题。
- **Dry 故障演练**：固定的合成项目，通过正式 Anthropic／OpenAI 响应解码模拟故障；不用模型凭据、不访问网关、不计费。
- **真实模式**：各岗位独立请求模型网关。主控运行时决定下一个角色，不使用演示的固定回应。每个角色请求都由后端重新装配，不带工具、不继承主控会话。

## 接入自己的模型

**必须自己指定模型和网关，没有可用的默认值。** 这两项因人和部署而异，程序不替你猜：没配 `STORY_ENDPOINT` 或 `STORY_MODEL` 时，创建真实运行会直接报错并说明缺什么，不会发出一笔注定失败的请求。

工作台默认使用 **Anthropic Messages**；设 `STORY_PROTOCOL=openai` 后使用 **OpenAI Chat Completions**。两种协议都可通过相应兼容的网关。

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `STORY_ENDPOINT` | **必填** | 网关根地址，会拼协议对应的路由 |
| `STORY_MODEL` | **必填** | 传给网关的模型名 |
| `STORY_PROTOCOL` | `anthropic` | `anthropic` → `/v1/messages`；`openai` → `/v1/chat/completions` |
| `STORY_API_KEY` | 空 | 密钥；本地网关不校验时可留空 |
| `STORY_API_KEY_ENV` | `STORY_API_KEY` | 改从哪个环境变量读密钥 |
| `STORY_CREDENTIALS` | `~/.story-orchestrator/credentials.yaml` | 可选凭据文件（`KEY: VALUE` 一行） |
| `STORY_TIMEOUT` | `600` | 单次调用秒数上限，有效区间 30–3600 |
| `STORY_ALLOW_REMOTE` | 空 | 设为 `1` 才允许连非 loopback 端点 |
| `STORY_PRICES` | `model_prices.json` | 单价表路径 |
| `STORY_TOKENS_<岗位>` | 见下 | 覆盖某岗位的输出预算（如 `STORY_TOKENS_WRITER`） |
| `STORY_CHANNEL` | 由端点推断 | 计费渠道名，只在价格表里有多渠道时需要 |

最小可用三步：

```bash
export STORY_ENDPOINT=https://your-gateway.example.com   # 你自己的网关
export STORY_MODEL=your-model-name                       # 网关里实际存在的模型名
export STORY_API_KEY=...                                 # 远端通常必填
export STORY_ALLOW_REMOTE=1                              # 只有连非 loopback 才需要
python3 server.py --port 8765
```

启动日志会回读 `模型：… · 端点：… · 凭据已配置：…`；`GET /api/config` 另外返回 `model_configured`、`live_available` 和 `config_error`，凭此确认配置是否生效。

只跑演示或 dry 演练时不需要任何模型配置。

模型名写错、端点可达但没有该模型，都会以 `模型网关 HTTP 404` 之类的错误停在第一个任务上（属于可重试的传输类失败，会自动换尝试）。

**一个运行内所有岗位共用同一个模型。** 主控、角色、主写、复核、分段、认知复查、检查点复核都属于同一 `STORY_MODEL`；目前没有按岗位分模型的能力，只有输出预算可以按岗位覆盖。

密钥不写入前端、运行记录或导出。**默认只允许 loopback 端点**；要连远程服务必须显式设 `STORY_ALLOW_REMOTE=1`，请自己确认该端点的信任级别。

`STORY_TIMEOUT` 是单次模型调用的秒数上限，默认 600，有效区间 30–3600，非数字或越界时回落到 600。本机网关慢时（实测主控一次可耗 140 秒以上），角色调用容易触顶并报「连接失败或超时」，此时应抬高该值，或先压缩项目与开场长度。同一子任务失败后会自动换一次尝试（默认 2 次，`auto_retries` 可调，0 关闭）。

## 费用计算

每次调用的 tokens 用量已随任务留痕（`usage.input_tokens / output_tokens` 与实际返回的模型名），费用按可编辑的价格表 `model_prices.json` 事后换算，**不是网关账单**。

- 价格按「渠道 × 模型」单独计价：**相同模型在不同渠道必须各写一条，不互相借用单价**。渠道由 `channels` 端点映射决定；`STORY_CHANNEL` 环境变量可显式指定；未登记的端点直接用端点串作渠道名。运行记录自创建起留存端点，历史运行按各自端点归渠道。
- `input` / `output` 为每百万 tokens 的费用，`fixed_per_call` 为每次调用固定费，`currency` 留 null 时用 `default_currency`（默认 USD）。条目里 `channel` 或 `model` 写 `"*"` 可作该渠道/该模型的兜底，无 `(*, *)` 全兜底。
- 单价留 null 的模型只计 tokens，界面明确标「无单价」，不计入合计；文件缺失或 JSON 损坏时全部按无单价处理，不阻塞运行。
- 每次运行填完单价后，历史运行的费用也会随之按新单价重算（费用是读取时换算的派生值，运行快照本身不改写）。
- 展示位置：运行汇总行、侧栏运行列表、任务详情「费用」格、`export.md` 的「## 费用」段，`tools/run_project.py` 结束时也会打印。失败或未完成的调用没有用量记录，不计入合计但单独标注（远端仍可能已计费）。
- 可用 `STORY_PRICES` 指向其他价格表文件。价格表只含单价，不含任何凭据。

## 页面操作

1. 新建运行，选择演示、离线故障演练或真实模式。
2. 检查/编辑项目 JSON：场景目标、作者边界、角色私卡、事实与允许披露范围、已经发生的开场事件。
3. **单步**执行一个任务；**连续运行**自动串行推进。全应用同一时间只允许一个执行中的模型请求。
4. **暂停**在当前请求返回后停止，不启动下一任务。**取消**不会撤回已经发出的网关请求；迟到输出保留记录但不采用。
5. 点击 agent 或时间线任务，查看实际输入、原始输出与采用决定。作者界面可以看到私有记录，这些内容不会因此进入角色请求。
6. 成文后查看本版复核结论。获准后可下载终稿（`final.md`）；JSON／Markdown 审计导出另列，可能含未通过的文字与私有材料，不可公开。`rejected` 表示返修用尽但未通过。

### 正文来源标注

正文按 agent 标色，每个 agent 一种颜色，侧栏执行节点与时间线任务使用同一颜色。悬停（触屏轻点）文字弹出气泡，显示：该 agent 第几次输出、全局任务编号、角色互动轮次、正文原句、角色真实说出口的原话、采用任务与统稿任务；可继续展开该角色本轮实际输入与完整原始响应，或跳转到任务检视。

- **实线下划**：逐字对应已采用事件。对白必须等于角色 `output.speech`，动作措辞必须等于角色 `attempt`；被主控改写的动作结果标为主控。
- **虚线下划**：主写组织，未逐字对应角色原文。仅当主写完整响应与全文完全一致时才这样标注，不推断它改写了谁。
- **作者开场 / 来源待核**：作者提供的初始事件，以及同一句文字出现在多处、无法唯一归因的片段。后者会列出候选记录但不自动挑选。

标色只是阅读层，不修改正文、事件或模型输入。右上开关可关闭颜色，关闭后正文恢复纯文本。映射逻辑在 `public/provenance.js`，只读取已采用事件与已完成任务，不搜索私有内心、待裁候选或未来任务。


### 检查点、重试和终稿

- 回合触顶或互动岗出错时，进入**成文前检查点复核**：可据已有材料成文、要求补一个明确的剧情节拍、或保留检查点等待恢复。自动追加最多三次、累计最多 20 轮（手工追加与自动共用累计上限）；没有新增剧情证据不继续自动加轮。成文前复核不等于正文通过。
- **子任务自动重试**：某个岗位调用失败时，引擎用相同输入、新尝试号自动重来，默认最多 2 次；旧尝试标为 `superseded` 留档。重试用尽才停下来等人工。几十个任务的串行流程里单次抖动是常态，不该作废整轮。
- 用尽后可用「仅重试失败任务」继续恢复；保存的事件、角色记忆不回滚，失败输入和尝试号可审计。服务重启不会自动重发；超时或断线仍可能产生上游费用。
- 新稿需重新复核。终稿由写作任务、正文摘要、当前复核和可选分段任务共同证明；分段只动换行，一个字都不改。长台词可以直接在句末断成几个小段（引号跨段是中文小说的常规排法），段长上限对叙述与对白一体适用。旧版运行仍可查看，但无版本证据不能当终稿或正式回填。

### 认知复查（每 15 轮）

内心（`private_thought` → `thought` 事件）最容易变成「换个说法复述刚说过的话」。这类问题程序判不准，所以交给独立岗位：

- 每 15 个角色轮、主控裁定完下一拍开始前，自动插一次**认知复查**；不占角色预算。
- 它读已采用事件、获准事实和台词，逐条判 `redundant`（复述）/ `informational`（用内心交代剧情信息）/ `misplaced`（不是转折却写内心），给 `drop|keep|resolve`。
- 判 `drop` 的内心在成文前就被移除，正文与后续角色都看不到；`resolve` 表示这条信息应由一拍对白或动作承担。
- 项目可用 `cognition_every: 0` 关闭；`thought_share` 控制内心密度上限（默认约每 3 轮 1 条）。

### Dry 演练

```bash
python3 tools/dry_run.py --list
python3 tools/dry_run.py --scenario rehearsal --protocol openai --retry
python3 tools/dry_run.py --all
# 只开放演示/dry；让工作台也不读模型凭据
python3 server.py --port 8765 --offline-only
```

`--all` 在临时目录中跑整个场景矩阵。单场景默认遇到故障后停止；`--retry` 显式授权重试一次。使用 `--run-dir PATH` 保留记录，再用 `--resume RUN_ID --retry` 恢复。工作台也能在「新建运行」中选择场景和协议，运行后按按钮重试。排练验证协议和工作流行为，不验证真实模型的剧情质量；dry 不能进入正式大纲。

## 新工作流

```text
作者项目与起始事件
       ↓
主控检查当前状态，选择受影响角色
       ↓
后端按权限装配该角色请求
       ↓
角色独立回应（原始候选）
       ↓
主控采用/拒绝，裁定行动结果
       ↓
后端验证原话、事实权限与事件接收者
       ↓
实际采用的可见事件 → 下一角色
       ↓ 互动自然完成
主写连续成文 → 独立复核 → 作者查看/导出
```

主控不能直接改写角色台词或行为。`speech` 与 `action` 事件都必须与角色原产物逐字匹配（`behavior_author=controller` 的旧模式除外）；若候选有问题，拒绝后按中性 `intent` 和角色可读焦点重新调度。角色私下心理只有本人持续上下文可见；主控与独立复核为了审计可以读取。主写仅接收读者允许的事实与采用事件，不接收角色全部私卡；角色行为由角色本人写，主写只写过渡与环境。

### 文风层（style_rules）

文风由复核岗兼管，分工是**程序数、模型判**。默认空表＝关闭。

```json
"style_rules": {
  "molds": [{"id": "W-01", "label": "解释冗余", "pattern": "要知道，", "per_1000": 0.5}],
  "tics": [{"word": "这笔账", "label": "账本隐喻"}],
  "scene_allow": ["凉粉", "过秤", "对账差事"]
}
```

| 字段 | 作用 |
|---|---|
| `molds[].pattern` | 正则，程序只数命中 |
| `molds[].per_1000` | 每千字配额；超了进 `over`，**只提示不阻断** |
| `tics[].word` | 固定词面，命中即列出 |
| `scene_allow` | 本单元自带词面：**同一句内**出现即豁免该句命中 |

`scene_allow` 按句生效，不做全文距离匹配——否则一个高频自带词会把全篇同模命中一起扣掉。

复核算完把机械佐证（`style_report`）放进它输入，要求逐处判 `keep`/`revise` 写进 `style_notes`。**`style_notes` 不进 `issues`、不影响 verdict、不占返修轮**——文风建议不该把一句台词逼成返修。只有严重到正文不能用，才走 `issues` 给 `revise`。

### 内心落位（thought）

角色每轮会产出 `private_thought`。它默认只是本人的内部材料，但可以在判定有塑人／动机／推剧情价值时，被主控额外采用为一条 `thought` 事件，由主写写成「某某心想，……」这样的内心句——这是网文最常见的心理描写入口。

三条硬边界，程序强制：

1. **逐字**：`thought.text` 必须逐字等于该角色本轮 `private_thought`，主控不得改写（与 `speech`/`action` 同等待遇）。
2. **不泄露**：`thought` 事件的 `visible_to` 必须为空。内心不是可感知事件，任何角色（含本人）都不会在后续装配里"听见"它；只有主写能拿到它用于落位。
3. **有许可**：角色必须在项目 `thought_allow` 名单内。

对应字段：

| 字段 | 默认 | 说明 |
|---|---|---|
| `thought_allow` | 全体角色 | 允许被写成内心句的角色 ID 列表；`[]` 表示全体；`thought_enabled: false` 才关闭 |
| `pov` | 无 | 视点人物 ID，可选；给了会在装配里标注，便于主写与复核判断语气 |

主控侧的用量建议写在提示词里而非硬限制：只在情绪转折、价值判断、隐瞒或决断的当口用；全批大致不超过角色轮数的三分之一；内心是**本人相信的事**，可以写成内心，不能写成旁白断言的世界事实。

复核会新增核查：内心是否只来自获准角色、是否逐字、正文是否给了明确归属、是否被写成对白或无归属旁白、是否被扩写成心理论述段。

## 项目 JSON

示例见 `examples/name-reveal.json`，页面也通过“加载示例”获取。

- `actors[].id`：稳定角色 ID。
- `actors[].name`：作者与本人使用的真实姓名。
- `actors[].public_name`：向其他角色显示的可见称呼，避免姓名尚未揭露就从元数据泄漏。
- `profile / private_memory`：只投放给本人的稳定资料。
- `style_rules`：文风层的自登记句式模与指纹词；空表即关闭。
- `thought_allow`：允许被写成内心句的角色 ID；缺省或 `[]` 表示全体，关闭用 `thought_enabled: false`。
- `pov`：视点人物 ID（可选，装配时标注，不强制限制谁能有内心）。
- `facts[].known_by`：开场已知道此事实的角色。
- `facts[].share_with`：允许后续通过明确事件获知的其他角色；不代表他们现在已知。
- `facts[].reader_visible`：主写能否在叙述中使用此事实。
- `initial_events[].visible_to`：实际感知该事件的角色。
- `initial_events[].fact_ids`：该事件明确披露的已登记事实。
- `max_actor_turns`：调用预算，不是文学字数或对白配额。

作者不要把秘密写进通用称呼或不该知道的角色 profile。`opening` 为成文背景；角色实际所见应放在可见事实/初始事件里。所有模型生成内容都是候选，人物的声称不是世界真相。

## 能保证的边界与限制

后端使用白名单构造角色输入：本人卡、本人已获知事实、本人已采用私有记忆、本人能感知的已采用事件。不会把主控理由、作者规则、其他角色私卡、候选总日志直接拼接进角色请求，角色也没有文件读取/搜索工具。

程序能核验已标注事实的披露权限和原话来源，但不能完美判断自然语言中所有隐含秘密、新事实或事实 ID 漏标；语义筛选由主控处理，独立复核再次核对实际请求。模型可能凭预训练知识推断或编造，不能声称绝对知识隔离。示例展示的是投放边界，不是封闭模型已有知识。

这是全新的应用，不替代旧小说的 G2、Gate A/B/C、IR/strict；也不会自动修改原正文或既有工作流状态。工作台获准稿不替代这些外部门禁。

## 目录

```text
server.py                 本机 HTTP 服务与静态路由
engine.py                 主控调度、输入装配、模型接入、事件与采用
model_prices.json         费用单价表（渠道 × 模型，每百万 tokens，单价待填）
examples/name-reveal.json 预录演示所用项目
public/index.html         页面结构
public/styles.css         版面与 agent 配色
public/app.js             页面状态、轮询与控制
public/provenance.js      正文来源映射（纯函数，无依赖）
public/draft-sources.js   标色渲染与来源气泡
tests/                    后端、模型网关、来源映射的离线测试
tools/                    需要手动运行或已启动服务的验收脚本
data/runs/                本机运行快照（不入库）
qa/                       验收截图、记录与归档副本
```

## 存储与测试

运行快照写入 `data/runs/`，包含作者私有设定与完整审计记录，仅供本机作者使用。服务只绑定 `127.0.0.1`，检查 Host/Origin，不向外网暴露。数据目录不通过静态文件服务暴露。

```bash
python3 -m unittest discover -s tests -v     # 后端、网关、dry 场景（含费用计算）
node tests/test_provenance.cjs               # 来源映射测试
node --check public/app.js                   # 前端语法
node --check public/draft-sources.js
```

需要已启动服务的验收脚本：

```bash
node tools/browser_check.cjs       # 演示全流程、导出、桌面/手机布局
node tools/ui_source_check.cjs     # 标色、气泡、键盘与触屏
python3 tools/live_check.py        # 真实网关联调（会产生计费调用）
```

本地长期使用时，在终端保持服务进程运行。暂停服务不删除历史记录。


### 协议：anthropic 与 openai

`STORY_PROTOCOL` 选协议，默认 `anthropic`：

| 值 | 端点 | 鉴权 |
|---|---|---|
| `anthropic`（默认） | `{STORY_ENDPOINT}/v1/messages` | `x-api-key` |
| `openai` | `{STORY_ENDPOINT}/v1/chat/completions` | `Authorization: Bearer` |

openai 模式下 `system` 会作为第一条 `role: system` 消息发出，响应的 `prompt_tokens` / `completion_tokens` 归一成 `input_tokens` / `output_tokens`，费用表不用改。
