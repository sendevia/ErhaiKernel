# ErhaiKernel

适用于 **OnePlus Pad 2 Pro / OnePlus Pad 3**（代号 `erhai`）的 LineageOS 定制内核镜像，内置 **Droidspaces** 容器支持与 **SukiSU-Nova**（KernelSU）Root。

本仓库在服务器时间每天 0 点自动检查 LineageOS 官方构建，并在发现新版本时自动编译发布到 [Releases](https://github.com/sendevia/ErhaiKernel/releases)。

## 适用条件

- 设备：OnePlus Pad 2 Pro / OnePlus Pad 3（`erhai`）
- 系统：已安装对应日期的 [LineageOS 官方版本](https://download.lineageos.org/devices/erhai/builds)
- 环境：设备已解锁 Bootloader，电脑已安装 `fastboot`

## 下载文件说明

每个 Release 主要包含以下刷机文件：

- `boot.img`：已启用 Droidspaces 所需特性的定制内核镜像
- `init_boot.img`：已集成 SukiSU-Nova Root 的引导镜像
- `SHA256SUMS.txt`：文件 SHA-256 校验清单

> Release 中附带的 `Image`、`kernelsu.ko` 与 `lineage_build_info.json` 仅供按需取用，常规刷入只需 `boot.img` 与 `init_boot.img`。

## 刷入步骤

1. 前往 [Releases](https://github.com/sendevia/ErhaiKernel/releases)，选择与设备当前 LineageOS 日期对应的版本，下载 `boot.img`、`init_boot.img`（可选下载 `SHA256SUMS.txt` 并执行 `sha256sum -c SHA256SUMS.txt` 校验文件完整性）。
2. 将设备重启至 Fastboot 模式并连接电脑，依次执行：

```bash
fastboot flash boot boot.img
fastboot flash init_boot init_boot.img
fastboot reboot
```

3. 开机后：
   - 安装与本次 Release 版本一致的 [SukiSU-Nova 管理器](https://github.com/SukiSU-Nova/SukiSU-Nova/releases)，确认已获取 Root 权限。
   - 安装并打开 [Droidspaces](https://github.com/ravindu644/Droidspaces-OSS/releases)，进入 **Settings → Requirements → Check Requirements** 验证容器运行环境。

## 恢复官方

如需取消 Root 或遇到启动异常，请从 [LineageOS 官方下载页](https://download.lineageos.org/devices/erhai/builds) 下载同日期官方版本的 `boot.img` 与 `init_boot.img`，进入 Fastboot 模式刷回即可：

```bash
fastboot flash boot boot.img
fastboot flash init_boot init_boot.img
fastboot reboot
```

## 自行触发构建

如果你 Fork 了本仓库，可在 **Actions → Build LineageOS Erhai Kernel & SukiSU-Nova init_boot → Run workflow** 中手动触发构建，按需调整强制重编、上游版本、Root 模式（`lkm` / `gki`）或额外内核选项。

## 上游项目

- [LineageOS/android_kernel_oneplus_sm8750](https://github.com/LineageOS/android_kernel_oneplus_sm8750)
- [ravindu644/Droidspaces-OSS](https://github.com/ravindu644/Droidspaces-OSS)
- [SukiSU-Nova/SukiSU-Nova](https://github.com/SukiSU-Nova/SukiSU-Nova)
