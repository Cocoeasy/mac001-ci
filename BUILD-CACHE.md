# liuqin 8 GB 华星 0.5.26 构建与缓存

手动入口 `mac001-build.yml` 可选 `base`（默认）、`daily` 或 `both`。双版使用两个独立的托管 Mac 任务，串行运行，按配置区分草稿标签。仅接受原有 `Cocoeasy/mac001-ci` 仓库的 `build/liuqin-csot-interaction` 分支和原账号。此处不改变授权范围。

## 绑定源码

1. 在 CI 根目录放 `base.patch` 和 `daily.patch`，各自从官方 `521019d6c244082653b61a24c4ecaab3224fbc78` 生成完整的 `git diff --binary --full-index`。保留 LF 原字节。两版都要包含 991 MiB、8 GB 华星 `touch-fw=0`、72 GiB 模板及配套 `check-liuqin.py` 检查。基础版仅接受 `fang-pack.py` 的 `BASE_FILES` 路径。旧 `interaction-build.patch` 不参与构建。
2. 在 `profiles.json` 填两份补丁各自的 64 位小写 `patch_sha256`。基础版 `source_commit` 保持 `9780746` 完整提交，`features` 留空。两版均锁定 `source_tree`（对应提交的 Git 树）；构建在修改临时脚本前比较树，离线接收再次比较。日用版填写实际 40 位小写提交及 `D01 D02 D03 D05 D06 D09 L01 L02 L03 L04 L05`。编号仅表示构建路径包含该项，不代表已启用或实测。L02 在日用版固定开启，D04 保留上游；D07/08/10/11 不进本次运行时。日用任务额外跑 FPC1264 的 Mac 主机模拟检查，不构建认证服务。
3. 本地分别执行 `py -3.13 -B -X utf8 fang-pack.py verify base` 和 `py -3.13 -B -X utf8 fang-pack.py verify daily` 检查绑定。空值、错配和两版摘要相同都会阻止相应构建。正式打包还需逐份通过 `git apply --index --whitespace=error`、原生预检和产物检查。

本地接收须单独核对受信构建日志中的 `Plaintext ZIP SHA256` 与 `Sealed SHA256`，两者不可混用。加密包仍仅含 `volume.bin`、`firmware.fd` 和 `record.json`。接收端要核对 `profile`、`version`、`device_revision`、`source_commit`、`source_tree`（应用补丁后、CI 临时改写前）、`patch_sha256`、`ci_commit`、`features` 及产物摘要。OMR143 兼容影响所有 BLE 连接。回执中 `standard_le_length` 日用版必须为 `true`、基础版必须为 `false`；仅基础版允许原始组件报告省略该字段。CI 只使用占位设备号和临时模板，原机种子、身份和恢复入口需在独立的本地封装阶段核验。

## 失败诊断

`Mac pack` 失败时按阶段定位；内核阶段从最后一个子步骤起提取固定错误类别、白名单源码行列（最多 12 处）、已知输入文件名（最多 4 个）及构建脚本栈位置（最多 6 处）。不输出原始日志、命令、完整路径、符号或异常文本，不上传失败日志。用 `py -3.13 -I -B -m unittest discover -p test_pack_diagnostics.py` 验证合成日志。

## 缓存与复验

只影响带有这些步骤的下一次手动构建，不能给已经运行的任务补缓存。只在原测试分支和原账号的 GitHub 托管 arm64 Mac 上使用。第一次构建仍会从头编译，**完整构建和加密交付成功后**才保存新缓存。失败或取消的任务不写缓存。缓存恢复与保存失败不应阻断正常编译。

- **LLVM 下载**：默认启用。仅允许固定清单中 `llvm`、`cmake`、`third-party` 三个公开源码压缩包。逐个比较 SHA-256，缺失或损坏的由原构建脚本重新下载并复验。升级 LLVM 时需同步修改清单摘要和工作流的版本前缀。
- **TurnipMetal**：须经机主批准后，在仓库 Actions secrets 中配置 `LIUQIN_GPU_CACHE_KEY`（单独生成的 32 个随机字节，编码成 64 位十六进制文本）。不要复用 age 身份、令牌或设备密钥，不要在日志、参数、源码或聊天中记录密钥。未配置时只复用公开源码，不外传驱动。删除密钥可停用 GPU 复用；轮换后旧缓存无法解密，下次成功编译将重新填充。
- **命中条件**：分支内按前缀定位最新候选，不以 Actions 的 `cache-hit` 字段判断驱动能否使用。Node 独立步骤用 AES-256-GCM 解密和认证，构建进程不接收密钥。检查临时 ZIP 摘要、五个固定文件、GPU 输入与工具链指纹、插件和驱动签名。输入含构建脚本、驱动源码、GPU ABI、Mesa 补丁、LLVM 清单、Xcode、SDK、系统版本、架构、Conda 与 Python 依赖。GPU 候选按配置和完整补丁摘要隔离，认证上下文也区分配置。指纹还包括应用补丁后的源码树、锁文件、配置、构建器和补丁。仅三份经过逐一校验的公开 LLVM 下载跨版共享。以 `GPU cache: verified hit` 或 `GPU cache: building from source` 为准。
- **禁止缓存**：Apple 系统文件、IPSW、镜像、内核、UEFI 固件、用户数据、设备标识、密钥、明文 GPU 构建产物及整个构建目录。固件和蓝牙仍按本次源码编译及验证；最终交付仍用指定的 age 公钥加密。

获准构建后依次验证冷构建、同配置重跑、切换配置和切回。对照加密回执内的 `gpu_cache_hit`、`gpu_fingerprint`（未启用或不可用时为空）、`board_archive_sha256`、`link_members_sha256`、`service_reports` 和 `seedless_sha256`。分别审阅两份补丁和实际包内容，不能仅凭缓存命中认定功能正确。
