# 迁证 PortProof 立项要点

本文摘自立项书，目标验收表、测试工程和开发计划见 [README](../README.md)。

## 项目概况

| 项目 | 内容 |
|---|---|
| 项目名称 | 迁证 PortProof（暂定） |
| 赛道 | 工具生态赛道 |
| 作品形式 | 转换器 + CLI + MCP Server |
| 输入 | Altium Designer 二进制 .PcbDoc；原理图 .SchDoc 为扩展目标 |
| 输出 | 嘉立创EDA 专业版 .eprj3 文件夹工程，以及 HTML/JSON 格式的等价证书 |
| 运行依赖 | Python 3.11；嘉立创EDA 专业版桌面客户端 4.1.70 及以上（内置 lceda-pro CLI） |
| 大模型 | 核心链路不依赖模型。扩展目标中的料号映射，立项时打算接入模型、做多厂商验证；实际用规则做到了，没有接入模型，见[补料号](fill-parts.md) |
| 开源协议 | MIT。格式只参考公开资料，不复制 GPL 代码 |

本方向对应[官方灵感清单](https://oshwhub.com/article/article_lmecuseu)工具赛道第 10 项：异构 EDA 工程双向编译与等价自检。

## 背景与痛点

> **2026-12-24 更正：** 下面说官方导入器只支持 ASCII，依据的是立项时的官方文档。实测客户端 4.1.128 已经能直接读二进制的 PcbDoc，见[和别的做法比一比](comparison.md)。

嘉立创EDA 官方导入器目前只支持 Altium 的 ASCII 格式，二进制工程暂不支持。转换结果官方不担保，要用户自己逐项核对。官方文档（[Import Altium Designer](https://prodocs.easyeda.com/en/import-export/import-altium-designer/)、[Format Converter](https://prodocs.easyeda.com/en/import-export/easyeda-pro-format-converter/)）写明的限制：

- 二进制 .SchDoc / .PcbDoc 暂不支持导入。必须先在 Altium Designer 里另存为 ASCII，批量转换也要在 Altium 里跑官方脚本，所以迁移时手上还得有 Altium。
- 另存 ASCII 时中文可能乱码，导入后乱码字符会变成下划线。
- 总线、Harness、差分对等指示对象不导入；隐藏引脚、多部件位号等会被改写。
- 兼容性以 Altium 17 格式为准，其他版本可能有差异。官方不对转换差异造成的损失负责，要求用户仔细检查。

| 目标用户 | 场景 | 现在的做法 | 用迁证之后 |
|---|---|---|---|
| 从 Altium 迁到嘉立创EDA 的企业和团队 | 批量迁移历史工程，继续改版 | 在 Altium 里逐个另存 ASCII，导入后人工逐层核对 | 直接读二进制，只看证书里的差异清单 |
| 复用开源 Altium 工程的工程师和学生 | 把 GitHub 上的开源板改成自己的版本，在嘉立创下单 | 没有 Altium 就打不开 | 直接转换，结果附证书 |
| 老产品复产 | 手上只有二进制工程和当年的 Gerber，要小改后下单 | 人工比对 Gerber | 自动与原厂 Gerber 逐层比对 |
| AI Agent | 在存量 Altium 工程上做审查、改版 | 只能操作 .eprj3 | 通过 MCP 先迁移再操作 |

## 技术路线

技术路线分两条链。转换链把二进制 PcbDoc 写成 .eprj3；验证链用两条互相独立的真值核对结果，最后出具等价证书。真值 A 核对源文件与客户端实际读到的内容；真值 B 只用 Altium 和嘉立创EDA 各自导出的 Gerber 与钻孔，不经过本工具的解析器。

| 模块 | 做什么 | 依赖 |
|---|---|---|
| 读取器 | 读 CFB 复合文档，解析 Board6、Nets6、Components6、Pads6、Vias6、Tracks6、Arcs6、Fills6、Regions6、Polygons6、Texts6、WideStrings6、Rules6、Classes6、DifferentialPairs6，输出中间表示 IR | 无，只用标准库 |
| 映射器 | 层映射（含负片内电层）、焊盘形状、铺铜（保真与可编辑两种模式）、规则、网络类、差分对、中文文本 | shapely（BSD） |
| 写入器 | 按官方 Workflow B 生成 .eprj3：工程骨架由 API 创建，再写入 FOOTPRINT、DEVICE 文档，以及 NET、COMPONENT、ATTR、PAD_NET、POLY、LINE 等 PCB 记录 | lceda-pro CLI |
| 客户端闭环 | `format validate` 检查结构与引用；`open --headless` 打开工程；`invoke` 回读图元、跑 DRC、导出 Gerber 与钻孔 | 嘉立创EDA 专业版 4.1.70 及以上 |
| 校验器 | 先做源一致性预检。真值 A 比对 IR 与回读图元、焊盘级网表；真值 B 逐层比对原厂与导出的 Gerber 和钻孔，并从铜皮重建连通性 | gerbonara（Apache-2.0）、networkx（BSD） |
| 证书与接口 | HTML + JSON 证书；CLI 命令 convert、verify、report；MCP Server 提供同名工具 | 无额外依赖 |

写入路径依据官方 [CLI for AI 文档](https://prodocs.lceda.cn/storage/texts/api/guide/cli-for-ai.md)第 9 节（Workflow B）。

## 创新点

迁证和现有方案的根本区别在验证方式：是否等价，以 Altium 和嘉立创EDA 各自导出的 Gerber 与钻孔文件为准，结论不依赖本工具自己的解析器。

- **验证器与转换器解耦。** verify 只看两边的制造文件和客户端回读结果，所以也能给官方导入器或 MigraEDA 的转换结果出证书，扩展目标 E3 就是这样对比的。
- **二进制解析不算创新点。** 读二进制 PcbDoc 已有开源实现：KiCad 的 Altium 导入器（GPL-3.0）、altium2kicad（GPL-2.0）、altium_monkey（AGPL-3.0，已能不装 Altium 从 PcbDoc 生成 Gerber）。本项目只参考公开的格式知识，代码自写，以 MIT 发布。
- **赛内无同类作品。** 截至 2026-12-18，GitHub 上带本赛标签的 324 个仓库里没有 Altium 迁移类作品。MigraEDA 创建于 2026-11-07，README 未带本赛标签。

## 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| 封装（FOOTPRINT）文档无法手工生成。官方建议从编辑器导出收集 | 写入器卡住 | 按 `doc format` 逐字段生成，以 `format validate` 为准。备选方案：用 `invoke` 调扩展 API 创建封装，再从磁盘读回 |
| 已有开源项目 MigraEDA 功能相近 | 被判为“简单复制”或“高度相似” | 不复用其代码；写明四点差异：.eprj3、制造文件真值、规则与差分对、中文；E3 用同一套 verify 给其结果出证书 |
| 原厂 Gerber 与 PcbDoc 不是同一版本 | 真值 B 误报差异 | 源一致性预检：先比板框、钻孔、焊盘位置，不一致就停止比对并提示 |
| 二进制格式随 Altium 版本变化 | 个别记录解析失败或字段错位 | 未知记录和字段写进证书，不静默丢弃；用例来自不同团队、不同年份的工程 |
| 铺铜算法不同 | 重建的铺铜与原厂形状不同 | 保真模式写入原始铺铜形状；可编辑模式重建铺铜，只比连通性，面积差单独报告 |
| 嘉立创EDA 客户端更新改了格式 | 生成的工程打不开 | 固定客户端版本，CI 里跑 `format validate`；升级时先跑全部用例 |
| 官方在赛期内支持二进制导入 | 转换器的价值下降 | verify 与转换器解耦，照样能给官方结果出证书 |
| 春节（除夕 2027-02-05） | 截止前一周无法工作 | 2/4 提交，比截止早 8 天；W6 结束（1/28）前完成全部核心目标 |

## 与立项书初稿的出入

W1–W3 实现时调整了以下几处，以本仓库为准：

- 读取器不依赖 olefile，CFB 容器解析改为自己实现，只用标准库，对损坏的文件做越界和成环检查。
- tests/cases.toml 记录的是 git blob SHA-1 而不是 SHA-256。它与 GitHub 上 `git ls-tree` 显示的对象 ID 相同，可以直接对照上游仓库核验。
- 测试工程按源一致性预检的结果锁定：C1 固定在 2020-08-08 添加 Gerber 的提交，因为最新提交的 PcbDoc 在出 Gerber 后又改过；C2 由 24V Multiphase Buck Rev 2 换成同仓库的 48V-5V Buck Rev1，因为原定的板子找不到与 Gerber 完全一致的已提交版本。详见 README 的“源一致性预检”一节。
- S1 是 6 层板，不是 8 层：它的铜层名叫 L1、L2、L3、L6、L7、L8，立项时照名字数错了。微孔在 L1–L2、L7–L8，埋孔在 L2–L7。
- 写入器自己生成工程索引，没有用 API 创建工程骨架；官方的 easyeda-eprj3-skill 也是这样做的，客户端 4.1.128 能正常打开。PCB 模板记录（层、规则等）可以用 `--template` 从客户端新建的空工程里取。铺铜起先只写 Altium 灌好的铜皮，2026-12-25 起连外框和设计规则一起写，可以在客户端里重灌。详见 [eprj3-format.md](eprj3-format.md)。
