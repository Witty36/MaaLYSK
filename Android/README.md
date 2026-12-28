# Android 客户端（MaaFwApp）

安卓外壳使用 [Aliothmoon/MaaFwApp](https://github.com/Aliothmoon/MaaFwApp)。
MaaLYSK 的 `assets/interface.json` 不在仓库根，`agent/` 也不在 `assets/` 下，
所以构建前先用 `Android/prepare.py` 组装出一个完整的 PI payload，再交给 MaaFwApp 打包。

```text
Android/
├── MaaFwApp/                    # 官方外壳 Git 子模块，主仓锁定提交
├── profile.yaml                 # MaaFwApp 打包配方
├── prepare.py                   # 组装 .build/payload（interface/resource/agent/...）
├── verify_apk.py                # 出包后的结构与签名校验
├── patches/
│   └── maafwapp-maalysk.patch   # 竖屏 + BUILD_VERSION_CODE 适配
├── tests/test_prepare.py
└── .build/                      # 生成物，已 gitignore
    ├── payload/                 # PI 根目录
    └── agent-dist/              # build_agent_bundle.py 的输出
```

## 为什么需要补丁

MaaLYSK 的流水线是 **720×1280 竖屏**（全屏模板就是 720×1280，ROI 最大到 y≈1145）。
MaaFwApp 上游在构建期强制 `display.presets` 横屏，且内置档位是 1280×720 / 1920×1080。
[`patches/maafwapp-maalysk.patch`](patches/maafwapp-maalysk.patch) 基于 [MaaFwApp 子模块](MaaFwApp) 锁定的提交做四件事：

1. 允许 profile 声明竖屏 preset（只挡掉正方形）
2. 虚拟屏默认尺寸改成 720×1280
3. 全屏预览只在横屏画面时强制横屏
4. 支持 `BUILD_VERSION_CODE` 环境变量覆盖 versionCode

`profile.yaml` 同时声明竖屏和横屏档位，第一项是默认的 720P 竖屏。MaaFwApp 不支持按任务
自动旋转；横屏任务在 App 的「设置 - 分辨率」里手动切换档位，虚拟屏会在下一次运行前重建。
前台模式已关闭：它按手机物理分辨率截图且不缩放，和 720×1280 流水线对不上。

## 本地构建

需要 JDK 17、Android SDK（platform 37、build-tools 36.0.0、NDK 29、CMake 3.22.1）、Python 3.13。

```bash
# 1. 在 MaaLYSK 仓库根目录初始化子模块
git submodule update --init --recursive
root="$PWD"

# 2. 应用竖屏/版本号补丁
git -C Android/MaaFwApp apply --check "$PWD/Android/patches/maafwapp-maalysk.patch"
git -C Android/MaaFwApp apply "$PWD/Android/patches/maafwapp-maalysk.patch"

# 3. OCR 模型（MaaCommonAssets 子模块，不进 git）
python tools/ci/configure.py

# 4. 组装 payload
python Android/prepare.py --version v0.4.6-beta1 \
    --version-code 10201 \
    --maafw-version 6.0.0 \
    --agent-core-tag 3.13.15-maafw6.0.0 \
    --abi arm64-v8a \
    --shell-source Android/MaaFwApp

# 5. Python agent 运行时（内核 tag 与 Android 构建解析结果一致）
python Android/MaaFwApp/scripts/build_agent_bundle.py \
    --out Android/.build/agent-dist \
    --abi arm64-v8a \
    --core-tag 3.13.15-maafw6.0.0 \
    --requirements Android/.build/payload/requirements.txt

# 6. MaaFramework 原生库（版本与 Android 内核一致）
#    脚本通过 GitHub API 查 release，匿名请求容易 403；本地建议带 GITHUB_TOKEN
GITHUB_TOKEN=<token> python Android/MaaFwApp/scripts/setup_maa_framework.py --tag v6.0.0 --abi arm64-v8a

# 7. local.properties（不进 git；pi.profile 也可以用 PI_PROFILE 环境变量）
cat > Android/MaaFwApp/local.properties <<EOF
sdk.dir=/path/to/Android/Sdk
build.debugAbi=arm64-v8a
build.releaseAbi=arm64-v8a
EOF

# 8. 出包
cd Android/MaaFwApp
PI_PROFILE="$root/Android/profile.yaml" \
BUILD_VERSION_NAME=v0.4.6-beta1 \
BUILD_VERSION_CODE=10201 \
./gradlew :app:assembleDebug
```

APK 在 `Android/MaaFwApp/app/build/outputs/apk/debug/app-debug.apk`（release 为
`.../apk/release/app-release.apk`）。出 x86_64 包时：第 4/5/6 步的 `--abi` 换成
`x86_64`，`--agent-core-tag` 不变，`local.properties` 里两个 ABI 也换成 `x86_64`。

本地想同时保留正式包和测试包时，在第 8 步额外给预览身份：

```bash
MAALYSK_APP_ID=maalysk.ci MAALYSK_APP_LABEL="MaaLYSK · CI" ...
```

包名会变成 `com.aliothmoon.maafw.maalysk.ci`，和正式包互不覆盖。

## CI

[`.github/workflows/android.yml`](../.github/workflows/android.yml) 同时支持两种入口：

- 手动：`workflow_dispatch`（默认 debug），只出 Actions artifact，不发布
- 发版：`install.yml` 把它当作可复用 workflow（`workflow_call`）调用，
  `assemble=release`、`release_tag=<tag>`；`install.yml` 的 `release` job
  `needs` 桌面 + Android，**全部成功后才创建 Release**，Android 失败则不发 Release

矩阵：

- `arm64-v8a` → 资产名 `MaaLYSK-android-arm64-<version>.apk`
- `x86_64` → 资产名 `MaaLYSK-android-x64-<version>.apk`

版本约定：

- 发版：versionName / PI version 都取 tag（含 `v`），versionCode =
  `github.run_number * 100 + github.run_attempt`
- 手动：version 取 `ci.<run>-<sha>`，只上传 Actions artifact

签名 secrets（发版必需；手动 debug 包不需要）：

| Secret | 内容 |
| --- | --- |
| `KEYSTORE_BASE64` | release keystore 的 Base64 内容 |
| `KEYSTORE_PASSWORD` | keystore 密码 |
| `KEY_ALIAS` | 密钥别名 |
| `KEY_PASSWORD` | 密钥密码 |

可选仓库变量 `ANDROID_SIGNING_CERT_SHA256`：设置后校验 APK 签名证书指纹。
tag 发版缺签名材料会直接失败——未签名 APK 装不上。

### 内核解析

`Resolve versions` 步骤会用 [resolve_versions.py](resolve_versions.py) 解析 MaaFW / 内核配对：

- 从根目录 `requirements.txt` 读 `maafw==X`。当前外壳最低要求正式版 6.0.0，低于该版本时仅 Android 将目标版本提升到 6.0.0。打包时将实际配对版本写入 payload 的 `requirements.txt`，桌面端依赖保持不变。
- 从 MaaFwApp 的 `scripts/build_agent_bundle.py` 读 `CORE_PY`（当前 `3.13.15`）
- 在 `MaaAgentCoreAndroid` 里找 `<CORE_PY>-maafwX`
- 精确配对优先；内核还没发 `X` 时自动退到“不高于 X 的最近配对”，打 warning
- 没有可用配对、回退或应急覆盖低于 6.0.0 时构建失败

应急时可以在手动 dispatch 里填 `agent_core_tag`，或配置仓库变量 `AGENT_CORE_TAG`。
覆盖后 client 原生库会跟着内核走，和 `requirements.txt` 的固定版本可能不同，构建日志会打 warning。

### 预览包身份

非发版构建（手动 debug / 分支 CI）使用独立身份：

| | 正式包 | 预览包 |
| --- | --- | --- |
| 包名 | `com.aliothmoon.maafw.maalysk` | `com.aliothmoon.maafw.maalysk.ci` |
| 名称 | `MaaLYSK` | `MaaLYSK · CI` |
| 签名 | release keystore | debug keystore |

所以测试包和正式包可以同时安装，不会互相覆盖。实现上 profile 的 `app.id` / `app.label` 用了
`${MAALYSK_APP_ID:-maalysk}` / `${MAALYSK_APP_LABEL:-MaaLYSK}`，CI 按构建类型注入。

> [!IMPORTANT]
> Shizuku 授权是按包名给的。预览包是独立的 `com.aliothmoon.maafw.maalysk.ci`，
> 即使正式包已经授权，预览包也要在 Shizuku 里**单独授权一次**；否则后台模式启动虚拟屏会报
> “虚拟屏幕启动失败，请检查服务权限”。设备已 root 时可以在 App 里切到 root 模式绕过。

## 包名与升级

MaaFwApp 的包名固定为 `com.aliothmoon.maafw.` + `app.id`，本配方是
`com.aliothmoon.maafw.maalysk`，与旧 MFAAvalonia 安卓版的 `io.github.witty36.maalysk`
不同。首次切换需要卸载旧 App；两者可以并存，但应用内更新只认新包。
CI 预览包是 `com.aliothmoon.maafw.maalysk.ci`，可以和正式包同时安装。

应用内更新支持 GitHub Releases 和 Mirror 酱。GitHub 更新读取 PI 的 `github` 字段，
按资产名里的 ABI 标记选包。Mirror 酱更新从 `profile.yaml` 读取 `update.mirrorchyanRid: MaaLYSK`，
按 `os=android` 和设备架构查询 APK。

## 更新 MaaFwApp

在 GitHub 的 **Actions → Sync MaaFwApp → Run workflow** 选择默认分支运行。
首次使用前，在 **Settings → Actions → General → Workflow permissions** 确认允许
**Allow GitHub Actions to create and approve pull requests**。工作流只创建 PR，不审批、合并或发布。

1. [同步工作流](../.github/workflows/sync-maafwapp.yml) 比较上游 `main` 和
   主仓锁定的 `Android/MaaFwApp` 子模块提交。相同时直接结束。
2. 检查上游 MaaFramework 最低版本，重新生成补丁并检查能否应用。补丁冲突或最低版本提高时，
   先人工核对补丁或 `resolve_versions.py`，避免在未验证兼容性的情况下升级内核。
3. 使用同一份候选 SHA 和补丁构建 arm64、x86_64 Debug APK，两个架构均通过后才创建 PR。
   从运行页下载 APK 测试，合并 PR 后常规构建才会使用新版本。
4. 同步分支已存在时不会强推。若分支内容冲突，请先检查现有 PR。

手动升级时，在主仓根目录执行以下命令。先确认子模块没有未保存的修改。如果之前按本地构建步骤应用过补丁，
可先运行 `git -C Android/MaaFwApp apply -R "$PWD/Android/patches/maafwapp-maalysk.patch"` 撤销该补丁。

```bash
git submodule update --init Android/MaaFwApp
git -C Android/MaaFwApp fetch origin main
git -C Android/MaaFwApp checkout --detach FETCH_HEAD
python Android/sync_maafwapp.py
git add Android/MaaFwApp Android/patches/maafwapp-maalysk.patch
```

确认脚本成功后再提交子模块指针和补丁。其他开发者拉取主仓更新后运行
`git submodule update --init --recursive` 切换到对应版本。

## 许可

APK 附带 MaaLYSK 的 AGPL-3.0-only 正文 `LICENSE`、MaaXYZ 的 MIT 声明
`LICENSE-MaaXYZ`、MaaFwApp 外壳的许可证 `LICENSE-MaaFwApp`，以及应用内的
`LICENSES.md` 说明。 [MaaFwApp 源码](https://github.com/Aliothmoon/MaaFwApp)
