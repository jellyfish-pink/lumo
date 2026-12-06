# 拾光集 Lumo

部署在自己电脑上的私人照片库：手机照片视频经局域网自动备份到 PC，按时间线、相册、地点、人物整理浏览。数据全程留在本地，不经任何第三方云盘。

> PC 服务端（Python / FastAPI）+ Android App（Kotlin / Jetpack Compose）。本仓库为完整源码。

## 功能亮点

- **自动备份**：App 后台常驻，Wi-Fi 下增量备份照片与视频，内容指纹去重；换手机也不怕，防重复上传
- **智能整理**：时间线（年/月）、相册、文件夹；视频独立视图
- **AI 语义搜索**：中文自然语言搜图（"狗"、"海边的合影"），全部本地推理，不上传任何数据
- **人脸聚类**：自动归组人物，可命名、合并、隐藏；增量聚类 + 大簇去均值拆分，越用越准
- **地点分组**：国家 → 城市 → 地点三级分组（国内基于行政区划精确判定 + 离线逆地理，海外走 GeoNames）；错标可手动改名/合并
- **隐私空间**：照片隐藏加密门禁、人物独立隐藏；回收站 30 天可还原
- **视频时间正确**：相机文件名 / 视频容器双来源识别拍摄时间，避免"导入日期"污染时间线
- **HEIC 友好**：iPhone 原格式入库，浏览时自动转码显示
- **WebDAV 兼容层**：`/dav/` 端点，FolderSync 等第三方 App 可直连上传，自动走入库管线

## 快速开始

### Windows 一键包（推荐，无需安装任何环境）

1. 到 [Releases](https://github.com/jellyfish-pink/lumo/releases) 下载 `Lumo-PC-v1.14.12-Windows.zip`（约 380MB，已内置全部 AI 模型，解压即用）
2. 解压到任意目录（如 `D:\Lumo`）
3. 双击运行 `Lumo.exe`（首次运行如出现 SmartScreen 提示，点「更多信息 → 仍要运行」）
4. 浏览器打开 http://127.0.0.1:8765 ，首次登录密码 `lumo`，**登录后请立即修改**
5. 手机装 App：在 Releases 下载 `Lumo-1.0.1.apk` 安装；网页「设置 → 已配对设备」点「生成配对码」（10 分钟有效），App 内输入电脑 IP 和配对码完成配对，选好相册即开始自动备份

### 从源码运行（开发者）

```bash
cd server
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
.venv/Scripts/python run_server.py
```

浏览器访问 http://127.0.0.1:8765，首次登录密码 `lumo`，**登录后请立即修改**。

### Android App（源码构建）

`android/` 目录为标准 Android 工程（Gradle 构建）：

```bash
cd android
gradle assembleDebug
```

安装 APK 后，在网页「设置 → 已配对设备」点「生成配对码」（10 分钟有效），App 内输入 PC 的 IP 地址和配对码完成配对，选择要备份的相册即可开始自动备份。

### WebDAV 直连（FolderSync 示例）

- 服务器：`http://<电脑IP>:8765/dav`
- 用户名：任意（建议 `lumo`）
- 密码：Web 管理密码
- 上传的文件自动按拍摄时间归档、哈希去重后进图库

## AI 模型说明

仓库不含模型文件（体积原因），服务端**首次启动会自动后台下载缺失模型**到 `server/models/ai/`，也可手动执行：

```bash
cd server
python download_models.py --list   # 查看下载清单
python download_models.py          # 执行下载
```

模型下载失败不影响照片备份与浏览，仅 AI 搜索与人脸功能暂不可用，补齐后重启生效。自导出的 Chinese-CLIP 模型默认从项目 GitHub Release 下载，可用环境变量 `LUMO_MODEL_BASE` 指向其他地址。

| 文件 | 来源 / 许可 |
|---|---|
| face_detection_yunet.onnx | [OpenCV Zoo](https://github.com/opencv/opencv_zoo) · Apache-2.0 |
| face_recognition_sface.onnx | [OpenCV Zoo](https://github.com/opencv/opencv_zoo) · Apache-2.0 |
| ccip_text.onnx / vision_model_quantized.onnx | 基于 [OFA-Sys/Chinese-CLIP](https://github.com/OFA-Sys/Chinese-CLIP) 合并导出，遵循其原许可 |
| models/geo/cities.tsv | [GeoNames](https://www.geonames.org/) · CC-BY 4.0 |
| models/geo/adm_cn.json | 基于阿里 [DataV.GeoAtlas](http://datav.aliyun.com/portal/school/atlas/area_selector) 简化生成，仅供学习研究 |

## 目录结构

```
server/    PC 服务端（FastAPI + SQLite + ONNX Runtime）
  lumo/    业务代码
  models/        AI 模型（自动下载）与地理数据（随仓库）
  static/        网页端（单文件 SPA）
  tests/         入库管线冒烟测试
android/   Android App（Kotlin + Jetpack Compose）
```

## 许可

- 本项目代码：MIT License
- 各模型/数据集许可见上表，使用时请遵循对应许可
- 赞赏码为 Lumo 作者本人微信赞赏码，任何其他以本码请求转账的行为均与本项目和作者无关

## 支持作者

如果拾光集帮到了你，网页端「💝 支持作者」可以请作者喝杯咖啡 ☕
