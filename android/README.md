# PhotoVault Android 端

Kotlin + Compose + WorkManager 的配套 App，与 Windows 服务端配对后自动备份照片和视频。

## 本机构建环境（已装好）

- JDK 17：`../../tools/jdk/jdk-17.0.21.1+2`（Temurin，清华镜像）
- Android SDK：`../../tools/android-sdk`（cmdline-tools + platform-tools + android-35 + build-tools 35.0.0，Google 源）
- Gradle 8.10.2：`../../tools/gradle/gradle-8.10.2`（腾讯镜像）
- Maven 依赖走阿里云镜像（settings.gradle.kts 已配置）
- `local.properties` 已写好 sdk.dir

## 构建

```bash
export JAVA_HOME=../../tools/jdk/jdk-17.0.21.1+2
gradle.bat assembleDebug
# 产物: app/build/outputs/apk/debug/app-debug.apk
```

首次构建已验证通过（2026-11-28），产物约 34MB（含 mlkit 扫码库）。

## 配对流程

1. 电脑端托盘 → 生成 6 位配对码
2. App 输入电脑局域网 IP:端口 + 配对码 → 换取设备令牌（DataStore 加密保存）
3. 配对成功后自动按策略（Wi-Fi 限定等）每 15 分钟检查新照片/视频并上传

## 结构

- `MainActivity.kt` — 导航（配对页/主页）
- `SettingsStore.kt` — DataStore 偏好
- `data/PhotoVaultApi.kt` — 服务端 API 客户端（OkHttp）
- `backup/BackupWorker.kt` — MediaStore 扫描 + 清单比对 + 上传
- `backup/BackupService.kt` — 调度与前台通知
