# ErhaiKernel

为 **OnePlus Pad 2 Pro / OnePlus Pad 3**（代号 `erhai`，SM8750 / GKI 6.6）自动构建支持 **Droidspaces** 与 **SukiSU-Nova** 的 LineageOS 内核镜像。

## 为什么同时产出 `boot.img` 和 `init_boot.img`

`erhai` 使用 Android GKI 6.6 分离式启动分区（`header_version = 4`）：

- **`boot.img`**：包含已合入 Droidspaces 补丁的 GKI 6.6 内核 `Image`（完整保留无 ramdisk 结构与压缩格式）。
- **`init_boot.img`**：包含 ramdisk；使用预构建静态主机端 `ksud`（来自 `tiann/KernelSU` 最新 Release）将 **SukiSU-Nova** 最新发版的预编译 `kernelsu.ko` 与 `ksuinit-aarch64` 修补进官方 LineageOS `init_boot.img`。

两个镜像均直接基于当期 LineageOS 官方构建发布的原始 `boot.img` / `init_boot.img` 生成，并校验官方 API 返回的 SHA-256。

## 动态拉取与无硬编码设计

所有上游组件均在每次运行时动态解析并记录精确 commit SHA（写入 `lineage_build_info.json` 与 Release 说明）：

- **LineageOS 内核**：`LineageOS/android_kernel_oneplus_sm8750` 按当期 LineageOS 版本自动匹配分支，例如 `lineage-24.0`，并动态解析 AOSP Clang 版本。
- **Droidspaces-OSS**：`ravindu644/Droidspaces-OSS` 每次自动获取默认分支适配本机型的最新提交。
- **SukiSU-Nova**：`SukiSU-Nova/SukiSU-Nova` 每次自动查询 GitHub `releases/latest` 获取最新发版 **tag** 及其对应的精确 **commit SHA**。

## 自动触发机制

工作流 [.github/workflows/build-erhai-kernel.yml](.github/workflows/build-erhai-kernel.yml) 默认服务器时间每天 0 点轮询 LineageOS 官方 API：

- 读取最新一次构建的 `version`、`date`、`datetime`、`os_patch_level` 以及 `boot.img` / `init_boot.img` 下载链接与 SHA-256。
- 检查本仓库 GitHub Releases 中是否已存在对应标签及 `LineageOS datetime: <datetime>`：
  - 若尚未发布，自动触发编译并创建 Release。
  - 若同一天有重新打包（`datetime` 不同），自动以 `erhai-los-<version>-<date>-<datetime>` 创建新 Release，不覆盖旧版本。
  - 若已存在相同构建，跳过编译以节省 Actions 时长。

## 顶层可配置变量（`.github/workflows/build-erhai-kernel.yml` `env`）

| 变量                                                                                           | 默认值                                                                                         | 说明                                     |
| ---------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- | ---------------------------------------- |
| `DEVICE_CODENAME`                                                                              | `erhai`                                                                                        | LineageOS 设备代号                       |
| `KERNEL_REPO_SLUG` / `KERNEL_REPO_URL` / `KERNEL_DIR_NAME`                                     | `LineageOS/android_kernel_oneplus_sm8750`（`sm8750`）                                          | 内核源码仓库及目录名                     |
| `KERNEL_MODULES_REPO_SLUG` / `KERNEL_MODULES_REPO_URL` / `KERNEL_MODULES_DIR_NAME`             | `LineageOS/android_kernel_oneplus_sm8750-modules`（`sm8750-modules`）                          | 伴生模块仓库（满足内核树相对符号链接）   |
| `KERNEL_DEVICETREES_REPO_SLUG` / `KERNEL_DEVICETREES_REPO_URL` / `KERNEL_DEVICETREES_DIR_NAME` | `LineageOS/android_kernel_oneplus_sm8750-devicetrees`（`sm8750-devicetrees`）                  | 伴生设备树仓库（满足内核树相对符号链接） |
| `KERNEL_BASE_DEFCONFIG`                                                                        | `gki_defconfig`                                                                                | 基础 defconfig                           |
| `KERNEL_CONFIG_FRAGMENTS`                                                                      | `vendor/sun_perf.config vendor/oplus/sun_perf.config`                                          | 按顺序合并的配置片段（空格分隔）         |
| `KERNEL_ADDITIONAL_FLAGS`                                                                      | `TARGET_BOARD_PLATFORM=sun CONFIG_OPLUS_DEVICE_DTBS=y CONFIG_ERHAI_DTB=y OPLUS_WIFI_ONLY=true` | 额外 make 参数（空格分隔）               |
| `DROIDSPACES_REPO_SLUG` / `DROIDSPACES_REPO_URL`                                               | `ravindu644/Droidspaces-OSS`                                                                   | Droidspaces 上游仓库                     |
| `SUKISU_REPO_SLUG` / `SUKISU_REPO_URL`                                                         | `SukiSU-Nova/SukiSU-Nova`                                                                      | SukiSU-Nova 上游仓库                     |

## 手动触发参数（`workflow_dispatch`）

| 参数                      | 默认值  | 说明                                                                                                   |
| ------------------------- | ------- | ------------------------------------------------------------------------------------------------------ |
| `force_build`             | `false` | 即使对应 LineageOS 构建已有 Release 也强制重编并覆盖资产                                               |
| `kernel_branch_override`  | 空      | 手动指定内核分支；留空时按 `lineage-<version>` 自动匹配                                                |
| `sukisu_ref`              | 空      | 手动指定 SukiSU-Nova tag/分支/commit；留空时自动获取最新 Release tag 及其精确 commit                   |
| `droidspaces_ref`         | 空      | 手动指定 Droidspaces-OSS tag/分支/commit；留空时自动获取默认分支最新 commit                            |
| `ksu_mode`                | `lkm`   | `lkm`：修补 `init_boot.img`；`gki`：将 SukiSU-Nova 直接编入内核 `Image`                                |
| `use_prebuilt_lkm`        | `true`  | 为 `true` 时直接使用 SukiSU-Nova 预编译 `lkm-aarch64-<kmi>_kernelsu.ko`；设为 `false` 则改为从源码编译 |
| `kabi_slots`              | `auto`  | `ANDROID_KABI_RESERVE` 槽位；`auto` 自动选取空闲槽位（优先 `6_7_8`，其次 `3_4_5`/`1_2_3`）             |
| `enable_optional_configs` | `true`  | 开启从 Droidspaces 文档动态解析的 ABI 安全可选配置                                                     |
| `extra_configs`           | 空      | 额外内核选项覆盖（空格或逗号分隔，如 `CONFIG_FOO=y CONFIG_BAR=n`）                                     |

## 刷入与验证

从 Release 下载 `boot.img` 与 `init_boot.img`（建议先用 `sha256sum -c SHA256SUMS.txt` 校验）：

```bash
fastboot flash boot boot.img
# 若使用默认的 lkm 模式：
fastboot flash init_boot init_boot.img
fastboot reboot
```

开机后：

1. 安装与本次 Release 标签版本一致的 **SukiSU Nova** 管理器 APK，确认获取 Root 权限。
2. 打开 **Droidspaces** 应用，依次进入 **Settings → Requirements → Check Requirements** 验证容器所需内核特性。
3. 若遇到卡开机，请先刷回当期官方 LineageOS `boot.img` / `init_boot.img`，并在手动触发工作流时尝试切换 `kabi_slots` 为 `3_4_5`。
