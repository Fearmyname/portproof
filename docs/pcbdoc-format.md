# PcbDoc 二进制格式笔记

本文只记录已在 C1–C4 上核对过的内容，读取器 [src/portproof/pcbdoc.py](../src/portproof/pcbdoc.py) 按此实现。“核对”指以下检查都通过：

- 每个存储区按下文分帧后，记录条数与该存储区 Header 流声明的条数一致；
- 网络、器件、铺铜索引全部在范围内；
- 焊盘级网表自洽：每个网络都连着焊盘，同一引脚不会连到两个网络；
- 文字的标志位与器件数对得上，例如 C1 有 39 个器件、39 条位号文字、39 条注释文字。

没写进本文的字段都还没核对，不要据此推断。

## 容器

PcbDoc 是 CFB 复合文档（[MS-CFB]，C1–C4 都是 v3，扇区 512 字节）。根目录下每类对象一个存储区，比如 `Pads6`、`Tracks6`，里面有两个流：

| 流 | 内容 |
|---|---|
| Header | u32，记录条数 |
| Data | 记录依次排列，分帧方式见下节 |

另有两个与版本有关的对象：

- `FileVersionInfo` 存储区：一条属性记录，`COUNT` 为项数，`VER0`…`VER{COUNT-1}` 的值是逗号分隔的 UTF-16 码元。最后一项是文件格式版本：C1、C2 为 Release 20.0，C3 为 Release 24.4，C4 为 Release 23.6。
- 根目录下的 `FileHeader` 流：24 字节，u32 值 19 加上截断的 UTF-16 文本 `PCB 5.0 Bi`，不能用来判断版本。

C3 的 `Advanced Placer Options6`、`Design Rule Checker Options6`、`Pin Swap Options6` 三个存储区 Header 为 0，Data 里却有 1 条记录。这几个存储区读取器不解析，也不参与条数核对。

## 分帧

所有整数都是小端序。

| 存储区 | 分帧 |
|---|---|
| Board6、Nets6、Components6、Classes6、Polygons6、DifferentialPairs6 | 属性记录：`[u32 长度][文本]` |
| Rules6 | 每条记录前先有 2 个字节（含义未核对），之后同属性记录 |
| Arcs6、Pads6、Vias6、Tracks6、Texts6、Fills6、Regions6、ShapeBasedRegions6、BoardRegions、ComponentBodies6、ShapeBasedComponentBodies6 | 二进制图元：`[u8 类型][N 个子记录]`，每个子记录是 `[u32 长度][数据]` |
| WideStrings6 | 依次为 `[u32 序号][u32 字节数][UTF-16LE 文本，含结尾 NUL]` |

二进制图元的类型字节和子记录个数：

| 存储区 | 类型字节 | 子记录个数 |
|---|---|---|
| Arcs6 | 0x01 | 1 |
| Pads6 | 0x02 | 6 |
| Vias6 | 0x03 | 1 |
| Tracks6 | 0x04 | 1 |
| Texts6 | 0x05 | 2 |
| Fills6 | 0x06 | 1 |
| Regions6、ShapeBasedRegions6、BoardRegions | 0x0B | 1 |
| ComponentBodies6、ShapeBasedComponentBodies6 | 0x0C | 1 |

Fills6、Regions6 及之后几类目前只核对了分帧和条数，字段还没解析。

## 属性记录

属性记录的文本形如 `|KEY=VALUE|KEY=VALUE…`，以 NUL 结尾。长度字段的最高字节在 C1–C4 里都是 0，读取时按标志位屏蔽。键不区分大小写。

同一个键可能有三份值，读取器按以下顺序取用：

1. `UNICODE__KEY`：只在记录里有 `UNICODE=EXISTS` 时出现，值是逗号分隔的十进制 UTF-16 码元；
2. `%UTF8%KEY`：UTF-8 文本；
3. `KEY` 本身：8 位文本，按保存者系统的代码页编码。

8 位副本是有损的。C1 的 `100Ω ±1%` 在 8 位副本里存成 `100O ±1%`，C3 的 `RES 499kΩ ±1%` 存成 `RES 499kO ±1%`；C4 的 8 位副本是 GBK。读取器把同一字符串的 Unicode 副本与 8 位副本逐条对照，选能逐字还原最多的代码页（候选：gbk、big5、shift_jis、cp1252、cp1251、cp1250），没有可对照的样本时默认 cp1252。

长度值带单位，例如 `1000mil`、`25.4mm`。

## 坐标与索引

- 坐标、尺寸是 i32，单位为 1/10000 mil（1 单位 = 2.54 nm），Y 轴向上。
- 网络、器件、铺铜索引是 u16，指向 Nets6、Components6、Polygons6 中记录的序号（从 0 开始）。0xFFFF 表示“无”。
- 走线、圆弧的铺铜索引为 0xFFFE 时，表示负片内电层的边界线：只出现在内电层，无网络、不属于器件，沿板框围成一圈（C2、C3）。

## Pads6

6 个子记录。子记录 1 是焊盘名，Pascal 字符串 `[u8 长度][字节]`。子记录 5 的长度随版本为 185、194 或 202 字节，已核对的字段：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0 | u8 | 层编号，74 为 Multi-Layer |
| 3 | u16 | 网络索引 |
| 7 | u16 | 器件索引；0xFFFF 为不属于器件的自由焊盘 |
| 13、17 | i32 | X、Y |
| 21、25 | i32 | 顶层尺寸 X、Y |
| 29、33 | i32 | 中间层尺寸 X、Y |
| 37、41 | i32 | 底层尺寸 X、Y |
| 45 | i32 | 孔径，0 为贴片焊盘 |
| 49、50、51 | u8 | 顶层、中间层、底层形状 |
| 52 | f64 | 旋转角度 |
| 60 | u8 | 非 0 为金属化孔 |
| 62 | u8 | 焊盘堆栈模式 |

子记录 6 的长度为 0、651 或 711 字节，尚未解析。

## Vias6

1 个子记录，C1–C4 中为 321 字节。

| 偏移 | 类型 | 含义 |
|---|---|---|
| 3 | u16 | 网络索引 |
| 13、17 | i32 | X、Y |
| 21 | i32 | 直径 |
| 25 | i32 | 孔径 |
| 29、30 | u8 | 起始层、结束层 |

C1–C4 的过孔全部是 1 → 32 的通孔。C4 有 4 个过孔孔径等于直径，像是安装孔，不是解析错误。

## Tracks6

1 个子记录，49 字节。

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0 | u8 | 层编号 |
| 3 | u16 | 网络索引 |
| 5 | u16 | 铺铜索引 |
| 7 | u16 | 器件索引 |
| 13、17、21、25 | i32 | 起点 X、Y，终点 X、Y |
| 29 | i32 | 线宽 |

## Arcs6

1 个子记录，60 字节。

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0 | u8 | 层编号 |
| 3、5、7 | u16 | 网络、铺铜、器件索引 |
| 13、17 | i32 | 圆心 X、Y |
| 21 | i32 | 半径 |
| 25、33 | f64 | 起始角、终止角（度） |
| 41 | i32 | 线宽 |

## Texts6 与 WideStrings6

2 个子记录。子记录 2 是 8 位文本，Pascal 字符串。子记录 1 为 252 字节：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0 | u8 | 层编号 |
| 7 | u16 | 器件索引 |
| 13、17 | i32 | X、Y |
| 21 | i32 | 字高 |
| 25 | u16 | 笔画字体 |
| 27 | f64 | 旋转角度 |
| 35 | u8 | 镜像 |
| 36 | i32 | 笔画宽度 |
| 40 | u8 | 非 0 为注释文字 |
| 41 | u8 | 非 0 为位号文字 |
| 115 | u32 | 在 WideStrings6 中的序号 |

偏移 40 及之后的字段只在子记录 1 不短于 123 字节时读取。

WideStrings6 为每条文字存一份 UTF-16 副本，条数与 Texts6 相同。读取器优先用这份副本：C4 的中文丝印（如 `排针_P2_2.54`、`拆开干嘛？`）在 8 位副本里是 GBK，UTF-16 副本不受代码页影响。

## Board6

一条属性记录。

**铜层叠层。** 从 `LAYER1NEXT` 开始，沿 `LAYER{n}NEXT` 一直走到编号 32（底层），途经的就是全部铜层。编号 1–32 是信号层（1 顶层，32 底层），39–54 是负片内电层。每层另有 `LAYER{n}NAME`（层名）和 `LAYER{n}COPTHICK`（铜厚，如 `1.4mil`）。C3 的叠层：1 Top Layer → 39 Int1 (GND) → 2 Int2 (Sign) → 41 Int3 (PWR) → 40 Int4 (GND) → 32 Bottom Layer。

**板框。** 顶点依次为 `VX{i}`、`VY{i}`；`KIND{i}` 非 0 时该顶点带一段圆弧，圆心 `CX{i}`、`CY{i}`，半径 `R{i}`，起止角 `SA{i}`、`EA{i}`。圆弧与相邻顶点如何连接，留到写入器阶段用原厂 Gerber 核对。

## 尚未核对

- Fills6、Regions6、ShapeBasedRegions6、BoardRegions、ComponentBodies6、ShapeBasedComponentBodies6 的字段；
- Polygons6、Rules6、Classes6、DifferentialPairs6 的属性含义；
- Pads6 的子记录 2–4、6；
- Dimensions6、Texts（无 6 后缀）等其他存储区。

[MS-CFB]: https://learn.microsoft.com/openspecs/windows_protocols/ms-cfb/
