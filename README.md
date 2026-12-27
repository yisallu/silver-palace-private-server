# 白银之城 Silver Palace · 本地私服套件 (1.0.1.11)

基于开源服务端模拟器 **Roze**（`git.xeondev.com/roze/roze`）与网络层 **Bloom**（`git.xeondev.com/roze/bloom`）搭建的《白银之城》(Silver Palace) 国际服 **1.0.1.11** 本地离线私服完整套件备份。

- **服务端**：适配 1.0.1.x 全量 97 个 Proto 与 15 张配表，附带 GM 存档编辑器（全解锁 / 90 级 / 满血）
- **网关桥接**：Python 实现的 `silver-gate-v1` 原生网关（X25519 + BLAKE2b + AES-256-GCM）↔ Roze 明文帧桥接
- **客户端**：通过目录联接（Junction）挂载只读游戏资源，官方客户端目录 **100% 零改动**
- **密钥**：637 把大世界动态 AES-256 Pak 密钥 + 1 把主密钥归档（`loader/pak_keys.json`）
- **辅助**：外部 OCR 任务速通 / 剧情跳过桌面助手（`helper/`，不读内存、不注入）

> ⚠️ 本项目仅供本地离线学习、研究与备份交流使用，请勿用于任何商业或线上用途。游戏客户端与全部游戏资源的版权归原厂商所有。

---

## 架构

本地服务端四组件 + 一个桥接网关（无需修改系统全局代理）：

| 组件 | 监听地址 | 说明 |
| --- | --- | --- |
| `roze-sdk-server.exe` | `127.0.0.1:30001` | URL 发现、2334 文件热更清单、本地账号鉴权 |
| `roze-dir-server.exe` | `127.0.0.1:30002` | 1.0.1.11 区服列表服务（`world_id=976`） |
| `roze-scene-server.exe` | `127.0.0.1:30003` | 场景 / 逻辑服务端（全量 Proto 与配表） |
| `roze_bridge.py` | `127.0.0.1:30004` (HTTP)<br>`127.0.0.1:30005` (TCP+UDP) | 本地 HTTP ↔ Roze TCP 明文帧高速桥接；`silver-gate-v1` 原生网关；637 把密钥下发 |

客户端侧由 `build_roze_patch.py` 在 `loader/ClientInstance/` 生成隔离实例：
- `Engine` → 目录联接（Junction）到官方客户端只读资源，不复制 44GB
- 独立 `Saved/` 与独立服务端存档 `server/builds/v1/store_v1/`
- `Content/Paks` 与 `Saved/Paks` 为隔离副本，并注入 `pakchunk0-Base-ScriptRelease-WindowsClient_99_P.pak`（15 个重定向 Lua 模块）与 `_98_P.pak`（INI 重定向）

---

## 目录结构

```
.
├── README.md
├── docs/
│   ├── RozeLoader-使用说明.txt          # 私服套件日常使用说明（启动 / 关闭 / GM / 密钥）
│   ├── SilverPalaceServer-v0-使用说明.txt # 旧版 0.10.82 私服说明
│   └── SILVER_GATE_V1_SPEC.md           # silver-gate-v1 原生网关协议规范
├── loader/                              # 私服启动器与网关套件（原 D:\SilverPalaceLauncherGlobal\RozeLoader）
│   ├── 1_提取官方服大世界密钥(仅首次运行一次).bat
│   ├── 2_一键启动新版白银之城私服.bat
│   ├── 3_Boss战一键挑战工具.bat
│   ├── GM工具.bat / 关闭私服.bat
│   ├── server_manager.py                # 静默后台服务管理器（start / stop / restart / status）
│   ├── roze_bridge.py                   # HTTP↔Roze 桥接 + silver-gate-v1 原生网关
│   ├── silver_gate_v1.py / test_silver_gate_v1.py
│   ├── build_roze_patch.py              # 构建隔离客户端实例 + Lua/INI 补丁包
│   ├── capture_world_keys.py            # 只读内存扫描并校验归档 637 把 Pak 密钥
│   ├── boss_challenge.py / boss_catalog.json / boss_catalog.json.bak
│   ├── pak_keys.json                    # 637 把 AES-256 密钥 + 主密钥（SHA-1 校验通过）
│   ├── pak_keys_backup_1.0.1.11.json    # 同上，备份副本
│   ├── red_rose_v2.exe + build.zig / src/*.zig   # Zig 组件（Interception / nt）
│   ├── _lua_patch_src/ → _lua_patch_out/         # 15 个 Lua 5.4 路由补丁模块（源码 + 字节码）
│   └── _ini_patch_out/                           # BaseVersion.ini / WindowsLauncher.ini 重定向
├── helper/                              # OCR 任务速通 / 剧情跳过桌面助手（原 SilverPalaceHelper）
│   ├── README.md                        # 快捷键与使用说明（F7 传送任务 / F8 跳过剧情 / F12 急停 …）
│   ├── main.py / config.py / vision.py / quest_rusher.py / story_skipper.py / teleporter.py
│   ├── sp_agent_ctl.py / sp_vinput.py / win32_helper.py / overlay.py / snipper.py / ocr_worker.ps1
│   ├── config_backup/                   # 画质/配置备份（极低耗 / 还原正常画质）
│   └── *.bat
├── server/
│   ├── roze-src-v1/                     # 1.0.1.11 服务端源码（Roze 上游 6502907 + 本地修改）
│   ├── roze-src/                        # 0.10.82 旧版服务端源码（Roze 上游 6502907 + 本地修改）
│   ├── bloom-src/                       # 网络层库 Bloom（上游 7977224，无本地修改）
│   ├── builds/
│   │   ├── v1/                          # 1.0.1.11 构建产物 roze-*.exe + roze-gm-editor.exe + store_v1/ 存档
│   │   ├── roze-build/                  # 兼容 CPU 的重新编译产物
│   │   └── v0-legacy/                   # 旧版 0.10.82 运行时（Server exe、db-dir、gm、启停脚本）
│   └── patches/
│       ├── roze-src-v1-vs-upstream-6502907.patch   # v1 源码相对上游的完整 diff（含新增文件）
│       └── roze-src-v0-vs-upstream-6502907.patch   # v0 源码相对上游的完整 diff
└── tools/
    └── tools_v1/                        # Pak 解包 / Lua 反编译 / Proto 导出 / .zon 配表导出
        ├── unpack_pak.py / run_pipeline.py / export_zon.py / export_all_zon.py / analyze_scripts.py
        ├── dump_lua_table.lua / test_compile_proto.exe / test_zon_tables.zig / queryversionres.json
        ├── decompiled_focus/            # 191 个重点反编译 Lua（登录 / 密钥 / 版本更新 / 路由链）
        ├── proto_out/ proto_flat/ proto_roze_ready/   # 97 个 Proto 的三类产物
        ├── tables_out/                  # 15 张 .zon 配表
        ├── unpacked_scripts/            # 解包出的全部 Lua 字节码脚本
        └── unpacked_ini/                # 解包出的 Ini 与多语言 .data 表
```

---

## 原机路径映射（恢复时使用）

脚本里使用了绝对路径（`server_manager.py`、`build_roze_patch.py`、`capture_world_keys.py`、`GM工具.bat`、`helper/sp_agent_ctl.py` 等），从仓库恢复时请按下表放回原位置：

| 仓库路径 | 原机绝对路径 |
| --- | --- |
| `loader/` | `D:\SilverPalaceLauncherGlobal\RozeLoader\` |
| `helper/` | `D:\SilverPalaceLauncherGlobal\SilverPalaceHelper\` |
| `server/roze-src-v1/` | `D:\SilverPalace\roze-src-v1\` |
| `server/roze-src/` | `D:\SilverPalace\roze-src\` |
| `server/bloom-src/` | `D:\SilverPalace\bloom-src\` |
| `server/builds/v1/` | `D:\SilverPalace\SilverPalaceServerV1\` |
| `server/builds/roze-build/` | `D:\SilverPalace\roze-build\` |
| `server/builds/v0-legacy/` | `D:\SilverPalace\`（`SilverPalaceServer\*` + `gm\` + 根目录 `*.bat`） |
| `tools/tools_v1/` | `D:\SilverPalace\tools_v1\` |
| `docs/*` | 原 `loader\使用说明.txt`、`D:\SilverPalace\使用说明.txt`、`loader\SILVER_GATE_V1_SPEC.md` |

---

## 未包含在仓库中的大体积内容（可重新生成）

| 内容 | 原大小 | 获取 / 重新生成方式 |
| --- | --- | --- |
| 官方游戏客户端 `Silver Palace\` | 44 GB | 官方启动器 `Launcher.exe` 重新下载安装 1.0.1.11 国际服 |
| 官方启动器运行时 `1.2.8.2345\`、`Launcher.exe`、`Uninstaller.exe` | ~310 MB | 官方安装包 |
| `tools_v1/unpacked_project/` | 276 MB | 官方客户端 + `unpack_pak.py` / `run_pipeline.py` 重新解包 |
| `tools_v1/unpacked_tables/` | 352 MB | 同上（`run_pipeline.py`） |
| `tools_v1/bin/` | 50 MB | 第三方工具：Lua 5.4.3（`lua54.exe` / `luac54.exe` / `lua54.dll`）、`repak.exe`、`oo2core_9_win64.dll`（Oodle）、unluac |
| `toolchain/` | 986 MB | Zig 编译器 `0.17.0-dev.1778+767d25269` / `0.17.0-dev.1946+d813faaf0`（ziglang.org/builds） |
| `loader/logs/`、`loader/ClientInstance/` | 6 MB / 37 MB | 运行日志可忽略；隔离客户端实例由 `build_roze_patch.py` 自动重建 |
| `helper/_shots/` | 282 MB | 开发期调试截图与临时脚本（非运行依赖） |
| `server/*/.zig-cache/`、`zig-out/` | ~740 MB | `zig build` 重新生成 |
| `SilverPalaceServer/Server/*.dll`（Qt6 等 7 个） | 71 MB | 官方启动器 / SDK 中的 Qt 运行时依赖，从官方文件提取 |

---

## 从仓库恢复 / 快速开始

1. **安装官方客户端**：用官方启动器把国际服 1.0.1.11 客户端安装到 `D:\SilverPalaceLauncherGlobal\Silver Palace`。
2. **放回套件文件**：按「原机路径映射」把本仓库对应目录复制到原路径（或直接把仓库克隆/解压后自行建立上述目录结构）。
3. **（可选）重新解包**：需要重建 `unpacked_project/` 等解包数据时：
   ```
   python tools\tools_v1\run_pipeline.py <主密钥 base64>
   ```
   主密钥 = `loader/pak_keys.json` 中 GUID `00000000-0000-0000-0000-000000000000` 对应的值。
4. **启动私服**：双击 `loader\2_一键启动新版白银之城私服.bat`
   - 首次运行会自动调用 `build_roze_patch.py` 重建 `loader\ClientInstance\`
   - 自动后台静默启动 4 个服务端组件（`:30001 ~ :30005`）并拉起隔离客户端
   - 进入标题画面后点击屏幕即可自动完成本地账号登录并连入 `Roze Private Server`
5. **关闭私服**：`loader\关闭私服.bat`
6. **GM 工具**：`loader\GM工具.bat`（全传送点/存档点解锁、全角色 90 级、满血；修改前自动备份存档）
7. **Boss 一键挑战**：`loader\3_Boss战一键挑战工具.bat`
8. **任务速通 / 剧情跳过助手**：见 `helper/README.md`

详细说明见 [`docs/RozeLoader-使用说明.txt`](docs/RozeLoader-使用说明.txt)。

> 游玩期间请保持系统代理关闭（登录请求走代理会失败）；不要用官方 `Launcher.exe` / `SilverPalaceClient.exe` 启动私服。

---

## 编译服务端

| 源码 | Zig 版本 | 命令 | 产物 |
| --- | --- | --- | --- |
| `server/roze-src-v1` | `0.17.0-dev.1778+767d25269`（见 `build.zig.zon`） | `zig build` | `zig-out/bin/`：`roze-sdk-server.exe`、`roze-dir-server.exe`、`roze-scene-server.exe`、`roze-gm-editor.exe` |
| `server/roze-src` | `0.17.0-dev.1778+767d25269` | `zig build` | 旧版 0.10.82 三个服务端 |
| `server/bloom-src` | `0.17.0-dev.1946+d813faaf0` | `zig build` | 网络层库 |

构建后把 `zig-out/bin/*.exe` 复制到 `server/builds/v1/`（或 `v0-legacy/Server/`）即可直接运行。
`roze-src-v1` 的 `assets/tables/*.zon`、`lib/proto/*.proto` 与 `assets/queryversionres.json` 均为 1.0.1.11 适配版，已随源码一起提交。

### 本地修改摘要（相对上游 `6502907`）

- **roze-src-v1**：100 个已跟踪文件修改 + 31 个新增文件（见 `server/patches/roze-src-v1-vs-upstream-6502907.patch`）
  - 全量 97 个 Proto 升级适配 1.0.1.x（`lib/proto/`，新增 24 个 `cs_*.proto`）
  - 15 张配表升级为 1.0.1.6+ 数据（`assets/tables/`）
  - 新增 GM 编辑器（`tools/gm_editor.zig` → `roze-gm-editor.exe`）
  - 新增 `src/commands/gm.zig`、`collection.zig`、`v1_init.zig`、`src/ext_save.zig`、`src/assets/full_unlock_data.zig`
  - `src/commands/*` 大量命令补全与修复（character、dungeons、equipment、item_bag、map、talent、wanted …）
- **roze-src（v0 旧版）**：4 个文件修改 + 新增 `gm.zig`、`collection.zig`、`tools/`（见 `server/patches/roze-src-v0-vs-upstream-6502907.patch`）

---

## tools_v1 工具链

| 脚本 | 作用 |
| --- | --- |
| `unpack_pak.py` | UE5.4 Pak v11 解包器（AES-256-ECB + Oodle/Zlib，含旧客户端混淆 Footer） |
| `run_pipeline.py <master_key>` | 一键解包 ScriptRelease / BaseTableData / BaseTable / Ini 四类 Pak → `unpacked_scripts/`、`unpacked_tables/`、`unpacked_ini/` |
| `export_zon.py` / `export_all_zon.py` | 把解包出的配表转换为 Roze 的 `.zon` 结构并校验 → `tables_out/` |
| `dump_lua_table.lua` + `test_compile_proto.exe` | 配表 dump、Proto 编译测试 |
| `analyze_scripts.py` | 扫描 & 反编译重点 Lua（密钥下发、HeSDK v3、DirSvr、Proto 命令号差异） |

已提交的产物：`decompiled_focus/`（191 个反编译 Lua）、`proto_out/`、`proto_flat/`、`proto_roze_ready/`（97 个 Proto）、`tables_out/`（15 张配表）、`unpacked_scripts/`、`unpacked_ini/`。

---

## 上游与许可

- **Roze** — Silver Palace Server Emulator：<https://git.xeondev.com/roze/roze>（上游提交 `650290762673c57c65d03359cc062b7c369f13b5`），许可见 `server/roze-src-v1/LICENSE`、`server/roze-src/LICENSE`
- **Bloom** — 网络拦截/IO 层：<https://git.xeondev.com/roze/bloom>（上游提交 `7977224125840e309b2945d7a2c433ca162a9136`），许可见 `server/bloom-src/LICENSE`
- 其余 `loader/`、`helper/`、`tools/tools_v1/` 为本套件的本地原创与修改部分。

> 本项目与游戏官方无关；仅供本地离线学习、研究与个人备份。请在下载/使用后 24 小时内删除相关游戏文件，支持正版。
