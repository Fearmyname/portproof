# 迁证 PortProof

不装 Altium，把 Altium Designer 二进制工程迁移成嘉立创EDA 专业版工程，并以两边 EDA 各自导出的制造文件为真值，出具等价证书。

#嘉立创EDA AI生态热身赛 · 工具生态赛道 · MIT 协议

> **当前进度：W1、W2 已完成（2026-12-21）。** 读取器、测试工程管理、源一致性预检和 KiCad 交叉核对已经可用；转换、校验和证书还在开发中。各项进度见[目标验收表](#目标验收表)。

## 为什么做

嘉立创EDA 官方导入器只支持 Altium 的 ASCII 格式（见官方文档 [Import Altium Designer](https://prodocs.easyeda.com/en/import-export/import-altium-designer/)）：

- 二进制 .PcbDoc / .SchDoc 要先在 Altium 里另存为 ASCII，所以迁移时手上还得有 Altium；
- 另存 ASCII 时中文可能乱码，导入后乱码字符会变成下划线；
- 差分对、总线等指示对象不导入；
- 官方不担保转换结果，要用户自己逐项核对。

迁证要做两件事：

1. **直接读二进制。** 不需要 Altium，也不需要先转成 ASCII。
2. **自动核对结果。** 转换后出具网表、铜皮、钻孔三项等价证书，用户只需要看证书里的差异清单。

## 怎么证明“等价”

证书依据两条互相独立的真值：

| 真值 | 比什么 | 依据 |
|---|---|---|
| A | 源文件的解析结果，与嘉立创EDA 客户端回读的图元、焊盘级网表 | 本工具的读取器，以及官方 lceda-pro CLI 的回读 |
| B | Altium 原厂 Gerber 与钻孔，和嘉立创EDA 导出的 Gerber 与钻孔：逐层 XOR、比对孔位孔径、从铜皮重建连通性 | 只用两边 EDA 自己导出的制造文件，不经过本工具的解析器 |

比对之前先做源一致性预检，确认原厂 Gerber 和 PcbDoc 是同一版本，避免误报。

校验只看制造文件和客户端回读结果，与转换器解耦，所以 `verify` 也能给官方导入器或其他转换器的结果出证书。

## 现在能用的功能

需要 Python 3.11 及以上，不依赖第三方库。在仓库根目录运行：

```bash
python -m pip install -e .
portproof fetch        # 下载核心测试工程 C1–C4（约 30 MB），逐个校验 git blob SHA-1
portproof inspect C3   # 读取 PcbDoc，报告叠层、规模、网表与文本编码
portproof precheck C3  # 源一致性预检：原厂 Gerber、钻孔文件与 PcbDoc 是否同一版本
```

`portproof inspect C3` 的实际输出：

```text
迁证 PortProof 0.1.0.dev0 · inspect · C3 · USB3.2-Hub-4Port v1.0
文件　　  cases/C3/USB3.2_Hub_4Port.PcbDoc（9.6 MB）
格式版本  Release 24.4
铜层　　  6 层：Top Layer → Int1 (GND)* → Int2 (Sign) → Int3 (PWR)* → Int4 (GND)* → Bottom Layer（* 为负片内电层，共 3 层）
板框　　  9 个顶点，外接矩形 100.00 × 50.00 mm
规模　　  网络 122 · 器件 182 · 焊盘 691（通孔 28） · 过孔 1354 · 走线 4762 · 圆弧 1113
　　　　  文字 517 · 填充 199 · 区域 119 · 铺铜 63 · 规则 98 · 类别 24 · 差分对 30
网表　　  686 个引脚（位号.焊盘号），未连网络 37，网络冲突 0
焊盘形状  矩形 500 · 圆形或长圆形 68 · 圆角矩形 123；通孔：圆孔 12 · 槽孔 16
铺铜　　  63 个，灌出铜皮 87 块；另有区域 32 块（其中禁止布线 4 块）、填充 199 个
规则　　  98 条，启用 68 条：线宽 2 · 间距 6 · 过孔 1 · 差分对 2 · 孔径 1 · 最小环宽 1 · 内电层连接 2 · 内电层间距 1 · 铺铜连接 2 · 阻焊扩展 1 · 锡膏扩展 1 · 其他 78
网络类　  Power_Nets（14 个网络）、USB_SuperSpeed（50 个网络）、USB_HighSpeed（10 个网络）
差分对　  30 对，例如 USB_UP：USB_UP_P / USB_UP_N
文本编码  文字 517/517 条取自 UTF-16 副本，器件与网络属性 98 处取自 Unicode 副本
　　　　  8 位副本的代码页：cp1252（由 Unicode 副本与 8 位副本对照判定）
　　　　  8 位副本有损：文字 0 条、属性 50 处，已以 Unicode 副本为准
记录核对  20 个存储区的解析条数与 Header 声明值核对，一致 20 个；另有 35 个存储区暂不解析
预期　　  与 tests/cases.toml 中 C3 的预期全部一致
```

其他用法：

```bash
portproof inspect 某块板.PcbDoc --json   # 输出 JSON 摘要
portproof inspect C4 --netlist           # 焊盘级网表：位号、焊盘号、网络
portproof cases                          # 列出测试工程和下载状态
portproof fetch --all                    # 连同扩展用例 S1、S2 一起下载（另需约 80 MB）
portproof precheck 某块板.PcbDoc --gerber 制造文件目录或.zip   # 对任意工程做源一致性预检
```

`inspect` 的退出码：0 表示正常；1 表示读取结果与 tests/cases.toml 里的预期不一致；2 表示文件损坏或无法读取。`precheck` 的退出码：0 表示一致或无从比较（跳过），1 表示不一致，2 表示文件无法读取。

### 运行测试

```bash
python -m pip install pytest
python -m pytest
```

- `tests/test_cases.py`：在 C1–C4 四个真实工程上，核对读取结果与清单里的预期值、各存储区条数与 Header 声明值、网表自洽性、文本来源，以及源一致性预检的结论。没下载的用例会跳过，并提示先运行 `portproof fetch`。
- 其余测试用合成数据，覆盖损坏的 CFB 文件、越界索引、截断记录、代码页判定、Excellon 与 Gerber 解析、预检的平移与配对、下载校验与断线重试。

GitHub Actions 在 Linux、macOS、Windows 上用 Python 3.11 和 3.13 跑全部测试，另有一个任务用 KiCad 10 做交叉核对，见 [.github/workflows/ci.yml](.github/workflows/ci.yml)。

## 源一致性预检

真值 B 要拿原厂 Gerber 和钻孔文件当比对基准，前提是它们与 PcbDoc 是同一版本。`portproof precheck` 核对三样东西：

- **钻孔：** 每个过孔、通孔焊盘的位置、孔径、是否金属化，以及槽孔的槽长，与钻孔文件里的孔逐个配对；
- **焊盘：** 顶层、底层每个焊盘和过孔的位置，与铜层 Gerber 里的闪光逐个配对，并比较形状、尺寸和圆角（Gerber 孔径宏会展开计算）；
- **铜皮：** 顶层、底层的铜皮区域和孔洞，与 Gerber 的区域轮廓比较外接矩形和面积；
- **板框：** 板框的外接矩形，与轮廓层（X2 的 Profile，或 GKO、GM 机械层）比较。

制造文件的坐标原点通常和 PcbDoc 不同。预检先用投票法求出平移量，再按位置配对，位置容差 0.01 mm，与验收标准 T5 相同。报告里的坐标都换算到制造文件的坐标系，可以直接在 Gerber 查看器里对照。

W1 对 4 个核心用例的预检结果：

| 用例 | 结论 | 钻孔 | 顶层 / 底层焊盘和过孔 | 铜皮区域 | 板框 |
|---|---|---|---|---|---|
| C1 | 一致 | 47 个全部对上 | 172 / 47 个，位置、形状、尺寸全部对上 | 6 块、16 个孔洞 | 30.10 × 52.58 mm（GM1 层） |
| C2 | 一致 | 68 个全部对上 | 127 / 68 个，位置、形状、尺寸全部对上 | 7 块、45 个孔洞 | 75.00 × 40.00 mm（GM1 层） |
| C3 | 一致 | 1382 个全部对上，含 16 个槽孔 | 1833 / 1594 个，位置、形状、尺寸全部对上 | 93 块、196 个孔洞 | 100.00 × 50.00 mm（Profile） |
| C4 | 跳过 | 仓库里没有 Gerber 和钻孔文件 | — | — | — |

锁定测试工程时，预检就发现了两处版本不一致：

- **C1：** 上游最新提交的 PcbDoc 在 Gerber 生成之后又改过。开关 SW1、接插件 P3 和 10 个过孔的位置变了，47 个孔只对上 35 个。往前翻历史，2020-08-08 添加 Gerber 的那次提交与原厂文件完全一致，清单改为固定在这次提交。
- **C2：** 原定的 24V Multiphase Buck Rev 2，文件夹里的 Gerber 是从 Rev 1 复制来的，与 Rev 2 的 PcbDoc 只对上 3 个孔。Rev 1 的各个提交版本也都有 1 个过孔差 15 mil（0.381 mm），说明这套制造文件出自一个没有提交过的中间版本。按立项书的预案，换成同仓库的 48V-5V Buck Rev1：它有两层负片内电层，为嘉立创下单准备的 JLC 输出与 PcbDoc 完全一致。

## 与 KiCad 交叉核对

验收标准 T1 要求把读出的数量与 KiCad 导入同一文件的结果交叉核对。CI 里有一个只在 Ubuntu 24.04 上跑的任务：从 KiCad 官方 PPA 安装 KiCad 10，用它自带的 pcbnew 模块导入 C1–C4，由 [tools/kicad_crosscheck.py](tools/kicad_crosscheck.py) 逐项对照，结果作为 JSON 构件保存。KiCad 只作为独立的参照，不随迁证分发，也不复用它的代码。

| 用例 | 网络 | 焊盘 | 过孔 | 网表引脚 | 器件 | 铜层走线 | 铜层圆弧 | 铺铜区域 |
|---|---|---|---|---|---|---|---|---|
| C1 | 28 | 143 | 29 | 140 | 41 | 269 | 0 | 6 |
| C2 | 14 | 75 | 52 | 75 | 40 | 65 | 0 | 8 |
| C3 | 122 | 768 | 1293 | 672 | 182 | 2223 | 1039 | 63 |
| C4 | 203 | 720 | 397 | 711 | 139 | 3506 | 2 | 528 |

表中每个数两边都相同（KiCad 10.0.9）。网络、焊盘、过孔和焊盘级网表必须一致，否则 CI 失败。KiCad 导入时会做下面几种转换，迁证这边按自己读出的数据先算进去再比，每一种都在 C1–C4 上逐条核实过：

1. **器件里的过孔变成焊盘。** 属于器件、接了网络的过孔，在 KiCad 里是封装的焊盘：C3 有 61 个，是芯片散热焊盘和安装孔周围的过孔。C4 的 4 个定位孔没接网络，仍是过孔。
2. **器件里的铜皮变成异形焊盘。** C3 有 16 块。61 + 16 = 77，正好是 C3 在 KiCad 里多出的焊盘数（768 = 691 + 77）。
3. **非金属化孔不编号。** KiCad 把非金属化孔的焊盘号清空，所以它们不参与网表比对；本来就没有编号的焊盘（基准点）同样不参与。
4. **内电层分割线不是走线。** C3 内电层 41 上有 81 条没有网络的线，KiCad 用它们切分铺铜。
5. **极小圆弧被丢掉。** 张角小于 0.1° 的圆弧 KiCad 当作退化圆弧（C3 有 22 段，张角 0.0003°–0.066°，弦长 0.004–1.02 µm；保留下来的最小张角是 0.108°）。
6. **等长调节图案。** C3 的 14 个等长调节图案，KiCad 认出 13 个；没认出的联合体 8 有 7 条走线、6 段圆弧，按普通走线导入。不属于铺铜和器件的铜皮区域则变成铺铜区域（C4 有 518 块），没有网络、也没灌出铜皮的铺铜不导入（C1 有 1 个）。

前几条是用逐条配对查出来的：脚本先用过孔位置求出两边坐标的换算关系，再按端点把每条走线、每段圆弧配对，把配不上的连同层、网络、半径、张角、弦长一条条列出来。

## 目标验收表

核心目标 T1–T10 计入验收，扩展目标 E1–E4 不计入。每一项都能用测试命令或证书里的字段复现。状态随开发更新。

**核心目标（计入验收）**

| 编号 | 目标 | 验收标准 | 用例 | 状态 |
|---|---|---|---|---|
| T1 | 不装 Altium，直接解析二进制 PcbDoc | Windows 与 macOS 上都能解析 C1–C4。网络、器件、焊盘、过孔、走线的数量与 KiCad 导入结果交叉核对，有差异的逐条说明 | C1–C4 | 完成 |
| T2 | 生成可编辑的 .eprj3 工程 | `lceda-pro format validate` 报 0 个 ERROR。在嘉立创EDA 专业版中打开工程，移动一个器件后保存，重新打开不报错 | C1–C4 | 未开始 |
| T3 | 网表等价 | 焊盘级网表（位号 + 焊盘号 → 网络）与源文件 100% 一致。迁移不了的对象逐项写进证书的例外清单 | C1–C4 | 未开始 |
| T4 | 铜层几何等价 | 每个铜层都与原厂 Gerber 做 XOR。走线、焊盘、过孔超出 ±25 µm 公差的残差为 0。铺铜和铜层文字单独统计面积差，并给出连通性结论 | C1–C3 | 未开始 |
| T5 | 钻孔等价 | 孔位偏差不超过 0.01 mm，孔径完全一致，PTH/NPTH 分类一致，匹配率 100% | C1–C3 | 未开始 |
| T6 | 规则、网络类、差分对迁移 | 线宽、间距、过孔规则和网络类全部迁移，C3 的差分对全部在嘉立创EDA 中建好。每条 DRC 违规都有归因，其中“转换缺陷”类为 0 | C1–C3 | 未开始 |
| T7 | 中文无损 | C4 的中文丝印和中文器件描述逐字一致：没有乱码，没有被替换成下划线 | C4 | 进行中 |
| T8 | 等价证书 | 每次转换都输出 HTML + JSON 证书。证书包含源一致性预检、逐层差异图，差异定位到源图元 ID 并做三类归因，最后给出总结论。JSON 带版本化 schema | C1–C4 | 进行中 |
| T9 | CLI 与 MCP 接口 | 提供 convert、verify、report 三个命令，以及同名 MCP 工具。在 2 家不同厂商模型驱动的 Agent 客户端里跑通“转换 → 验证 → 读证书” | C1 | 未开始 |
| T10 | 性能 | C3（6 层，1354 个过孔）从转换到出证书不超过 5 分钟，在普通笔记本上测 | C3 | 未开始 |

已完成：

- **T1：** CI 在 Windows、macOS、Linux 上用 Python 3.11 和 3.13 解析 C1–C4，15 项计数与清单预期一致，20 类存储区的解析条数与文件里的 Header 声明值一致。与 KiCad 10.0.9 导入结果的交叉核对见[与 KiCad 交叉核对](#与-kicad-交叉核对)：网络、焊盘、过孔、焊盘级网表、器件、铜层走线和圆弧全部一致，KiCad 导入时的 6 类转换逐条说明。

进行中：
- **T7：** 读取侧已能逐字读出 C4 的中文丝印和中文器件描述（取 UTF-16 副本，不受系统代码页影响）；写入和回读核对还没做。
- **T8：** 证书的第一部分“源一致性预检”已完成（`portproof precheck`），C1–C3 全部一致；逐层差异图、差异归因和 HTML/JSON 证书还没做。

**扩展目标（不计入验收）**

| 编号 | 目标 | 验收标准 | 用例 | 状态 |
|---|---|---|---|---|
| E1 | 原理图迁移 | 二进制 SchDoc 转为嘉立创EDA 原理图，并与 PCB 关联；原理图网表与 PCB 网表一致 | C1 | 未开始 |
| E2 | 立创商城料号映射 | 大模型给出候选料号，再做确定性的参数校验；在 2 家厂商的模型上报告准确率 | C3 | 未开始 |
| E3 | 与官方导入器对比 | 把 S2 自带的同版 ASCII 文件交给官方导入器，再用同一套 verify 给两边的结果出证书对比；全程不需要 Altium | S2 | 未开始 |
| E4 | HDI 盲埋孔 | S1（8 层，L2–L7 埋孔）完成迁移，并通过 T3–T5 | S1 | 未开始 |

## 测试工程

测试数据不放进本仓库。[tests/cases.toml](tests/cases.toml) 为每个工程固定一个上游 commit，逐个记录文件的路径、大小和 git blob SHA-1；`portproof fetch` 下载后重新计算，不一致就丢弃。各工程保留原协议与署名。

| 用例 | 工程（固定 commit） | 协议 | 铜层 | 规模 | 原厂制造文件 | 重点验证 |
|---|---|---|---|---|---|---|
| C1 | [qfsae/pcb · Debugger](https://github.com/qfsae/pcb/tree/d581fe93e311bdbce22a9f4374a71e387f2c6068/Debugger) | MIT | 2 | 41 器件，143 焊盘，28 网络，29 过孔 | Gerber | 最小端到端闭环 |
| C2 | [MarsRoverHardware · 48V-5V Buck Rev1](https://github.com/uwrobotics/MarsRoverHardware/tree/602b52c1fb2bbb91b9ad74089614d83a8d2abd92/Projects/48V-5V%20Buck/Rev1) | CC-BY-SA-4.0 | 4，其中 2 层负片内电层 | 40 器件，75 焊盘，14 网络，52 过孔 | Gerber，为嘉立创下单准备的 JLC 输出 | 两层负片内电层，大电流铺铜 |
| C3 | [USB3.2-Hub-4Port v1.0](https://github.com/Alberto0235/USB3.2-Hub-4Port/tree/d1abb037c688321e6b22450e6164d02fa21b6257) | MIT | 6，其中 3 层负片内电层 | 182 器件，691 焊盘，122 网络，1354 过孔，30 个差分对 | Gerber X2 | 差分对，阻抗规则 |
| C4 | [RBCM S32K344 · RBCM_Core](https://github.com/Caler10/RBCM_S32K344_AUTOSAR_MBD/tree/1e08eea65743345d4d93d5d038e72f04ca6b3287/Hardware/RBCM_MultiBoard/RBCM_Core) | Apache-2.0 | 6 | 134 器件，720 焊盘，203 网络，397 过孔 | 无 Gerber，有 ODB++ | 中文丝印，GBK 编码的中文器件描述 |
| S1 | [Precursor 主板 pvt2b](https://github.com/betrusted-io/betrusted-hardware/tree/fecea1061a07330163fad5ab834a63d52f23e575/mainboard-pvt2) | CERN-OHL-1.2 | 8，HDI | 未统计 | Gerber | L2–L7 埋孔，对应 E4 |
| S2 | [LimeSDR-USB 1v4](https://github.com/myriadrf/LimeSDR-USB/tree/c6ea7cea27b90e94625b8e49b71ee2a10a5345bb/hardware/plug/1v4) | CC-BY-3.0 | 12 | 未统计 | Gerber，另附同版 ASCII 导出 | 与官方导入器对比，对应 E3 |

- 规模由 `portproof inspect` 读出，并写进 tests/cases.toml 作为用例测试的预期值。
- C1 固定在 2020-08-08 添加 Gerber 的那次提交，C2 换成了 48V-5V Buck Rev1，原因见[源一致性预检](#源一致性预检)。
- C4 的仓库没有 Gerber，但有 ODB++ 输出，W2 评估能否作为真值 B。

## 读取器实测记录

读取器只用 Python 标准库，CFB 容器解析也是自己实现的。在 C1–C4（文件格式版本分别为 Release 20.0、23.6、24.4、23.6）上核对时有这些发现：

- **记录条数可以交叉核对。** 每个存储区的 Header 流都声明了记录条数。读取器分帧后与之对照，C1–C4 已解析的 20 类存储区全部一致；不一致时写进警告，不会静默跳过。
- **8 位文本副本会丢字符。** 器件描述等字段同时存有 8 位副本和 Unicode 副本。C1 的 `100Ω ±1%` 在 8 位副本里是 `100O ±1%`，Ω 变成了 O；这样有损的副本在 C1 有 14 条文字和 2 处属性，C2 有 6 条文字和 6 处属性，C3 有 50 处属性。读取器一律取 Unicode 副本：文字取 WideStrings6 里的 UTF-16，属性取 `UNICODE__` 字段。
- **代码页靠对照判定。** 8 位副本的代码页随保存者的系统而变：C4 是 GBK，C1、C3 是 cp1252。读取器把同一字符串的两份副本逐条对照，选能逐字还原最多的代码页，不依赖本机的系统设置。
- **板上的位号以位号文字为准。** 器件记录里的位号（SOURCEDESIGNATOR）是原理图的，可能没同步：C2 有 8 个测试点在原理图里叫 TP16 等，板上显示 NetRfbb 等。读取器取板上的位号文字，Altium 自动维护的“板内器件”类与之在 C1–C4 上完全一致。
- **焊盘形状用原厂文件当标准答案。** 圆角矩形和槽孔的参数藏在焊盘记录的第 6 个子记录里。读出来以后与 Gerber 孔径（包括 ROUNDEDRECT 宏）逐个比较：C1–C3 顶层、底层共 3841 处焊盘和过孔的形状、尺寸、圆角全部一致，C3 的 16 个槽孔槽长与钻孔文件一致。
- **铜皮有两份存法。** 区域同时存在 Regions6（无圆弧，双精度顶点）和 ShapeBasedRegions6（带圆弧）里，条数一一对应；读取器用带圆弧的那份，再与 Gerber 的区域轮廓比对：C1–C3 共 106 块铜皮、257 个孔洞的面积偏差不超过 0.1%。比对时要考虑 Altium 输出 Gerber 时会把相邻的同层铜皮合并成一个轮廓。
- **内电层边界线有专门的标记。** 走线、圆弧的铺铜索引为 0xFFFE 时，表示负片内电层的边界线，沿板框围成一圈（C2、C3），不能当作越界索引。

格式细节见 [docs/pcbdoc-format.md](docs/pcbdoc-format.md)。

## 开发计划

共 7 周，2 月 4 日提交，比官方截止的 2 月 12 日早 8 天（2 月 5 日是除夕）。

| 周 | 日期 | 内容 |
|---|---|---|
| W1 | 12/18–12/24 | 立项、环境与样本：锁定测试工程，读取器，源一致性预检 |
| W2 | 12/25–12/31 | 二进制解析与 IR |
| W3 | 1/1–1/7 | 写入器，C1 端到端 |
| W4 | 1/8–1/14 | Gerber 比对与证书 |
| W5 | 1/15–1/21 | 规则、差分对、内电层 |
| W6 | 1/22–1/28 | MCP、性能、扩展目标 |
| W7 | 1/29–2/4 | README、视频、提交 |

完成后每个用例的命令形式如下（计划中，以最终版本为准）：

```bash
portproof fetch C3
portproof convert cases/C3/USB3.2_Hub_4Port.PcbDoc -o out/C3
portproof verify out/C3 --gerber cases/C3/gerber -o out/C3/cert
```

预期结果：`cert.json` 中 `netlist.mismatch = 0`、`drill.mismatch = 0`、`verdict = PASS`。

## 和现有方案的区别

| 能力 | 官方导入器 | [MigraEDA](https://github.com/Apollo-lwx/MigraEDA) 0.1.0 | 迁证 PortProof |
|---|---|---|---|
| 读取 Altium 二进制 | 不支持，需先在 Altium 里另存 ASCII | 支持 | 支持 |
| 输出 | 嘉立创EDA 工程 | 旧版 .eprj（SQLite） | .eprj3 文件夹工程，经 `lceda-pro format validate` 校验并在客户端回读 |
| 结果验证 | 不验证，提示用户自行检查 | 用自带解析器读回比对 | 以两边 EDA 各自导出的 Gerber 与钻孔为真值，另比对客户端回读的焊盘级网表 |
| 规则、网络类、差分对 | 差分对等指示对象不导入 | README 未提及 | 迁移，并逐条归因 DRC 违规 |
| 中文文本 | 可能乱码，乱码字符变成下划线 | README 未提及 | 读取 UTF-16 副本 |

二进制 PcbDoc 的解析本身不算创新点：KiCad 的 Altium 导入器（GPL-3.0）、[altium2kicad](https://github.com/thesourcerer8/altium2kicad)（GPL-2.0）、[altium_monkey](https://github.com/wavenumber-eng/altium_monkey)（AGPL-3.0）都已实现。本项目只参考公开的格式知识，代码自写，以 MIT 发布。

更多背景见[立项要点](docs/proposal.md)。

## 目录结构

```text
src/portproof/
  cfb.py        CFB 复合文档读取（按 MS-CFB 规范，标准库实现）
  pcbdoc.py     PcbDoc 读取器：分帧、字段解析、编码判定
  ir.py         中间表示：叠层、网络、器件、焊盘、过孔、走线、圆弧、文字
  excellon.py   Excellon 钻孔文件读取
  gerber.py     Gerber（RS-274X、X2）读取：闪光位置、外接矩形、文件属性
  precheck.py   源一致性预检：钻孔、焊盘、板框与 PcbDoc 逐个配对
  cases.py      测试工程清单、下载与校验
  cli.py        命令行：cases、fetch、inspect、precheck
tests/
  cases.toml    测试工程清单：固定 commit、git blob SHA-1、预期值
  synthetic.py  合成测试数据：最小 CFB 文件、PcbDoc 记录、钻孔与 Gerber 文件
  test_*.py     单元测试与用例测试
tools/
  kicad_crosscheck.py  用 KiCad 导入同一批 PcbDoc，与读取结果逐项对照（CI 里运行）
docs/
  proposal.md       立项要点
  pcbdoc-format.md  已核对的 PcbDoc 格式笔记
```

## 协议

代码以 MIT 协议发布，见 [LICENSE](LICENSE)。测试工程不在本仓库内，按各自的协议使用。
