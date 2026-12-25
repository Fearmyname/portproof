# 第二次盲测：另外 60 块没见过的公开板子

**验收的 20 块通过 14 块，这是对外的成绩。** 同样的 20 块，客户端自带的导入有 2 块全部一致。每块的结果见[下面](#验收的-20-块结果)。清单是 2026-12-24 列出的，同一天测完了先测的 40 块；第二天又[加测了 83 块](blind-test-3.md)找问题，改完以后才下载、验收，板子和规则都没有变。

| | 没有为它们改过的版本 | 照着查出的问题改正以后 |
|---|---|---|
| 先测的 40 块 | 通过 18 块，16 块需要人工确认，5 块有差异，1 块读不了 | 通过 28 块，11 块需要人工确认，1 块读不了 |
| **验收的 20 块** | **通过 14 块**，4 块需要人工确认，2 块有差异 | 通过 20 块 |

40 块里有 28 块，原厂文件和板子是同一个版本。这 28 块第一轮通过 18 块，改正以后全部通过。其余 12 块通过不了，原因不在转换上：

- 11 块放在一起的原厂文件是别的版本，没有东西可以作证，结论只能是“需要人工确认”；
- 1 块（D7）仓库里的 PcbDoc 本来就是坏的，2 MB 全是 0。

**右边一列不是对外的成绩。** 程序正是照着这些板子查出的问题改的，它们已经不算没见过的板子了。

## 验收的 20 块：结果

2026-12-25 测的，用的是已经推送的提交 `40336b8` 和嘉立创EDA 4.1.128。每块只跑一次，没有重跑过。**通过 14 块；** 没通过的 6 块里，3 块是转换的错误（V14、V20、W2），3 块是核对太严（V7、V12、V18）。转换有错的，没有一块得到“通过”。

同样的 20 块，客户端自带的导入也各跑了一次：与原厂文件全部一致的 2 块（V1、V6），只差板框的 1 块，导进来就有短路的 5 块。有一处它做得比我们好：W2 的 30 个安装孔，它一个不少。

| 编号 | 板子 | 迁证 | 客户端自带的导入 | 核对了多少，或者差在哪里 |
|---|---|---|---|---|
| V1 | 吉他效果器 Sexy Rodent | **通过** | **全部一致** | 2 层铜，162 个焊盘，331 个孔 |
| V2 | IRIS 红外成像机的限位开关板 | **通过** | 板框 | 2 层铜，17 个焊盘，5 个孔 |
| V6 | 3D 打印机的供电板 | **通过** | **全部一致** | 2 层铜，53 个焊盘，17 个孔 |
| V7 | 车载音乐控制器 | 需要人工确认 | 短路 1 组；钻孔 121 个只对上 119 个；板框；丝印 107 处 | 核对太严：一段反白的字，引号的位置差几十微米，刚好超出 50 µm |
| V8 | 电机驱动测量系统的电流传感器板 | **通过** | 铜层 15 处；开窗 48 处；板框；丝印 4 处 | 2 层铜，113 个焊盘，58 个孔 |
| V9 | nRF52832 蓝牙开发板 | **通过** | 开窗 240 处；丝印 13 处 | 4 层铜，233 个焊盘，164 个孔 |
| V10 | PCB 设计教程的示例板 | **通过** | 短路 1 组；铜层 115 处；开窗 214 处；板框 | 4 层铜，136 个焊盘，109 个孔 |
| V11 | HERON 立方星的载荷 LED 板 | **通过** | 开窗 107 处；板框 | 4 层铜，155 个焊盘，75 个孔 |
| V12 | 开源婴儿保温箱的主板 | 需要人工确认 | 开窗 34 处；钻孔 956 个只对上 953 个；丝印 286 处 | 核对太严：Altium 把大号字的曲线拆得较粗，有 1 处超出 50 µm |
| V13 | 音频设备的电位器自动化板 | **通过** | 丝印 3 处 | 4 层铜，138 个焊盘，78 个孔 |
| V14 | ESP32-S3 电机和传感器演示板 | 需要人工确认 | 钻孔 1313 个只对上 1309 个；丝印 95 处 | **转换错误：** 丝印图案里两个实心的小块被当成孔挖掉了。它们在文件里写成“孔”，位置却在图形外面，Altium 画成实心的 |
| V16 | 低成本脑电采集板 | **通过** | 短路 1 组；开窗 684 处；钻孔 396 个只对上 392 个；板框 | 4 层铜，412 个焊盘，396 个孔 |
| V18 | 光声成像用的激光脉冲板 | 需要人工确认 | 铜层 124 处；开窗 690 处；板框；丝印 8 处 | 核对太严：画在阻焊层上的字，笔画差十几微米，超出开窗的 10 µm |
| V19 | ISL6236A 笔记本电源 | **通过** | 短路 1 组；铜层 80 处；开窗 3 处；板框 | 6 层铜，119 个焊盘，115 个孔 |
| V20 | 卫星追踪器 Linkit V4 | 有差异 | 短路 1 组；铜层 430 处；开窗 44 处；钻孔 973 个只对上 972 个；板框 | **转换错误：** 内电层上有 12 小块铜没有让开：2 个过孔在文件里记着不连这一层，我们按位置算成连上；方形的孔按圆孔让开。天线 U9 的 20 个焊盘，锡膏开窗的规则写的是“面积缩小 12%”，我们没有认出来，开大了。另有一个宽度为 0 的焊盘，画出来有 1 µm 宽 |
| W2 | 鱼缸智能排插 | 有差异 | 铜层 24 处；板框；丝印 432 处 | **转换错误：** 30 个安装孔没有转过来。它们的焊盘没有铜、大小写着 0，客户端读入时丢掉了 |
| W4 | USB-C 充电模块 | **通过** | 钻孔 6 个只对上 2 个 | 2 层铜，17 个焊盘，6 个孔 |
| W5 | 智能车的电磁传感器板 | **通过** | 板框；丝印 2 处 | 2 层铜，53 个焊盘，59 个孔 |
| W7 | 立方星 LoRaWAN 网关 | **通过** | 板框；丝印 3 处 | 4 层铜，877 个焊盘，3982 个孔 |
| W8 | Altium 布线挑战赛的参赛板 | **通过** | 丝印 11 处 | 4 层铜，509 个焊盘，260 个孔 |

“核对太严”的 3 块照规则也不算通过。客户端自带的导入那一列只看六样有没有超差，没有这样要求；怎么量的，见[和别的做法比一比](comparison.md)。

### 查出的问题都已改正

| 问题 | 在哪块上 | 现在怎么做 |
|---|---|---|
| 没有铜的安装孔，焊盘大小写着 0，形状写着八边形。写出来的多边形没有面积，客户端读入时连孔一起丢掉，也不报错 | W2，30 个 | 写成大小为 0 的圆形焊盘，孔和开窗都在 |
| 网络与内电层相同、位置也在分区里的过孔，原厂文件却让开了 | V20，2 个 | 文件里另有一个记录，写着每个孔连着哪几个内电层，照它来 |
| 方孔在内电层上按圆孔让开，四个角上各多了一小块铜 | V20，1 个 | 让开的也是方的 |
| 锡膏规则写的是“面积缩小 12%”，我们当成了不缩 | V20，20 个 | 照面积算。另外加了一道核对：按规则的开窗，Altium 算好的数也存在文件里，与照规则算的不同就以存的为准，并且写进转换说明 |
| 丝印图案里有两个“孔”画在外轮廓的外面，Altium 画成实心的，我们当成孔去挖，什么也没留下 | V14 | 拆出来单独画 |
| 宽度为 0 的焊盘，客户端画出 1 µm 宽的一条，算成了差异 | V20，1 个 | 单独一条不到 2 µm 宽的铜不算，哪种工艺都做不出来 |
| 照字形画的字，笔画的边与原厂文件差几十微米，算成了差异 | V7、V12、V18 | 差不到字高的 3%（最多 0.15 mm）不算 |

最后一条放宽了核对，所以专门试过，写错的字会不会也放过去。拿真的字体去掉一笔、填掉一个空洞，872 处都照样报；换成别的字，两千三百多对里只有“天”和“夭”分不出来，它们的轮廓只差字高的 2.2%。放宽的只是字的边上，旁边的焊盘开窗照旧按 10 µm 比，铜层上的字也没有放宽。

改完以后，又请没有参与的 AI 把改动独立审了一遍，查出几处这些板子碰不到的错误，例如铜皮上的孔有一半伸到外面时，整块铜皮都没有写。也都已改正，每处都做成了测试。

最后把以前测过的 187 块板子在客户端里全部重跑了一遍：139 块通过，48 块需要人工确认（47 块的原厂文件和板子文件本来就对不上，多半是别的版本；1 块没有原厂文件），没有一块比原来差。验收的这 20 块现在全部通过。**这不是对外的成绩，** 程序正是照着它们改的，它们已经不算没见过的板子了。写出来的工程有变化的只有 V14、V20、W2 这三块，其余 184 块与改之前一字不差。

**更正（2026-12-25）：** 验收结果刚公布时，V20 的锡膏写的是“原厂文件少装一个器件”，查下来不是。原厂的锡膏文件没有问题，是我们没有读对规则，上面已经改过来。它本来就不算通过，14 块这个成绩不受影响。客户端自带的导入在这 20 处同样没有缩小，当时也没有算进它的差异里。

**换掉的板子。** 原厂文件是别的版本、没法核对的，按[规则](#规则)依次用候补：先用层数相同的，按编号顺序来；6 层以上没有候补，用 4 层的。8 块候补全部用上了，其中 3 块也是别的版本。都是在测完一次以后，由预检查出来，再到 PcbDoc 的原始数据里查过的：

| 原来的 | 哪里对不上 | 换成 |
|---|---|---|
| V3 TSSOP-32 转接板 | 底层有几条走线改过 | W1 |
| W1 树木检测仪 | 正反面的“DISPLAY”字样一起挪了 4.8 mm，板子外面的 16 个方块删掉了 | W4 |
| V4 开源超声模块 alt.tbo | 两组散热过孔后来接了地，铺铜重新灌过 | W2 |
| V5 平衡机器人控制板 | 原厂文件是 10 块拼在一起的拼板 | W3 |
| W3 ESP8266 三路调光器 | 顶层多接了一小段线 | W5 |
| V15 USB-C 转串口板 | PcbDoc 里三块铺铜都搁置（Shelve）了，原厂文件里还有 | W6 |
| W6 双路 ADC 板 | 有一个过孔挪了 0.02 mm，旁边还留着挪动时补的短线 | W8 |
| V17 24 路直流、4 路微波的载板 | 576 个孔有 26 个对不上，铺铜也不同 | W7 |

## 为什么再测一次

[第一次盲测](blind-test.md)验收 10 块，只通过 3 块。没有通过的 7 块里，有 6 块查出了先测的 20 块上没有出现过的转换错误，说明 20 块太少，碰不全常见的情形。

这一次先用 40 块找问题，改完以后再拿 20 块验收。

40 块测完，能拿来核对的 28 块第一轮只通过 18 块，没见过的板子上多半还有没碰到过的问题。验收的 20 块每块只测一次，用掉就没有了，所以 2026-12-24 又定下[加测 83 块](blind-test-3.md)，第二天测完：能核对的 61 块，第一轮通过 59 块。

## 规则

与第一次相同，只是数量变了：

1. **先定清单、公开，再下载。** 不因为结果不好就换掉板子。每块的结果都公布，没通过的也公布。
2. **先测 40 块找问题，留 20 块验收。** 留下的 20 块等前面的问题修完才下载，每块只测一次，对外说的成绩以这一次为准。
3. **每块跑同一条命令：** `portproof migrate 板子.PcbDoc --gerber 原厂文件夹`，不按板子单独调参数。
4. **证书结论是“通过”、参照是原厂文件，才算通过。** “需要人工确认”和“没有验完”单独统计，不算通过。
5. **只有一种情况可以换板子：** 原厂 Gerber 和板子不是同一个版本，没法拿来核对。这要由源一致性预检查出，再经人工确认。先测的不换，只注明；验收的按顺序用候补，并写明原因。

## 怎么选的

选哪些板子不是人挑的。在[第一次调查](blind-test.md#怎么选的)过的 2906 个仓库里，按下面的办法取：

- 每块板子算一个 SHA-256，内容是“仓库/文件路径@完整 commit”。按铜层分成 2 层、4 层、6 层以上三组，每组从小到大排，依次取符合条件的：2 层 32 块，4 层 20 块，6 层以上 8 块。6 层以上符合条件的只有这么多。
- 每组排在最前面的 8 块、8 块、4 块留作验收，其余的先测。再往后的是候补。
- 每个仓库只取一块，仓库里有几块时，也取这个值最小的。

符合条件是指：

- 许可证允许商用和修改。写着禁止商用的、说法前后矛盾的、看不明白的，都不取；
- 附有同名的原厂 Gerber（铜层、阻焊、丝印、板框）和钻孔文件，一个文件夹里只有一块板子；
- 链接固定在原厂文件最后一次提交的那个版本上。两者是否真的一致，下载后由预检确认；
- 连同原厂文件不超过 60 MB。

另外排除了 5 块，都是在下载之前按仓库的说明判断的：

| 仓库 | 为什么不取 |
|---|---|
| liangkunJoin/L-ink_Card | 第一次盲测 1 号的翻版 |
| ViktorHrynchyshyn/repo | 测试工程 C2 的翻版 |
| OpenGK-org/ecu-reverse-engineering | 照着别人的产品抄的板 |
| sfpascal/pascal-sdr-platform、chancehowarth33/OpenBand | 第三方的参考设计，仓库的许可证管不到 |

第一次没有用到、也没有下载过的候补里，低成本脑电采集板和 EtherCAT 六口模块这次按顺序选中了；全志 H3 那个仓库选中的是另一块板子。

选出来的 60 块最早是 2015 年的，最新 2026 年，8 块有负片内电层。

## 先测的 40 块：查出了什么

第一轮用的是提交 `5138b07`，每块跑一次。原因分两种。

**转换的错误，10 处，在 7 块板子上。** 前面几条照着做板会出问题，最后两条只影响丝印：

| 问题 | 在哪块上 |
|---|---|
| 盲孔、埋孔写成了通孔 | D38，590 个 |
| 1.3 × 3.5 mm 的长方孔读成了 3.5 mm 见方的 | D22，4 个 |
| 有一块填充设了 −5 mm 的锡膏扩展，应该缩到没有，却翻过来变成一大块，多出 62 mm² 的锡膏 | D38 |
| 过孔在中间层上的直径写着 0，意思是那一层没有焊环，没有认出来，过孔写成了直径 0 | D39，759 个 |
| 自定义形状的焊盘，基本形状伸出去的一截也画成了铜 | D25，2 个 |
| 焊盘自己设了“开窗从孔边算起”，当成了从焊环边上算起，开窗大了 | D26，7 个 |
| 画在阻焊层上的图形又设了盖油，Altium 不输出它，我们照画，多开了窗 | D26，2 个 |
| 新版 Altium 的八边形焊盘，四个角切多了 | D22，42 个 |
| 位号文字清空了的器件，板上又出现了位号 | D14，5 个 |
| 反白的标签，文字首尾的空格没有算，底窄了一截 | D35，1 条 |

**核对的误报，转换本身没有错：**

| 问题 | 在哪块上 |
|---|---|
| 开槽伸出了板边，轮廓线交叉；板边的线没有正好接上，围出几个看不见的小环。原来按围成的一块一块去比，对不上 | D11、D30 |
| 整套原厂 Gerber 是左右镜像输出的 | D12 |
| 半径很小的圆弧，开窗缩窄以后中间有个小洞，我们没有算出来 | D23 |
| 没有孔的定位焊盘，中间层上没有连接的那一份，原厂文件没有输出 | D31 |
| 去掉了焊环的过孔，原厂文件在孔的正中画了一个和孔一样大的圆点。会被钻掉，有没有都一样 | D39 |

转换有错的 7 块，第一轮没有一块得到“通过”。每个问题都做成了测试。

改正时还发现，嘉立创EDA 4.1.128 导出长方孔时只钻中间一个圆孔，所以长方孔要写成槽孔，见[工程格式笔记](eprj3-format.md#官方文档与客户端实测的出入)。

改完以后，又请没有参与的 AI 把改动独立审了一遍，查出几处这 40 块板子碰不到的错误，例如用圆弧画的异形焊盘会丢掉锡膏开窗。也都已改正，并用一块专门的试验板在客户端里核对过。

**怎样认定原厂文件是别的版本。** 改正以后仍然对不上的有 11 块。D37 看层数就知道是另一块板子。另外 10 块把两边叠在一起画出来看过，都是个别器件、过孔、走线或者铺铜改过，没有整片的偏差。其中 D1、D26、D29 只差一两处，又到 PcbDoc 的原始数据里查过，原厂多出来的东西里面确实没有。这 11 块转换的结果，与 PcbDoc 的读取结果逐层一致。

| 编号 | 板子 | 第一轮 | 改正以后 | 与原厂文件核对了多少，或者为什么没法核对 |
|---|---|---|---|---|
| D1 | 发动机排气温度表 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：原厂顶层丝印多一个直径 9.25 mm 的圆，PcbDoc 的哪一层都没有它。其余全部一致 |
| D2 | 树莓派用的 nRF24L01+ 无线板 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：原厂多一个过孔，底面晶振 Y1 附近改过 |
| D3 | ThinkPad 701C 改装用的音频转接板 | 通过 | 通过 | 2 层铜，33 个焊盘，16 个孔 |
| D4 | ESP32 摄像头读表板 | 通过 | 通过 | 2 层铜，150 个焊盘，77 个孔 |
| D5 | RyuBoard v2.0 | 通过 | 通过 | 2 层铜，486 个焊盘，464 个孔 |
| D6 | 心形 LED 灯板 | 通过 | 通过 | 2 层铜，119 个焊盘，52 个孔 |
| D7 | MT6305B 电源芯片测试板 | 读不了 | 读不了 | 仓库里的 PcbDoc 是坏的，2 MB 全是 0 |
| D8 | TTL 八位计算机的程序计数器板 | 通过 | 通过 | 2 层铜，225 个焊盘，401 个孔 |
| D9 | STM32F103C8T6 核心板 | 通过 | 通过 | 2 层铜，183 个焊盘，79 个孔 |
| D10 | RFID 门禁控制板 | 通过 | 通过 | 2 层铜，630 个焊盘，238 个孔 |
| D11 | RX5808 图传接收机 | 有差异：板框 | 通过 | 2 层铜，247 个焊盘，185 个孔 |
| D12 | ATmega8 混合 PWM 驱动板 | 需要人工确认 | 通过 | 2 层铜，156 个焊盘，168 个孔 |
| D13 | ESP32 桌面小站 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：一个过孔挪了 0.8 mm，走线跟着改过 |
| D14 | 六足机器人控制扩展板 | 有差异：丝印 | 通过 | 2 层铜，240 个焊盘，217 个孔 |
| D15 | 面包板用的电位器模块 | 通过 | 通过 | 2 层铜，17 个焊盘，17 个孔 |
| D16 | ATmega328P 温湿度板 | 通过 | 通过 | 2 层铜，80 个焊盘，32 个孔 |
| D17 | 颜色感应音乐盒 | 通过 | 通过 | 2 层铜，90 个焊盘，88 个孔 |
| D18 | 3D 打印机的风扇扩展板 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：器件 P1 挪了 0.03 mm，铺铜和丝印改过 |
| D19 | 铅酸电池管理系统的从板 | 通过 | 通过 | 2 层铜，92 个焊盘，90 个孔 |
| D20 | ATmega16 颜色计数器 | 通过 | 通过 | 2 层铜，125 个焊盘，135 个孔 |
| D21 | 模块合成器的四路折波器 | 通过 | 通过 | 2 层铜，267 个焊盘，175 个孔 |
| D22 | 12 V 转 220 V 逆变器，500 W | 需要人工确认 | 通过 | 2 层铜，483 个焊盘，473 个孔 |
| D23 | 新生儿监护仪 | 有差异：开窗 | 需要人工确认 | 原厂文件是别的版本：孔、开窗、丝印全部一致，顶层有几条走线改过 |
| D24 | PCB 名片 | 通过 | 通过 | 2 层铜，66 个焊盘，25 个孔 |
| D25 | 可穿戴传感平台的调试板 | 需要人工确认 | 通过 | 4 层铜，163 个焊盘，92 个孔 |
| D26 | 滑翔伞用的升降速度表 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：原厂底层丝印多一行产品名，PcbDoc 里已经删掉。其余全部一致 |
| D27 | 微功耗 1.23 V 带隙基准板 | 通过 | 通过 | 4 层铜，86 个焊盘，137 个孔 |
| D28 | 脑电有源传感板 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：铺铜重新灌过，原厂底层丝印多一处文字。孔和开窗全部一致 |
| D29 | 交通信号机柜的接口板 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：铺铜重新灌过，只差 1 处，0.005 mm²。其余全部一致 |
| D30 | ESP32 载荷板 BEAR4 | 有差异：板框 | 通过 | 4 层铜，501 个焊盘，422 个孔 |
| D31 | ESP32 智能时钟的主板 | 需要人工确认 | 通过 | 4 层铜，118 个焊盘，116 个孔 |
| D32 | Dionysus FPGA 板的液晶扩展板 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：板框宽了 2.54 mm，196 个孔有 24 个对不上 |
| D33 | STM32H723 USB 示波器 | 通过 | 通过 | 4 层铜，396 个焊盘，185 个孔 |
| D34 | DW1000 超宽带定位锚点 | 通过 | 通过 | 4 层铜，210 个焊盘，377 个孔 |
| D35 | 无刷电机三相逆变板 | 需要人工确认 | 通过 | 4 层铜，1242 个焊盘，899 个孔 |
| D36 | 任意波形发生器模块 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：器件 S3 和 5 个过孔挪过，布线跟着改过 |
| D37 | 全志 H3 核心板的调试板 | 需要人工确认 | 需要人工确认 | 原厂文件是别的版本：放在一起的原厂文件是另一块 6 层板的 |
| D38 | 助听器开发板 Tiresias | 有差异：开窗 | 通过 | 6 层铜，548 个焊盘，842 个孔 |
| D39 | EtherCAT 六口模块 | 需要人工确认 | 通过 | 6 层铜，1699 个焊盘，795 个孔 |
| D40 | EtherCAT 从站板 EtherSNACKS | 通过 | 通过 | 8 层铜，1133 个焊盘，535 个孔 |

**自己重做一遍。** 每个文件都固定在一个提交上，下载后核对校验值：

```bash
portproof fetch --cases-file tests/blind2.toml D38
portproof migrate cases/D38/Tiresias_PCB.PcbDoc --gerber cases/D38/gerber
```

## 清单

先测的 40 块 221 MB，验收的 20 块 108 MB。大小包括板子和原厂文件。日期是这个版本的板子提交到 GitHub 的时间，设计时间可能更早。下载用的文件清单和校验值在 `tests/blind2.toml` 里。

### 先测的 40 块

| 编号 | 板子 | 铜层 | 许可证 | 大小 | 日期 |
|---|---|---|---|---|---|
| D1 | [发动机排气温度表](https://github.com/IvayloSotirov/EGT_V2/blob/a1c0b141389cf2efaf493af2592899cd06b2d495/pcb/EGT_V1.PcbDoc)<br>IvayloSotirov/EGT_V2 | 2 | GPL-3.0 | 4.6 MB | 2016-02 |
| D2 | [树莓派用的 nRF24L01+ 无线板](https://github.com/DM6JM/PaHoy/blob/2fd455c5c8125dc77b4bbd3022e6353805a76516/PaHoy/PaHoy.PcbDoc)<br>DM6JM/PaHoy | 2 | Apache-2.0 | 3.5 MB | 2023-02 |
| D3 | [ThinkPad 701C 改装用的音频转接板](https://github.com/basketofkittens/framework701c/blob/2154dccfa194081d790f3466403ee8b33b0652fc/PCB/Breakout%20Boards/Audio%20board%20breakout/Audio%20Board%20Breakout.PcbDoc)<br>basketofkittens/framework701c | 2 | MIT | 0.8 MB | 2024-01 |
| D4 | [ESP32 摄像头读表板](https://github.com/ximtech/ai-meter/blob/cfc1f15bcbf96c86fe0146f826355997befaaf1b/esp32-cam-shield/PCB.PcbDoc)<br>ximtech/ai-meter | 2 | MIT | 4.6 MB | 2024-01 |
| D5 | [RyuBoard v2.0](https://github.com/nikolas-sturm/ryuboard/blob/a333e357f5ef7b8138ad9ac35ed90c931b787306/RyuBoard%20v2.0/Ryu.PcbDoc)<br>nikolas-sturm/ryuboard | 2 | MIT | 2.7 MB | 2021-01 |
| D6 | [心形 LED 灯板](https://github.com/stanislawq/Heart-Shaped-LED-PCB/blob/2ae2f3fb503c9c0d921f549bcaa5a084fd0944eb/Heart-Shaped-LED-PCB/FullProject/PCB3.PcbDoc)<br>stanislawq/Heart-Shaped-LED-PCB | 2 | MIT | 2.4 MB | 2025-11 |
| D7 | [MT6305B 电源芯片测试板](https://github.com/Bresenham/AltiumProjects/blob/ca5167c206d99e70d05dff8538c0e50b2188c224/MT6305B/MT6305B_TestCircuit.PcbDoc)<br>Bresenham/AltiumProjects | 2 | GPL-3.0 | 2.4 MB | 2019-12 |
| D8 | [TTL 八位计算机的程序计数器板](https://github.com/ericsims/8B/blob/7a62cef0fe960fbd20ecf2f0adb12b04bbf20939/Hardware/Program_Counter/Program_Counter.PcbDoc)<br>ericsims/8B | 2 | MIT | 4.0 MB | 2026-01 |
| D9 | [STM32F103C8T6 核心板](https://github.com/Ntelhon/PCB-Stm32F103C8T6/blob/ae64e839deed2377e38f039f099380ffdacdf182/PCB_Project_0/PCB1.PcbDoc)<br>Ntelhon/PCB-Stm32F103C8T6 | 2 | MIT | 3.9 MB | 2021-10 |
| D10 | [RFID 门禁控制板](https://github.com/aytacdilek/RFID_DACS-01/blob/3d478671d4a46b8702069ffa08e46020979054bc/RFID_DACS-01.PcbDoc)<br>aytacdilek/RFID_DACS-01 | 2 | GPL-3.0 | 24.4 MB | 2016-10 |
| D11 | [RX5808 图传接收机](https://github.com/Ft-Available/RX5808-Div/blob/83eea92511a82b08e6d8a7ad2e8e9676595d4f55/Hardware/TOP/STM32/RX5808_TOP.PcbDoc)<br>Ft-Available/RX5808-Div | 2 | GPL-3.0 | 5.5 MB | 2022-06 |
| D12 | [ATmega8 混合 PWM 驱动板](https://github.com/MicrochipTech/avrfreaks-projects/blob/777ce2e170c03c094832405d0a6f1fcacc61afd7/projects/pwm-mixed-drive-using-atmega8/_MIXED_PWM_DRIVE/_ELETRONICA/HHO_DRIVE_V1.PcbDoc)<br>MicrochipTech/avrfreaks-projects | 2 | Apache-2.0 | 1.4 MB | 2022-03 |
| D13 | [ESP32 桌面小站](https://github.com/edtpui/ESP32_Smart_Station/blob/4a9a950263536eb4a3dc3e808f16f36d6ae3ea6f/hardware/Smart_Station/Smart_Station.PcbDoc)<br>edtpui/ESP32_Smart_Station | 2 | MIT | 2.6 MB | 2026-11 |
| D14 | [六足机器人控制扩展板](https://github.com/Quantum-Robotics/Hexapod-PCB/blob/1a43cfe0edc719fa8fc8549ff994d604b6ec932b/Controlador%20Robot/Shield%20Control.pcbdoc)<br>Quantum-Robotics/Hexapod-PCB | 2 | Apache-2.0 | 3.2 MB | 2018-06 |
| D15 | [面包板用的电位器模块](https://github.com/romhunter/breadboard-pot/blob/6875d825f2f8c88f1c127370409fc84831654a66/Breadboard_Pot.PcbDoc)<br>romhunter/breadboard-pot | 2 | GPL-3.0 | 1.1 MB | 2020-08 |
| D16 | [ATmega328P 温湿度板](https://github.com/yusufunal3/TempDetector-PCB/blob/48e4cc0b2caba3b39f2b0da3e13c2511045d3d5a/hardware/PCB1.PcbDoc)<br>yusufunal3/TempDetector-PCB | 2 | MIT | 1.7 MB | 2026-12 |
| D17 | [颜色感应音乐盒](https://github.com/joel05reyes/Color-Sensing-Music-Box/blob/d417b3783ef45c10736563eb77738d9c033e75b8/hardware/altium/pcb.PcbDoc)<br>joel05reyes/Color-Sensing-Music-Box | 2 | MIT | 4.8 MB | 2026-12 |
| D18 | [3D 打印机的风扇扩展板](https://github.com/Aus3D/TinyFan/blob/532d80497891fe957774795640938a685738dd0e/PCB%20Source/tinyFan.PcbDoc)<br>Aus3D/TinyFan | 2 | GPL-3.0 | 1.2 MB | 2016-10 |
| D19 | [铅酸电池管理系统的从板](https://github.com/giahuy-hcmut/BMS-Lead-acid-battery/blob/10f5dfa646e8403e0de66e01f6bb07cff4b48675/hardware/BMS_Slave/altium/Slave.PcbDoc)<br>giahuy-hcmut/BMS-Lead-acid-battery | 2 | MIT | 2.2 MB | 2026-11 |
| D20 | [ATmega16 颜色计数器](https://github.com/nqhung119/atmega16-tcs3200-project/blob/9e9e0f924d00a96e7261f1340ad44572f404de5b/hardware/atmega16-hw-001/pcb.PcbDoc)<br>nqhung119/atmega16-tcs3200-project | 2 | MIT | 5.4 MB | 2026-03 |
| D21 | [模块合成器的四路折波器](https://github.com/auxren/TripsQuad/blob/afee5654083ca92d48c7694e624561a555f344a2/Altium%20Project/TripsQuad.PcbDoc)<br>auxren/TripsQuad | 2 | GPL-3.0 | 2.4 MB | 2016-09 |
| D22 | [12 V 转 220 V 逆变器，500 W](https://github.com/ximtech/pure-sinus/blob/55a33a0db8f05c7582df0dddae53d8a4eade70ed/solr-mobile-power-manager/altium/inverter_12V_220V_500W/PCB.PcbDoc)<br>ximtech/pure-sinus | 2 | MIT | 13.9 MB | 2026-06 |
| D23 | [新生儿监护仪](https://github.com/Masimba249/AI-Enabled-NICU-Monitor-Design/blob/866a40b194fb55a4a010458d4ecdc3a6874337dd/Smart_NICU/Smart_NICU_PCB.PcbDoc)<br>Masimba249/AI-Enabled-NICU-Monitor-Design | 2 | MIT | 4.9 MB | 2026-04 |
| D24 | [PCB 名片](https://github.com/SummerFalls/PCB_BusinessCard/blob/a54fa5ce0daabbe959d08c74eb9ff23bf46eb44a/PCB_PatternDesignReference.PcbDoc)<br>SummerFalls/PCB_BusinessCard | 2 | MIT | 1.6 MB | 2021-02 |
| D25 | [可穿戴传感平台的调试板](https://github.com/Sens-Wear/hardware/blob/38ca486f9c11d28f2237f2dba5ff28e7f0918d4d/SensWear-V1R1-Debug/PCB/SensWear-V1R1-Debug.PcbDoc)<br>Sens-Wear/hardware | 4 | MIT | 3.7 MB | 2026-06 |
| D26 | [滑翔伞用的升降速度表](https://github.com/nico-malkov/variometer/blob/db31fb3be93e7843abe2c180493bf5a333cd3089/hardware/PCB/v1.5%20PCB.PcbDoc)<br>nico-malkov/variometer | 4 | GPL-3.0 | 2.3 MB | 2026-05 |
| D27 | [微功耗 1.23 V 带隙基准板](https://github.com/TechBlueprint-V/Micropower-1.23V-Bandgap-Reference/blob/d245d2c3e77bba44af9ec7b014232bf9614f5130/Design%20Files/Bandgap%20Reference.PcbDoc)<br>TechBlueprint-V/Micropower-1.23V-Bandgap-Reference | 4 | Apache-2.0 | 5.4 MB | 2025-06 |
| D28 | [脑电有源传感板（Google X 的 Amber 项目）](https://github.com/ep-infosec/50_google_x-amber/blob/8c61ee67c41ce66d47570ee9cf6b28499b7a3da5/hardware/electronic/schematics_and_pcb_files/Active%20Sensor%20BB%20Rev%203.1/Active%20Sensor%20BB.PcbDoc)<br>ep-infosec/50_google_x-amber | 4，其中 1 层负片 | CC-BY-4.0 | 3.4 MB | 2022-12 |
| D29 | [交通信号机柜的接口板](https://github.com/DiamondFire11/Vision-Integrated-Signal-Cabinet-Controller/blob/fa840dde0c79d3ff393fe62aa162fc26a5b64793/hardware/CALTRANS%20Signal%20Interface.PcbDoc)<br>DiamondFire11/Vision-Integrated-Signal-Cabinet-Controller | 4，其中 2 层负片 | GPL-3.0 | 9.6 MB | 2026-09 |
| D30 | [ESP32 载荷板 BEAR4](https://github.com/xieliwei/BEAR4-hardware/blob/ed2f099582b0719cfeaa188bf38e0cf77b40ec04/BEAR4.PcbDoc)<br>xieliwei/BEAR4-hardware | 4 | MIT | 4.4 MB | 2022-03 |
| D31 | [ESP32 智能时钟的主板](https://github.com/noelvissers/esp32-smart-clock/blob/4903ad981f47bcbb2dc219d3bfea6a10e034f43d/hardware/smart-clock/smart-clock-main-board/smart-clock-main-board.PcbDoc)<br>noelvissers/esp32-smart-clock | 4 | BSD-2-Clause | 3.3 MB | 2020-08 |
| D32 | [Dionysus FPGA 板的液晶扩展板](https://github.com/CospanDesign/dionysus/blob/aaffaf39bfb5ea62369d3e54fb1b3a323479a160/Dionysus%20LCD%20PMOD/Rev%20A/PCB/Dionysus%20LCD%20PMOD.PcbDoc)<br>CospanDesign/dionysus | 4，其中 2 层负片 | GPL-3.0 | 4.2 MB | 2017-07 |
| D33 | [STM32H723 USB 示波器](https://github.com/jx2014/USB_Oscope_STM32_H7232ZG/blob/325b93459a370a919e7a926f8310d1d10644bc64/Altium/USB_Oscilloscope_Project/USB_Oscilloscope.PcbDoc)<br>jx2014/USB_Oscope_STM32_H7232ZG | 4，其中 2 层负片 | GPL-3.0 | 5.6 MB | 2026-09 |
| D34 | [DW1000 超宽带定位锚点](https://github.com/lab11/polypoint/blob/d69775909944c410983e4889bbe6ba58c6c2d205/pcb/sdl-dw1000/anchor_sdl.PcbDoc)<br>lab11/polypoint | 4 | Apache-2.0 | 1.3 MB | 2015-09 |
| D35 | [无刷电机三相逆变板](https://github.com/g-rahul/Nucleo-G431RB-Custom_inverter-V1/blob/824677dac63d41741dda05c7cd076060717d86ed/PCB%20Design/CUSTOM-INVERTER-A2212/NUCLEOG431RB-Custom-IN-A2212.PcbDoc)<br>g-rahul/Nucleo-G431RB-Custom_inverter-V1 | 4 | GPL-3.0 | 25.1 MB | 2020-12 |
| D36 | [任意波形发生器模块](https://github.com/benjaminpaik/WaveSketchHW/blob/f0c4156e17daba4243c8632f1cd49dd6cab1a7e3/PCB1.PcbDoc)<br>benjaminpaik/WaveSketchHW | 4，其中 2 层负片 | BSD-3-Clause | 3.2 MB | 2020-03 |
| D37 | [全志 H3 核心板的调试板](https://github.com/KonataDev/LuckyStar-H3/blob/41956720236488954e45819c2d4d3dd5c0d1126c/hardware/Boards/DebugBoard/Boards/Board.PcbDoc)<br>KonataDev/LuckyStar-H3 | 6 | MIT | 7.7 MB | 2022-11 |
| D38 | [助听器开发板 Tiresias](https://github.com/joaocolombari/Tiresias_HW/blob/29d84e49efd18dfd8c144a1309f34bdf7b9c2074/Tiresias_PCB.PcbDoc)<br>joaocolombari/Tiresias_HW | 6 | CERN-OHL-S-2.0 | 8.4 MB | 2025-02 |
| D39 | [EtherCAT 六口模块](https://github.com/haroonismailbasha/H4_EtherCAT_6-Port_Module/blob/e78d075928ec91eb349c7c548fb4f5c98218c558/H4_6-port_EtherCAT_Junction_Module.PcbDoc)<br>haroonismailbasha/H4_EtherCAT_6-Port_Module | 6 | BSD-3-Clause | 18.4 MB | 2023-08 |
| D40 | [EtherCAT 从站板 EtherSNACKS](https://github.com/ihmcrobotics/ihmc-ethersnacks-board-hardware/blob/a7d481b6f5250f87be61150b4664cefb6e18cdd9/PCB_F2838_Node.PcbDoc)<br>ihmcrobotics/ihmc-ethersnacks-board-hardware | 8 | BSD-3-Clause | 9.7 MB | 2022-07 |

### 验收的 20 块

| 编号 | 板子 | 铜层 | 许可证 | 大小 | 日期 |
|---|---|---|---|---|---|
| V1 | [吉他效果器 Sexy Rodent](https://github.com/yann-ygn/altium-projects/blob/8f109698ac549b24b157d06e9fb76782efcf26ef/Sexy%20Rodent/%23%20-%20v1.1/Sexy%20Rodent.PcbDoc)<br>yann-ygn/altium-projects | 2 | MIT | 6.1 MB | 2019-06 |
| V2 | [IRIS 红外成像机的限位开关板](https://github.com/bunnie/iris-hw/blob/45bbdd2888d0ea957c6bedfb6ece6f35fc7339dd/imager-tool/elec/limit-sw-upper/limit-sw1u.PcbDoc)<br>bunnie/iris-hw | 2 | CERN-OHL-S-2.0 | 1.7 MB | 2024-03 |
| V3 | [TSSOP-32 转接板（立方星项目）](https://github.com/RossPorter506/APSS-Reference-PCBs/blob/341c8bcc27c8a320d65a7d7565b67291671c271c/Breadboard%20Adapters/TSSOP-32%2CVSSOP-32%2CMSOP-32/PCB.PcbDoc)<br>RossPorter506/APSS-Reference-PCBs | 2 | GPL-3.0 | 0.9 MB | 2025-03 |
| V4 | [开源超声模块 alt.tbo](https://github.com/kelu124/echomods/blob/e91946e55b228b284eb8245305a021adbe655ebf/retired/alt.tbo/source/altium/v2/PCB1.PcbDoc)<br>kelu124/echomods | 2 | TAPR-OHL-1.0 | 2.4 MB | 2018-04 |
| V5 | [平衡机器人控制板](https://github.com/pedrojbm/Balancing-Robot/blob/e9d3f42ebb73d9aefc7fbf0e979f4cb7a03c2406/AltiumProject/ControlBoard/PCB/ControlBoardV1.PcbDoc)<br>pedrojbm/Balancing-Robot | 2 | GPL-2.0 | 7.3 MB | 2022-01 |
| V6 | [3D 打印机的供电板](https://github.com/Fake-Oxygen/3D-PRINTER/blob/088cbb75586e87d4f07ac9c8f69427f68ac32ea0/MOTHERBOARD%20V2/Power_Delivery/PCB.PcbDoc)<br>Fake-Oxygen/3D-PRINTER | 2 | GPL-3.0 | 0.8 MB | 2023-06 |
| V7 | [车载音乐控制器](https://github.com/milkrusk/BootlegSC/blob/5fdc98610c54d85de94590e466275f4066282a34/pcb/SP_Bootleg.PcbDoc)<br>milkrusk/BootlegSC | 2 | MIT | 6.2 MB | 2023-03 |
| V8 | [电机驱动测量系统的电流传感器板](https://github.com/Severson-Group/AMDS/blob/28ed66d749346c143f852caa7be29abf77e829ef/CurrentCard/altium/CurrentSensorBoard.PcbDoc)<br>Severson-Group/AMDS | 2 | BSD-3-Clause | 3.3 MB | 2021-01 |
| V9 | [nRF52832 蓝牙开发板](https://github.com/aferodeveloper/Modulo-1B-TY/blob/9b2cdf01aea7da41e64cc559eb01118baca80538/Modulo-1B-TY.PcbDoc)<br>aferodeveloper/Modulo-1B-TY | 4 | Apache-2.0 | 9.8 MB | 2019-03 |
| V10 | [PCB 设计教程的示例板](https://github.com/bakerboy908/PCB_Design_Tutorial/blob/718d3975b32d4d1214bda35ab086506072fc0c1a/AltiumHandbook.PcbDoc)<br>bakerboy908/PCB_Design_Tutorial | 4，其中 2 层负片 | MIT | 2.1 MB | 2022-11 |
| V11 | [HERON 立方星的载荷 LED 板](https://github.com/utat-ss/HERON-pcbs/blob/b28de666b58a7e2dc5f23bdd2aa433e5118e18f0/payload/pay-led/pay-led-1-v3.PcbDoc)<br>utat-ss/HERON-pcbs | 4 | CERN-OHL-P-2.0 | 1.9 MB | 2019-09 |
| V12 | [开源婴儿保温箱的主板](https://github.com/medicalopenworld/IncuNest/blob/2a3b992a9174fb4dc6378d322acd0026725e2805/Hardware/Electronics/Motherboard/Project%20Outputs%20for%20in3ator/V15.1/Sources/PCB/Motherboard.PcbDoc)<br>medicalopenworld/IncuNest | 4 | MIT | 11.6 MB | 2025-10 |
| V13 | [音频设备的电位器自动化板](https://github.com/ElShiny/Distopik-automation/blob/1778143b823bd425774c9c0e1791a9c9f47356b9/hardware_v2/Mott_Pott/PCB1.PcbDoc)<br>ElShiny/Distopik-automation | 4 | GPL-3.0 | 2.4 MB | 2023-10 |
| V14 | [ESP32-S3 电机和传感器演示板](https://github.com/zip-tie/runit-board/blob/047edbcc0d6c5c652a55de4bd2013a8b72dd1c72/altium/PCB.PcbDoc)<br>zip-tie/runit-board | 4 | GPL-3.0 | 18.7 MB | 2026-12 |
| V15 | [USB-C 转串口板](https://github.com/maxkunes/USBC-UART-3.3V/blob/5203dd1ddb7517866d84bfb1154347a0dc4376e4/usbc_uart/PCB.PcbDoc)<br>maxkunes/USBC-UART-3.3V | 4 | Unlicense | 2.0 MB | 2021-04 |
| V16 | [低成本脑电采集板](https://github.com/XavierAsghar/Low-Cost-EEG/blob/2a0e3e749e9ea47ec10d3169649397e2479abf66/Hardware/PCB_Altium_Project/EEG_PCB.PcbDoc)<br>XavierAsghar/Low-Cost-EEG | 4 | GPL-3.0 | 8.0 MB | 2026-06 |
| V17 | [24 路直流、4 路微波的载板](https://github.com/alexist2623/QSTL_24DC_4MW_PCB/blob/7fac31ac352d9cece015df689b3c5d5610eff900/QSTL_24DC_4MW_PCB/QSTL_24DC_4MW_PCB.PcbDoc)<br>alexist2623/QSTL_24DC_4MW_PCB | 6 | MIT | 3.7 MB | 2026-09 |
| V18 | [光声成像用的激光脉冲板](https://github.com/pulp-bio/HELIOS-R/blob/47fe47e2402613661ba20225f9c6d9c6a8499ac0/hardware/ld_pulser/Hardware/pulser.PcbDoc)<br>pulp-bio/HELIOS-R | 6 | SHL-0.51 | 7.2 MB | 2025-07 |
| V19 | [ISL6236A 笔记本电源（课程项目）](https://github.com/Idris139/ISL6236A/blob/0708eb55b7771ce5a6033590aee819f2a9fc483f/ISL6236A/PCB_Main.PcbDoc)<br>Idris139/ISL6236A | 6，其中 2 层负片 | MIT | 1.4 MB | 2026-12 |
| V20 | [卫星追踪器 Linkit V4](https://github.com/arribada/linkit-v4-hw/blob/7a3919c445355afc5e7eab88ab516ed8be3006a3/pcb/linkit-v4-1.1_6layers_smdonly.PcbDoc)<br>arribada/linkit-v4-hw | 6，其中 2 层负片 | CERN-OHL-1.2 | 10.4 MB | 2026-08 |

### 候补

共 8 块，67 MB，用到时才下载。先用层数相同的，按编号顺序来；6 层以上没有候补，用 4 层的。

| 编号 | 板子 | 铜层 | 许可证 | 大小 | 日期 |
|---|---|---|---|---|---|
| W1 | [树木检测仪](https://github.com/dpmj/bachelors-thesis-tree-inspection-kit-pcb/blob/1e3c42fd469df4554af29a0422ad4d0571316acd/PCB/TIK_PCB.PcbDoc)<br>dpmj/bachelors-thesis-tree-inspection-kit-pcb | 2 | CERN-OHL-S-2.0 | 25.7 MB | 2025-09 |
| W2 | [鱼缸智能排插](https://github.com/blueacro/reefvolt-essential-power-bar/blob/130a1361357221105ed364796b268a4ac9c7213b/pcb/altium/rv_pwr_es.PcbDoc)<br>blueacro/reefvolt-essential-power-bar | 2 | CERN-OHL-S-2.0 | 10.8 MB | 2023-09 |
| W3 | [ESP8266 三路调光器](https://github.com/SasaKaranovic/ESP-IoT-Dimmer/blob/685bd6c7c414763c004f74b50a951f059a14fdb1/Schematic/Altium%20Source%20Files/PCB.PcbDoc)<br>SasaKaranovic/ESP-IoT-Dimmer | 2 | GPL-3.0 | 5.3 MB | 2018-07 |
| W4 | [USB-C 充电模块（旧电子烟电池再利用）](https://github.com/ximtech/salt-energy/blob/a171b72bbbfe96010fd352011132b1aa9ef5d787/salt-battery/altium/USBTypeCModule/PCB.PcbDoc)<br>ximtech/salt-energy | 2 | MIT | 2.1 MB | 2024-11 |
| W5 | [智能车的电磁传感器板](https://github.com/CSU-iMag/AltiumPCBs/blob/f9814148c751c538fbffa38c110cb8bd76f11213/%E3%80%904%E8%BD%AE%E3%80%91%E4%B8%BB%E6%9D%BF/v1.0/%E7%94%B5%E7%A3%81%E6%9D%862/PCB1.PcbDoc)<br>CSU-iMag/AltiumPCBs | 2 | GPL-3.0 | 1.6 MB | 2020-05 |
| W6 | [双路 ADC 板](https://github.com/vijayalakshmi44/Altium-ADC-Board/blob/5eed6a83d60e250136ba5a5e37dc255eae53869e/Source%20Files/Attempt1-ADC.PcbDoc)<br>vijayalakshmi44/Altium-ADC-Board | 4 | MIT | 4.4 MB | 2025-03 |
| W7 | [立方星 LoRaWAN 网关](https://github.com/lucasliano/lorawan_cubesat/blob/bc523ae3df6dccea31229f6eb533821dc96dfdd8/HW/lorawan_gateway/pci_104.PcbDoc)<br>lucasliano/lorawan_cubesat | 4 | MIT | 10.0 MB | 2022-07 |
| W8 | [Altium 布线挑战赛的参赛板](https://github.com/saifubhatti/altium_design_challenge_board/blob/9f2256ec451a164c61fe0b26348c734ce1e5333b/Altium_Design_Challenge/Altium_Design_Challenge/AA-Design-Challenge_Muhammad.PcbDoc)<br>saifubhatti/altium_design_challenge_board | 4 | Unlicense | 7.5 MB | 2024-03 |
