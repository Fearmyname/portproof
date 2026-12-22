# 在 AI 助手里用

装好以后，对助手说一句话就行：

> 把 D:\项目\旧板子 里的板子转到嘉立创EDA

助手会自己找到 PcbDoc 和旁边的原厂 Gerber，转换，在嘉立创EDA 里核对，把结论讲给你听，再打开工程。

## 安装

电脑上要有嘉立创EDA 专业版 4.1.70 及以上。然后分两步。这两步也可以交给助手做：把这一页的链接发给它，说“照这个装好”。

**第一步，装程序。** 用 [uv](https://docs.astral.sh/uv/) 最省事，它会自己准备 Python：

```bash
uv tool install git+https://github.com/Fearmyname/portproof
```

没有 uv、但有 Python 3.11 及以上的，用 `python -m pip install git+https://github.com/Fearmyname/portproof`。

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

下表按各家官方文档核对过（2026-12-22）。没有列出的助手，把 `portproof mcp --config` 打印的 JSON 粘贴到它的 MCP 设置里，格式是通用的。

| 助手 | MCP 配置 | Skill 目录 |
|---|---|---|
| Claude Code | `claude mcp add --scope user …` | `~/.claude/skills/` |
| Claude Desktop | macOS：`~/Library/Application Support/Claude/claude_desktop_config.json`<br>Windows：`%APPDATA%\Claude\claude_desktop_config.json` | — |
| Codex | `codex mcp add …`，写在 `~/.codex/config.toml` | `~/.agents/skills/` |
| Qwen Code | `qwen mcp add …`，写在 `~/.qwen/settings.json` | `~/.agents/skills/` 或 `~/.qwen/skills/` |
| Kimi | `kimi mcp add …`，写在 `~/.kimi/mcp.json` | — |
| CodeBuddy | `codebuddy mcp add …`，写在 `~/.codebuddy/.mcp.json` | — |
| Antigravity | `~/.gemini/config/mcp_config.json` | — |

## 五个工具

与同名的命令做同样的事，看到的结论也一样。

| 工具 | 做什么 | 参数 |
|---|---|---|
| `migrate` | 一次做完：转换、核对、出证书、打开工程 | `source`，可选 `fab`、`out`、`open` |
| `verify` | 核对已有的工程，重新出证书；别的工具转换的工程也行 | `project`，可选 `source`、`fab` |
| `report` | 读一份证书；工程在出证书以后被改动过会提醒 | `certificate` |
| `convert` | 只转换，不核对，不需要客户端 | `source`，可选 `out` |
| `inspect` | 看看这块板：层数、尺寸、器件、网络等；给文件夹时列出里面的板子 | `source` |

`source` 可以是 .PcbDoc、.PrjPcb 或文件夹。`fab` 是原厂 Gerber 和钻孔文件的位置，不给时自动在板子附近找。

返回的内容有两份：给人和模型看的文字，以及同样内容的结构化数据（带 `outputSchema`）。

## 你可能关心的

**会不会改动我的文件？** 不改源文件。结果写在板子旁边的新文件夹里，核对完才放进去，中途停掉不会留下半成品。结果被你改动过，或者正在客户端里开着，再次转换会另存一份。

**我正开着嘉立创EDA 怎么办？** 照常用。它在自己的隐藏窗口里干活，只关自己打开的窗口。

**板子会不会传出去？** PortProof 只在你的电脑上运行，不联网。但是助手会把工具返回的文字发给它背后的模型，里面有文件名、位号、网络名、尺寸和差异的坐标，没有整板设计。不能接受的，用命令行，不要用助手。

**板子里写的字会不会骗过助手？** 丝印和器件描述这类自由文字不放进返回结果，只说有几处不同；位号、网络名去掉控制字符并限制长度，并告诉模型它们只是数据。

**板子很大，助手说超时？** 不少助手的工具超时是 60 秒。`migrate` 和 `verify` 最多等 45 秒，没做完就先答复“还在进行”，助手用同样的参数再调用一次，接着等同一个任务。助手的超时更短时，把服务的启动参数改成 `mcp --wait 20`。

**助手中途退出呢？** 服务马上停下，另一个小进程负责关掉它打开的隐藏窗口、删掉临时文件。

## 试用记录

2026-12-22，macOS，嘉立创EDA 4.1.128。让没接触过本项目的 Claude Haiku（Claude Code 的子代理）来做，只给它 Skill 文件和用户说的话，不告诉它该怎么做：

| 用户说的 | 板子 | 它怎么做的 |
|---|---|---|
| 我有个老板子是 AD 画的，在某文件夹里，帮我转到嘉立创EDA。转完先别打开窗口 | C1，旁边有原厂 Gerber | 51 秒做完。结论“通过”，说明参照的是原厂制造文件，列出没有迁移的 4 类对象 |
| 把某文件夹里那块 AD 的板子转成立创EDA 的工程 | 文件夹里其实有两块 | 没有乱猜，列出两块板请用户选 |
| 不用打开窗口。转完是不是就可以直接拿去打板了 | C4，没有 Gerber | 回答还不能：有 22 处开窗没有核对过，也没有独立的对照，请用户提供 Gerber |
| 我刚才动了一下这个工程，存盘了，现在还一样吗，哪里不一样 | 同上，挪动了晶振 Y1 | 查出 Y1 偏了 2.54 mm，并造成两处短路，建议先不要制板 |

MCP 工具用官方 SDK 的客户端，在真的嘉立创EDA 上对 C1 跑通了 `convert` → `verify` → `report`，共 19 秒。还没有在其他厂商的助手里试过，也没有在 Windows 上试过。

## 协议

服务用标准库实现，走标准输入输出。支持 MCP 2026-07-28（每个请求自带版本，没有握手），以及需要握手的 2025-11-25、2025-06-18、2025-03-26 和 2024-11-05。CI 用官方 Python SDK 的 1.x 和 2.x 客户端在 Windows、macOS、Linux 上各核对一遍。

要接着改板，可以把嘉立创EDA 自带的 MCP 服务（`lceda-pro --mcp stdio`）也接上：PortProof 负责转换和核对，它负责编辑。
