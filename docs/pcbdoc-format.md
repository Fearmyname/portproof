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
| Board6、Nets6、Components6、Classes6、Polygons6、DifferentialPairs6、SmartUnions | 属性记录：`[u32 长度][文本]` |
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

6 个子记录。子记录 1 是焊盘名，Pascal 字符串 `[u8 长度][字节]`。子记录 5 的长度随版本为 185、194、202 或 228 字节，已核对的字段：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0 | u8 | 层编号，74 为 Multi-Layer |
| 1 | u8 | 标志：0x20 顶面盖油，0x40 底面盖油 |
| 3 | u16 | 网络索引 |
| 7 | u16 | 器件索引；0xFFFF 为不属于器件的自由焊盘 |
| 13、17 | i32 | X、Y |
| 21、25 | i32 | 顶层尺寸 X、Y |
| 29、33 | i32 | 中间层尺寸 X、Y |
| 37、41 | i32 | 底层尺寸 X、Y |
| 45 | i32 | 孔径，0 为贴片焊盘 |
| 49、50、51 | u8 | 顶层、中间层、底层形状：1 圆形（长宽不等时是长圆形），2 矩形，3 八边形 |
| 52 | f64 | 旋转角度 |
| 60 | u8 | 非 0 为金属化孔 |
| 62 | u8 | 焊盘堆栈模式：0 简单，1 顶-中-底，2 全叠层 |
| 86、90 | i32 | 锡膏扩展、阻焊扩展；按规则时是规则的值 |
| 101、102 | u8 | 锡膏扩展、阻焊扩展的模式：1 按规则，2 手动 |
| 120 | u8 | 非 0 时底面的阻焊扩展与顶面分开，第 90 字节只管顶面 |
| 121 | i32 | 底面的阻焊扩展 |

子记录 6 只在焊盘用到圆角、槽孔或分层尺寸时才有，长度见过 651、711、1131 字节，前 596 字节的布局相同：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0、116 | i32 × 29 | 29 个中间层的 X、Y 尺寸 |
| 232 | u8 × 29 | 29 个中间层的形状 |
| 262 | u8 | 孔形：0 圆孔，1 方孔，2 槽孔（贴片焊盘的这个字节没有意义） |
| 263 | i32 | 槽孔全长，含两端半圆 |
| 267 | f64 | 槽孔旋转角度，相对焊盘：C3 的 16 个槽孔，钻孔文件里的槽方向都等于焊盘旋转角加这个角度 |
| 532 | u8 × 32 | 32 层的替代形状，9 为圆角矩形；子记录 5 里的形状码此时是 1 |
| 564 | u8 × 32 | 32 层的圆角，单位是短边一半的百分比 |

圆角半径 = 百分比 × 短边 / 2，例如 0.5 × 0.2 mm、50% 的焊盘圆角半径为 0.05 mm，与 Gerber 里 ROUNDEDRECT 宏的圆形图元直径一致。替代形状和圆角按层号取第 0 项为顶层、第 31 项为底层；C1–C4 里没有顶层、底层形状不同的焊盘，这一点还没有实例验证。

以上字段都用原厂制造文件核对过：C1–C3 顶层、底层共 3841 处焊盘和过孔，形状、外接尺寸和圆角与 Gerber 孔径（含 ROUNDEDRECT 宏）一致；C3 的 16 个槽孔，槽长与钻孔文件一致。

## Vias6

1 个子记录，C1–C4 中为 321 字节。

| 偏移 | 类型 | 含义 |
|---|---|---|
| 1 | u8 | 标志：0x20 顶面盖油，0x40 底面盖油 |
| 3 | u16 | 网络索引 |
| 7 | u16 | 器件索引；芯片散热焊盘下的过孔等属于器件 |
| 13、17 | i32 | X、Y |
| 21 | i32 | 直径 |
| 25 | i32 | 孔径 |
| 29、30 | u8 | 起始层、结束层 |
| 54 | i32 | 阻焊扩展 |
| 66 | u8 | 阻焊扩展的模式：1 按规则，2 手动 |
| 241 | u8 | 非 0 时底面的阻焊扩展与顶面分开 |
| 242 | i32 | 底面的阻焊扩展 |

C1–C4 的过孔全部是 1 → 32 的通孔。C4 有 4 个过孔孔径等于直径，属于接插件 BTB1、BTB2，没有网络，是定位孔，不是解析错误。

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
| 36 | u32 | 所属联合体（SmartUnions 的 UNIONINDEX），0 为无 |

第 2 字节的 0x02 标志表示禁止布线用的线，与区域相同。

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
| 48 | u32 | 所属联合体，同 Tracks6 |

## SmartUnions

把一组图元绑在一起的联合体，属性记录：UNIONINDEX、UNIONTYPE、NETNAME、LAYER 等。类型 4 是等长调节图案：C3 的 14 个都在 USB 差分线网络上，成员由 Tracks6、Arcs6 的联合体字段指回来，共 136 条走线、118 段圆弧；KiCad 10 把其中 13 个导入为它的等长调节图案。类型 2 带过孔直径、孔径、间距等参数，C2、C3 里都有，含义还没核对。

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
| 124、128 | i32 | 文字框的宽和高。Release 16.0 的文件记录较短，没有这两个字段 |
| 43 | u8 | 字体类型：0 笔画字体，1 TrueType，2 条形码 |
| 115 | u32 | 在 WideStrings6 中的序号 |

偏移 40 及之后的字段只在子记录 1 不短于 123 字节时读取。字高对笔画字体（字体类型 0）是大写字母笔画中心线的高度，对 TrueType 字体是整个字框的高度，大写字母约占 0.66。镜像的文字先左右翻转、再旋转。镜像、笔画宽度和字体类型在 C1–C4 上看过：底层丝印（34 层）上的 186 条文字镜像标志都是 1；笔画字体的笔画宽度多为 10 mil 或 5 mil，TrueType 文字多为 0.1 mm。

WideStrings6 为每条文字存一份 UTF-16 副本，条数与 Texts6 相同。读取器优先用这份副本：C4 的中文丝印（如 `排针_P2_2.54`、`拆开干嘛？`）在 8 位副本里是 GBK，UTF-16 副本不受代码页影响。

## Board6

一条属性记录。

**铜层叠层。** 从 `LAYER1NEXT` 开始，沿 `LAYER{n}NEXT` 一直走到编号 32（底层），途经的就是全部铜层。编号 1–32 是信号层（1 顶层，32 底层），39–54 是负片内电层。每层另有 `LAYER{n}NAME`（层名）和 `LAYER{n}COPTHICK`（铜厚，如 `1.4mil`）。C3 的叠层：1 Top Layer → 39 Int1 (GND) → 2 Int2 (Sign) → 41 Int3 (PWR) → 40 Int4 (GND) → 32 Bottom Layer。

**内电层的网络和内缩。** `PLANE{n}NETNAME` 是整层只有一个网络时的网络名，n 为层编号减 38；分成几块时写着 `(Multiple Nets)` 之类带括号的说明，要看 Polygons6。`PLANE{n}PULLBACK` 是铜从板边内缩的距离，这里的 n 只是序号，属于哪一层要看同名的 `.LAYER` 键：C3 的第 2 条属于 PLANE3。

**用户原点。** `ORIGINX`、`ORIGINY` 是 Altium 界面上显示坐标的零点，例如 C1 为 (3145 mil, 2925 mil)。写入器把它设为嘉立创EDA 画布的原点，两边显示的坐标一致。

**板框。** 顶点依次为 `VX{i}`、`VY{i}`；`KIND{i}` 非 0 时该顶点带一段圆弧，圆心 `CX{i}`、`CY{i}`，半径 `R{i}`，起止角 `SA{i}`、`EA{i}`。圆弧从这个顶点到下一个顶点，按圆心和半径画；顶点偶尔不在圆周上，差出来的一小段是直线。

## 填充、区域与铺铜

**层名。** 区域和铺铜用 V7 层名表示层：TOP 为 1，MID1–MID30 为 2–31，BOTTOM 为 32，TOPOVERLAY 33，BOTTOMOVERLAY 34，TOPPASTE 35，BOTTOMPASTE 36，TOPSOLDER 37，BOTTOMSOLDER 38，PLANE1–PLANE16 为 39–54，KEEPOUT 56，MECHANICAL1–16 为 57–72，MULTILAYER 74。C1–C4 里核对过 TOP、MID1–MID4、BOTTOM、TOPOVERLAY、TOPPASTE、KEEPOUT、MECHANICAL6、MECHANICAL15。

**Fills6。** 1 个子记录，50 字节：层 @0，网络 u16 @3，器件 u16 @7，两个对角点 i32 @13、@17、@21、@25，旋转角 f64 @29。第 2 字节的 0x02 位是禁止布线标志，与走线、圆弧、区域相同：C3 铜层上的 120 个填充都带这个标志，原厂 Gerber 里都不是铜。读取器最初漏读了它，写出的工程在这些地方多出实心铜，是和原厂 Gerber 逐层相减时发现的。

**板内开槽。** 属性 ISBOARDCUTOUT 为 TRUE 的区域表示把这一块板子挖掉，层写的是 Keep-Out，也可以属于器件：C4 的 USB 座有两个 0.7 mm 的定位孔就是这样画的。不能当成禁止布线区。BoardRegions 里也有这个属性，那里表示的是整块板。

**ShapeBasedRegions6 与 Regions6。** 两者条数相同、一一对应，是同一批区域的两种存法：前者的顶点带圆弧，是精确几何；后者把顶点存成双精度、没有圆弧。读取器用前者。子记录的布局：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0 | u8 | 层编号 |
| 2 | u8 | 标志，0x02 为禁止布线区域（这类区域不输出到制造文件，属性里另有 KEEPOUTRESTRICTIONS） |
| 3、5、7 | u16 | 网络、所属铺铜、器件；铺铜灌出的铜皮，网络记在所属铺铜上 |
| 14 | u16 | 孔洞数 |
| 18 | u32 | 属性文本长度，之后是属性文本（V7_LAYER、NAME、KIND 等） |
| 属性之后 | u32 | 顶点数 n |
| 其后 | — | ShapeBasedRegions6：n + 1 个顶点，每个 37 字节，最后一个重复第一个；Regions6：n 个 (f64 x, f64 y) |
| 其后 | — | 各个孔洞：[u32 点数][点数 × (f64 x, f64 y)]，两种存法完全相同 |

37 字节的顶点依次是：是否圆弧 u8，x、y、圆心 x、圆心 y、半径各一个 i32，起始角、终止角各一个 f64。圆弧顶点表示从它到下一个顶点是一段圆弧，覆盖起始角到终止角（逆时针）这一段。C1–C4 的全部区域按这个布局恰好读到最后一个字节。

用原厂 Gerber 的区域（G36/G37）核对过：C1–C3 顶层、底层共 106 块铜皮和 257 个孔洞，外接矩形和面积都对得上，面积偏差不超过 0.1%。Altium 输出时会把相互接触或重叠的同层铜皮合成一个轮廓（C2、C3 各有一处），孔洞输出为亮极性的区域。

**Polygons6。** 铺铜的定义，属性记录：LAYER（V7 层名）、NET（网络序号）、NAME（按逗号分隔的字符码存放，例如 71,78,68 即 GND）、HATCHSTYLE、POURINDEX，外框顶点的键与 Board6 的板框相同（KIND、VX、VY、CX、CY、R、SA、EA）。C1–C4 共 159 块灌出来的铜皮都落在所属铺铜的外框里，层也一致。POLYGONTYPE 为 `Split Plane` 的不是铺铜，而是内电层的一个分区，见下节。

## 内电层

负片内电层（编号 39–54）在文件里没有铜皮，只有下面几样，铜皮要自己算：

- **分区：** Polygons6 里 POLYGONTYPE 为 `Split Plane` 的记录，给出层、网络和外框。C2 的两层各 1 个分区，C3 的 Int1、Int4 各 1 个，Int3 有 8 个。
- **分割线和边框线：** 画在内电层上的走线、圆弧。边框线的铺铜索引是 0xFFFE，见[坐标与索引](#坐标与索引)。分区的外框已经扣掉了这些线的宽度。
- **规则：** `PlaneClearance` 的 CLEARANCE 是孔边到铜的间距；`PlaneConnect` 决定同网络的孔怎么连接。PlaneConnect 的参数在新版文件里分焊盘、过孔两套，前缀为 `PAD.`、`VIA.`；旧版只有一套，没有前缀。PLANECONNECTSTYLE 取 Direct（直接连接）、Relief（散热连接）或 NoConnect（不连接）。

每个分区整片是铜，再按每个孔挖掉一块。孔所在的分区与孔的网络相同时按 PlaneConnect 连接，否则避让：

| 情形 | 挖掉的图案 |
|---|---|
| 避让（网络不同、没有网络，或规则为 NoConnect） | 直径为 孔径 + 2 × CLEARANCE 的圆 |
| 直接连接 | 不挖 |
| 散热连接 | 孔边先留 RELIEFEXPANSION 宽的一圈铜，再挖 RELIEFAIRGAP 宽的一圈，由 RELIEFENTRIES 根 RELIEFCONDUCTORWIDTH 宽的连线接到整片铜上，方向是 45°、135° 等 |

槽孔把圆换成两端半圆的跑道形，散热连接的连线从两端的圆心引出。内电层上没有焊环。

规则按 PRIORITY 从小到大找第一条作用范围匹配的。C3 就需要这样判断：安装孔 MH1–MH4 有一条单独的 PlaneConnect 规则，写着直接连接，优先于对全部对象的散热连接。

**核对。** C2、C3 的原厂内电层 Gerber 是负片，闪光就是挖掉的图案。5 个内电层推出 2624 个图案，位置、尺寸（都在 0.002 mm 以内）和种类与原厂的闪光一一对应，不多不少，这项核对在 `tests/test_cases.py` 里。算出的铜皮再与原厂相减，没有超过 25 µm 的差别。

## 阻焊和锡膏开窗

开窗的大小等于焊盘每边加上扩展量。扩展量从这几处来：

- **规则：** `SolderMaskExpansion`、`PasteMaskExpansion` 的 EXPANSION，按优先级和作用范围找。SolderMaskExpansion 另有 ISTENTINGTOP（盖油）。
- **焊盘、过孔自己的设置：** 见 [Pads6](#pads6) 和 [Vias6](#vias6)。模式为手动时用记录里的值，盖油标志优先于扩展量。C1、C3 里不开窗的焊盘，扩展量写成 −1000 mm 或 −99999 mil。
- **铜皮单独设置的开窗：** 走线、圆弧、填充、区域默认不开窗，设置过的在 ExtendedPrimitiveInformation 存储区里有一条属性记录：PRIMITIVEOBJECTID（如 Region）和 PRIMITIVEINDEX 指明是哪个图元，TYPE 为 Mask，SOLDERMASKEXPANSIONMODE、PASTEMASKEXPANSIONMODE 为 None、Rule 或 Manual，手动值在 `…EXPANSION_MANUAL`。C3 有 16 条，是两个芯片引脚的异形铜皮，扩展都是 0。
- **直接画在阻焊层、锡膏层上的图元**，按普通图元处理。

贴片焊盘只在自己那一面开窗。通孔焊盘和过孔两面都开阻焊窗，不开锡膏窗。圆角矩形扩展后，圆角半径也加上扩展量；直角矩形扩展后仍是直角。

**核对。** 这样推出的开窗，C1 有 344 个、C2 有 252 个、C3 有 1422 个，与原厂阻焊层、锡膏层 Gerber 的闪光和区域一一对应，位置、形状、尺寸都一致。这项核对是 `portproof precheck` 的一部分，C1–C3 的结果固定在 `tests/test_cases.py` 里。

## 规则、类别与差分对

**Rules6。** 每条规则是一条属性记录（记录前有 2 个字节）。公共字段有 NAME、RULEKIND（规则类别，如 Clearance、Width、RoutingVias、DiffPairsRouting）、ENABLED、PRIORITY、SCOPE1EXPRESSION 和 SCOPE2EXPRESSION（作用范围，如 `All`、`InNetClass('Power_Nets')`）。其余字段是各类别自己的参数，值带单位，例如 Width 的 MINLIMIT、MAXLIMIT、PREFEREDWIDTH（Altium 原文就是这个拼写），Clearance 的 GAP。

**Classes6。** 字段有 NAME、KIND、SUPERCLASS（为真时是 Altium 自带的类，如 All Nets），以及成员 M0、M1…。已用成员核对过的 KIND：0 网络类（C3 的 74 个成员都是网络名），1 器件类，2 From-To 类，3 焊盘类，4 层类，6 差分对类，7 铺铜类。

**DifferentialPairs6。** 字段有 NAME、POSITIVENETNAME、NEGATIVENETNAME；C3 的 30 对都能对应到 Nets6 里的网络。

**位号与注释是否显示。** Components6 的 `NAMEON`、`COMMENTON` 表示器件的位号文字、注释文字是否显示。

**位号。** Components6 的 SOURCEDESIGNATOR 是原理图里的位号，可能与板上的不同：C2 有 8 个测试点在原理图里是 TP16 等，板上显示 NetRfbb 等。板上的位号是 Texts6 里位号标志为真、器件索引指向该器件的那条文字。Altium 自动维护的 Inside Board Components 类，成员与这样读出的位号在 C1–C4 上完全一致。

## 尚未核对

- BoardRegions、ComponentBodies6、ShapeBasedComponentBodies6 的字段；区域属性 KIND 除 0 以外的取值；
- Polygons6 的属性含义，以及 Rules6 各类别参数的完整含义；
- 开窗的几种情形：规则里的盖油选项（C1–C4 都是 FALSE），铜皮扩展量不为 0 时拐角的形状，从孔边算起的扩展，以及 CustomMaskShapes（C4 有 22 条，写的是顶层贴片焊盘在底面的开窗，没有采用）；
- 内电层上的几种情形，C1–C4 里都没有，转换时会提示：方孔的避让图案，连线不是 4 根的散热连接，没有存分区、只在 Board6 里有网络名的内电层，以及规则的作用范围里用到 InNet、InNetClass、InComponent、HasFootprint、IsPad、IsVia、All 之外的条件；
- Pads6 的子记录 2–4，以及子记录 6 里 596 字节之后的部分（全叠层焊盘的各层尺寸）；
- Dimensions6、Texts（无 6 后缀）等其他存储区。

[MS-CFB]: https://learn.microsoft.com/openspecs/windows_protocols/ms-cfb/
