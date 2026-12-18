# 发版与升级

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
