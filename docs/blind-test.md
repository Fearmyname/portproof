# 盲测：30 块没见过的公开板子

**成绩：没见过的 10 块板子，通过了 3 块。** 2026-12-24 用提交 `fbccfa6` 测的，每块只跑一次。没有通过的 7 块里，6 块查出了转换错误，1 块是核对的判断有误；转换有错的，没有一块得到“通过”。

| | 没有为它们改过的版本 | 照着查出的问题改正以后 |
|---|---|---|
| 先测的 20 块 | 通过 0 块，8 块读不了，12 块有差异 | 通过 19 块，1 块需要人工确认 |
| **验收的 10 块** | **通过 3 块** | 通过 9 块，1 块需要人工确认 |

**右边一列不是对外的成绩。** 程序正是照着这些板子查出的问题改的，它们已经不算没见过的板子了。改正以后到底准了多少，要用另外 60 块再测一次，见[第二次盲测](blind-test-2.md)。

## 为什么要测

C1–C4 是开发时一直在用的板子。在它们上面结果再好，也只能说明工具适合这四块。换成没见过的板子还准不准，要另找一批来测。

## 规则

1. **先定清单，再下载。** 不因为结果不好就换掉板子。每块的结果都公布，没通过的也公布。
2. **先测 20 块找问题，留 10 块验收。** 留下的 10 块等前面的问题修完才下载，只测一次，对外说的成绩以这一次为准。留哪 10 块不是人挑的：对“仓库/文件路径@完整 commit”算 SHA-256，从小到大排，2 层的取前 4 块，4 层的取前 3 块，6 层的取前 2 块，8 层以上的取第 1 块。
3. **每块跑同一条命令：** `portproof migrate 板子.PcbDoc --gerber 原厂文件夹`，不按板子单独调参数。
4. **证书结论是“通过”才算通过。** 核对的参照是原厂 Gerber 和钻孔。“需要人工确认”和“没有验完”单独统计，不算通过。
5. **只有一种情况可以换板子：** 原厂 Gerber 和板子不是同一个版本，没法拿来核对。这要由源一致性预检查出，再经人工确认。换的时候按顺序用候补，并写明原因。

板子下载到 `cases/` 下，不进仓库。公布的只有结果数字和来源。

## 验收的 10 块：只测一次的结果

| 编号 | 板子 | 只测一次的结果 | 为什么没有通过 | 改正以后 | 与原厂文件核对了多少 |
|---|---|---|---|---|---|
| 2 | Dream 96 无线键盘 | 没有做完，15 分钟后中止 | 网格状的铺铜，一层有两万多段线、近二十万个小孔，合并时算不完。算得完以后又查出两处转换错误：正八边形的焊盘角切少了；两个只在顶面有铜的定位脚，底面多画了一圈 | 通过 | 2 层铜，629 个焊盘，687 个孔 |
| 3 | 声音采集器 | 需要人工确认，2 处 | 转换错误：画在“多层”上的走线，每个铜层都该有，漏掉了 | 通过 | 2 层铜，185 个焊盘，94 个孔 |
| 11 | 水下机器人声呐板 | **通过** | | 通过 | 2 层铜，304 个焊盘，112 个孔 |
| 12 | 19×19 超声相控阵的放大器板 | 没有验完 | 文件有 60 MB，客户端打开和导出要好几分钟，程序只等 2 分钟。等够以后又查出一处转换错误：30 块轮廓交叉成 8 字的小铜皮漏掉了 | 通过 | 2 层铜，6042 个焊盘，6614 个孔 |
| 14 | Battman 锂电池管理板 | 读不了原厂文件 | Altium 16 导出的 Gerber，坐标格式没有见过。读得了以后又查出一处转换错误：规则写着阻焊开窗从孔边算起，当成了从焊环边上算起，646 个过孔的开窗都大了 | 通过 | 4 层铜，735 个焊盘，675 个孔 |
| 19 | OVT13 开源笔记本的键盘板 | 有差异 | 转换错误：异形焊盘上正好半圆的圆弧鼓向了反面；没有孔的异形焊盘，顶层的形状丢了 | 通过 | 4 层铜，2244 个焊盘，1085 个孔 |
| 22 | TK8620 ExpressLRS 接收模块 | 不算通过：参照不是原厂文件 | 核对的判断有误：50 个过孔在原厂文件里盖了油，在板子文件里开着窗。程序因此以为原厂文件是别的版本，改拿自己读出来的结果作参照，得出了“通过” | 需要人工确认：76 处过孔开窗，原厂文件是盖油的 | 4 层铜，205 个焊盘，187 个孔 |
| 24 | OAK-D-LR 深度相机 | 有差异 | 转换错误：丝印上有两段正好半圆的圆弧鼓向了反面，不影响电路。另有 298 处是误报：原厂文件把圆弧画成了折线 | 通过 | 6 层铜，1184 个焊盘，928 个孔 |
| 28 | 14 串锂电池管理从板 | **通过** | | 通过 | 6 层铜，563 个焊盘，161 个孔 |
| 29 | Sonata XL FPGA 开发板 | **通过** | | 通过 | 8 层铜，2668 个焊盘，2019 个孔 |

22 号教训最大：结论写着“通过”，其实没有拿到原厂文件作证。现在改成这样：

- 只要孔和铜层对得上，就认定是同一块板子，其余不同的地方全部列出来请人确认；
- 原厂文件对不上、没法作参照时，结论一律是“需要人工确认”，不再拿自己读出来的给自己作证；
- 列出来的不同，证书写明有两种可能：出完 Gerber 又改过板子，或者本工具没有读对。原来写的是“多半是导出以后又改过板子”，等于把自己的错推给用户。

每个问题都做成了测试。

## 先测的 20 块：查出了什么

第一轮用的是 2026-12-23 的版本（提交 `946d10d`），每块跑一次，没有一块通过。原因分三种。

**一条读法错误，挡住了 8 块。** 空文字的长度写着 2 个字节，后面却没有数据。C1–C4 里没有空文字，所以一直没有发现。

**转换的错误。** 前面几条照着做板会出问题，最后两条只影响丝印：

| 问题 | 在哪几块上 |
|---|---|
| 画在丝印、锡膏、机械层上的“焊盘”当成了铜，多出铜皮，15 号上还接通了两个网络 | 6、10、15、候补 3 |
| 有的焊盘，铜皮的中心不在焊盘的坐标上，画偏了 0.1–0.15 mm | 16、18 |
| 去掉了焊环的内层，把焊环画了回去，会和铺铜短路 | 25 |
| 自定义形状的焊盘，多出来的那部分没有开阻焊窗 | 8 |
| 电源层里，小分区套在大分区中间，两个网络的铜叠在一起 | 13 |
| 电源层上的文字原来是镂空，写成了铜，把两个网络接到一起 | 13 |
| 铜层上的文字换了一种字体，变宽后碰到旁边的走线，短路 | 1 |
| 铜皮的轮廓自己碰到自己，客户端把中间的空洞也填上了 | 5 |
| 只在内层上的焊盘写到了顶层 | 18 |
| 拿没有孔的过孔当定位点，多出直径 0.001 mm 的钻孔 | 候补 2 |
| 丝印上的尺寸标注没有画出来 | 4、5 |
| 丝印上反白的标签（白底镂空的字）变成了普通文字 | 1、20、27 |

**核对的误报，转换本身没有错：** 可读的 12 块里，有 10 块的原厂文件明明是同一版本，却说不是。原来是把焊盘、铜皮列成表逐个配对，碰到没见过的导出选项和写法就对不上；现在改成每一层整个画出来相减。另外几块只错在阻焊开窗的圆角、原设计里本来就相连的网络、读取结果里的个别乱码上。

每个问题都做成了测试，见 `tests/test_fonts.py`、`tests/test_reference.py`、`tests/test_writer.py` 等。

**换掉的两块。** 按规则 5，预检查出以后，又把两边叠在一起画出来看过：

- 4 号的原厂文件是别的版本：底面有一个器件换过封装，451 个孔里有 12 个对不上，铺铜也不同。候补 1 的原厂文件其实是另一块板子，外形 25 × 47 mm，而板子文件是 46.5 × 31 mm，所以也不能用。换成候补 2。
- 15 号的原厂文件是别的版本：布局改过很多，201 个孔只对上 103 个。换成候补 3。

这两块转换的结果与板子文件的读取结果逐层一致，只是没有原厂文件可以作证，证书的结论是“需要人工确认”。

| 编号 | 板子 | 第一轮 | 改正以后 | 与原厂文件核对了多少 |
|---|---|---|---|---|
| 1 | L-ink 电子墨水屏 NFC 卡片 | 读不了 | 通过 | 2 层铜，169 个焊盘，70 个孔 |
| 5 | 100 路售货机电机驱动板 | 有差异：图元个数、铜层、文字 | 通过 | 2 层铜，652 个焊盘，417 个孔 |
| 6 | K001 三键键盘 | 有差异：网表、铜层、开窗、丝印、短路 | 通过 | 2 层铜，253 个焊盘，240 个孔 |
| 7 | HoloSpin 旋转 LED 显示屏 | 读不了 | 需要人工确认 | 2 层铜，4508 个焊盘，2361 个孔 |
| 8 | BitDogLab V7 教学板 | 有差异：图元个数 | 通过 | 2 层铜，354 个焊盘，118 个孔 |
| 9 | USB 转 DMX512 适配器 | 有差异：开窗 | 通过 | 2 层铜，75 个焊盘，26 个孔 |
| 10 | 以太网转 CAN 转换板 | 有差异：铜层、开窗、丝印 | 通过 | 2 层铜，654 个焊盘，222 个孔 |
| 13 | 超声成像开发套件的 ADC 板 | 有差异：连通性、铜层、开窗、重建内电层、短路 | 通过 | 4 层铜，496 个焊盘，506 个孔 |
| 16 | IRIS-2 成像仪的 CPU 板 | 有差异：开窗 | 通过 | 4 层铜，432 个焊盘，380 个孔 |
| 17 | 6502 电脑的 CPU 板 V1.2 | 读不了 | 通过 | 4 层铜，1499 个焊盘，1146 个孔 |
| 18 | PW-Sat2 卫星的 RadFET 辐射测量板 | 有差异：铜层、开窗、短路 | 通过 | 4 层铜，384 个焊盘，212 个孔 |
| 20 | 立方星电源板 | 读不了 | 通过 | 4 层铜，472 个焊盘，966 个孔 |
| 21 | USB4 固态硬盘盒 | 读不了 | 通过 | 4 层铜，660 个焊盘，438 个孔 |
| 23 | RocketLogger 数据记录仪 | 读不了 | 通过 | 6 层铜，1293 个焊盘，490 个孔 |
| 25 | 6 通道生理信号采集板 | 读不了 | 通过 | 6 层铜，416 个焊盘，231 个孔 |
| 26 | Biocoin 可穿戴电化学检测板 v1.3 | 有差异：开窗 | 通过 | 6 层铜，425 个焊盘，206 个孔 |
| 27 | 五路 GaN MPPT 控制器 | 读不了 | 通过 | 6 层铜，1421 个焊盘，2590 个孔 |
| 30 | AM625 核心模块，带 DDR4 | 有差异：开窗 | 通过 | 10 层铜，1274 个焊盘，579 个孔 |
| 候补 2 | 空气质量监测器 | 有差异：钻孔 | 通过 | 2 层铜，328 个焊盘，1302 个孔 |
| 候补 3 | Open Speech Platform 载板 V8 | 有差异：开窗 | 通过 | 4 层铜，1052 个焊盘，492 个孔 |

7 号出完 Gerber 以后，又把器件 P7_LED1 挪了 0.04 mm，旁边的铺铜和丝印跟着变了。工程跟的是板子文件，证书把这几处列出来请人确认，其余部分与原厂文件一致。按规则不算通过。

候补 3 是改正以后第一次跑就通过的。候补 2 第一次没有通过，查出了没有孔的过孔那一条。

**自己重做一遍。** 每个文件都固定在一个提交上，下载后核对校验值。候补的编号是 R1–R7：

```bash
portproof fetch --cases-file tests/blind.toml B5
portproof migrate cases/B5/货道电机驱动板.PcbDoc --gerber cases/B5/gerber
```

## 怎么选的

在 GitHub 上看了 2906 个有许可证的 Altium 相关仓库的文件清单，其中 226 个仓库的 487 块板子附有完整的原厂文件。从里面挑出 30 块，条件是：

- 许可证允许使用。写着禁止商用，或者说法前后矛盾的，都没有选；
- 附有同名的原厂 Gerber（铜层、阻焊、丝印、板框）和钻孔文件；
- 从提交记录看，Gerber 和板子是同一个版本。是否真的一致，下载后由预检确认；
- 每个仓库只选一块，开发时用过的仓库都不选。

选出来的板子有 2 层到 10 层，最早 2014 年，最新 2026 年。7 块有负片内电层，9 块来自国内作者或公司。

## 清单

共 30 块，374 MB。先测的 20 块 192 MB，验收的 10 块 182 MB。

大小包括板子和原厂文件。日期是这个版本的板子提交到 GitHub 的时间，设计时间可能更早。链接固定在选定的版本上。

| 编号 | 板子 | 铜层 | 许可证 | 大小 | 日期 | 什么时候测 |
|---|---|---|---|---|---|---|
| 1 | [L-ink 电子墨水屏 NFC 卡片](https://github.com/peng-zhihui/L-ink_Card/blob/e564ff6e246ad2e57836813481b42121a3032d55/Hardware/source/L-ink.PcbDoc)<br>peng-zhihui/L-ink_Card | 2 | GPL-3.0 | 5.3 MB | 2020-06 | 先测 |
| 2 | [Dream 96 无线键盘](https://github.com/Moxu0212/Wireless-Keyboard/blob/5b2cde191701c60038b038f7f7b05e589d9cca5f/HW/Dream_96_V2.0.PcbDoc)<br>Moxu0212/Wireless-Keyboard | 2 | GPL-3.0 | 14.6 MB | 2018-07 | 验收 |
| 3 | [声音采集器（课程项目）](https://github.com/siyouluo/SoundCollector/blob/5969cdf3316200b89dc493844d62cf18fc13ec1e/AltiumDesignerProject/soundcollector.PcbDoc)<br>siyouluo/SoundCollector | 2 | GPL-3.0 | 9.9 MB | 2019-04 | 验收 |
| 4 | [四位辉光钟](https://github.com/kmakise/NixieX4V1/blob/dc4166f00542cd0341babcf9fc3b09f44bef5f9c/PCBproject/NixieProject/NixiePCB_V1.00.PcbDoc)<br>kmakise/NixieX4V1 | 2 | BSD-3-Clause | 14.6 MB | 2020-10 | 先测 |
| 5 | [100 路售货机电机驱动板](https://github.com/RenBuyi-code/vending-machine-100ch/blob/c55243cbbc695788bde7e73f6f8764eebf393e1d/HW/%E5%BC%B9%E7%B0%A7%E8%B4%A7%E9%81%93%E7%94%B5%E6%9C%BA%E9%A9%B1%E5%8A%A8%E6%9D%BFV0816/PCB/%E8%B4%A7%E9%81%93%E7%94%B5%E6%9C%BA%E9%A9%B1%E5%8A%A8%E6%9D%BF.PcbDoc)<br>RenBuyi-code/vending-machine-100ch | 2 | Apache-2.0 | 33.7 MB | 2026-04 | 先测 |
| 6 | [K001 三键键盘（量产产品）](https://github.com/SonicloudTech/sonicloud-open-hardware/blob/51b6f28ff5f2b1dc65ccbf602ea2a2c287f19aab/K001_FR2012/K001%E4%B8%89%E9%94%AE%E9%94%AE%E7%9B%98-B85_%E6%89%93%E6%9D%BF/K001_3K_3M_ARGB%20V1.0%E4%B8%89%E9%94%AE%E9%94%AE%E7%9B%98/K001_3K_3M_ARGB%20V1.0%E4%B8%89%E9%94%AE%E9%94%AE%E7%9B%98.PcbDoc)<br>SonicloudTech/sonicloud-open-hardware | 2 | CERN-OHL-P-2.0 | 6.3 MB | 2026-12 | 先测 |
| 7 | [HoloSpin 旋转 LED 显示屏](https://github.com/zhupingqi/HoloSpin/blob/f2ac7d8d0a87c38471b5964bb483e2048605162e/hardware/3208led2%E5%B1%82%E6%9D%BF/3208%E5%B1%8F%E5%B9%95x8.PcbDoc)<br>zhupingqi/HoloSpin | 2 | Apache-2.0 | 7.7 MB | 2026-12 | 先测 |
| 8 | [BitDogLab V7 教学板](https://github.com/BitDogLab/BitDogLab/blob/2e8317f3d0a103579e7ed7ee13387519c898c074/pcb-prototyping/BitDogLab%20V7/BitDogLab%20V7.PcbDoc)<br>BitDogLab/BitDogLab | 2 | CERN-OHL-S-2.0 | 13.6 MB | 2026-06 | 先测 |
| 9 | [USB 转 DMX512 适配器（俄文文件名）](https://github.com/S-LABc/Adapter-USB-DMX512/blob/2867ab45717f86db3869f83caa4c801c8767e2ac/Altium_Designer_Project/%D0%90%D0%B4%D0%B0%D0%BF%D1%82%D0%B5%D1%80_USB-DMX512.PcbDoc)<br>S-LABc/Adapter-USB-DMX512 | 2 | MIT | 2.0 MB | 2021-02 | 先测 |
| 10 | [以太网转 CAN 转换板](https://github.com/MikhailBerezhanov/CNCU-01/blob/38aca4e3e0b9030017653cf75c057f95de9694cc/pcb/ETH_CAN.PcbDoc)<br>MikhailBerezhanov/CNCU-01 | 2 | GPL-3.0 | 14.0 MB | 2022-04 | 先测 |
| 11 | [水下机器人声呐板](https://github.com/cheehieu/usc-auv-passive-sonar/blob/f0b1bf64e74dd17d6ca36cb65259e7c69c0f6a5b/hw/Altium/sonar.PcbDoc)<br>cheehieu/usc-auv-passive-sonar | 2 | GPL-2.0 | 1.3 MB | 2014-12 | 验收 |
| 12 | [19×19 超声相控阵的放大器板](https://github.com/ultrasonic-phased-array/hardware/blob/dbfc3d3d0eec2a1b173f12a997998f27d9cd7326/amp.PcbDoc)<br>ultrasonic-phased-array/hardware | 2 | GPL-3.0 | 60.1 MB | 2017-10 | 验收 |
| 13 | [超声成像开发套件的 ADC 板](https://github.com/kelu124/murgen-dev-kit/blob/61cf772e4a7915d606a14c878e415dbfab5014b2/hardware/Altium/PCB/echOpen_ADC_Card.PcbDoc)<br>kelu124/murgen-dev-kit | 4，其中 2 层负片 | TAPR OHL 1.0 | 9.3 MB | 2016-04 | 先测 |
| 14 | [Battman 锂电池管理板](https://github.com/raphaelchang/battman-hardware/blob/04a6c9663a0b5401d90a234c7c3801d88d8ed309/BMS/BMS.PcbDoc)<br>raphaelchang/battman-hardware | 4，其中 2 层负片 | LGPL-3.0 | 10.7 MB | 2020-12 | 验收 |
| 15 | [NetLoc UWB 定位扩展板](https://github.com/BerndBaumann/NetLoc/blob/5ebe292abec3d42ba367a888483c9b2bfd6853f0/hardware/altium_project/PCB2.PcbDoc)<br>BerndBaumann/NetLoc | 4，其中 2 层负片 | GPL-3.0 | 1.8 MB | 2019-04 | 先测 |
| 16 | [IRIS-2 成像仪的 CPU 板](https://github.com/bultza/IRIS2-hardware/blob/1f6fd6500413d8342d47f82c2771fda27092832a/IRIS2_PCB_CPU/IRIS2_PCB_CPU.PcbDoc)<br>bultza/IRIS2-hardware | 4，其中 2 层负片 | CERN-OHL-W-2.0 | 3.2 MB | 2024-09 | 先测 |
| 17 | [6502 电脑的 CPU 板 V1.2](https://github.com/TerryAbs/ABSDataSystems/blob/6f6c2ea544874621265399182abdb39df3e4d08c/Altium/ProjectFiles/CPU_Board_V1_2/6502_CPU_MainBoard_PCB_V1_2.PcbDoc)<br>TerryAbs/ABSDataSystems | 4，其中 2 层负片 | MIT | 7.1 MB | 2025-10 | 先测 |
| 18 | [PW-Sat2 卫星的 RadFET 辐射测量板](https://github.com/PW-Sat2/hardware/blob/a2742a9148948ea3165d61e52f095e15a023c17d/RadFET-EM/RadFET_EM1/tags/2016-12-12_technoservice_manufactured/pcb.PcbDoc)<br>PW-Sat2/hardware | 4 | AGPL-3.0 | 4.4 MB | 2019-05 | 先测 |
| 19 | [OVT13 开源笔记本的键盘板](https://github.com/OV-Tech-GmbH/OVT13/blob/ec9f51d904c814e3c11d6047c5246116b7554162/01_Electronics/01_Keyboard/KB-PCB-R02/PCB/KB-PCB-R02.PcbDoc)<br>OV-Tech-GmbH/OVT13 | 4 | CERN-OHL-S-2.0 | 27.1 MB | 2024-03 | 验收 |
| 20 | [立方星电源板](https://github.com/Dominik-Workshop/cube-sat-eps/blob/dda97a1e6d9d0d365c1fea1a4fddc5343510604a/pcb/EPS.PcbDoc)<br>Dominik-Workshop/cube-sat-eps | 4 | MIT | 8.1 MB | 2024-05 | 先测 |
| 21 | [USB4 固态硬盘盒（40 Gbps）](https://github.com/Leaves232/2230-USB4-SSD-Enclosure-Design/blob/f2046fded8612ea35b2329aab6dbffcf927054f3/ASM2464PD%20DEMO%20Board%20B2%20%5BAltium%20Designer%5D/ASM2464PD%20-%20B2%20Sample.PcbDoc)<br>Leaves232/2230-USB4-SSD-Enclosure-Design | 4 | MIT | 5.4 MB | 2025-06 | 先测 |
| 22 | [TK8620 ExpressLRS 接收模块](https://github.com/Taolink-Tech/TK8620-ELRS/blob/abb490c5d2b7808f3ef1e58eebeb1f2f67eb123e/hardware/boards/tk8620-elrs-rx/eda/altium/ELRS-RX-MODULE-V11-20260204.PcbDoc)<br>Taolink-Tech/TK8620-ELRS | 4 | CERN-OHL-P-2.0 | 2.4 MB | 2026-07 | 验收 |
| 23 | [RocketLogger 数据记录仪](https://github.com/ETHZ-TEC/RocketLogger/blob/3a12ee21a657a34693f50e0c35b2aa22782c5740/hardware/pcb/Cape/PCB.PcbDoc)<br>ETHZ-TEC/RocketLogger | 6 | BSD-3-Clause | 15.3 MB | 2017-04 | 先测 |
| 24 | [OAK-D-LR 深度相机](https://github.com/luxonis/oak-hardware/blob/51fee507ca16bb3d5e9372b01820c4d44ac665b7/BC2087_OAK-D-LR/PCB/BC2087.PcbDoc)<br>luxonis/oak-hardware | 6 | MIT | 20.4 MB | 2023-02 | 验收 |
| 25 | [6 通道生理信号采集板](https://github.com/ETH-PBL/QVar_VitalPack/blob/f268acf9a3d78bf0de99f11a4877ba2461c3a040/hardware/PCB/QVAR6_VC_Backpack.PcbDoc)<br>ETH-PBL/QVar_VitalPack | 6 | SHL-0.51 | 5.2 MB | 2025-07 | 先测 |
| 26 | [Biocoin 可穿戴电化学检测板 v1.3](https://github.com/ProfDrewHall/Biocoin/blob/a2ca2af3df8ed2fd671d08deb3beeeaf3d2394bf/PCB/Biocoin/design/Biocoin_v1.3.PcbDoc)<br>ProfDrewHall/Biocoin | 6 | CERN-OHL-W-2.0 | 4.0 MB | 2026-03 | 先测 |
| 27 | [五路 GaN MPPT 控制器](https://github.com/a-m-a-c/gan_mppt/blob/a0334f028740111e33e9701eca4839558614befd/hardware/mppt.PcbDoc)<br>a-m-a-c/gan_mppt | 6 | MIT | 22.3 MB | 2026-09 | 先测 |
| 28 | [14 串锂电池管理从板](https://github.com/Kubranur-code/bms-slave-14s-mc33771c/blob/3a7a248cca5b6605ad43235b2fa6e224594a2524/hardware/PCB1.PcbDoc)<br>Kubranur-code/bms-slave-14s-mc33771c | 6，其中 2 层负片 | CERN-OHL-P-2.0 | 4.2 MB | 2026-11 | 验收 |
| 29 | [Sonata XL FPGA 开发板](https://github.com/newaetech/sonata-pcb/blob/cfb1feba3422b14baf347856af13f230ba7856f2/sonata-xl/sonata_altium_project/cheriot-test.PcbDoc)<br>newaetech/sonata-pcb | 8 | Apache-2.0，部分 PCB 文件 CC BY-SA 4.0 | 31.3 MB | 2025-04 | 验收 |
| 30 | [AM625 核心模块，带 DDR4](https://github.com/joshbrew/PunyPi/blob/20b1b6f8dccf2864d15ebe0183c7b5cb0b4a6cbf/AM625_Chiplet_Altium/PCB/PCB%20MODULE%20AM625.PcbDoc)<br>joshbrew/PunyPi | 10，其中 2 层负片 | GPL-3.0 | 8.3 MB | 2024-02 | 先测 |

## 候补

共 7 块，84 MB，用到时才下载。用层数相同的候补，按编号顺序来；8 层以上没有找到合适的，用 6 层的候补。

| 编号 | 板子 | 铜层 | 许可证 | 大小 | 日期 |
|---|---|---|---|---|---|
| 候补 1 | [USB 转 CAN 适配器](https://github.com/rm-controls/rm_usb2can/blob/02185f038d7b4555801dbbf6ebae11517dd4ad42/circuit/USB2CAN.PcbDoc)<br>rm-controls/rm_usb2can | 2 | MIT | 18.5 MB | 2021-08 |
| 候补 2 | [空气质量监测器](https://github.com/SergeiSOficial/icaRUS/blob/dae979b5c862ebc8de28936129a81c242fb041ee/hardware/icaRUSv0.2/icaRUSv0.2.PcbDoc)<br>SergeiSOficial/icaRUS | 2 | CC0-1.0 | 5.8 MB | 2021-11 |
| 候补 3 | [Open Speech Platform 载板 V8](https://github.com/nihospr01/OpenSpeechPlatform-2020B/blob/a4f0420bb6b02443be49eb8803c3143ccf09e5f9/Hardware/Carrier%20%28PCD%29/OSP_Carrier_V8/OSP_Carrier_V8.PcbDoc)<br>nihospr01/OpenSpeechPlatform-2020B | 4 | BSD-2-Clause | 7.3 MB | 2019-12 |
| 候补 4 | [无线安防检测器（土耳其文）](https://github.com/mesihcelik/Wireless-Security-Detector/blob/d4b95154c8203eeca9fadb94eb1e04dc4931e907/HedefProjem.PcbDoc)<br>mesihcelik/Wireless-Security-Detector | 4，其中 2 层负片 | GPL-3.0 | 8.4 MB | 2021-11 |
| 候补 5 | [低成本脑电采集板](https://github.com/XavierAsghar/Low-Cost-EEG/blob/2a0e3e749e9ea47ec10d3169649397e2479abf66/Hardware/PCB_Altium_Project/EEG_PCB.PcbDoc)<br>XavierAsghar/Low-Cost-EEG | 4 | GPL-3.0 | 8.0 MB | 2026-06 |
| 候补 6 | [LuckyStar-H3 核心板（全志 H3）](https://github.com/KonataDev/LuckyStar-H3/blob/41956720236488954e45819c2d4d3dd5c0d1126c/hardware/Boards/CoreBoard/Boards/Board.PcbDoc)<br>KonataDev/LuckyStar-H3 | 6 | MIT | 17.5 MB | 2022-11 |
| 候补 7 | [EtherCAT 六口模块](https://github.com/haroonismailbasha/H4_EtherCAT_6-Port_Module/blob/e78d075928ec91eb349c7c548fb4f5c98218c558/H4_6-port_EtherCAT_Junction_Module.PcbDoc)<br>haroonismailbasha/H4_EtherCAT_6-Port_Module | 6 | BSD-3-Clause | 18.4 MB | 2023-08 |
