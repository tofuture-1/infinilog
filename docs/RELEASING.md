# 发版与升级

## 维护者发版

1. 在 `version.txt` 填新版本号，例如 `1.2.1`，提交并推送这一版源码。Git 源码分支包含源码、通用脚本、测试、示例、主题和文档。构建输出、私有配置和采集数据均由 `.gitignore` 排除。
2. 双击根目录的 `build_exe.bat`。新 ZIP 直接生成在 `dist/INFINILOG-portable.zip`，重新打包会覆盖这份本地产物。解压到常用安装目录时，请选 `dist/` 之外的位置。
3. 在 GitHub 的 [Releases](https://github.com/tofuture-1/infinilog/releases) 点击 **Draft a new release**。创建与 `version.txt` 一致的 Tag，例如 `v1.2.1`，Target 选对应的源码分支或提交。上传 **`INFINILOG-portable.zip`**，发布为最新正式版本。GitHub 会提供 ZIP 的 SHA-256 值供软件校验。若要兼容早期测试版的更新器，同次发布也可附上生成的 `.sha256`。

平时改代码双击 `run_infinilog.bat` 验证。演示入口会把公开示例复制到 Git 忽略的 `.local/`，在演示里更改设置不会写回示例文件。

## 使用者安装与更新

- **首次安装**：从 Releases 下载 `INFINILOG-portable.zip`，解压整个目录，双击 `INFINILOG.exe`。其旁边的 `_internal/` 包含运行库。
- **联网升级**：点软件顶部版本号 →「检查更新」，下载并确认安装。更新器会保存当前配置与历史，退出后替换程序并重启。
- **离线升级**：用「从本地 ZIP 更新」，选比已安装版本更高的 ZIP。把打包时生成的 `INFINILOG-portable.zip.sha256` 和 ZIP 放在同一目录。
- **从无更新入口的旧版迁移**：退出旧版，解压新版到另一个目录，再复制旧版的配置 JSON、`*_history.npz` 和 `*_history.bak.npz`。有自定义配置时，启动新版继续指定原来的 `--config` 路径。

更新只交换 EXE 和 `_internal/`。旧程序保存在安装目录下的 `.infinilog-update-*/previous/`，路径记录在 `infinilog_update.log`。需要手动回退时，先退出应用，再用备份恢复这两项。
