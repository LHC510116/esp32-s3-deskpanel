# ESP32-S3 桌面副屏 · DeskPanel

把一块 2.8 寸的小屏变成电脑的第二块屏：**能投屏、能看电脑状态、能当电子相框，还带触摸和电池**。
电脑这一端是一个双击就能用的 Windows 软件（不用浏览器、不用装驱动），板子这一端是自己写的固件。

- 固件版本：**4.1.0**（ESP32-S3 / Arduino）
- 上位机版本：**v5.6**（Windows，Python + tkinter，已打包成单个 exe）
- 许可：MIT，随便改、随便用，商用也行

![主界面](截图/01-主界面-浅色.png)

## 三分钟上手

1. **烧固件**：`固件/` 里三个 bin 用 esptool 烧到 `0x0 / 0x8000 / 0x10000`（[详细步骤](#方法-a直接用编译好的-bin最快)）
2. **装软件**：到 [Releases](../../releases) 下 `ESP32-S3-Panel-v5.6.exe`，双击打开
3. **连板子**：板子第一次开机会自己开一个热点，名字是 `DeskPanel-S3-` 加四位十六进制（屏上也会显示），
   密码 `12345678`。用电脑连上它，浏览器开 `192.168.4.1` 填你家 WiFi（**只能 2.4GHz**）→
   然后在软件里点「重新发现」→「开始投屏」

> 没有路由器也没关系：电脑开「移动热点」，板子连它，一样能用。

---

## 目录

- [它能做什么](#它能做什么)
- [你需要准备什么](#你需要准备什么)
- [接线表](#接线表)
- [第一步：把固件烧进板子](#第一步把固件烧进板子)
- [第二步：装上电脑端软件](#第二步装上电脑端软件)
- [第三步：连上板子](#第三步连上板子)
- [软件每一页怎么用](#软件每一页怎么用)
- [TF 卡：相册、壁纸、截图存卡](#tf-卡相册壁纸截图存卡)
- [电池与电量显示](#电池与电量显示)
- [时钟：6 种版式 + 自动对时](#时钟6-种版式--自动对时)
- [常见问题](#常见问题)
- [想改代码？协议与结构在这](#想改代码协议与结构在这)
- [目录结构](#目录结构)
- [许可与致谢](#许可与致谢)

---

## 它能做什么

| 功能 | 说明 |
| --- | --- |
| **投屏** | 电脑桌面实时推到屏上。走 WiFi，不用插线；软件里能调帧率、画质、旋转、反色 |
| **电脑状态** | CPU / 内存 / 显卡 / 磁盘 / 温度 / 网络，做成一块小仪表盘推到屏上（不占桌面） |
| **桌面 + 状态叠加** | 桌面画面右下角压一条状态栏，一边用一边能瞄一眼占用 |
| **壁纸与时钟** | 不投屏时显示卡里的图片，叠上大号时间日期、电量、WiFi 信号，像一块锁屏。**6 种版式**随便挑 |
| **离线相册** | 卡里放一堆图，板子自己按秒轮播，**电脑关机也照转** |
| **TF 卡管理** | 在软件里列目录、上传、下载、删除、格式化、预览图片，不用拔卡、不用「我的电脑」 |
| **截图存卡** | 板子正在显示的那一帧，一键存成 JPEG 到卡上 |
| **触摸板** | 板子的触摸屏当电脑的触控板用（移动鼠标 / 单击 / 右键） |
| **主题工坊** | 在软件里拖拽排版「电脑状态」那一屏，存成 `.esptheme`，也可以直接推到板子上 |
| **固件烧录** | 软件里选串口、点一下就能烧固件，不用开 Arduino IDE |
| **电池** | 板子有电池接口，软件右上角实时显示电量百分比，壁纸屏上也画 |

深色 / 浅色两套外观，右上角还能点开「网络」面板看板子和电脑各自的 WiFi 情况。

![壁纸与时钟](截图/03-壁纸与时钟.png)
![TF 卡](截图/05-TF卡.png)

---

## 你需要准备什么

| 东西 | 具体要求 | 大概价格 |
| --- | --- | --- |
| 开发板 | **ESP32-S3**，带 8MB PSRAM + 16MB Flash（这版固件按这个配置编的；换配置见[改配置](#改配置换板子或换屏)） | 40~80 元 |
| 屏幕 | **2.8 寸 ILI9341V，320×240，SPI 接口，带 FT6336G 电容触摸** | 40~70 元 |
| TF 卡 | microSD，**FAT32**，建议 8~32G（64G 也能用，但要先格成 FAT32，见 [TF 卡](#tf-卡相册壁纸截图存卡)） | 20 元 |
| 电池 | 3.7V 锂电（板子带 TP4054 充电） | 可选 |
| 电脑 | Windows 10/11，同一 WiFi 或热点 | — |

> 我用的这块是「2.8 寸 ILI9341 + FT6336G 触摸」的成品模组（LCDWiki 那套资料），
> 引脚定义在 `固件源码/PcDisplayTcp/config.h` 里全是配置项，换板子改这一处就行。

---

## 接线表

### 屏幕（SPI）

| 屏幕引脚 | ESP32-S3 |
| --- | --- |
| SCLK / SCK | IO12 |
| MOSI / SDA | IO11 |
| CS | IO10 |
| DC / RS | IO13 |
| RST | IO46 |
| BL（背光） | IO45 |

### 触摸（I2C）

| 触摸引脚 | ESP32-S3 |
| --- | --- |
| SDA | IO16 |
| SCL | IO15 |
| RST | IO18 |
| INT | IO17 |

### TF 卡（SDIO 4 线，不是 SPI）

| 卡座引脚 | ESP32-S3 |
| --- | --- |
| CLK | IO38 |
| CMD | IO40 |
| D0 | IO39 |
| D1 | IO41 |
| D2 | IO48 |
| D3 | IO47 |

> 卡座没有引出「插卡检测」脚，所以固件是靠「挂载成不成功」判断有没有卡。
> 只用 1 线也能跑（把 `SD_BUS_WIDTH_4BIT` 改 false），但慢很多。

### 其它

| 用途 | ESP32-S3 |
| --- | --- |
| 电池电量检测（ADC） | IO9 |
| BOOT 键 | IO0（板载） |
| RGB 灯 | IO42（本固件没用） |

---

## 第一步：把固件烧进板子

### 方法 A：直接用编译好的 bin（最快）

`固件/` 里有三个文件，全部烧进去：

| 文件 | 烧到地址 |
| --- | --- |
| `PcDisplayTcp.ino.bootloader.bin` | `0x0` |
| `PcDisplayTcp.ino.partitions.bin` | `0x8000` |
| `PcDisplayTcp.ino.bin` | `0x10000` |

用 `esptool` 一条命令搞定（先 `pip install esptool`）：

```bash
python -m esptool --chip esp32s3 --port COM4 --baud 921600 write_flash -z \
  0x0     PcDisplayTcp.ino.bootloader.bin \
  0x8000  PcDisplayTcp.ino.partitions.bin \
  0x10000 PcDisplayTcp.ino.bin
```

> **进不去下载模式？** 按住板子上的 **BOOT** 键不放，点一下 **RST（复位）** 键，再松开 BOOT，
> 这时串口会多出一个 `COM4`（下载模式）。烧完点一下 RST 就正常启动。
> 如果只按住 BOOT 拔插 USB 也行，效果一样。

### 方法 B：自己编译（改了代码要走这条）

需要 `arduino-cli` + ESP32 core **3.3.13**：

```bash
arduino-cli core install esp32:esp32@3.3.13
arduino-cli lib install "LovyanGFX" "JPEGDEC"
```

编译（在 `固件源码/PcDisplayTcp/` 的上一级目录执行）：

```bash
arduino-cli compile \
  --fqbn "esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi,CPUFreq=240,PartitionScheme=huge_app" \
  --output-dir ./out \
  ./PcDisplayTcp
```

这几个板卡选项不能省：

| 选项 | 值 | 为什么 |
| --- | --- | --- |
| `PSRAM` | `opi` | 8MB PSRAM，JPEG 缓冲放在这里 |
| `FlashSize` | `16M` | 16MB Flash |
| `PartitionScheme` | `huge_app` | 固件 1.6MB，默认分区装不下 |
| `CDCOnBoot` | `cdc` | USB 串口打印调试信息 |

> 想开更详细的串口日志，编译时加 `--build-property "build.defines=-DCORE_DEBUG_LEVEL=5"`，
> WiFi / 文件系统 / SD 卡的内部报错就都会打出来。

---

## 第二步：装上电脑端软件

### 方法 A：下载 exe（推荐）

到 [Releases](../../releases) 下 `ESP32-S3-Panel.exe`，放到一个文件夹里双击就能用。
第一次运行 Windows 可能提示「已保护你的电脑」→ 点「更多信息」→「仍要运行」（这是没买代码签名的正常现象）。

### 方法 B：跑源码

```bash
pip install -r requirements.txt
python main.py
```

> Python 版本 3.11 最稳。3.13+ 个别版本的 Pillow 会报 `unknown slot ID`，遇到就换 3.11。

exe 和源码读的配置文件是同一套字段，区别只在位置：
**exe 读它自己旁边的 `config.json`，源码版读 `上位机源码/config.json`。**

---

## 第三步：连上板子

1. 板子第一次上电会自己开一个热点，名字是 **`DeskPanel-S3-` + 四位十六进制**（每块板子不一样，屏上会写），
   密码 **`12345678`**。用手机或电脑连上它，浏览器打开 `192.168.4.1` 填你家 WiFi 的名字和密码
   （**只能 2.4GHz，5G 连不上**）。热点名想改就改 `config.h` 里的 `CONFIG_AP_PREFIX`。
2. 保存后板子重启，之后会自动连那个 WiFi。
3. 电脑端软件打开，点左上「**连接与投屏**」→ 点「**重新发现**」，软件会自己找到板子（不用记 IP）。
   找到后点「**开始投屏**」，屏上就有画面了。

> 板子的 IP 是路由器/热点动态分配的，**会变**。软件每 8 秒自己重新找一次，
> 换了 IP 也能自动接回来，不用手填。

**Windows 自带的「移动热点」也可以用**：电脑开热点 → 板子连这个热点 →
之后不联外网也能投屏（这招在没路由器的地方很好用）。

---

## 软件每一页怎么用

左侧导航按使用频率排的，从上到下：

### 1. 连接与投屏

![主界面浅色](截图/01-主界面-浅色.png)

- **板上显示什么**：三选一（壁纸 + 时钟 / 电脑状态 / 桌面 + 状态叠加）。板子上按 **BOOT 键**也能循环切换。
- 右上三个小按钮：**旋转 0°/90°/180°/270°**、**关屏 / 亮屏**、**连 WiFi**（重连）。
- **板子地址**：一般不用填，「重新发现」会自动填。知道 IP 也可以手填。
- **帧率 / 画质**：投屏流畅度就调这两个。无线环境差就降到 8~10 帧、画质 40。
- **开始投屏 / 停止**：停止后板子停在最后一帧。要看壁纸就得停止投屏（不然每帧都把它盖掉）。
- **启动与后台**：开机自启、隐藏到托盘、启动后自动连、PC 端反色、自适应画质。
- **硬件实时监控**：电脑自己的 CPU / 内存 / 显卡 / 磁盘，2 秒刷一次。
- 右上角三块牌子：**WiFi 强度**、**电池百分比**、**当前状态**。点 WiFi 或电池牌子会弹出「网络」面板，
  里面能同时看到板子和电脑各自的 WiFi 名称、信号、速率。

切换右上角「切换到深色 / 浅色」两套外观都能用，窗口拉大拉小布局会自己重排。

![深色](截图/02-主界面-深色.png)

### 2. 壁纸与时钟

![壁纸与时钟](截图/03-壁纸与时钟.png)

- 左边是「板子上此刻的壁纸」——**软件合成的预览**，跟屏上看到的一样（含时钟、电量、信号格）。
- **从电脑选图…**：挑一张图，自动裁成 320×240 铺满（不拉伸变形），存到卡上 `/theme/screensaver.jpg` 并立刻显示。
- **立即显示**：把卡上那张壁纸重新推上屏。
- **六个样式按钮**：居中 / 左上 / 左下 / 右下 / 顶部 / 只时间。按哪个屏上立刻就是哪个，当前那个是蓝底。
- **显示时间与日期**：关掉就只显示图，不叠字。
- **退出壁纸模式**：回到黑屏等待状态（之后电脑投屏就能接管）。
- 下面「卡上的图片」是卡里所有能当壁纸的图（`/theme` 和 `/album` 两个目录），**点一张就换上去**。

> 上壁纸会自动**停掉投屏**。这是故意的：板子只要收到一帧桌面就会把壁纸顶掉。

### 3. TF 卡

![TF 卡](截图/05-TF卡.png)

- 上面一行：当前路径、根目录、上一级、刷新、**格式化…**、**截屏存卡**。
- 第二行：预览、删除、设为屏保、加入相册、轮播开关 + 间隔秒数、上传文件、下载到电脑。
- 双击文件夹进入，双击图片看大图（大图窗口里可以直接「设为屏保」、左右翻页）。
- **截屏存卡**：把板子正在显示的那一帧存成 JPEG 到 `/shots/`（要先投屏，没画面会提示）。
- 上传/下载都是边传边显示进度；**传大文件时会自动暂停投屏**，否则两个抢带宽会断。

### 4. 主题工坊

![主题工坊](截图/06-主题工坊-深色.png)

「电脑状态」那一屏是可以在软件里自己排版的：左边画布 320×240，右边是元素列表，
拖位置、改字号、改颜色、选数据源（CPU 占用、内存、温度、磁盘…），
存成 `.esptheme` 文件，或者点「应用到板子」直接推上去。

`主题样例/` 里有两个现成的，双击软件里的「打开」就能载入。

### 5. 固件烧录

![固件烧录](截图/07-固件烧录.png)

选串口 → 点「开始烧录」，进度和日志都在页面里。烧完会提示你按一下板子的 RST 键。

### 6. 触摸板

把板子的触摸屏当电脑触控板：单指移动、单击、双指右键。点导航上的「触摸板」开关即可。

### 7. 使用说明

![使用说明](截图/08-使用说明.png)

就是这一套东西的精简版，界面里随时能查。

---

## TF 卡：相册、壁纸、截图存卡

### 卡必须先格成 FAT32

板子只认 FAT32。**新卡、exFAT 卡、没格式化的卡都挂不上**，表现是软件里「没插卡」。
两种办法：

1. 软件「TF 卡」页点 **格式化…**（会清空整张卡，有二次确认）；
2. 电脑上格成 FAT32（Windows 自带工具对 64G 以上卡不给 FAT32 选项，用第三方工具）。

### 卡上的目录

| 目录 | 放什么 |
| --- | --- |
| `/theme/` | 壁纸（`screensaver.jpg`） |
| `/album/` | 离线相册的图（一张一个文件，随便起名） |
| `/shots/` | 「截屏存卡」存下来的截图 |

上传图片时软件会自动把它们裁成 320×240、转成 JPEG 再传，这样板子解码最快。

### 离线相册

「加入相册」把图放进 `/album`，然后在 TF 卡页设一下间隔（秒），打开「轮播」。
板子就会自己一张张翻，**电脑关机也照转**。退出方法：板子上按一下 BOOT 键，或者电脑点「开始投屏」。

### 为什么传大文件有点慢

板子端用的是 Arduino `WebServer`，它解析上传表单是**逐字节**的，所以上限大概 150~170 KB/s。
8MB 的文件要 50 秒左右。想要更快得换专用 TCP 端口传裸流（这版没做，留给你发挥）。

---

## 电池与电量显示

板子自带 TP4054 充电 + IO9 分压检测。接上电池后：

- 软件右上角显示「电池 87%」，低于 25% 变黄、低于 10% 变红；
- 壁纸屏右上角也画百分比；
- 底部状态栏显示实测电压（如「电池 4.08V」）。

**百分比是估算的**（裸分压没有电量计），会漂几个百分点，看趋势别当真值。

### 校准分压系数

不同板子的分压电阻不一样，默认按 1/2 算（`BAT_DIV_RATIO = 2.0`）。测得不准就校准：

1. 串口（115200）敲 `bat`，会打印「引脚 mV / 电池 mV / 系数 / 百分比」；
2. 用万用表量一下电池真实电压，比如 3.90V，而串口算出 3.60V → 系数改成 `2.0 × 3.90 / 3.60 ≈ 2.17`；
3. 串口敲 `bat k=2.17` 立刻生效，满意了再改 `config.h` 里的 `BAT_DIV_RATIO` 重新编译（不然重启会丢）。

> 我实测这块板子系数正好是 2.0（引脚 2037mV → 电池 4074mV），但你的板子不一定。

---

## 时钟：6 种版式 + 自动对时

| 编号 | 版式 |
| --- | --- |
| 0 | 居中（时间正中，日期在下） |
| 1 | 左上 |
| 2 | 左下 |
| 3 | 右下 |
| 4 | 顶部居中 |
| 5 | 只时间（不显示日期） |

三种换法：软件「壁纸与时钟」页的六个按钮、`GET /wall?style=N`、串口 `wallstyle N`。

时间是板子自己联网对时的（`ntp.aliyun.com`，时区 +8）。刚上电头半分钟会显示「时间同步中」，
连上网之后自动校准，之后**断网也继续走**。

文字是**白字黑描边**，不铺黑底——所以壁纸始终是铺满整屏的。

---

## 常见问题

**Q：软件里一直「板子未连接」/ 找到了但连不上？**
先看板子屏上有没有 IP。没有就是没连上 WiFi：板子只支持 2.4GHz，5G 热点连不上。
`连 WiFi` 按钮可以让它重连一次。

**Q：电脑的「移动热点」显示有设备连着，但板子说没连上？**
Windows 热点有时候会「假开着」——显示还挂着几个客户端，其实热点已经死了（常见于电脑 WiFi 切到别的网络之后）。
在 PowerShell 里把热点停掉再开一次就好：

```powershell
[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime] | Out-Null
$mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile([Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile())
$mgr.StopTetheringAsync().AsTask().Wait(15000)
Start-Sleep -Milliseconds 800
$mgr.StartTetheringAsync().AsTask().Wait(20000)
```

**Q：TF 卡插着但软件说没卡？**
八成是格式不对（exFAT / 新卡没格式化）。点「TF 卡」页的 **格式化…** 就好。
如果格式化也失败，把卡拔出来擦一下触点、确认插到底——卡座接触不良很常见。

**Q：卡里明明有图，「TF 卡」页却是空的？**
先点「刷新」。还空就说明卡没挂上（同上一条）。根目录偶尔会有几个名字显示成「_」的残渣，
那是 FAT 表的删除残留，固件已经把它们过滤掉了。

**Q：设为屏保了，板子上没变化？**
投屏还在推帧，屏保被下一帧盖掉了。点「停止投屏」，或者重设一次屏保（软件会自动停投屏）。

**Q：投屏帧率上不去，一直 6~8 帧？**
板子解 JPEG + WiFi 传输就是这个上限（实测 7~8fps）。想更快只能降画质/降分辨率，或者改固件走专用 TCP 传裸流。

**Q：屏上画面反了 / 颜色不对？**
`config.h` 里 `LCD_INVERT`、`SCREEN_ROTATION` 两个配置项调一下，重新编译。

**Q：烧录时提示 `cannot find -lxtensa: Invalid argument`？**
工具链路径里有中文。把 Arduino / 工具链整个放到纯英文路径下。

**Q：改了 `config.h` 的引脚，编译能过但屏不亮？**
屏不亮基本是 SPI 引脚或背光脚接错了；触摸不灵是 I2C 两根线（SDA/SCL）反了。

**Q：软件窗口拉大之后右边有黑边？**
v5.2 之后不会了，所有页面都跟着窗口重排。如果还看到，说明你跑的是旧 exe，换新的。

---

## 想改代码？协议与结构在这

### HTTP 接口（板子默认 80 端口）

| 路径 | 方法 | 作用 |
| --- | --- | --- |
| `/` | GET | 板子自己的网页控制台 |
| `/status` | GET | 状态 JSON（版本、IP、SSID、RSSI、fps、卡、电量、壁纸、相册…） |
| `/save` | POST | 保存 WiFi 配置 |
| `/hid` | GET | 触摸板开关 |
| `/sleep` | GET | 息屏 / 亮屏 |
| `/reconnect` | GET | 重连 WiFi |
| `/reboot` | GET | 重启 |
| `/reset` | GET | 清掉 WiFi 配置（回到配网热点） |
| `/sd?path=/` | GET/POST | 列目录 |
| `/sd/download?path=` | GET | 下载文件 |
| `/sd/upload` | POST | multipart 上传（`path` 参数可选） |
| `/sd/delete?path=` | GET/POST | 删除 |
| `/sd/mkdir?path=` | POST | 建目录 |
| `/sd/format?confirm=1` | POST | 把卡格成 FAT32 |
| `/sd/view?path=` | GET | 立刻把某张 JPEG 显示到屏上 |
| `/wall?show=1&clock=1&style=N&path=` | GET/POST | 壁纸模式 + 时钟 + 版式 |
| `/album?on=1&interval=秒&dir=/album` | GET/POST | 离线相册轮播 |
| `/capture` | POST | 把当前帧存到 `/shots/` |
| `/bat?k=2.0` | GET | 电池读数 / 改分压系数 |

### 投屏协议（TCP 3333）

```
[ "ESPF" ][ 4 字节小端长度 ][ 一整个 JPEG ]
```

一帧一个包，收到就解，没收到就停着。**同一时间只接受一个客户端**。

### 自动发现（UDP 3334）

电脑往 3334 广播 `ESP32-DISCOVER`，板子回：

```
ESP32-DISPLAY|<板子IP>|3333|<固件版本>
```

软件就是靠这个自动找到板子的（所以换 IP 不用手填）。

### 代码结构

```
上位机源码/
├── main.py          主界面、投屏线程、状态轮询、页面调度
├── protocol.py      TCP 投屏、HTTP 控制、UDP 发现、TF 卡客户端
├── capture.py       GDI 抓屏（ctypes）
├── theme_render.py  .esptheme → PIL 渲染
├── theme_editor.py  主题工坊
├── sd_page.py       TF 卡页
├── wall_page.py     壁纸与时钟页
├── flash_page.py    固件烧录页
├── flasher.py       esptool 封装
├── help_page.py     使用说明页
├── ui_kit.py        自绘控件库（圆角卡片 / 按钮 / 输入框 / 图标）
├── audit_ui.py      自检：控件遮挡、出界
├── audit_theme.py   自检：深浅两套的对比度
└── audit_shot.py    自动截图

固件源码/PcDisplayTcp/
├── PcDisplayTcp.ino  主程序：LGFX、WiFi、HTTP、投屏、触摸、串口命令
├── config.h          所有可调项（引脚 / 版本 / 缓冲区 / TF 卡 / 电池）
└── sd_card.h         TF 卡：挂载、文件接口、壁纸、相册、截图
```

### 改配置换板子或换屏

`config.h` 里都是常量，改完重新编译即可：

```c
static constexpr int PIN_TFT_SCLK = 12;   // 屏幕
static constexpr int PIN_SD_CLK  = 38;    // TF 卡
static constexpr int PIN_BAT_ADC = 9;     // 电池
static constexpr bool SD_BUS_WIDTH_4BIT = true;
static constexpr float BAT_DIV_RATIO = 2.0f;
static constexpr int WALL_CLOCK_STYLE = 0; // 默认时钟版式
```

### 调试用的串口命令（115200）

| 命令 | 作用 |
| --- | --- |
| `sd` | 重新挂载 TF 卡，打印总/已用空间 |
| `sd ls` | 打印卡根目录条目（含原始 hex，排查乱码用） |
| `sd format` | 把卡格成 FAT32 |
| `sd probe` | 裸扇区读写探针（判断卡到底通不通） |
| `bat` / `bat k=2.17` | 看电池读数 / 改分压系数 |
| `wallstyle N` | 切换时钟版式 |

---

## 目录结构

```
esp32-s3-deskpanel/
├── README.md          ← 你正在看的
├── CHANGELOG.md       ← 版本记录
├── LICENSE            ← MIT
├── requirements.txt   ← 上位机依赖
├── 截图/              ← 界面截图
├── 上位机源码/        ← Windows 端（Python）
│   └── firmware/      ← 内置固件（给「固件烧录」页用）
├── 固件源码/          ← ESP32-S3 端（Arduino）
│   └── PcDisplayTcp/
├── 固件/              ← 编译好的 bin，可直接烧
└── 主题样例/          ← .esptheme 示例
```

---

## 许可与致谢

MIT License，见 [LICENSE](LICENSE)。随便改、随便用、商用也行，出事不负责。

用到的开源库：

- [LovyanGFX](https://github.com/lovyan03/LovyanGFX) —— 屏幕驱动
- [JPEGDEC](https://github.com/bitbank2/JPEGDEC) —— JPEG 解码（板子收帧用）
- 内置 TJpgDec（LovyanGFX 自带）—— 卡上的图解码
- [Pillow](https://python-pillow.org/)、[pyserial](https://github.com/pyserial/pyserial)、
  [esptool](https://github.com/espressif/esptool)、[pystray](https://github.com/moses-palmer/pystray)

界面里的图标全部是代码画的（`ui_kit.py` 里的 `draw_icon`），没有用第三方图标集。

有问题欢迎开 issue；想加功能直接提 PR。