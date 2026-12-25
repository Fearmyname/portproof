# 加测：验收之前再找 83 块没见过的板子

**能和原厂文件核对的 61 块，第一轮通过 59 块；同样的板子，客户端自带的导入有 11 块全部一致。** 清单公开以后（提交 `a80f3c6`）才下载板子，2026-12-25 当天测完。没通过的 2 块，原因都找到了。另外 22 块的原厂文件和板子不是同一个版本，两边都不算。

这一批用来找问题，也用来和客户端自带的导入对比，不算验收成绩。对外的成绩仍然以[第二次盲测](blind-test-2.md)留下的 20 块为准。

## 为什么加测

第二次盲测先测的 40 块里，原厂文件能拿来核对的有 28 块，没有为它们改过的版本只通过 18 块。查出的问题都已改正，但照这个比例，没见过的板子上多半还有没碰到过的问题。留作验收的 20 块每块只测一次，用掉就没有了，所以先多测一批。

**验收的板子和规则都不变。** 那 20 块当时还没有下载，后来测的结果见[第二次盲测](blind-test-2.md#验收的-20-块结果)。

## 规则

1. **先定清单、公开，再下载。** 每块的结果都公布，没通过的也公布，不因为结果不好就换掉。
2. **第一轮用列出这份清单的那个提交，每块只跑一次：** `portproof migrate 板子.PcbDoc --gerber 原厂文件夹`，不按板子单独调参数。证书结论是“通过”、参照是原厂文件，才算通过。
3. **同样的板子也用客户端自带的导入做一遍，** 用同一套办法与原厂文件核对，办法见[和别的做法比一比](comparison.md#怎么量的)。
4. **原厂文件和板子不是同一个版本的，两边都不算，** 写明原因。
5. **照着查出的问题改完以后再跑一遍，** 前后两个结果都写出来。

## 怎么选的

选哪些板子不是人挑的。条件与[第二次](blind-test-2.md#怎么选的)相同，还是在第一次调查过的 2906 个仓库里找，这次把符合条件的全部取来：

- **72 块来自没有用过的仓库，** 每个仓库一块。仓库里有几块时，取 SHA-256 最小的，算法与第二次相同。
- **11 块来自已经用过的仓库，是里面 4 层以上的另外的板子，** 每个仓库最多两块。4 层以上的公开板子太少，所以加上这些。留作验收和候补的板子所在的仓库不取，测过的板子的别的版本也不取。

2 层的 62 块，4 层的 17 块，6 层的 4 块，其中 5 块有负片内电层；最早是 2015 年的，最新 2026 年。按层数分组，每组照 SHA-256 从小到大编号。

有 61 块看过以后不符合条件：许可证看不明白的 22 块，禁止商用或修改的 21 块，那个版本里没有板子的 12 块，没有钻孔文件的 5 块，几块板子混在一个文件夹里的 1 块。

另外排除了下面这些，都是在下载之前按仓库的说明判断的：

| 仓库 | 为什么不取 |
|---|---|
| WendyTeslaburger/WT-312、Mozzie-AU/LeafOBC-WafflePlate | 仿照别人的产品做的 |
| xundullah/W--Industry-and-Production-Grade-PCB-Design | 说明里写着是在公司任职时做的，仓库的许可证管不管得到，说不清 |
| aferodeveloper/Plumo-2D、aferodeveloper/ASR-2DF | 和留作验收的 V9 是同一个作者。先测它们，V9 就不能算没见过了 |
| theatrus/ledbrick | 看文件名和产品，和候补 W2 像是同一个作者 |
| nihospr01/OpenSpeechPlatform-2020B 里的载板 | 第一次盲测候补 3 的旧版本 |

## 查出了什么

第一轮用的是提交 `a80f3c6`，每块跑一次。

**转换的错误，1 处：**

| 问题 | 在哪块上 |
|---|---|
| 搁置（Shelve）的铺铜，铜皮还存在文件里，但 Altium 输出时没有。我们照样写成了铜 | X52，两面各一大片 |

**核对的误报，2 处，转换本身没有错：**

| 问题 | 在哪块上 |
|---|---|
| 原厂文件夹里混着以前输出的一套钻孔文件，坐标原点也不同，同一批孔算了两遍 | X1 |
| 一大片铺铜有两个孔自己碰到自己，修整图形时整片铜都丢了，报出 4972 mm² 的差异 | X82 |

**重灌以后才看得出来的错误，5 处。** 直接导出的制造文件不受影响，所以第一轮的结论是通过；用户改完板子一重灌，就会碰上。第一轮的证书里有线索：“重灌铺铜”一项写着 X56 的铜皮变了 57.3%，但只报了数，没有说是哪里。

| 问题 | 在哪些板子上 | 重灌后铜皮的出入，改正前后 |
|---|---|---|
| “无填充”的铺铜、网格状的铺铜，画出来的线没有写网络。别的铺铜绕开它们，整片地和焊盘断开 | X2、X56，盲测 B2 | X56 57.3% → 0.7% |
| 一整圈的禁止布线圆弧写成了空的，安装孔外面本来不铺铜的地方灌上了铜 | X3 等 11 块，以前的板子上还有 9 块 | X3 10.6% → 6.1% |
| 铺铜外框中间留的空洞被灌满 | X53、X79，盲测 D30 | X79 14.5% → 0.1% |
| 封装里自带的“铺铜挖空”没有写 | X14、X48、X52，以前的板子上还有 6 块 | 盲测 D38 8.2% → 1.7% |
| 铺铜离禁止布线的线、离板边该留多远，没有照 Altium 的办法，差 0.1–0.5 mm | 多数板子 | X53 1.7% → 0.3%，X47 3.6% → 1.9% |

现在证书会点出重灌以后变化大的地方，断开几处也按断成几块来数；原来整片地散开，只说“1 处”。剩下的出入，多半是 Altium 嫌太窄没有灌、客户端灌了的地方，重灌之前在铺铜属性里打开“制造优化”会接近得多。

**没有影响结论，但可以做得更好的，也一并改了：**

- **规则带得更全。** X7 是高压板，16 条“离别的网络 2.7 mm，挨着的两级除外”的间距规则写成 `Net = 'X'`，原来不认得。线长、差分对两根线的误差、等长组、层压结构，原来没有迁移，现在都带过去。
- **重灌以后断开的更少。** 设计者后来加的小铺铜，次序排在大片的地后面，全部重灌时会被地盖掉。现在按灌好的铜皮看出实际谁在先，照实际的次序写。X18 由断开 3 处减到 2 处。
- **反白的标签。** 分成几行的、靠下对齐的，原来变成了普通文字，现在照原样写。盲测 12 号一块就有 960 条。
- **提示只留要紧的。** Altium 新建板子时自带二十来条没有改过的规则，不再一条条地提醒；设计者改过的点名列出来。

每个问题都做成了测试。改完以后，这 83 块和以前测过的 76 块又全部用客户端跑了一遍，结论没有一块变差。规则也逐条查过：客户端照带过去的规则，在这 83 块上一共报了 22543 条违规，19706 条是原设计就有的，2491 条是两边量法不同，346 条是客户端查得更严，没有一条是转换带进来的。

**怎样认定原厂文件是别的版本。** 第一轮没有通过的 24 块都逐个查过，拿 PcbDoc 里的原始记录和原厂文件对照，说得出是哪里改过，才算别的版本，每块的理由写在下面。这些板子不管通过没通过，都没有换掉。

## 客户端自带的导入

61 块里，与原厂文件六样全部一致的 11 块，只差板框的另有 13 块。X28 导入以后没有生成工程，也没有报错，连试四次都一样。X1、X52 用改正以后的核对办法重新量过。其余的差在哪里：

| 哪一样不一致 | 块数 |
|---|---|
| 板框 | 35 |
| 丝印 | 18 |
| 开窗 | 17 |
| 铜层 | 15 |
| 连通性 | 11 |
| 钻孔 | 6 |

**有 11 块的连通性变了，** 也就是导进来就有短路：

| 原因 | 在哪块上 |
|---|---|
| 负片内电层没有给别的网络的过孔让开。在客户端里重建一次内电层，多半就好了 | X64、X67、X73 |
| 原设计去掉了内层上没有用的焊环，导进来又长了出来，碰到旁边的铜 | X72、X80、X81 |
| USB 座的 4 个槽孔变成了 1.4 mm、2.1 mm 的大圆孔，打穿了旁边的铜 | X74 |
| 搁置的铺铜写成了铜，和我们第一轮犯的错一样 | X52 |
| 铜层上的文字用了测试电脑上没有的字体，客户端换了别的字体来画，字变宽后碰到旁边的铜。装了这些字体的电脑上可能没有这个问题 | X10、X35、X56 |

另外有 27 块，器件描述或板上的文字与原来不同，多半是 ±、°、Ω、℃ 这类符号变成了问号，还有俄文。怎么量的、公不公平，见[和别的做法比一比](comparison.md)。

## 每块的结果

| 编号 | 板子 | 迁证，第一轮 | 改正以后 | 客户端自带的导入 | 核对了多少，或者为什么没法核对 |
|---|---|---|---|---|---|
| X1 | 电触觉界面的高压切换板 | 需要人工确认 | 通过 | 板框 | 2 层铜，286 个焊盘，98 个孔 |
| X2 | ESP32 游戏手柄 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：铺铜重新灌过：两面网格的边线挪了 0.2 mm 左右。孔、开窗、丝印全部一致 |
| X3 | STM32 外扩 SRAM 开发板 | 通过 | 通过 | 铜层 4 处；板框 | 2 层铜，342 个焊盘，179 个孔 |
| X4 | KNoT 物联网入门板 | 通过 | 通过 | 丝印 295 处 | 2 层铜，107 个焊盘，132 个孔 |
| X5 | uARM 机械臂控制板 | 通过 | 通过 | **全部一致** | 2 层铜，216 个焊盘，90 个孔 |
| X6 | 用电监测仪的采集板 | 通过 | 通过 | 板框 | 2 层铜，43 个焊盘，43 个孔 |
| X7 | 逆变器的栅极驱动板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：原厂顶层丝印多两处文字，PcbDoc 里没有。其余全部一致 |
| X8 | 河流泥沙传感器的红外发射板 | 通过 | 通过 | **全部一致** | 2 层铜，4 个焊盘，4 个孔 |
| X9 | 穿越机的 LED 灯板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：开窗的规则改过：原厂每边大 1.97 mil，PcbDoc 里是 4 mil。铜和孔全部一致 |
| X10 | 微型无人机的 ToF 测距板 | 通过 | 通过 | 短路 1 组；铜层 87 处；开窗 77 处；板框 | 2 层铜，140 个焊盘，98 个孔 |
| X11 | 水质 pH 测量板 | 通过 | 通过 | 铜层 142 处；板框 | 2 层铜，306 个焊盘，121 个孔 |
| X12 | 蓝牙音箱主板 | 通过 | 通过 | 板框 | 2 层铜，232 个焊盘，136 个孔 |
| X13 | 智能照明的通用控制板 | 通过 | 通过 | 板框 | 2 层铜，175 个焊盘，82 个孔 |
| X14 | 微型移动机器人 | 通过 | 通过 | 板框 | 2 层铜，720 个焊盘，336 个孔 |
| X15 | 遥控车的手柄板 | 通过 | 通过 | 钻孔 112 个只对上 107 个；板框 | 2 层铜，111 个焊盘，112 个孔 |
| X16 | MB102 面包板电源升级版 | 通过 | 通过 | 开窗 8 处；板框；丝印 50 处 | 2 层铜，229 个焊盘，156 个孔 |
| X17 | AS5600 磁编码器模块 | 通过 | 通过 | 板框；丝印 4 处 | 2 层铜，29 个焊盘，7 个孔 |
| X18 | 太阳能板自动清洁机的主板 | 通过 | 通过 | 钻孔 403 个只对上 400 个；板框 | 2 层铜，389 个焊盘，403 个孔 |
| X19 | 桌面微型反应器的控制板 | 通过 | 通过 | 开窗 36 处；板框；丝印 26 处 | 2 层铜，298 个焊盘，150 个孔 |
| X20 | ESP32-C2 节点板 | 通过 | 通过 | 板框 | 2 层铜，97 个焊盘，117 个孔 |
| X21 | 实验室电源的测量板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：108 个孔的孔径和一个过孔的位置都不同 |
| X22 | 水冷电脑的风扇控制器 | 通过 | 通过 | 开窗 34 处；板框 | 2 层铜，241 个焊盘，148 个孔 |
| X23 | PCB 尺子 | 通过 | 通过 | **全部一致** | 2 层铜，316 个焊盘，40 个孔 |
| X24 | 多协议智能家居网关 | 通过 | 通过 | 钻孔 250 个只对上 242 个；丝印 8 处 | 2 层铜，367 个焊盘，250 个孔 |
| X25 | 学生火箭的航电供电板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：原厂丝印没有板子四周的边框线。其余全部一致 |
| X26 | 荧光照明驱动板 | 通过 | 通过 | 钻孔 154 个只对上 153 个；板框 | 2 层铜，262 个焊盘，154 个孔 |
| X27 | 重画的 Arduino Uno R3 | 通过 | 通过 | 板框 | 2 层铜，323 个焊盘，191 个孔 |
| X28 | 睡眠环境监测仪 | 通过 | 通过 | 导入不了 | 2 层铜，208 个焊盘，82 个孔 |
| X29 | 20 W 功放板 | 通过 | 通过 | 开窗 1 处；丝印 100 处 | 2 层铜，99 个焊盘，66 个孔 |
| X30 | STM32F103 的 RFID 扩展板 | 通过 | 通过 | 板框；丝印 12 处 | 2 层铜，124 个焊盘，72 个孔 |
| X31 | 车载 CAN 网络的 ECU 载板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：PcbDoc 里全部焊盘和过孔都设成了盖油，原厂文件里都开着窗。铜、孔、丝印全部一致 |
| X32 | ThinkPad T420 键盘的蓝牙转接板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：PcbDoc 多一个过孔，旁边的铜和丝印改过 |
| X33 | 红外转 TTL 串口板 | 通过 | 通过 | 丝印 41 处 | 2 层铜，55 个焊盘，215 个孔 |
| X34 | 电动赛车的绝缘监测子板 | 通过 | 通过 | 板框 | 2 层铜，212 个焊盘，84 个孔 |
| X35 | altium_monkey 自带的示例板 SB0041B | 通过 | 通过 | 短路 1 组；铜层 14 处；开窗 4 处；丝印 16 处 | 2 层铜，167 个焊盘，89 个孔 |
| X36 | I2C 扩展板 | 通过 | 通过 | **全部一致** | 2 层铜，127 个焊盘，66 个孔 |
| X37 | 模块合成器 MIDICTRL 的接口板 | 通过 | 通过 | **全部一致** | 2 层铜，196 个焊盘，136 个孔 |
| X38 | nRF54L15 蓝牙温湿度气压节点 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：射频网络到地的间距规则改成了 0.2 mm，原厂的铺铜是按 0.15 mm 灌的。孔、开窗、丝印全部一致 |
| X39 | 弹珠轨道站的主控屏幕板 | 通过 | 通过 | 钻孔 315 个只对上 311 个；板框 | 2 层铜，155 个焊盘，315 个孔 |
| X40 | 自制电子宠物 | 通过 | 通过 | 板框 | 2 层铜，293 个焊盘，139 个孔 |
| X41 | 水质监测平台的 GPS 供电板 | 通过 | 通过 | 开窗 10 处；板框 | 2 层铜，28 个焊盘，20 个孔 |
| X42 | 飞线实验板 Bodge 10080 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：原厂有 284 个孔，PcbDoc 只有 141 个，铜、丝印都不同 |
| X43 | 10 路风扇控制器 TOUFU-FAN | 通过 | 通过 | 丝印 350 处 | 2 层铜，382 个焊盘，226 个孔 |
| X44 | 手持脉搏波仪的传感器板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：543 个孔有 25 个对不上，板框、丝印都不同 |
| X45 | TL494 降压电源 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：一个过孔挪了 0.28 mm。开窗、丝印全部一致 |
| X46 | 触摸传感器模块 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：器件和走线都挪过，板框也不同 |
| X47 | AX5043 无线收发模块 | 通过 | 通过 | 铜层 8 处；开窗 8 处；板框 | 2 层铜，169 个焊盘，112 个孔 |
| X48 | 蓝牙温湿度记录仪 | 通过 | 通过 | **全部一致** | 2 层铜，113 个焊盘，59 个孔 |
| X49 | 大学生方程式赛车的数据记录仪 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：三个过孔后来设成了盖油，板框宽了 0.1 mm。铜和孔全部一致 |
| X50 | 三舵机六足机器人 Penny | 通过 | 通过 | 开窗 32 处 | 2 层铜，121 个焊盘，77 个孔 |
| X51 | 音频编解码实验板 AudioLab | 通过 | 通过 | **全部一致** | 2 层铜，329 个焊盘，503 个孔 |
| X52 | 超级任天堂扩展口的引导板 21FX | 需要人工确认 | 需要人工确认 | 短路 1 组；铜层 60 处；开窗 32 处；板框 | 2 层铜，150 个焊盘，120 个孔 |
| X53 | 打印口声卡 | 通过 | 通过 | 开窗 2 处；板框 | 2 层铜，135 个焊盘，136 个孔 |
| X54 | 4 位译码器板 | 通过 | 通过 | 板框 | 2 层铜，302 个焊盘，203 个孔 |
| X55 | 传感器胶带 SensorTape 的主控板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：原厂机械层上多一个 0.25 × 0.2 mm 的小方块，每一层都叠加了它，PcbDoc 里没有。孔和丝印全部一致 |
| X56 | 通信板 | 通过 | 通过 | 短路 1 组；铜层 3 处 | 2 层铜，386 个焊盘，314 个孔 |
| X57 | UP5K FPGA 开发板 arise | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：36 个焊盘的孔径从 0.762 mm 改成了 0.9 mm。铜、开窗、丝印全部一致 |
| X58 | Olivetti M21 老电脑的 ISA 转接板 | 通过 | 通过 | **全部一致** | 2 层铜，322 个焊盘，260 个孔 |
| X59 | Buchla 合成器的供电母板 | 通过 | 通过 | 开窗 630 处；板框；丝印 20 处 | 2 层铜，199 个焊盘，442 个孔 |
| X60 | 蓝牙开门器的接口板 | 通过 | 通过 | 板框 | 2 层铜，41 个焊盘，53 个孔 |
| X61 | 本科课程设计的主板 | 通过 | 通过 | **全部一致** | 2 层铜，211 个焊盘，220 个孔 |
| X62 | 自动驾驶卡丁车的操作面板 | 通过 | 通过 | **全部一致** | 2 层铜，96 个焊盘，86 个孔 |
| X63 | 6502 计算机的数字输出卡 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：12 个过孔挪过，铺铜也不同 |
| X64 | 6502 计算机的 DAC 卡 | 通过 | 通过 | 短路 1 组；铜层 562 处 | 4 层铜，575 个焊盘，209 个孔 |
| X65 | 可穿戴传感平台的温度板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：9 个孔只对上 6 个，焊盘、走线都改过 |
| X66 | 可穿戴传感平台的振动反馈板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：24 个孔只对上 6 个，布线不同 |
| X67 | ThinkPad 701C 改装用的 eDP 转接板 | 通过 | 通过 | 短路 1 组；铜层 200 处；板框；丝印 15 处 | 4 层铜，231 个焊盘，86 个孔 |
| X68 | 边缘计算游戏板 | 通过 | 通过 | 铜层 5 处；板框 | 4 层铜，330 个焊盘，212 个孔 |
| X69 | 火箭飞控 CATS 的地面站 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：423 个孔只对上 287 个，板框也不同 |
| X70 | RP2350 多信号分析仪 | 通过 | 通过 | 铜层 45 处；板框；丝印 164 处 | 4 层铜，430 个焊盘，844 个孔 |
| X71 | CAN-FD 测试仪 | 通过 | 通过 | 开窗 10 处 | 4 层铜，516 个焊盘，394 个孔 |
| X72 | 音箱用的 PoE 供电板 | 通过 | 通过 | 短路 2 组；铜层 193 处；开窗 576 处；丝印 20 处 | 4 层铜，294 个焊盘，527 个孔 |
| X73 | 无刷电调 Infinity ESC | 通过 | 通过 | 短路 1 组；铜层 398 处；开窗 599 处；丝印 4 处 | 4 层铜，512 个焊盘，626 个孔 |
| X74 | DIP 封装的 RP2350 核心板 | 通过 | 通过 | 短路 1 组；钻孔 211 个只对上 207 个；丝印 920 处 | 4 层铜，372 个焊盘，211 个孔 |
| X75 | 智能眼镜的光谱探头板 | 通过 | 通过 | 开窗 4 处 | 4 层铜，60 个焊盘，14 个孔 |
| X76 | Open Speech Platform 的 DJB 板 | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：原厂顶层丝印没有四个安装孔外的圆圈。其余全部一致 |
| X77 | USB-C 串口调试板 USB-Cereal | 通过 | 通过 | 板框 | 4 层铜，225 个焊盘，111 个孔 |
| X78 | 多合一人体存在和空气传感器 | 通过 | 通过 | 板框 | 4 层铜，95 个焊盘，56 个孔 |
| X79 | 开源笔记本 OVT13 的摄像头转接板 | 通过 | 通过 | **全部一致** | 4 层铜，382 个焊盘，214 个孔 |
| X80 | 机器人 rae 的主板 | 通过 | 通过 | 短路 1 组；铜层 419 处；板框；丝印 53 处 | 6 层铜，2136 个焊盘，1817 个孔 |
| X81 | 四目相机板 OAK-FFC-4P-PoE | 通过 | 通过 | 短路 3 组；铜层 2203 处；开窗 812 处；板框；丝印 14 处 | 6 层铜，1557 个焊盘，1202 个孔 |
| X82 | AM625 核心模块的测试板 | 有差异：连通性、铜层 | 需要人工确认 | — | 原厂文件是别的版本：844 个孔有 14 个对不上，插座 J201 换过 |
| X83 | 生物电放大板 Luchador | 需要人工确认 | 需要人工确认 | — | 原厂文件是别的版本：铺铜重新灌过：两面丝印上的网格整体错开，铜皮有细小的出入。孔和开窗全部一致 |

## 清单

共 83 块，425 MB，大小包括板子和原厂文件。日期是这个版本的板子提交到 GitHub 的时间，设计时间可能更早。下载用的文件清单和校验值在 `tests/blind3.toml` 里。

| 编号 | 板子 | 铜层 | 许可证 | 大小 | 日期 |
|---|---|---|---|---|---|
| X1 | [电触觉界面的高压切换板](https://github.com/aid-lab-org/eTactileKit/blob/936c6c087520ae99111eb3a9a2ddfbaaef915f99/1_Hardware/02_PCB_Designs/02_Switching_PCB_HV513/switch_board.PcbDoc)<br>aid-lab-org/eTactileKit | 2 | CC-BY-SA-4.0 | 2.9 MB | 2026-04 |
| X2 | [ESP32 游戏手柄](https://github.com/Quinlan-S/ESP32-Gamepad/blob/79943f72f4b68d32b95e52e2e9a94325803c8194/Controller%20PCB%20and%20CAD%20files/Copy%20of%20PCB1.PcbDoc)<br>Quinlan-S/ESP32-Gamepad | 2 | GPL-3.0 | 3.0 MB | 2024-04 |
| X3 | [STM32 外扩 SRAM 开发板](https://github.com/Hitajadhav1234/STM32_External_SRAM_Board/blob/a79fe0f1dcd9d066680721444dd8fbdb3ebe5158/RAM_BOARD.PcbDoc)<br>Hitajadhav1234/STM32_External_SRAM_Board | 2 | MIT | 2.8 MB | 2026-07 |
| X4 | [KNoT 物联网入门板](https://github.com/CESARBR/knot-hardware-pcbs/blob/ed73f28dcb57e06e5da1f1a7cb53ad61ee7906cc/KNoT_Thing/KNoT_Thing_Starter_Board/cads/KNoT_Thing_Starter_Board.PcbDoc)<br>CESARBR/knot-hardware-pcbs | 2 | BSD-2-Clause | 8.7 MB | 2018-02 |
| X5 | [uARM 机械臂控制板](https://github.com/abstractguy/TSO_project/blob/a0db3a619e3d118faffdf4d5658a2c87cbec7a79/electronics/uARM.PcbDoc)<br>abstractguy/TSO_project | 2 | BSD-2-Clause | 3.7 MB | 2021-05 |
| X6 | [用电监测仪的采集板](https://github.com/coderbunker/energy-monitor/blob/690a5f634b03f4ff837c43afae99c739b15d012d/Altium%20PCB/MonitoringIOT/AT%20long%20bus%20%2813.3%20x%204.2%20inches%29.PCBDOC)<br>coderbunker/energy-monitor | 2 | GPL-3.0 | 3.6 MB | 2019-10 |
| X7 | [逆变器的栅极驱动板](https://github.com/hildogjr/easyinverter/blob/ebaa60dc22313634c4b9b348f093298e8b6c6b90/prj%20v2%20%5BLuis%5D/GateDriver%20board/GateDriver_board_pcb.PcbDoc)<br>hildogjr/easyinverter | 2 | GPL-3.0 | 6.4 MB | 2019-05 |
| X8 | [河流泥沙传感器的红外发射板](https://github.com/rivertechlabs/suspendedsedimentsensor/blob/ffd89ee47c0a6e2cbd5ed88443d09b68fa0a9a1f/PCB/IRDiode/IRDiode.PcbDoc)<br>rivertechlabs/suspendedsedimentsensor | 2 | AGPL-3.0 | 0.8 MB | 2022-08 |
| X9 | [穿越机的 LED 灯板](https://github.com/Kian-Wee/75x_LED/blob/9c5ebd5978435b107dc127ff88721046eb8234f8/PCB.PcbDoc)<br>Kian-Wee/75x_LED | 2 | MIT | 2.1 MB | 2022-02 |
| X10 | [微型无人机的 ToF 测距板](https://github.com/ETH-PBL/Matrix_ToF_Drones/blob/f325756d447557add763e75db955d5f78b9d1381/Hardware/TofDeck/Deck.PcbDoc)<br>ETH-PBL/Matrix_ToF_Drones | 2 | GPL-3.0 | 2.7 MB | 2023-10 |
| X11 | [水质 pH 测量板](https://github.com/obitvn/8ms-esp32-pH-water/blob/66c270d2410ab7567dc4c12185a037f0a479ed4a/hardware/Only_pH.PcbDoc)<br>obitvn/8ms-esp32-pH-water | 2 | MIT | 6.1 MB | 2022-02 |
| X12 | [蓝牙音箱主板（BM83 加 TPA3116）](https://github.com/connor-carlisle/bm83-tpa3116-bluetooth-speaker/blob/111ee02dddefabcdc415838cd7309e3e8e48b2ee/altium/PCB1.PcbDoc)<br>connor-carlisle/bm83-tpa3116-bluetooth-speaker | 2 | MIT | 6.0 MB | 2026-04 |
| X13 | [智能照明的通用控制板](https://github.com/casa-inteligente/bolsaDePesquisa/blob/e70049df21f8eae868e6a70d4ebb9f67340e6e99/Hardware/pcb_universal/pcb.PcbDoc)<br>casa-inteligente/bolsaDePesquisa | 2 | GPL-3.0 | 4.1 MB | 2017-09 |
| X14 | [微型移动机器人](https://github.com/paulomarconi/IEA_Robotics/blob/2ada01db74990e669395a841914b54366d1ad8fd/IEA_uRobots_v2/hardware/IEA_uRobots_v2.PcbDoc)<br>paulomarconi/IEA_Robotics | 2 | CERN-OHL-W-2.0 | 6.3 MB | 2025-07 |
| X15 | [遥控车的手柄板](https://github.com/shubhmp1/rc-car-project/blob/fd705fe462e13008151ca53ecbf0d24d2bf69228/hardware/pcb/RC_Remote/RC_Remote.PcbDoc)<br>shubhmp1/rc-car-project | 2 | MIT | 1.7 MB | 2026-08 |
| X16 | [MB102 面包板电源升级版](https://github.com/MarcosCarballoV/MB102_Upgrade/blob/416e6a6a765aeb8e5507085e9011e2e2df1d154a/MB102_Upgrade.PcbDoc)<br>MarcosCarballoV/MB102_Upgrade | 2 | MIT | 4.4 MB | 2024-09 |
| X17 | [AS5600 磁编码器模块](https://github.com/S-LABc/AMS-AS5600-AS5601-Sensors-Board/blob/3ec4d504d92eeb0f5a8a1ebe03cfb73d125a1454/AS5600_AS5601/AS5600_AS5601.PcbDoc)<br>S-LABc/AMS-AS5600-AS5601-Sensors-Board | 2 | MIT | 1.6 MB | 2022-11 |
| X18 | [太阳能板自动清洁机的主板](https://github.com/stevenperez2057/Smart-solar-cleaner-altium_firmware/blob/deefb77aa3ca08588744d47be4ea44027b8aaafc/hardware/Auto-Solar-Cleaner/SOLAR_CLEANER_PCB.PcbDoc)<br>stevenperez2057/Smart-solar-cleaner-altium_firmware | 2 | MIT | 5.9 MB | 2026-02 |
| X19 | [桌面微型反应器的控制板](https://github.com/mmattice/microlab-pcb/blob/ed28284036bf5fc16af63291caec07cc1aba2e82/src/microlab.PcbDoc)<br>mmattice/microlab-pcb | 2 | GPL-3.0 | 1.6 MB | 2018-07 |
| X20 | [ESP32-C2 节点板](https://github.com/UsefulElectronics/esp32c2-node-board/blob/0a2351583e64ec3268476c6d0b7e7521bd8212db/esp-node/esp-node.PcbDoc)<br>UsefulElectronics/esp32c2-node-board | 2 | MIT | 2.2 MB | 2023-01 |
| X21 | [实验室电源的测量板](https://github.com/RodrigoChe/fonte_de_bancada/blob/01c7c07635e8266002918023ba7fbf5d60888cc4/monitor_fonte/PCB_Altium/PCB_INSTRUMENTATION_VSOURCE/PCB_INST_FONTE.PcbDoc)<br>RodrigoChe/fonte_de_bancada | 2 | MIT | 3.4 MB | 2024-03 |
| X22 | [水冷电脑的风扇控制器](https://github.com/jpjporto/Fan-Controller/blob/604546997fec0ea24559ef1d438ef8be38eccd9f/PCB/WC_Board/WC_Board.PcbDoc)<br>jpjporto/Fan-Controller | 2 | GPL-3.0 | 1.5 MB | 2016-07 |
| X23 | [PCB 尺子（Sigfox 版）](https://github.com/jmarcelino/SigfoxPCBruler/blob/3ce40c84a98fd9ab0b4102a05d2353c9d7a2d768/design/SIGFOX-PCB-RULER.PcbDoc)<br>jmarcelino/SigfoxPCBruler | 2 | CC-BY-SA-4.0 | 3.4 MB | 2016-10 |
| X24 | [多协议智能家居网关](https://github.com/acvigue/ESPHomeHub/blob/7e0057b678d58a0bd49de96d30a5204f73598194/homehub_pcb/SRC-ESP32-HomeHub-A.10/PCB1.PcbDoc)<br>acvigue/ESPHomeHub | 2 | GPL-3.0 | 6.9 MB | 2023-07 |
| X25 | [学生火箭的航电供电板](https://github.com/cheehieu/usc-rpl-avionics-power/blob/b3e8cd04e7fe1ff36c59e6c5e662ead32733117a/hw/power/lipo_board.PcbDoc)<br>cheehieu/usc-rpl-avionics-power | 2 | GPL-2.0 | 0.7 MB | 2015-02 |
| X26 | [荧光照明驱动板](https://github.com/iowlabs/FluOpti/blob/97847851c2a9ce9c1f947a45c7319152e054867e/hardware/miniFOdriver_V1.0/PCB1.PcbDoc)<br>iowlabs/FluOpti | 2 | MIT | 3.8 MB | 2023-12 |
| X27 | [重画的 Arduino Uno R3](https://github.com/kaustubhshan27/arduino-uno-rev-3-clone/blob/3e47f5128bf80d97bab0afd3ecb94e52639d8a86/28pins_Project_V1I1/28pins_Project_V1I1_PCB.PcbDoc)<br>kaustubhshan27/arduino-uno-rev-3-clone | 2 | GPL-3.0 | 6.2 MB | 2020-09 |
| X28 | [睡眠环境监测仪](https://github.com/OxMarco/Quiesco/blob/5e8502431182724ae485ed6d9f925529acc041f1/hardware/pcb-jst-sh/source/L-1K1W1007851A.PcbDoc)<br>OxMarco/Quiesco | 2 | GPL-3.0 | 8.4 MB | 2026-10 |
| X29 | [20 W 功放板](https://github.com/nucleoduro/20W_DEATHSOUND/blob/6125a4fb2772f29074386746a568198aa66e2e8f/Power%20Amp.PcbDoc)<br>nucleoduro/20W_DEATHSOUND | 2 | GPL-2.0 | 2.2 MB | 2015-06 |
| X30 | [STM32F103 的 RFID 扩展板](https://github.com/wazzapsenk/RFID-Shield-for-STM32F103-Uno/blob/74ed961c4ce49fd6ba357d99c75ff70f09ce7447/Shield_PCB.PcbDoc)<br>wazzapsenk/RFID-Shield-for-STM32F103-Uno | 2 | MIT | 2.8 MB | 2022-06 |
| X31 | [车载 CAN 网络的 ECU 载板](https://github.com/dobuuphuoc/automotive-multi-ecu-can-network/blob/e2af1a50121013c2696bdd117ce70ab7ee923deb/Thesis/ECU_Carrier_Board/ECU_Carrier_PCB.PcbDoc)<br>dobuuphuoc/automotive-multi-ecu-can-network | 2 | MIT | 2.2 MB | 2026-11 |
| X32 | [ThinkPad T420 键盘的蓝牙转接板](https://github.com/orbitinstasis/T420_KB_BLE/blob/7cf95391774883e337dbd82561abc0fd30fd518b/PCB/Lenovo_Scanner%20t32.PcbDoc)<br>orbitinstasis/T420_KB_BLE | 2 | Apache-2.0 | 1.8 MB | 2022-11 |
| X33 | [红外转 TTL 串口板](https://github.com/a1aw/IrDA2TTLBoard/blob/f0f1382a33ff23bb82594a075fcc5b4f5074a39f/IrDA2TTLBoard.PcbDoc)<br>a1aw/IrDA2TTLBoard | 2 | CC-BY-SA-4.0 | 1.8 MB | 2023-04 |
| X34 | [电动赛车的绝缘监测子板](https://github.com/QUT-Motorsport/QUTMS_IMD/blob/1e9b6c36c18b63065b8453737551db884d12f5b3/Hardware/QUTMS-SHDN-IMD-V00/SHDN-IMD-S00-V00-IMDDaughter.PcbDoc)<br>QUT-Motorsport/QUTMS_IMD | 2 | MIT | 3.9 MB | 2020-07 |
| X35 | [altium_monkey 自带的示例板 SB0041B](https://github.com/wavenumber-eng/altium_monkey/blob/755ff60b58d7603562271f64b2745ebee89fd173/examples/assets/projects/goomba/input/SB0041B.PCBDOC)<br>wavenumber-eng/altium_monkey | 2 | AGPL-3.0 | 3.9 MB | 2026-04 |
| X36 | [I2C 扩展板](https://github.com/omerclkc/i2c-shield-pcb-design/blob/23bf7d783127ca29da57795100b1ddd31a570a97/I2C_Shield.PcbDoc)<br>omerclkc/i2c-shield-pcb-design | 2 | MIT | 2.3 MB | 2026-09 |
| X37 | [模块合成器 MIDICTRL 的接口板](https://github.com/noelvissers/nusynths-midictrl-hardware/blob/06ea51ed9057d23946fc540b11e9c2f619e93616/midictrl-connector-board/NU-SYNTHS_MIDICV_CONN_8HP.PcbDoc)<br>noelvissers/nusynths-midictrl-hardware | 2 | CERN-OHL-S-2.0 | 4.1 MB | 2026-03 |
| X38 | [nRF54L15 蓝牙温湿度气压节点](https://github.com/phucphamdo/BLE_Env_Node_nRF54L15/blob/f117dfa6e4dd559394b46dbf457a79e7f89eb93d/03_PCB_Design/Main_PCB.PcbDoc)<br>phucphamdo/BLE_Env_Node_nRF54L15 | 2 | MIT | 2.2 MB | 2026-12 |
| X39 | [弹珠轨道站的主控屏幕板](https://github.com/JovankaBry/Marble-Station-ESP32/blob/95f57ed85f1b9e1c4aef1edfc03ddcd0d6cc016b/pcb/Altium%20Designer/Master_Screen/V1.00/PCB_Master_Screen.PcbDoc)<br>JovankaBry/Marble-Station-ESP32 | 2 | MIT | 6.8 MB | 2025-11 |
| X40 | [自制电子宠物](https://github.com/p4nic4ttack/diy-tamagotchi/blob/647575f63e14998242b02b7ab42ba78521d938bb/pcb-design-Altium/Sources/PCB1.PcbDoc)<br>p4nic4ttack/diy-tamagotchi | 2 | GPL-3.0 | 2.9 MB | 2022-09 |
| X41 | [水质监测平台的 GPS 供电板](https://github.com/nkinar/WaterWatcher/blob/79570e4fefe26fb61cee87d37aa9a17832903bcb/electronic/gps-power-pcb/gps_power.PcbDoc)<br>nkinar/WaterWatcher | 2 | GPL-3.0 | 1.0 MB | 2021-04 |
| X42 | [飞线实验板 Bodge 10080](https://github.com/vincent-himpe/BodgeBoards/blob/5b9af378f295b45c1ddbe0ebcf2f44c2f4f7a12f/CAD/Bodge10080.PcbDoc)<br>vincent-himpe/BodgeBoards | 2 | CC0-1.0 | 3.7 MB | 2025-02 |
| X43 | [10 路风扇控制器 TOUFU-FAN](https://github.com/knightsam1991/TOUFU-FAN-Controller/blob/49b9c52ee37553478bdae95fd8f57e564345d305/hardware/TOUFU_FAN_NET.PcbDoc)<br>knightsam1991/TOUFU-FAN-Controller | 2 | MIT | 14.1 MB | 2026-12 |
| X44 | [手持脉搏波仪的传感器板](https://github.com/skyfall133/PPG_handheld_device/blob/bf90cb0203f7e0df1af198531c590c9045f0f0a5/PPG_sensor/PPG_sensor.PcbDoc)<br>skyfall133/PPG_handheld_device | 2 | MIT | 7.3 MB | 2026-01 |
| X45 | [TL494 降压电源](https://github.com/dw-debug/buck-converter/blob/19170c0fd19882cffe92a3585984363ba945e3cd/hardware/PCB1.PcbDoc)<br>dw-debug/buck-converter | 2 | CERN-OHL-P-2.0 | 11.6 MB | 2026-10 |
| X46 | [触摸传感器模块](https://github.com/FizzyStudio/SENZ005_Touch_Sensor/blob/dfdabf106ccfa3120553a5e6e9472bd59bcb979a/pcb/0030.PcbDoc)<br>FizzyStudio/SENZ005_Touch_Sensor | 2 | Apache-2.0 | 0.6 MB | 2017-07 |
| X47 | [AX5043 无线收发模块](https://github.com/2ftg/AX5043_module/blob/fcf1455315a03a2d5af3614fcd71cd7cf20402fe/AX5043_module_pcb.PcbDoc)<br>2ftg/AX5043_module | 2 | MIT | 1.6 MB | 2018-03 |
| X48 | [蓝牙温湿度记录仪](https://github.com/r00li/RTemp/blob/360a425bfe65669d2ce083c435e0b1f0342d84df/Altium%20project/BLETemp.PcbDoc)<br>r00li/RTemp | 2 | GPL-3.0 | 1.3 MB | 2019-08 |
| X49 | [大学生方程式赛车的数据记录仪](https://github.com/mkowalik/AGHRacing2016/blob/475f24fd9be7dd3ddb614dc5a1f4cea0c51ed7e3/PCB_Telemetry_2016/DataLogger/PCB3_factory.PcbDoc)<br>mkowalik/AGHRacing2016 | 2 | GPL-3.0 | 5.1 MB | 2016-08 |
| X50 | [三舵机六足机器人 Penny](https://github.com/ssloy/penny/blob/1f625c80dc6cb7674f805e79ac3feea242970b6b/hardware/motherboard/penny.PcbDoc)<br>ssloy/penny | 2 | WTFPL | 0.8 MB | 2020-02 |
| X51 | [音频编解码实验板 AudioLab](https://github.com/almondsun/audiolab/blob/087a2bbda927a61997f6227c2e3074b8d02935aa/hardware/altium/project/AudioLab.PcbDoc)<br>almondsun/audiolab | 2 | Apache-2.0 | 6.3 MB | 2026-05 |
| X52 | [超级任天堂扩展口的引导板 21FX](https://github.com/defparam/21FX/blob/ff1ed217e2c1b98e9c33cb4563d1e79b6b205cbb/altium/snes_hook.PcbDoc)<br>defparam/21FX | 2 | GPL-3.0 | 2.8 MB | 2016-02 |
| X53 | [打印口声卡（OPL2LPT 重新设计的简化版）](https://github.com/zjuyzj/OPL2LPT-Replica/blob/6836dbe2aa191b288b7972784181392109ceb180/pcb/PCB.PcbDoc)<br>zjuyzj/OPL2LPT-Replica | 2 | MIT | 14.1 MB | 2021-07 |
| X54 | [4 位译码器板](https://github.com/zongr-ce/PCB_Design/blob/918ee37707c9a64c78ff8627b9c2945b8d3fa8c2/Altium_Designer/4bit_decoder/4bit_decoder.PcbDoc)<br>zongr-ce/PCB_Design | 2 | CC0-1.0 | 3.0 MB | 2025-10 |
| X55 | [传感器胶带 SensorTape 的主控板](https://github.com/ResEnv/SensorTape/blob/ed9f056978447a4fd45e659854b1aa4758d5ef97/Master_hw/PCB_SensorTapeMaster_v1.PcbDoc)<br>ResEnv/SensorTape | 2 | MIT | 1.1 MB | 2015-10 |
| X56 | [通信板](https://github.com/iDiontep/resume/blob/e84cdbb8fee4e6035be083f0ad514b66400afa09/communication.PcbDoc)<br>iDiontep/resume | 2 | MIT | 6.1 MB | 2025-05 |
| X57 | [UP5K FPGA 开发板 arise](https://github.com/pcossutta/arise/blob/17b96516855b408b99f6404ee5e960ba853691ab/altium/FPGA.PcbDoc)<br>pcossutta/arise | 2 | CC0-1.0 | 3.7 MB | 2020-11 |
| X58 | [Olivetti M21 老电脑的 ISA 转接板](https://github.com/ijsf/hw-pcb-olivetti-riser/blob/b1cb649b5df33ac56e116b918ce4df1775462b4c/Riser.PcbDoc)<br>ijsf/hw-pcb-olivetti-riser | 2 | GPL-3.0 | 1.2 MB | 2023-12 |
| X59 | [Buchla 合成器的供电母板](https://github.com/auxren/BuchlaBusBoardPSU/blob/096fcd6db84fa81b3618c45b1b0303c7d684217a/Buchla%20Bus%20Board%20PSU/Buchla6PosDist.PcbDoc)<br>auxren/BuchlaBusBoardPSU | 2 | MIT | 4.5 MB | 2016-12 |
| X60 | [蓝牙开门器的接口板](https://github.com/kmkaa/Door-unlocker/blob/82448810e254015b952ac80899c47d382b5168ab/Connector_Board.PcbDoc)<br>kmkaa/Door-unlocker | 2 | MIT | 0.9 MB | 2026-10 |
| X61 | [本科课程设计的主板](https://github.com/Tlalvani/GammaJuniorDesign/blob/92df0f3ea0359b20b80842caf94b8a317338aa96/hardware-electrical/main_board/main_board.PcbDoc)<br>Tlalvani/GammaJuniorDesign | 2 | MIT | 6.6 MB | 2022-10 |
| X62 | [自动驾驶卡丁车的操作面板](https://github.com/mlab-upenn/gokart-mechatronics/blob/5fe1a8e44a1c12fb4b43704a68fcceab97ba2189/Circuit%20Board/PCB%20User%20Inteface%20V1/User%20Interface.PcbDoc)<br>mlab-upenn/gokart-mechatronics | 2 | MIT | 1.1 MB | 2023-04 |
| X63 | [6502 计算机的数字输出卡](https://github.com/TerryAbs/ABSDataSystems/blob/a196ab81629813ae38af5d3c7033d773c3360701/Altium/ProjectFiles/Digital_Output_Card/Digital_Output_PCB.PcbDoc)<br>TerryAbs/ABSDataSystems | 4，其中 2 层负片 | MIT | 4.4 MB | 2026-12 |
| X64 | [6502 计算机的 DAC 卡](https://github.com/TerryAbs/ABSDataSystems/blob/6f6c2ea544874621265399182abdb39df3e4d08c/Altium/ProjectFiles/DAC_IO_Card/DAC_PCB.PcbDoc)<br>TerryAbs/ABSDataSystems | 4，其中 2 层负片 | MIT | 3.9 MB | 2025-10 |
| X65 | [可穿戴传感平台的温度板](https://github.com/Sens-Wear/hardware/blob/38ca486f9c11d28f2237f2dba5ff28e7f0918d4d/SensWear-V1R1-Temperature/PCB/SensWear-V1R1-Temperature.PcbDoc)<br>Sens-Wear/hardware | 4 | MIT | 1.6 MB | 2026-06 |
| X66 | [可穿戴传感平台的振动反馈板](https://github.com/Sens-Wear/hardware/blob/38ca486f9c11d28f2237f2dba5ff28e7f0918d4d/SensWear-V1R1-Haptic/PCB/SensWear-V1R1-Haptic.PcbDoc)<br>Sens-Wear/hardware | 4 | MIT | 1.8 MB | 2026-06 |
| X67 | [ThinkPad 701C 改装用的 eDP 转接板](https://github.com/basketofkittens/framework701c/blob/3fb4e528042423c883119a16fac78cbb23e9fa17/PCB/eDP%20Adapter/eDP%20Adapter.PcbDoc)<br>basketofkittens/framework701c | 4，其中 2 层负片 | MIT | 1.4 MB | 2023-06 |
| X68 | [边缘计算游戏板（课程项目）](https://github.com/jjfrank0324/IoT_Edge-computing_Game_Board/blob/a663f11b61b7452b28df7edc7dcf86b34879a885/ESE516_PCB.PcbDoc)<br>jjfrank0324/IoT_Edge-computing_Game_Board | 4 | MIT | 4.9 MB | 2021-03 |
| X69 | [火箭飞控 CATS 的地面站](https://github.com/catsystems/cats-hardware/blob/c5493d0229d927366bfa88d68a4df936d3d6ce2f/CATS-GS/CATS-GS.PcbDoc)<br>catsystems/cats-hardware | 4 | GPL-3.0 | 10.3 MB | 2023-06 |
| X70 | [RP2350 多信号分析仪](https://github.com/nivuciis/Multi-Signal-Analyzer-Hardware/blob/4252125777a62a6fa7ee50b9ec844d330542d44c/logic_analyzer_P1/logic_analyzer_P1/Edge_logic_analyzer.PcbDoc)<br>nivuciis/Multi-Signal-Analyzer-Hardware | 4 | CERN-OHL-P-2.0 | 8.4 MB | 2026-10 |
| X71 | [CAN-FD 测试仪](https://github.com/Alifizz01/automotive-pcb-portfolio/blob/a3d2df18db889bd6b6122731953f0e544cfd1557/02-CAN-Test-Runner/hardware/CAN_Test_Runner.PcbDoc)<br>Alifizz01/automotive-pcb-portfolio | 4 | MIT | 5.5 MB | 2026-09 |
| X72 | [音箱用的 PoE 供电板](https://github.com/hornej/beovox-poe/blob/5f0423f8d7481ef6da47685eb1298e6548fbbe10/pcb-files/beovox-poe.PcbDoc)<br>hornej/beovox-poe | 4 | MIT | 7.7 MB | 2026-05 |
| X73 | [无刷电调 Infinity ESC](https://github.com/raphaelchang/infinity-hardware/blob/f159a560e50c54d3b6c2b72cbc3fc646e23ae1e5/ESC/ESC.PcbDoc)<br>raphaelchang/infinity-hardware | 4，其中 2 层负片 | LGPL-3.0 | 7.7 MB | 2016-11 |
| X74 | [DIP 封装的 RP2350 核心板](https://github.com/vincent-himpe/DIP2350/blob/2d16a6859865fb2526bcf292aeaf06d79a07d8cc/CAD/DIP2350.PcbDoc)<br>vincent-himpe/DIP2350 | 4 | CC0-1.0 | 8.5 MB | 2025-05 |
| X75 | [智能眼镜的光谱探头板](https://github.com/M1RK02/LumiaGlasses/blob/226a3ea12860d31db50f4bddb3cd66852a79b106/altium/Lumos_Probe.PcbDoc)<br>M1RK02/LumiaGlasses | 4 | MIT | 1.2 MB | 2026-06 |
| X76 | [Open Speech Platform 的 DJB 板](https://github.com/nihospr01/OpenSpeechPlatform-2020B/blob/a4f0420bb6b02443be49eb8803c3143ccf09e5f9/Hardware/DJB%20%28Digital%20BTE-RIC%29/djb_v2/djb_v2_rigid/djb_v2_rigid.PcbDoc)<br>nihospr01/OpenSpeechPlatform-2020B | 4 | BSD-2-Clause | 3.0 MB | 2019-12 |
| X77 | [USB-C 串口调试板 USB-Cereal](https://github.com/suddenabnormalsecrets/usb-cereal/blob/7e271267d8a0f584d37ff979022955b31a461954/ecad/cereal-pcb.PcbDoc)<br>suddenabnormalsecrets/usb-cereal | 4 | Apache-2.0 | 3.8 MB | 2021-07 |
| X78 | [多合一人体存在和空气传感器](https://github.com/M1RK02/OmniSensor/blob/98d28c6bd08a44242192f1212941db8169e8e00b/hardware/altium/OmniSensor.PcbDoc)<br>M1RK02/OmniSensor | 4 | MIT | 2.2 MB | 2026-09 |
| X79 | [开源笔记本 OVT13 的摄像头转接板](https://github.com/OV-Tech-GmbH/OVT13/blob/f6d378eed0184d74518134ae92aaef7a660273ae/01_Electronics/02_Webcam/WCAM-BREAKOUT-PCB-R01/PCB/WCAM-BREAKOUT-PCB-R01.PcbDoc)<br>OV-Tech-GmbH/OVT13 | 4 | CERN-OHL-S-2.0 | 4.5 MB | 2024-03 |
| X80 | [机器人 rae 的主板](https://github.com/luxonis/oak-hardware/blob/dd9cbadd5c7f4ad953fb45762a9434b5286aaaf4/DM3370_RAE/PCB/DM3370.PcbDoc)<br>luxonis/oak-hardware | 6 | MIT | 33.0 MB | 2023-09 |
| X81 | [四目相机板 OAK-FFC-4P-PoE](https://github.com/luxonis/oak-hardware/blob/db6141ed7b546e0106b25a847605d804b8b0606f/NG2093_OAK-FFC-4P-POE/PCB/NG2093.PcbDoc)<br>luxonis/oak-hardware | 6 | MIT | 30.5 MB | 2023-07 |
| X82 | [AM625 核心模块的测试板](https://github.com/joshbrew/PunyPi/blob/940615d14a78fdcc81fb193d1f3f8b76be551c7b/AM625_Test_Board_Altium/V_1/PCB/PCB%20SOM%20AM625.PcbDoc)<br>joshbrew/PunyPi | 6 | GPL-3.0 | 21.1 MB | 2024-02 |
| X83 | [生物电放大板 Luchador（Google X 的 Amber 项目）](https://github.com/ep-infosec/50_google_x-amber/blob/8c61ee67c41ce66d47570ee9cf6b28499b7a3da5/hardware/electronic/bioamp/gerbers/Pcb/Luchador%20Pcb.PcbDoc)<br>ep-infosec/50_google_x-amber | 6，其中 1 层负片 | CC-BY-4.0 | 13.6 MB | 2022-12 |

**自己重做一遍。** 每个文件都固定在一个提交上，下载后核对校验值：

```bash
portproof fetch --cases-file tests/blind3.toml X1
portproof migrate cases/X1/switch_board.PcbDoc --gerber cases/X1/gerber
```
