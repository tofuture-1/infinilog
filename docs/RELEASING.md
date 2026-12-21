# 发版与升级

## 1.5.0 起的发布约定

- Windows x64 的稳定更新使用目录式便携 ZIP。源码仓库只提交源码、脚本、文档、主题和示例。发布附件固定为 INFINILOG-portable.zip 与 INFINILOG-portable.zip.sha256。安装器暂不作为更新源。
- 构建机安装 64 位 Python、Rust stable MSVC（至少 1.73）、Visual Studio C++ Build Tools 和 Windows SDK。用户不需要安装 Rust。构建脚本编译原生库，编译失败时停止发包。
- 每个稳定版本只构建一次，GitHub 与 Gitee 使用完全相同的附件和版本标签。已发布的修复使用新补丁版本。保留上一版发行附件。测试包不标记为 latest。
- 旧客户端在线升级只交换 EXE 与 _internal，内置解码示例随运行库更新。根目录说明书和可编辑示例需要从新 ZIP 或源码仓库获取。
- 发布前运行 unittest discover、协议测试及便携包离屏启动检查。双站发布后分别核对 latest、校验值和完整下载，再用独立旧版目录验证配置及历史。

## 维护者发版

1. 在 `version.txt` 填新版本号，例如 `1.2.1`，提交并推送这一版源码。Git 源码分支包含源码、通用脚本、测试、示例、主题和文档。构建输出、私有配置和采集数据均由 `.gitignore` 排除。
2. 双击根目录的 `build_exe.bat`。新 ZIP 直接生成在 `dist/INFINILOG-portable.zip`，重新打包会覆盖这份本地产物。解压到常用安装目录时，请选 `dist/` 之外的位置。
3. 在 GitHub 的 [Releases](https://github.com/tofuture-1/infinilog/releases) 点击 **Draft a new release**。创建与 `version.txt` 一致的 Tag，例如 `v1.2.1`，Target 选对应的源码分支或提交。上传 **`INFINILOG-portable.zip`**，发布为最新正式版本。GitHub 会提供 ZIP 的 SHA-256 值供软件校验。若要兼容早期测试版的更新器，同次发布也可附上生成的 `.sha256`。

平时改代码双击 `run_infinilog.bat` 验证。演示入口会把公开示例复制到 Git 忽略的 `.local/`，在演示里更改设置不会写回示例文件。

## 双源发布与回退

只构建一次。在 GitHub 和 [Gitee 发行页](https://gitee.com/ChaosAndAbyss/infinilog-chaos/releases) 发布相同版本标签，例如 v1.4.0，两站上传同一份 INFINILOG-portable.zip 和 INFINILOG-portable.zip.sha256。确认两站的 latest 指向预期版本。

从修订后的 1.4.1 开始，手动选择 GitHub 或 Gitee 后，只通过该站检查版本、获取摘要和下载。自动模式并行查询两站，选择有可用摘要的最高版本。相同版本仅在摘要一致时互为备用下载源，摘要冲突则停止更新。下载后仍检查文件哈希及包内版本。站内摘要用于检查一致性，不能替代独立签名。

1.4.0 仍需 GitHub 发布相应版本。若重新上传同版本附件，已安装该版本的用户须退出应用并手动替换程序或解压到新目录，建议提前导出配置及历史。

升级前退出采集，另存配置和历史。首次写入第 3 版配置前会保留原文件的 .v1.bak 或 .v2.bak。退回旧版时先另存新配置，再恢复备份。工作区工具可以导出 1.3 波形模板，不含新组件、布局比例和锁定状态。历史继续使用 NPZ 的 ts 和 data 数组。

## 使用者安装与更新

- **首次安装**：从 Releases 下载 `INFINILOG-portable.zip`，解压整个目录，双击 `INFINILOG.exe`。其旁边的 `_internal/` 包含运行库。
- **联网升级**：点软件顶部版本号 →「检查更新」，下载并确认安装。更新器会保存当前配置与历史，退出后替换程序并重启。
- **离线升级**：用「从本地 ZIP 更新」，选比已安装版本更高的 ZIP。把打包时生成的 `INFINILOG-portable.zip.sha256` 和 ZIP 放在同一目录。
- **从无更新入口的旧版迁移**：退出旧版，解压新版到另一个目录，再复制旧版的配置 JSON、`*_history.npz` 和 `*_history.bak.npz`。有自定义配置时，启动新版继续指定原来的 `--config` 路径。

更新只交换 EXE 和 `_internal/`。安装过程中保留回滚副本。新版正常启动 10 秒后在后台清理已成功更新的旧程序目录，包括 1.3 系列留下的备份。待安装包和失败现场保留。手动回退请从旧版发行页重新下载对应版本。

## 单独发布插件

运行 python scripts/pack_extensions.py 校验数据并生成离线包。同步提交 catalog-v2.json、兼容旧客户端的 catalog.json 和对应数据文件。旧索引自动排除仪表。不要手动维护两套条目。内置组件组和负载图随主程序发布。

沿用主程序两个仓库，均在 chaos 分支提供 extensions 目录。GitHub 使用 https://raw.githubusercontent.com/tofuture-1/infinilog/chaos/extensions/catalog-v2.json ，Gitee 使用 https://gitee.com/ChaosAndAbyss/infinilog-chaos/raw/chaos/extensions/catalog-v2.json 。先确认两个仓库匿名可读且分支名一致，不能返回登录页或重定向。无需单独建 Release，主程序仍通过 Release 升级。

1. 编辑 extensions/<id>.json 和 catalog-v2.json 的元数据，已有插件必须提高三段版本。api 为 1，kind 为 theme、decoder 或 component。新在线条目不设 bundled。主题含 accent、surface、edge、plot 四色及可选 radius 0–14、padding 0–8。
2. 在项目根运行 python scripts/pack_extensions.py。脚本校验规则、重算摘要并在 build/extensions 生成可选离线 .ilog 文件。不要手工改换行。新增内置包还要同步构建脚本的数据文件列表。
3. 将目录与数据同一提交推送到两站 chaos 分支。自动源合并各 ID 的最新版本，同版本不同摘要时拒绝刷新。下载后逐文件校验 SHA-256，配置旁 .extensions 存储已安装版本。校验依赖受信仓库及 HTTPS，当前没有独立签名。不要用该格式分发代码。
4. 在完整便携包分别选择 GitHub、Gitee，检查更新，安装 Lagoon、启用、重启、卸载，再使用离线包重新安装。升级回退测试需在测试环境提供更高版本。若只上传主程序 ZIP，在线目录不会生效。

见 [2.0 发布门槛](ROADMAP.md)。

### Windows 构建目录被占用

旧 build/portable 下的文件拒绝替换时，可在 PowerShell 中运行以下命令，本次构建改用 build/portable-next，发布文件仍写入 dist。

~~~powershell
$env:INFINILOG_ALT_BUILD = "1"
try { .\scripts\build_exe.bat } finally { Remove-Item Env:INFINILOG_ALT_BUILD }
~~~
