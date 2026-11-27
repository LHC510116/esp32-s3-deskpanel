// ============================================================
// ESP32-S3 无线桌面显示器 · 板级配置
// ------------------------------------------------------------
// 换板子/换屏/换接线，只改这个文件，.ino 不用动。
// 这里每一项都标了「改它会怎样」，照着改就行。
// ============================================================
#pragma once

// ------------------------------------------------------------
// 1. 版本与名字
// ------------------------------------------------------------
#define FW_VERSION      "4.1.0"
#define FW_BUILD_DATE   __DATE__ " " __TIME__
#define DEVICE_TITLE    "ESP32-S3 无线桌面显示器"
#define DEVICE_MODEL    "ESP32-S3"

// 配网热点的名字前缀，后面会自动拼 4 位芯片编号，
// 这样同一屋里放两块板子也不会撞名。
#define CONFIG_AP_PREFIX   "DeskPanel-S3-"
#define CONFIG_AP_PASSWORD "12345678"

// 首次刷机如果不写这两行，设备会直接进手机配网页。
// 想跳过配网可以直接把家里的 Wi-Fi 填进来。
#define DEFAULT_WIFI_SSID      ""
#define DEFAULT_WIFI_PASSWORD  ""

// ------------------------------------------------------------
// 2. 屏幕（2.8 寸 ILI9341 240x320 + FT6336G 触摸）
// ------------------------------------------------------------
static constexpr int  PIN_TFT_SCLK = 12;
static constexpr int  PIN_TFT_MOSI = 11;
static constexpr int  PIN_TFT_MISO = 13;
static constexpr int  PIN_TFT_CS   = 10;
static constexpr int  PIN_TFT_DC   = 46;
static constexpr int  PIN_TFT_RST  = -1;   // 复位与 EN 共用，不单独接
static constexpr int  PIN_TFT_BL   = 45;   // 背光
static constexpr bool TFT_BL_ACTIVE_HIGH = true;

// 触摸屏（I2C）
static constexpr int PIN_TOUCH_SDA = 16;
static constexpr int PIN_TOUCH_SCL = 15;
static constexpr int PIN_TOUCH_RST = 18;
static constexpr int PIN_TOUCH_INT = 17;

// 这块 2.8 寸屏装在本板上是倒的，所以要转 3 (270°)。
// 如果画面是反的/倒的，把这里改成 1；竖屏就改 0 或 2。
static constexpr int  SCREEN_ROTATION = 3;

// ILI9341 有的批次颜色整体发白/发灰，把反色打开就正常了。
static constexpr bool LCD_INVERT = true;

// SPI 速度：S3 板载排线 60 MHz 稳定。花屏/闪烁就降到 40000000。
static constexpr uint32_t TFT_SPI_WRITE_FREQUENCY = 60000000;
static constexpr uint32_t TFT_SPI_READ_FREQUENCY  = 16000000;

// ------------------------------------------------------------
// 3. 触摸当按键 / 触摸板
// ------------------------------------------------------------
// 触摸板模式下，屏幕坐标要翻 180° 才和手指对得上（屏幕是倒装的）。
// 换方向装就改这两行，或者换成 false。
static constexpr bool HID_FLIP_X = true;
static constexpr bool HID_FLIP_Y = true;

// 触摸每秒扫几次。太高会拖慢刷帧，太低点击会丢。40 次/秒够用。
static constexpr uint32_t TOUCH_POLL_INTERVAL_MS = 25;

// 手势时间参数（毫秒）
static constexpr uint32_t BUTTON_DEBOUNCE_MS       = 35;
static constexpr uint32_t BUTTON_LONG_PRESS_MS     = 3000;   // 按住多久 = 息屏/唤醒
static constexpr uint32_t BUTTON_MULTI_CLICK_GAP_MS = 650;   // 连点间隔超过这个就断开计数
static constexpr uint32_t SHUTDOWN_CONFIRM_MS      = 10000;  // 关机确认倒计时

// 板载 BOOT 键（GPIO0）
static constexpr int      BOOT_BUTTON_PIN       = 0;
static constexpr uint32_t BOOT_WARMUP_MS        = 3000;   // 上电先稳 3 秒
static constexpr uint32_t BOOT_DEBOUNCE_MS      = 120;   // 按住超过这么就算一次按键（原来 300 太钝，快速点按会丢）
static constexpr uint32_t BOOT_FACTORY_RESET_MS = 10000;  // 按住 10 秒才恢复出厂（原来 5 秒太容易误触）

// ------------------------------------------------------------
// 4. 网络端口与超时
// ------------------------------------------------------------
static constexpr uint16_t TCP_STREAM_PORT    = 3333;  // 上位机推画面
static constexpr uint16_t UDP_DISCOVERY_PORT = 3334;  // 广播找设备
static constexpr uint16_t UDP_LOCAL_PORT     = 3335;  // 本机收包口

static constexpr uint32_t FRAME_READ_TIMEOUT_MS  = 3500;   // 一帧等多久算超时
static constexpr uint32_t WIFI_CONNECT_TIMEOUT_MS = 18000;
static constexpr uint32_t WIFI_LOST_TO_AP_MS      = 30000; // 断网多久进配网页
static constexpr uint32_t WIFI_RETRY_INTERVAL_MS  = 5000;

// 上位机临时暂停推流（比如打开菜单）时，别急着断线重连。
// 连续几次读不到帧才真的断开。
static constexpr uint8_t  FRAME_TIMEOUT_TOLERANCE = 3;

// ------------------------------------------------------------
// 5. 内存缓冲
// ------------------------------------------------------------
// 优先在 PSRAM 里开大缓冲；没有 PSRAM 时按 96/80/64 KB 退回内部内存。
static constexpr size_t JPEG_BUFFER_PSRAM_SIZE    = 256 * 1024;
static constexpr size_t JPEG_BUFFER_PSRAM_FALLBACK = 128 * 1024;
static constexpr size_t JPEG_BUFFER_TARGET_SIZE   = 96 * 1024;
static constexpr size_t JPEG_BUFFER_FALLBACK_SIZE = 80 * 1024;
static constexpr size_t JPEG_BUFFER_MIN_SIZE      = 64 * 1024;

// ------------------------------------------------------------
// 6. 可选功能开关（开源版给别人的选择）
// ------------------------------------------------------------
// 网页管理端口令。留空 = 不校验（局域网内谁都能改设置，家用够方便）。
// 填上之后访问 /hid、/status、/reboot 要带 ?token=你的口令。
#define WEB_TOKEN ""

// mDNS：连接 Wi-Fi 后可以用 http://deskpanel-xxxx.local 打开网页，不用记 IP。
#define ENABLE_MDNS 1

// Wi-Fi 远程升级（默认关）：打开后浏览器打开 http://板子IP/update 就能上传固件。
// 它要求分区表是「双 app」，单 app 分区下没有另一块可写，开了也用不了，
// 所以默认关闭；关着还能省十几 KB Flash。
// 想用就改成 1，并且自己写一份双 app 分区表（app0/app1 各 1.5MB）放进
// 草图文件夹，Arduino 编译时会自动用它替换掉所选的分区方案。
#define ENABLE_OTA 0

// USB 触摸板：默认关，打开后手指当鼠标用。可以网页或串口改。
#define HID_DEFAULT_ON false

// ------------------------------------------------------------
// 7. TF 卡（microSD，SDIO 4 线，不是 SPI）
// ------------------------------------------------------------
// 这块板的卡座是 4 线 SDIO：CLK / CMD / D0 / D1 / D2 / D3。
// 六个脚都空闲，和屏幕、触摸零冲突。原厂没引出「插卡检测」脚，
// 所以「有没有卡」只能靠挂载成不成功判断（没插卡 = 挂载失败 = 跳过）。
//
// 换板子/换接线只改下面这几行：
//   只接了 1 线（CLK/CMD/D0）就把 SD_BUS_WIDTH_4BIT 改成 false，
//   D1/D2/D3 留 -1 即可。
//   走线长、读卡不稳就把 SD_FREQ_KHZ 从 20000 降到 10000。
static constexpr int      PIN_SD_CLK = 38;
static constexpr int      PIN_SD_CMD = 40;
static constexpr int      PIN_SD_D0  = 39;
static constexpr int      PIN_SD_D1  = 41;
static constexpr int      PIN_SD_D2  = 48;
static constexpr int      PIN_SD_D3  = 47;
static constexpr bool     SD_BUS_WIDTH_4BIT = true;
static constexpr uint32_t SD_FREQ_KHZ       = 20000;

// 卡上的固定文件夹（不存在会自动建）。
// 以后的「卡上优先、内置兜底」就从这里找：主题、字体、相册。
#define SD_ROOT_DIR   "/"
#define SD_THEME_DIR  "/theme"
#define SD_SHOT_DIR   "/shots"
#define SD_ALBUM_DIR  "/album"          // 离线相册轮播的目录
static constexpr uint32_t SD_ALBUM_INTERVAL_MS = 8000;

// 壁纸/锁屏：一张 JPEG 铺满屏幕，可选叠上时间与日期
#define SD_WALL_FILE "/theme/screensaver.jpg"
static constexpr uint32_t WALL_CLOCK_REFRESH_MS = 30000;
// 壁纸时钟样式：0 居中 / 1 左上 / 2 左下 / 3 右下 / 4 顶部居中 / 5 只显示时间
static constexpr int WALL_CLOCK_STYLE = 0;   // 30 秒刷一次时间
// 板子没有 RTC，联网后用 NTP 拿时间；这两个是国内常用的公共 NTP
#define NTP_SERVER_1 "ntp.aliyun.com"
#define NTP_SERVER_2 "cn.pool.ntp.org"
static constexpr long NTP_TZ_OFFSET_SEC = 8L * 3600L;  // 默认每 8 秒换一张

// 一次目录列表最多回多少个文件（防止卡里塞几千个文件把响应撑爆）
static constexpr int SD_MAX_LIST = 200;

// ------------------------------------------------------------
// 9. 电池电量（板上 TP4054 充电管理 + IO9 分压检测）
// ------------------------------------------------------------
// 这块板子的电池检测：电池正极经过两个电阻分压后接到 IO9。
// 分压比 = 电池电压 / 引脚电压。常见做法是 1/2（两个 100k），
// 但不同批次可能不同：接上电池后敲串口命令 bat 看读数，
// 用万用表量一下电池实际电压，再把 BAT_DIV_RATIO 改成 实测电压/引脚电压。
static constexpr int   PIN_BAT_ADC      = 9;
static constexpr float BAT_DIV_RATIO    = 2.0f;
static constexpr uint32_t BAT_SAMPLE_MS = 2000;   // 2 秒采一次，别更勤
static constexpr int   BAT_FULL_MV      = 4200;   // 4.2V 满
static constexpr int   BAT_EMPTY_MV     = 3300;   // 3.3V 空（再低就伤电池）
static constexpr int   BAT_PRESENT_MV   = 3000;   // 低于这个数当没接电池
