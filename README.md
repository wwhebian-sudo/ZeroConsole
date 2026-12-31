<!-- en-overview-added -->
> **English Overview** · *Full Chinese documentation is preserved below.*

# ZeroConsole

Pocket USB serial console tool for **M5Stack CardputerZero**, tailored for Cisco / Ruijie / Huawei network devices.

- **Hardware / Platform**: M5Stack CardputerZero (ARM64 Linux, 320×170)
- **Author**: [Hebian (`wwhebian-sudo`)](https://github.com/wwhebian-sudo)

---

# ZeroConsole v0.3

专为 **M5Stack CardputerZero** 打造的口袋网络设备 Console 调试工具，原生适配 `320×170` RGB565 屏幕与 46 键实体键盘，支持 **Cisco IOS / 锐捷 RGOS / 华为 VRP** 交换机与路由器。

## 核心功能
- **即插即连 + 热插拔检测**：自动识别 `/dev/ttyUSB*`、`/dev/ttyACM*`（FTDI / CH340 / PL2303 / CP210x），默认 `9600 8N1`，支持切换 `9600 / 19200 / 38400 / 57600 / 115200`。
- **多厂商独立 YAML 模板**：内置 Cisco、锐捷、华为常用命令片段（Snippets）及填空式配置向导（开箱初始化、批量 Access、Trunk 上联、路由器接口 IP）。
- **安全下发引擎**：下发前命令预览；自适应等待耗时命令；遇到 `% Invalid input` / `Error:` 自动暂停。
- **一键备份与巡检**：自动处理 `--More--` / `---- More ----` 分页，自动清理 ANSI、`\r` 与退格残留，保存干净的 `.cfg` / `.txt`。
- **内置日志/备份查看器 + 局域网网页导出 + 安全删除**：可在小屏直接翻页阅读，按 `D`/`Del` 两步确认删除旧文件，也可一键开启临时 HTTP 下载页，手机/电脑浏览器直接导走配置文件。
- **多用户路径与偏好记忆**：商店 `.deb` 统一安装至 `/usr/share/ZeroConsole/`，用户数据（日志与 `config.json` 记忆上次厂商/波特率/日志开关）存于 `~/.local/share/ZeroConsole/`，任何用户名均开箱即用。
- **状态角标与交互提示**：顶部实时显示 `Shift(S)` / `Ctrl(C)` / `Alt(A)` / `Caps(K)` 修饰键、设备名、日志状态、电量与时间；底部自动识别 `[Y/N]` / `[yes/no]` / `--More--` 提示。
- **BREAK 信号**：一键发送串口 Break（Cisco 密码恢复 / ROMMON）。

## 快捷键说明
| 场景 | 按键 | 功能 |
| :--- | :--- | :--- |
| 任意界面 | 长按 `ESC` 2 秒 / `Ctrl+Q` | 退出回到启动器 |
| 终端 | 短按 `ESC` / `F1` / `Ctrl+A` | 打开主菜单 |
| 终端 | `Ctrl+C` / `Ctrl+B` / `Ctrl+L` | 中断 / 发送 BREAK / 清屏 |
| 终端 | `PgUp` / `PgDn` (`Shift+↑/↓`) | 翻看历史输出 |
| 终端（未连接） | `Enter` | 自动扫描并连接第一个串口 |
| 菜单 / 列表 | `F` / `;`（↑）、`X` / `.`（↓）、`Z` / `,`（←）、`C` / `/`（→） | **免 Fn 方向导航**（兼容 `fn+方向键`） |
| 菜单 | 数字 `1-9` / `A` / `0` | 直达对应功能 / 网页导出 / 退出 |
| 向导 | `Ctrl+U` / `Del` | 一键清空当前参数字段 |

## 自定义厂商模板
编辑 `templates/` 目录下的 YAML 文件（`cisco.yaml`、`ruijie.yaml`、`huawei.yaml`），或新增 YAML 文件即可自动加载，无需重新编译。

## 运行测试
```bash
python3 -m unittest tests/test_zeroconsole.py -v
```
