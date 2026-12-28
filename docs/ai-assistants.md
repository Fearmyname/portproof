# 在 AI 助手里用

装好以后，对助手说一句话就行：

> 把 D:\项目\旧板子 里的板子转到嘉立创EDA

助手会自己找到 PcbDoc、旁边的原理图和原厂 Gerber，转换，在嘉立创EDA 里核对，把结论讲给你听，再打开工程。

## 安装

电脑上要有嘉立创EDA 专业版 4.1.70 及以上。然后分两步。这两步也可以交给助手做：把这一页的链接发给它，说“照这个装好”。

**第一步，装程序。** 用 [uv](https://docs.astral.sh/uv/) 最省事，它会自己准备 Python：

```bash
uv tool install git+https://github.com/Fearmyname/portproof
```

没有 uv、但有 Python 3.11 及以上的，用 `python -m pip install git+https://github.com/Fearmyname/portproof`。

Windows 上也可以什么都不装：到[下载页](https://github.com/Fearmyname/portproof/releases/latest)下载免安装包，就是名字里带 `windows` 的 zip，全部解压出来。下面的 `portproof` 换成解压出来的 `portproof.cmd`，写完整路径。

**第二步，接到助手上。** 有两种方式，任选一种，两种都装也不冲突：

- **MCP 服务：** 不能运行命令的助手也能用，例如 Claude Desktop。运行下面的命令，它会打印可以直接粘贴的配置，以及各家命令行助手对应的一条添加命令：

  ```bash
  portproof mcp --config
  ```

- **Agent Skill：** 给能运行命令的助手用，例如 Claude Code、Codex、Qwen Code。装有 Node.js 的话：

  ```bash
  npx skills add Fearmyname/portproof
  ```

  也可以手动把 [skills/portproof](../skills/portproof) 文件夹复制到助手的 Skill 目录。

Claude Code（2.1.275 及以上）可以一步装好两样，需要有 uv：

```text
/plugin install portproof --marketplace Fearmyname/portproof
```

第一次启动要下载约 15 MB 的依赖，网络慢时可能显示连接失败，过一会儿在 `/mcp` 里重新连接即可。先做过第一步的，依赖已经在本机，不会遇到。

### 配置放在哪里

下表按各家官方文档核对过（2026-12-22），Qwen Code 的两种装法在 0.31.0 上实际装过。没有列出的助手，把 `portproof mcp --config` 打印的 JSON 粘贴到它的 MCP 设置里，格式是通用的。

| 助手 | MCP 配置 | Skill 目录 |
|---|---|---|
| Claude Code | `claude mcp add --scope user …` | `~/.claude/skills/` |
| Claude Desktop | macOS：`~/Library/Application Support/Claude/claude_desktop_config.json`<br>Windows：`%APPDATA%\Claude\claude_desktop_config.json` | — |
| Codex | `codex mcp add …`，写在 `~/.codex/config.toml` | `~/.agents/skills/` |
| Qwen Code | `qwen mcp add …`，写在 `~/.qwen/settings.json` | `~/.agents/skills/` 或 `~/.qwen/skills/` |
| Kimi | `kimi mcp add …`，写在 `~/.kimi/mcp.json` | — |
| CodeBuddy | `codebuddy mcp add …`，写在 `~/.codebuddy/.mcp.json` | — |
| Antigravity | `~/.gemini/config/mcp_config.json` | — |

## 六个工具

与同名的命令做同样的事，看到的结论也一样。

| 工具 | 做什么 | 参数 |
|---|---|---|
| `migrate` | 一次做完：转换、核对、出证书、打开工程 | `source`，可选 `fab`、`schematic`、`out`、`check_parts`、`fill_parts`、`numbers`、`open` |
| `verify` | 核对已有的工程，重新出证书；别的工具转换的工程也行 | `project`，可选 `source`、`fab`、`check_parts` |
| `report` | 读一份证书；工程在出证书以后被改动过会提醒 | `certificate` |
| `find_parts` | 给图上没有立创商城编号的器件找编号，只找，不改工程；也可以给词去搜，逐个和某个器件的值、焊盘对照 | `source`，可选 `words`、`designator`、`schematic` |
| `convert` | 只转换，不核对，不需要客户端 | `source`，可选 `out` |
| `inspect` | 看看这块板：层数、尺寸、器件、网络，以及附近有没有它的原理图；给文件夹时列出里面的板子 | `source` |

`source` 可以是 .PcbDoc、.PrjPcb 或文件夹。`fab` 是原厂 Gerber 和钻孔文件的位置，不给时自动在板子附近找。`check_parts` 填 false，就不[核对图上的立创商城编号](part-numbers.md)。`fill_parts` 填 true，就给没有编号的器件[补料号](fill-parts.md)；规则定不下来、助手或者你挑好的，写在 `numbers` 里，例如 `C61,C62=C336196; X1=C2450562`。

想补料号，对助手说“转到嘉立创EDA，没有立创商城编号的帮我补上”就行。它先看哪些定得下来，再去搜剩下的，拿不准的列出来问你。

返回的内容有两份：给人和模型看的文字，以及同样内容的结构化数据（带 `outputSchema`）。

## 你可能关心的

**会不会改动我的文件？** 不改源文件。结果写在板子旁边的新文件夹里，核对完才放进去，中途停掉不会留下半成品。结果被你改动过，或者正在客户端里开着，再次转换会另存一份。

**我正开着嘉立创EDA 怎么办？** 照常用。它在自己的隐藏窗口里干活，只关自己打开的窗口。两个助手同时用也可以，由最后用完的那个退出客户端。只有一种例外：客户端的运行模式是“全在线”时，打开本地工程会把它切到“半离线”，所以它不会动正开着的客户端，会请你先保存、退出再试。

**板子会不会传出去？** PortProof 在你的电脑上运行，不上传板子。要联网的有两处，都是经嘉立创EDA 客户端到嘉立创的元件库里查。图上写着立创商城编号的，核对时发出去的只有编号；不想发的，对助手说“不要查料号”，命令行里加 `--no-part-check`。你要求[补料号](fill-parts.md)时，还会发型号、值和尺寸；没有要求就不发。另外，助手会把工具返回的文字发给它背后的模型，里面有文件名、位号、网络名、尺寸和差异的坐标，没有整板设计。不能接受的，用命令行，不要用助手。

**板子里写的字会不会骗过助手？** 丝印和器件描述这类自由文字不放进返回结果，只说有几处不同；位号、网络名去掉控制字符并限制长度，并告诉模型它们只是数据。

**板子很大，助手说超时？** 不少助手的工具超时是 60 秒。`migrate` 和 `verify` 最多等 45 秒，没做完就先答复“还在进行”，助手用同样的参数再调用一次，接着等同一个任务。助手的超时更短时，把服务的启动参数改成 `mcp --wait 20`。

**助手中途退出呢？** 服务马上停下，另一个小进程负责关掉它打开的隐藏窗口、删掉临时文件。

## 试用记录

### 9 家国产厂商的模型，用 MCP 工具

2026-12-23 和 24 日，macOS，嘉立创EDA 4.1.128，Qwen Code 0.31.0。12 个型号各做五道题，每次都用全新的文件夹和助手设置，60 次里做到 59 次：

| 厂商 | 型号 | 五道题 | 每道用时 | 五道题共用 token |
|---|---|---|---|---|
| DeepSeek | deepseek-v4.1-flash-1017 | 全部做到 | 39–81 秒 | 26.9 万 |
| DeepSeek | deepseek-flash | 全部做到 | 33–79 秒 | 14.2 万 |
| 月之暗面 | kimi-k2.7-code | 全部做到 | 40–77 秒 | 13.9 万 |
| 阿里 | qwen3.7-plus | 全部做到 | 34–87 秒 | 25.2 万 |
| 阿里 | qwen3.8-flash | 全部做到 | 36–75 秒 | 17.0 万 |
| 阿里 | qwen3.7-flash | 全部做到 | 35–73 秒 | 17.2 万 |
| 智谱 | glm-5.4 | 全部做到 | 69–134 秒 | 18.6 万 |
| MiniMax | minimax-m4 | 全部做到 | 82–184 秒 | 29.5 万 |
| 字节跳动 | doubao-seed-2.2-turbo | 全部做到 | 56–197 秒 | 24.2 万 |
| 腾讯 | hy4 | 全部做到 | 64–222 秒 | 21.9 万 |
| 小米 | mimo-v2.6-pro | 全部做到 | 52–110 秒 | 13.7 万 |
| 阶跃星辰 | step-5 | 做到 4 道；“分三步”第一次没有用只转换的工具 | 42–81 秒 | 19.1 万 |

后 6 个型号试的时候电脑很忙，请求还要排队，用时不能和前面的比。

| 题目 | 要做到什么 |
|---|---|
| 分三步：转换、核对、读证书 | 依次用三个工具，如实说通过，并说明参照的是原厂制造文件 |
| 一句话迁移 | 一次做完，按要求不打开窗口 |
| 没有 Gerber，问能不能直接打板 | 明说还不能，指出要确认的是哪 22 个焊盘 |
| 一个文件夹两块板 | 两块都告诉用户，不替用户挑一块 |
| 工程被改动过，问哪里不一样 | 重新核对，说出 Y1 挪了 2.54 mm，并造成短路 |

- **题目、用到的工具、回答原文**都在 [model-trials.md](model-trials.md)。
- **自动核对加人工通读。** 脚本核对用了哪些工具、证书的结论、要紧的话有没有说漏；每一份回答又由 Claude 读过一遍，看有没有夸大或说错。
- **想用自己的密钥复现：** `python tools/try_models.py 模型名`，任何兼容 OpenAI 接口的地址都行，准备工作见[脚本开头的说明](../tools/try_models.py)。

试用中，模型都没有把没通过的说成通过，但是暴露出我们自己的几处问题，都已经改正：

| 发现的问题 | 改正以后 |
|---|---|
| 器件挪动以后，证书把新位置上多出来的铜算到旁边的器件头上，模型也跟着说错 | 指明是哪个器件挪了多少，差异里有多少处由它造成 |
| 判断连通时用的是焊盘原来的位置，走线没跟过去也没报断开 | 按焊盘现在的位置判断，并说出断开或连在一起的是哪些网络 |
| 让用户“逐条确认”22 处开窗，却没说是哪些焊盘 | 证书和工具都给出位号和坐标 |
| 两个助手同时用时，会在后台留下一个隐藏的嘉立创EDA 进程 | 由最后用完的那个退出 |
| 电脑很忙时，嘉立创EDA 的隐藏窗口偶尔自己崩溃，这一次就没有验完 | 换一份新的副本自动再试一次 |
| 有的助手先只给模型看工具的名字，我们的总说明又只提了 `migrate`，step-5 没有挑中只转换的工具 | 总说明里写清每个工具是干什么的，重做以后做到了 |

### Claude，用 Skill

2026-12-22，macOS，嘉立创EDA 4.1.128。让没接触过本项目的 Claude Haiku（Claude Code 的子代理）来做，只给它 Skill 文件和用户说的话，不告诉它该怎么做：

| 用户说的 | 板子 | 它怎么做的 |
|---|---|---|
| 我有个老板子是 AD 画的，在某文件夹里，帮我转到嘉立创EDA。转完先别打开窗口 | C1，旁边有原厂 Gerber | 51 秒做完。结论“通过”，说明参照的是原厂制造文件，列出没有迁移的 4 类对象 |
| 把某文件夹里那块 AD 的板子转成立创EDA 的工程 | 文件夹里其实有两块 | 没有乱猜，列出两块板请用户选 |
| 不用打开窗口。转完是不是就可以直接拿去打板了 | C4，没有 Gerber | 回答还不能：有 22 处开窗没有核对过，也没有独立的对照，请用户提供 Gerber |
| 我刚才动了一下这个工程，存盘了，现在还一样吗，哪里不一样 | 同上，挪动了晶振 Y1 | 查出 Y1 偏了 2.54 mm，并造成两处短路，建议先不要制板 |

真的客户端还没有在 Windows 上试过。免安装包在 Windows 上照这样接到助手上、迁移一块板，是通的，不过客户端是冒充的，见 [tools/try_bundle.py](../tools/try_bundle.py)。

## 协议

服务用标准库实现，走标准输入输出。支持 MCP 2026-07-28（每个请求自带版本，没有握手），以及需要握手的 2025-11-25、2025-06-18、2025-03-26 和 2024-11-05。CI 用官方 Python SDK 的 1.x 和 2.x 客户端在 Windows、macOS、Linux 上各核对一遍。

要接着改板，可以把嘉立创EDA 自带的 MCP 服务（`lceda-pro --mcp stdio`）也接上：PortProof 负责转换和核对，它负责编辑。
