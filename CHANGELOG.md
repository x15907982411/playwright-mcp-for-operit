# Changelog

本插件遵循 [语义化版本](https://semver.org/lang/zh-CN/)，但请注意：**插件自身版本与上游 `@playwright/mcp` 版本是两条独立的版本线**。

## [1.1.2] - 2026-12-13

### 修 A-01：新设备首次启动会「下载成功，然后被自己拒绝」

这是自举链上一个一直没被发现的缺口：

- `playwright-core@1.66.0-alpha-*` 的 `browsers.json` 里，`chromium` 默认下载 revision **1255**
- proot 下 rev1246+ 启动即 SIGTRAP，转发器会拒绝使用
- 结果：全新设备（无 `~/.cache/ms-playwright`）首次启动 → 下载 1255 → 被拦截 → 自举失败，用户必须手动准备 1237

修法：无缓存时改为**受控下载已知可用 build**（默认 1237）：

- `PW_MCP_BROWSER_BUILD`（默认 1237；设 0 回到上游默认下载）
- `PW_MCP_BROWSER_URL` 可覆盖下载源（支持 `file://`，便于离线部署/内网镜像）
- 1MB 分块 + Range 续传 + 3 次重试；先写临时目录，校验通过后原子改名，失败不破坏已有缓存
- 解压前拒绝绝对路径与 `..` 路径穿越；解压后显式 chmod，并校验 `chrome-linux/chrome` 存在可执行
- `PW_MCP_BROWSER_SHA256`：默认官方源 + arm64 + build 1237 使用**内置 SHA-256**；自定义 URL 或无内置摘要的组合**必须显式 pin**；程序**不会自动持久化**首次下载的摘要。校验用于确认下载内容与预期摘要一致，不单独证明来源身份
- 失败明确报错、不回退默认下载（避免再下 1255），错误信息内嵌手动准备命令

### 修 A-03：单文件安装脚本补下载转发器不再指向 main

`install.sh` 的 API 补下载从 `ref=main` 改为 `ref=v${PLUGIN_VER}`；tag 不存在或校验失败即 exit 1，并提示改用完整 Release 包。开发期可用 `PW_MCP_DEV_REF` 显式覆盖（会打 WARN）。

### 自检扩展

- 上游 MCP 版本纳入 `check_consistency.py`（此前只校验插件版本，`DEPLOY.md` 的旧 alpha 版本因此一路漏到发布）
- Markdown 围栏配对检查（状态机；带语言的闭合围栏视为错误）
- ENV_KEYS 反向漂移检查（测试里有、代码从不读取的键）

### 文档

- `DEPLOY.md` 不再写死下游 alpha 版本；`SECURITY.md` / `ISSUE_TEMPLATE` / `CONTRIBUTING.md` / `README.md` 的 `v1.0.x`、`v1.0.6` 陈旧表述更新
- `TROUBLESHOOTING.md` 问题 12/13 的代码围栏错位修复（此前正文被吞进代码块）

### 测试与脚本加固

- 新增 `tests/mcp_smoke.py`：CI 里真正拉起 MCP server，校验 `initialize` / `tools/list` / 工具名快照（25 项，不装浏览器）
- 新增 `tests/tool_names.txt` 工具名快照
- `test_keepdeps_rollback.sh` 的计数文件从 `/tmp` 固定名移入各自 `$WORK`（并发不串扰）
- `ENV_KEYS` 清掉从未读取的 `PW_MCP_SKIP_INSTALL`，补 3 个新变量
- 转发器新增 `find_npm()`（`NPM_BIN` → 与 `NODE_BIN` 同目录 → PATH），三处 npm 调用统一使用解析结果
- `uninstall.sh` 配置写回改为 tmp + `renameSync` 原子替换
- `install.sh` 的 venv 判定增加一次 `-c "import sys"` 启动校验，损坏时重建
- `.gitignore` 补 `venv/`、`*.bak.*`、`*.log.1`、`.old.*`、`.tmp.*`

### 外审 R1 的 10 条修复

- **R1-01 解压权限**：`zipfile.extractall` 不恢复权限，而真实 1237 里 `chrome_crashpad_handler`(750)、`chrome_sandbox`(700)、`libEGL.so`(755) 都需要执行位。现在按每个条目的 `ZipInfo.external_attr` 恢复 mode，主 `chrome` 另做 755 兜底
- **R1-02 内容身份**：`PW_MCP_BROWSER_URL` 自定义源现在**必须**同时提供 `PW_MCP_BROWSER_SHA256`，否则拒绝下载——避免任意结构合法的 ZIP 被误标成 1237 后启动。默认官方 URL 使用内置 SHA（见下）
- **R1-03 TOFU 表述**：不再声称“自动保存”；未配置哈希时只记录并 WARN。默认官方 URL 的哈希将作为内置常量维护
- **R1-04 冒烟超时**：`stdout.readline()` 阻塞使 60s 超时形同虚设 → 改为读取线程 + Queue，stderr 独立线程消费；实测假进程恰在 60 秒返回 `FAIL`
- **R1-05 冒烟 fail-closed**：缺 `cli.js` 默认 FAIL（exit 1），本地调试需显式 `ALLOW_SKIP=1`
- **R1-06 uninstall 权限/symlink**：tmp+rename 会把 0600 变成 0644；现在先读原文件 mode 并 `chmod` 临时文件，symlink 先 `realpath` 再在目标目录原子替换，异常时清理 tmp。实测：0600 保持、symlink 保留、无 tmp 残留
- **R1-07 npm 运行时**：npm 的 `#!/usr/bin/env node` 可能命中 PATH 里另一套 Node → 三处 npm 调用统一把选定 Node 的目录前置到子进程 PATH
- **R1-08 并发/续传**：临时 ZIP 按 URL hash 派生文件名，避免不同源拼接；校验 `Content-Range` 起点，偏移不符则整包重下
- **R1-09 坏 ZIP**：捕获 `BadZipFile`/`OSError`，清理下载文件并返回统一失败，不再抛 traceback
- **R1-10 文案**：`install.sh` 头部 v1.1.1 → 1.1.2；market 版本提示改为 SemVer 表述；自检新增「安装脚本头部版本」检查

> ⚠️ **仍未完成**：空 `PLAYWRIGHT_BROWSERS_PATH` 下的真实 195MB 下载与浏览器启动。这是发布前必做验收；内置 SHA 需要该次真实下载后回填。

### 外审 R2 的 10 条修复

- **R2-01 内置 SHA**：默认官方 URL + arm64 + build 1237 使用内置 SHA-256（`a188a0c1…`，2026-12-13 真实下载记录）；其他组合无内置值时仅记录并 WARN；自定义 URL 仍强制显式提供
- **R2-02 并发下载**：build 级 `flock`（`fcntl`）覆盖下载/校验/解压/部署；锁内先复查，若其他进程已完成则直接复用
- **R2-03 Range 严格校验**：完整正则解析 `bytes start-end/total`，校验起点、`end>=start`、实际文件长度 == total；初次请求收到 206 直接拒绝
- **R2-04 ZIP 异常**：捕获 `BadZipFile` / `NotImplementedError` / `RuntimeError` / `EOFError` / `zlib.error` / `OSError`，统一清理 part 文件
- **R2-05 冒烟语义**：`initialize` 必须无 `error` 且 `result` 为 object；`tools/list` 必须无 `error`、`tools` 为 list 且条目含 `name`；新增 initialize error 负例（实测 FAIL）
- **R2-06 chmod 失败**：归档标记为可执行的文件 chmod 失败 → 部署失败；部署前检查 `chrome_crashpad_handler` / `chrome_sandbox` / `libEGL.so` / `libGLESv2.so` 的可执行位
- **R2-07 install 配置写回**：与 uninstall 一致（`realpath` + 保留原 mode + 临时文件），0600 保持、symlink 不被替换
- **R2-08 下载器测试**：新增 `tests/test_downloader.py`（10 例：全量 / Range 续传 / 短响应 / 意外 206 / `file://` / 权限恢复 / ZIP 穿越 / 坏 ZIP / 自定义 URL 策略），CI 自动运行
- **R2-09 体积文案**：150MB → 约 195MiB（arm64）
- **R2-10 表述**：统一为「内置 SHA / 手动 pin，不自动持久化」；自定义 URL 的引导改为「用 `sha256sum` 计算并与可信来源核对」

### 外审 R7 的 4 条 P3 收尾

- **R7-01 CHANGELOG 表述**：把「TOFU 记录（首次下载后记录）」改为「内置 SHA / 自定义组合必须显式 pin / 不自动持久化」
- **R7-02 `.old` 符号链接残留**：清理旧路径时区分 `os.path.islink` → `os.unlink`，目录才用 `rmtree`。新增用例：符号链接目标不被触碰、`.old` 无残留
- **R7-03 峰值空间提示**：`market/README.md` 与 `install.sh --dry-run` 补充「首次下载+解压峰值约 0.8GiB，建议预留 ≥1GiB」
- **R7-04 CI 严格度**：workflow 单测命令固定为 `python -W error::ResourceWarning -m unittest discover -s tests -v`

### 最终候选代码空缓存验收（R7 + 4 条 P3 后，2026-12-13）

- 空目录 `/root/pw_v111/realclean_r7` → 受控下载 204,922,677 B
- 日志 `SHA-256 校验通过：a188a0c1…`（内置常量自动校验）
- 解压 642MB；`chrome` / `chrome_crashpad_handler` / `chrome_sandbox` / `libEGL.so` 均 755
- 完整链路：`initialize` OK / `tools/list`=25 / `browser_navigate` OK（len=311）

### 外审 R6 的 5 条修复

- **R6-01 磁盘空间**：README 区分「下载包 ~195MiB」与「首次下载+解压峰值约 0.8GiB，建议预留 ≥1GiB」；新增 `_zip_uncompressed_size()`，在 SHA 校验后、解压前按 1.1 倍余量检查 `shutil.disk_usage`，不足时**保留已校验 ZIP**并提示「释放空间后重启即可复用，无需重新下载」
- **R6-02 目标路径冲突**：`chromium-<build>` 若已是普通文件或符号链接，用 `os.replace` 移入 `.old` 隔离备份（移动链接本身，不覆盖链接目标），再原子部署。新增 1 例
- **R6-03 上游 fallback 文案**：`PW_MCP_BROWSER_BUILD=0` 的日志改为「体积取决于上游版本与架构」，不再写 150MB
- **R6-04 冒烟 error 负例**：假 CLI 新增 `init-error` / `list-error` 两个模式及断言（exit 1），防止未来误删 JSON-RPC error 检查
- **R6-05 1MiB 约束**：DEPLOY 注明 `PLAYWRIGHT_CHROME_BIN` 与缓存候选必须是完整 Chromium 可执行文件（>1MiB），不接受 wrapper/launcher

### 外审 R5 的 4 条修复

- **R5-01 锁内缓存复用条件**：抽取 `_is_valid_chrome_candidate(path, expected_build)`（普通文件 + 执行位 + >1MiB + build 匹配），`find_chrome()` 与下载锁内复查共用；9 字节残文件不再被当作完成品复用。新增 2 例：残缓存必须重新部署、有效缓存必须直接复用
- **R5-02 文档矛盾**：DEPLOY 中「其他组合为空时仅记录」改为「未显式提供 SHA 时**拒绝自动下载**」，与 fail-closed 实现一致
- **R5-03 体积文案**：`install.sh`、`market/README.md` 的「150MB」统一为「arm64 约 195MiB」
- **R5-04 测试卫生**：`test_smoke_negatives.py` 注册 `addCleanup(shutil.rmtree, ...)`，不再残留 `/tmp/mcp-neg-*`

### 外审 R4 的 4 条修复

- **R4-01 HTTP 416 续传闭环**：显式捕获 `HTTPError 416`，解析 `Content-Range: bytes */N`；本地长度 == N → 视为传输完成，交给 SHA-256 校验；长度不符或无法解析 → 删除临时文件整包重下。新增 2 个用例（完整文件 + 416、部分文件 + 416）
- **R4-02 冒烟协议校验**：校验 `jsonrpc == "2.0"`、`result`/`error` 互斥、`protocolVersion` 必须在支持列表、`capabilities.tools` 必须声明、每个工具 `inputSchema.type == "object"`、stdout 不得混入非 JSON 行。新增 `tests/test_smoke_negatives.py`（6 例：baseline / 空 result / 不支持协议 / 重复名 / 缺 inputSchema / 脏 stdout），全部进入 CI
- **R4-03 ResourceWarning**：`test_downloader.py` 改用 `Path.read_bytes()/write_bytes()`；本地用 `-W error::ResourceWarning` 跑全部单测无告警
- **R4-04 日志措辞**：`install.sh` 的转发器摘要日志改为「已计算并记录；未与可信预置摘要比对」，不再写成「已校验」

### 外审 R3 的 6 条修复

- **R3-01 Range 完整性**：`total=*` 一律拒绝并整包重下；校验本次响应体字节数 == `end-start+1`；200 响应校验 `Content-Length`。新增负例：`total=*`、服务器忽略 Range
- **R3-02 冒烟语义**：`initialize` 校验 `protocolVersion` / `capabilities` / `serverInfo.name+version`；工具名必须唯一。新增负例：空 result、重复工具名（均实测 FAIL）
- **R3-03 `PLAYWRIGHT_DOWNLOAD_HOST`**：文档与 docstring 明确它只对 `PW_MCP_BROWSER_BUILD=0` 生效；受控下载检测到该变量时 WARN 并引导改用 `PW_MCP_BROWSER_URL` + SHA
- **R3-04 支持矩阵**：非 arm64+1237 且无内置 SHA → **拒绝自动下载**（不再「仅记录后部署」）；DEPLOY 增加支持矩阵说明，提示改用 `PW_MCP_BROWSER_BUILD=0`
- **R3-05 锁 fail-closed**：`fcntl` 不可用 / 锁文件打开失败 / `flock` 失败 → 拒绝下载，不再静默无锁运行
- **R3-06 验收记录**：以最终代码重跑空缓存真实下载，删除提示词中「尚未真实下载」的矛盾备注（见下）

### 最终代码空缓存验收（R3 后，2026-12-13）

- 环境：ZTE W200DS / Android 13 / proot Ubuntu 24 / arm64 / Node v24.19.0
- 代码：v1.1.2（R3 修复后工作副本）
- 空缓存：`/root/pw_v111/realclean_final`（下载前为空）
- 下载：204,922,677 B；日志 **`SHA-256 校验通过：a188a0c1…`**（内置常量自动校验，不是仅记录）
- 解压：642MB；`chrome` / `chrome_crashpad_handler` / `chrome_sandbox` / `libEGL.so` / `libGLESv2.so` 均 755
- 并发锁：`.chromium-1237.lock` 创建成功，下载/校验/解压/部署全程持锁
- 完整链路：`initialize` OK / `tools/list`=25 / `browser_navigate` OK（len=311）
- 第二次启动：直接复用已部署的 1237 缓存（无重复下载），同一链路全通

### 首次真实下载验收（R2 脚本，2026-12-13）

- 空 `PLAYWRIGHT_BROWSERS_PATH=/root/pw_v111/realclean` → 受控下载 build 1237 成功
- 下载体积 204,922,677 B；SHA-256 `a188a0c13a944da8eb9b327dd473bf0378a10e170b2729d75b7be4520a9cfa1a`
- 解压后 642MB；`chrome` / `chrome_crashpad_handler` / `chrome_sandbox` / `libEGL.so` / `libGLESv2.so` / `libvk_swiftshader.so` / `libvulkan.so.1` 均可执行
- 用这份真实二进制跑转发器完整链路：`initialize` OK / `tools/list`=25 / `browser_navigate` OK
- 注：首次下载执行的是修复前脚本（helper 恰好已是 755）；修复后脚本按 `external_attr` 恢复权限，并对 chmod 失败 fail-closed

### 本版实测（ZTE W200DS / Android 13 / proot Ubuntu 24 / arm64）

- `tools/list` = 25，转发器完整链路 `initialize` / `navigate` 通过（`node=/usr/bin/node`、`npm=/usr/bin/npm`、`build=1237`）
- 受控下载逻辑用本地 `file://` 假档案验证：下载 → SHA 记录 → 解压 → chmod → 原子部署全通；URL 缺失（3 次重试后失败）、哈希不符、ZIP 路径穿越三种失败场景均正确拒绝且无残留
- CI 本地全绿：一致性 FAIL 0 / WARN 0，单测 15/15，负例 9/9，deploy 9/9，keepdeps 24/24，依赖版本探测 7/7，构建号一致性 11/11，`--dry-run` 两种模式 exit 0

## [1.1.1] - 2026-12-06

### 跟上上游 0.0.86

`@playwright/mcp` 从 0.0.85 升到 0.0.86，`playwright-core` 从 `1.66.0-alpha-2026-11-09` 走到 `1.66.0-alpha-2026-11-18`。

这次上游的运行时入口一行没动：`cli.js` / `index.js` / `index.d.ts` 逐字节一致，`config.d.ts` 只多了两个类型定义，`package.json` 只换了依赖版本号。真正干活的是 `playwright-core`。

上游 0.0.86 的变化，挑对手机有用的说：

- `--session-name` / `--session-color`：给同一浏览器里的不同客户端命名、上色（配合 `--extension` 的标签组）。Operit 走 stdio，用不到
- **Linux ARM64 可以装稳定版 Chrome 了**：`install-browser chrome` 不再拒绝 arm64。本设备仍继续用钉死的 Chromium 1237，安装策略不变
- **下载同名文件不再互相覆盖**：以前两次下载都叫 `report.pdf` 时后一次会盖掉前一次，现在自动加数字后缀（`report-1.pdf`）
- **CDP 连接不再被卡死的页面拖死**：某个标签页渲染进程无响应时，最多等 10 秒就继续，其他标签页还能用
- **`browser_close` 的描述与输出修正**：它一直关的是整个浏览器（所有标签页），以前描述和返回的代码写成了关单个页面；要关单个标签页请用 `browser_tabs` 的 `close`
- `browser_run_code_unsafe` 在既没给 `code` 也没给 `filename` 时会明确报错，而不是静默通过
- `browser_file_upload` 不带 `paths` 取消文件选择时，不再生成非法的 `setFiles(undefined)`，也不会清掉之前选好的文件
- Chromium 的 Service Worker 现在也跟随 `contextOptions.timezoneId`
- `locateOnlyVisible` 开启时，`first()` / `last()` / `nth()` 在可见元素里选，不再先选中隐藏元素再过滤

### 25 个工具，这次明明白白列出来

README 新增一张完整工具清单表（25 个 `browser_*`，逐个一句话说明）。背景：工具面是转发器运行时动态注册的，几个收录站抓不到，MCP Observatory 上只能显示 `0 tools recorded`。从 README 侧把这份清单补上，比让爬虫去猜代码靠谱。

### 顺手清掉的旧账

- `install.sh` 里从 Chromium 路径提取 build 号的两处 `sed`，以前只认 `chromium-1237` 这种目录名。当 `chrome` 是指向 `chromium_headless_shell-1237/...` 的符号链接时，`realpath` 之后提取会失败，打印「build=未知」并跳过版本下限检查。现在 `chromium-1237` 与 `chromium_headless_shell-1237` 都能正确提取（v1.0.9 记录的遗留项，原计划 v1.0.10 修，这次一起改了）
- 依赖说明里的版本号、「默认用官方源」的原因注释同步到 0.0.86

### 外审发现的两处（R1）

- **转发器 `_chrome_build()` 和安装脚本不一致**：Shell 侧已能识别 `chromium_headless_shell-1237`，Python 侧还只认 `chromium-` 开头的目录。当 `PLAYWRIGHT_CHROME_BIN` 指向 headless shell（或指向它的符号链接）时，build 被解析成 0，「rev>=1246 拒绝启动」的拦截就被绕过了。现在改成正则匹配真实路径段，两侧规则一致，1246 也会被拦截。新增 4 个用例：`chromium_headless_shell-1237` 、`-1246`、`PLAYWRIGHT_CHROME_BIN` 指向 headless shell、符号链接指向 headless shell。
- **`--keep-deps` 的版本探测把路径拼进了 JS 字面量**：`node -p "require('$RUN_DIR/...')"` 这种写法，路径里一旦有单引号（Linux 合法字符）就是 JS 语法错误，被 `|| true` 吞掉后 `_old_ver` 变空，安装器误判依赖缺失、退化成整目录部署，原 `node_modules` 会被删。现在改用 `process.argv[1]` 传路径，新增 `tests/test_dep_version.sh` 覆盖单引号、空格、文件缺失、非法 JSON 四种情形。
- **评审材料里混入了 `__pycache__`**：仓库 `.gitignore` 本来就忽略它，只是打包 diff 时没清理。已清理，发布产物只包含 `.py` 源文件。

### 外审 R2 修复

- **Python 与 Shell 的 build 解析优先级不一致**：Python 从路径左侧开始、取第一个匹配目录；Shell 的 sed 因贪婪匹配取最后一个。嵌套路径（外层 `chromium-1237`、内层 `chromium_headless_shell-1246`）时 Python 报 1237、Shell 报 1246，若该路径作为 `PLAYWRIGHT_CHROME_BIN`，真实的 1246 可能被当成 1237 放行。现在 Python 改为从右往左扫，取最接近可执行文件的目录段，与 Shell 语义一致。新增 `tests/test_chrome_build_parity.sh`：同一路径同时喂给 Python 与 Shell，要求结果一致；`test_find_chrome.py` 补嵌套路径与 Windows 风格路径两个用例
- **反斜杠归一化被写坏**：R1 改函数时 `path.replace("\\", "/")` 实际匹配的是两个反斜杠，Windows 风格路径会解析失败。已改回单反斜杠
- **CI 显式准备 Node 20**：`test_dep_version.sh` 在缺 node 时输出 SKIP 并 exit 0，若 runner 不再预装 Node，这项回归会静默跳过。现在用 `actions/setup-node@v4` 固定 Node 20

### 外审 R3 修复

- **CI workflow 的 step 结构被破坏**（本次变更自己引入的）：给 workflow 加 Node 准备与 parity 步骤时，插入方式吃掉了相邻 step 的 `- name:` 行，导致 Node setup step 同时含 `uses` 与 `run`，parity 步骤的 `run` 被后一个 `run` 覆盖——实际执行的是卸载脚本检查，parity 测试从未跑过。已重写整个 `checks.yml`，12 个 step 逐一用 YAML 解析器校验：没有 step 同时含 `uses`+`run`，pip / parity / uninstall 三个 `run` 都在。
- **parity 测试覆盖不足**：Shell 侧没有走 `realpath`、没有符号链接用例，也没断言安装脚本两处 sed 表达式一致。已补：符号链接 fixture（链接路径隐含 1237、真实目标 `headless_shell-1246`），Shell 先 `realpath` 再提取，Python 传原始链接，两边都必须得 1246；另加「两处 sed 表达式唯一值数 = 1」断言。用例从 7 增至 11。

### 本版实测（ZTE W200DS / Android 13 / proot Ubuntu 24 / arm64）

- `tools/list` = **25**，与 0.0.85 工具面一致
- `browser_navigate` 打开 `https://example.com` 成功（Page Title: Example Domain）
- `browser_snapshot` 正常返回无障碍树
- Chromium **1237** 与 `playwright-core@1.66.0-alpha-2026-11-18` 兼容，全程约 5 秒，无需重新下载浏览器
- CI：一致性 FAIL 0 / WARN 0，负例 9/9，单测 15/15（含新增 4 个 headless shell、嵌套路径、Windows 路径用例），依赖版本探测 7/7，构建号解析一致性 11/11，`--dry-run` 两种模式 exit 0
- R1 修复后经转发器完整链路复测：`initialize` / `tools/list` = 25 / `browser_navigate` 全通，bootstrap 日志显示 `build=1237`

## [1.1.0] - 2026-11-14

### 跟上上游 0.0.85

`@playwright/mcp` 从 0.0.84 升到 0.0.85，`playwright-core` 跟着从 `1.65.0-alpha-2026-10-30` 走到 `1.66.0-alpha-2026-11-09`。

这次上游动的东西，对 Operit 版来说大部分摸不到，但还是列一下：

- `--background`：配合 `--extension` 用时，控制的标签页不激活、浏览器窗口不抢焦点。需要浏览器扩展 0.5.0 以上
- `--no-tab-group`：配合 `--extension` 时，不把控制的标签页塞进 Playwright 自己的标签组。同样需要扩展 0.5.0 以上
- `browser.contextOptions.locateOnlyVisible`：新的配置项，开启后定位器只看可见元素，相当于自动给每个定位器加 `.filter({ visible: true })`。默认关
- `browser_snapshot` 现在会保留容器（对话框、地标、表格）的可访问名称，以前即使标题或 caption 就在眼前也可能显示为空
- 表单关联的自定义元素支持 `getByLabel` 了，原生的 `<label>` 关联以前对 `form-associated custom elements` 不生效

前两条是浏览器扩展专属，手机上的 Operit 用不到；后三条是全局生效的改进。

### 15 条修复，挑几个有意义的

- **回滚了 0.0.84 的 aria 可见性过滤**：inert 或 modal 对话框外的内容，`browser_snapshot` 不再因为这两个原因隐藏。点击、填写、选择仍然会等 inert 目标变成非 inert
- **配置文件里的相对路径改为「相对于源文件」解析**：profile、executable、storage-state、output 这些路径，以前按工作目录算，现在按配置文件所在目录算；符号链接则按目标文件所在目录。命令行参数和环境变量里的路径仍然按工作目录
- **页面定时器被节流或暂停时，settle 等待不再挂死**：这条对 Android 后台运行有实际价值，以前页面被系统压住时工具调用可能卡在那里
- **`browser_navigate` 不再把 HTTP 自动升级成 HTTPS**：内网或 HTTP 站点测试更准了
- `browser_evaluate` 现在能返回 `BigInt`、`NaN`、`Infinity`、`undefined` 和循环对象的可读表示，不再丢值或序列化失败
- `browser_console_messages` 的源行号改成从 1 开始（编辑器风格）
- `browser_take_screenshot` 的 `fullPage: true` 支持独立 SVG 文档了
- `--device` 传未知设备名会明确报错，也不再篡改共享的设备预设
- 页面和 context 监听器里抛出的异常，改为报成 console error，能在工具响应里看到

完整列表见上游 v0.0.85 的 release notes。

### Chromium 还是 1237

上游 0.0.85 配套的 Chromium 是 **1254**（Chrome for Testing 158.0.8127.18），比 0.0.84 那会儿的 1252 又跳了 2 个。

proot 环境里的红线不变：rev1246 以上一启动就是 SIGTRAP（exit 133）。所以 1237 继续留着，`PW_MCP_KNOWN_BAD_MIN=1246` 的拦截逻辑原样保留。

这次跨度更大，特意先把兼容性跑了一遍再动仓库：

- `playwright-core 1.66.0-alpha-2026-11-09` 驱动 `chromium-1237`（Chrome 152.0.7977.8），差 **17 个 build**
- launch 3.1 秒（冷启动）/ setContent / screenshot / evaluate / click / close 全通过，总耗时 4.9 秒
- 走真实 MCP 协议：initialize → tools/list → navigate → snapshot → screenshot → evaluate → close，全链路 **3.7 秒**
- `tools/list` 返回 **25 个**，跟 0.0.83 / 0.0.84 一模一样，工具面没变

### 这版我们几乎没改代码

把 0.0.84 和 0.0.85 的 npm 包逐文件 diff 了一遍：

```
cli.js        1,192 → 1,192   完全一致
index.js        747 →   747   完全一致
index.d.ts      901 →   901   完全一致
config.d.ts   9,317 → 10,005  只多了类型定义（tabGroup / background）
package.json  只变版本号和依赖
```

入口脚本一字没动，所以参数解析、stdio 握手、工具暴露全部和 0.0.84 一样。真正的代码改动全在 `playwright-core` 内部，通过 npm 依赖自动带上。

**所以这版的核心工作不是改代码，而是把兼容性验够。**

### 升级时注意
- 转发器里的 `MCP_VER` 默认值同步成 0.0.85 了。如果只升 npm 包不改转发器，启动时版本校验会发现对不上，然后自动把包装回 0.0.84，看起来就像「升级没生效」——跟 1.0.9 那次一样，是自愈逻辑在干活
- 全局目录里的旧版不影响使用，转发器优先用插件目录里的那份
- **新增的 `tabGroup` / `background` 两个配置项是浏览器扩展专属，手机上不用管**
- **`mcp.config.json` 里如果有相对路径，注意新版改成按配置文件目录解析了**。我们这个配置里全是绝对路径或环境变量，不受影响

### 🔒 外部审查又挖出七处（GPT 深度审查）

发版前请另一双眼睛把包翻了一遍，找到七个问题。全部核实为真，全部已修：

**P1 · GitHub Actions 脚本注入**（`.github/workflows/issue-notify.yml`）

以前是把 `${{ github.event.issue.title }}` 这类表达式直接拼进 `run:` 的 shell 脚本里。Issue 标题和正文是外部用户可控制的，GitHub 会先把表达式替换成实际内容再执行生成的脚本——攻击者用一个精心构造的标题就能让 Runner 执行任意命令，而这个 Job 后面还要用 SMTP 凭证发信。

改成：所有事件字段先进 step 级 `env:`，脚本里只读普通 shell 变量；标题先压成单行；多行正文用 `od` 现生成的随机 delimiter，防止正文里恰好出现 `EOF` 提前闭合。

**P2 · 升级不是事务性的**（`install.sh`）

原来是 `rm -rf 旧目录 && cp -r 新目录`。复制中途要是碰上磁盘满、权限错误或中断，旧目录已经没了、新目录只拷了一半、主配置却已经更新——一次失败的升级能把原本能用的安装毁掉。

改成先复制到同级 staging → 校验关键文件存在 → 旧目录改名为备份 → `mv` 原子上位 → 失败自动回滚。`--keep-deps` 的逐文件覆盖也改成 `cp` 到临时文件再 `mv`。

**P2 · 主配置根节点是数组时会假报成功**（`install.sh`）

只校验了 `main.mcpServers` 和 `main.pluginMetadata` 是不是对象，没管 `main` 自己。JavaScript 的数组可以挂命名属性，但 `JSON.stringify()` 不会序列化它们——结果是脚本打印「✅ 已合并进 …」，文件里却什么都没写。

改成入库前先 `isPlainObj(main)`，不是对象直接中止并提示从备份恢复，不静默重置（静默重置会毁掉用户其他配置）。

**P2 · 坏 build 拦截能被符号链接绕过**（`scripts/playwrightmcp.py`）

`_chrome_build()` 只看传入的路径字符串。做个 `chromium-1237/... -> chromium-1300/...` 的符号链接，实际指向 1300 的浏览器就会被当成 1237，直接绕过 1246+ 的拒绝逻辑。

改成先 `os.path.realpath()` 再提 build。

**P2 · README 解压目录名还是旧版**

`unzip …-v1.1.0.zip` 下面写的是 `cd …-v1.0.9`，照着敲会进不存在的目录。`check_consistency.py` 当时只查 `.zip` 文件名，没查目录名，所以 CI 没拦住。

已修 README，并给 `check_consistency.py` 补了「README 里所有 `playwright-mcp-for-operit-vX.Y.Z` 引用」的检查。

**P3 · 两处日期描述不准**

`docs/TROUBLESHOOTING.md` 把 `1.66.0-alpha-*` 的兼容实测标成 2026-09-19——那个版本 11-09 才存在。已拆成两条：旧驱动（09-19）与新驱动（11-14）分开写，各带实测数据。
`market/README.md` 的示例 `updatedAt` 还是 2026-09-30，同步到 2026-11-14。

**P3 · 浏览器探测细节**

- 扫描缓存目录时没检查可执行位，选了也起不来 → 加 `os.access(full, os.X_OK)`
- `PLAYWRIGHT_BROWSERS_PATH` 只能排第三，被硬编码的 `/root/.cache` 抢先 → 改成显式设置时独占优先（这也符合 Playwright 官方语义，顺带让测试可控）

**测试也补了三个**：符号链接指向坏 build、无执行位的 chrome 被跳过、坏 build 阈值能识别。现在单测 7/7。

### 🔒 第三轮审查：事务边界还不算完整

上一轮加的事务性部署方向对，但边界不够严。又被指出四处：

**P2 · `--keep-deps` 失败仍可能假报成功**

逐文件覆盖时，如果某个文件（比如 `playwrightmcp.py`）复制失败，原实现只 warn 一句就继续，并且 `KEEP_DEPS_EFFECTIVE=1` 已经置上——后面会跳过依赖安装。最终结果是：配置里声明 0.0.85、运行目录里还是 0.0.84、安装器照样打印部署完成。

改成两阶段：先把三个文件全部写到临时名，全部成功后再逐个原子改名；任一失败就清理临时文件并中止，不进入「成功」路径。

**P2 · 主配置提交是跑在运行目录部署之前的**

脚本结构上，主配置在 [5/6] 段开头就写入了，`deploy_run_dir()` 是后面才执行的。所以一旦部署失败，运行目录还是旧的，但主配置和插件元数据已经被改掉了——这不算回滚。

改成先把运行目录部署完（含结构校验），成功后才提交主配置。

**P2 · 两个 `mv` 之间存在窗口，且回滚失败也报「已回滚」**

`mv "$_dst" "$_backup"` 和 `mv "$_staging" "$_dst"` 各自是原子的，但中间有一段正式目录不存在的窗口。进程恰好在这里被 Ctrl+C / SIGTERM 杀掉，旧目录会卡在 `.bak` 里。

另外第二次 mv 失败时，原来的 `[ -d "$_backup" ] && mv ...` 没有检查恢复是否真的成功，却无条件打印「已回滚到旧安装」。

改了两处：

- 注册中断恢复：登记备份路径，在 EXIT / INT / TERM 时检查「备份在、正式目录不在」并把备份还原回去
- 回滚结果分三种报告：回滚成功 / 回滚也失败（给出备份路径和手动恢复命令）/ 无备份可回滚

**P3 · `PLAYWRIGHT_BROWSERS_PATH` 的代码比文档宽松**

这版文档写「显式设置时独占优先」，但代码是 `if env_path and os.path.isdir(env_path)` ——目录不存在就静默回退到默认路径。说的和做的不一致。

改成：只要设了变量就只认那个目录，目录不存在时打 WARN 但仍不回退。诊断结果才可预测。

**测试也跟着补了**

新增 `tests/test_deploy_rundir.sh`，用**确定性故障**（源目录不存在 / 源目录缺关键文件）验证失败路径，共 9 个断言。

特意不用 `chmod 000` 那种权限模拟：root 下 chmod 000 并不一定能阻止读取，测试会「声称失败、实际 cp 成功」，变成假绿。

### 🔒 第四轮：两个 P2 收尾（对方用故障注入复现出来的）

上一轮改的两处「方向对但没闭环」，这次补完：

**P2 · `--keep-deps` 的提交阶段没有回滚**

上一轮把「边复制边覆盖」改成了「先写临时名、再逐个 `mv`」，但 `mv` 阶段仍没有回滚。对方在隔离目录里让第二个 `mv` 确定失败，实际结果是：

```yaml
playwrightmcp.py  → 已更新为新版
requirements.txt → 仍是旧版
package.json     → 仍是旧版
临时文件          → 留下两个
```

也就是说不再「假报成功」了（进程以非 0 退出），但失败的升级仍会让运行目录处于**新旧文件混合**状态。

改成三阶段：

```yaml
① 三个新文件全部写临时名（此时正式文件未动）
② 现有正式文件备份成 .old（此时正式文件仍未动）
③ 逐个 mv 上位；任一失败就用 .old 回滚已替换项，再清理全部临时/备份文件
```

并且把这段逻辑抽成独立函数 `commit_keepdeps_files()`，这样能被单独 source 测试。

**P2 · 主配置校验发生得太晚**

上一轮加了根节点类型校验，但它在「运行目录部署之后」才执行。对方用临时 Operit 目录 + 合法的 `[]` 当主配置，跑了真实安装流程（`PW_MCP_INSTALL_MODE=skip`），结果：

```yaml
安装以 1 退出
主配置仍是 []              ← 保住了
但 Android 源目录已写入新版
但 Linux 运行目录已部署新版
但主配置旁还新增了一份 .bak
最后提示却是「已中止，未修改任何文件」   ← 与事实不符
```

改了两处：

- 主配置的 JSON 解析 + 根节点类型检查**提前到 [1.5/6]**，任何写入动作之前；`MAIN_CFG` 变量定义也跟着提到变量区
- 提交阶段的报错文案从「未修改任何文件」改为「主配置未被修改（插件目录可能已更新）」

改完实测同一场景：

```yaml
❌ 主配置根节点必须是 JSON 对象（实际: array）
   已中止，本次未修改任何文件。
--- 现场 ---
主配置内容: []          ← 原样
Android 目录: 不存在     ← 没创建
Linux 目录: 不存在       ← 没创建
```

这时「未修改任何文件」才是真的。

**新增测试 `tests/test_keepdeps_rollback.sh`（12 断言）**

同样只使用确定性故障：在 `PATH` 前置一个「第 2 次调用就失败」的假 `mv`。

```yaml
用例1 正常提交   → exit 0、三个文件都更新、无 .tmp / .old 残留
用例2 第二个 mv 失败 → 非 0 退出、三个文件全部回滚为旧版、无残留
```

### 🔒 第五轮：发布前的五处收尾

这轮的问题分两类——一类是真的坑，一类是「说和做不一致」。

**P2 · 卸载脚本拼错参数会真的执行卸载** ⚠️

`uninstall.sh` 第 38 行原来是：

```bash
*) warn "未知参数: $arg（已忽略）" ;;
```

对方实测 `bash uninstall.sh --dry-rnu`（`dry-run` 拼错一个字母）：

```yaml
退出码 0
主配置里的 playwrightmcp 条目被删除
Linux 运行目录被删除
最后还打印「卸载完成」
```

**用户只是手滑打错一个字，东西就没了。** 已改成直接 `warn` + 打印用法 + `exit 2`，与 `install.sh` 的未知参数处理保持一致。

**P2 · Node 版本承诺与上游不符**

我们的 `package.json` / `install.sh` / 转发器 / README 一直写 `>=18`，但上游有个容易漏的差异：

```yaml
@playwright/mcp@0.0.85   engines.node = ">=18"
playwright@1.66.0-alpha   engines.node = ">=20"   ←
playwright-core@1.66.0-alpha engines.node = ">=20" ←
```

也就是说这个插件实际跑在一个**上游没承诺支持**的环境上。npm 对 engines 不匹配只给 warning 不阻断，所以 Node 18 也许能跑，但没人保证。

这版统一提到 **`>= 20`**，四处一起改：`package.json`、`install.sh`（含检查逻辑与报错文案，并说明原因）、`scripts/playwrightmcp.py`（候选过滤 + die 文案）、`README` / `DEPLOY`。

> 这是本版唯一一处**可能影响现有用户**的变更：还在 Node 18 的环境会被告知需升级。

**P3 · 安装器的 Chromium 探测没有跟上转发器的修正**

上一轮把 Python 转发器的 `PLAYWRIGHT_BROWSERS_PATH` 改成了「显式设置就独占」，但 `install.sh` 第 343 行还是老三样：

```bash
for base in "$HOME/.cache/ms-playwright" "/root/.cache/ms-playwright" "${PLAYWRIGHT_BROWSERS_PATH:-}"; do
```

对方做了实际复现：默认缓存放 `chromium-1300`、指定目录放 `chromium-1237`，结果**安装器报 1300，转发器实际用 1237**。运行时选得对，但安装器打印的 build 信息和 ldd 检查结果都会误导用户。

已改成同一套逻辑：设了变量就只扫指定目录，否则扫两个默认位置。

**P3 · 两个 shell 回归测试没进 GitHub Actions**

`tests/test_deploy_rundir.sh`（9 断言）和 `tests/test_keepdeps_rollback.sh`（12 断言）本地都能跑，但 `checks.yml` 里没有调用它们——CI 一直是绿的，却从没覆盖这些失败路径。

已在 `checks.yml` 增加三个 step：

```yaml
- 部署失败路径回归（deploy_run_dir）
- keep-deps 回滚回归（commit_keepdeps_files）
- 卸载脚本未知参数应拒绝（期望 exit 2）
```

顺带说明：`test_deploy_rundir.sh` 目前只覆盖「源目录不存在 / 源目录缺关键文件 / 正常替换」三种；`mv` 中途失败、`INT/TERM` 中断恢复、staging 残留这些在 `test_keepdeps_rollback.sh` 与代码里的 trap 逻辑中覆盖。

**P3 · ZIP 里脚本没有执行位**

包内 `install.sh` / `uninstall.sh` 是 `600`，但 `CHANGELOG` 里写的是 `./install.sh`——照抄会得到 `Permission denied`（README 写的是 `bash install.sh`，所以正常用户不受影响）。

现在打包时统一 `chmod 755`，zip 内权限也确实是 755（已用 `zipfile.getinfo().external_attr` 验过）。

**这轮实测**

```yaml
install.sh --dry-run      exit 0
install.sh --bad-arg      exit 2
uninstall.sh --dry-rnu    exit 2   ← 以前是 0 并且真删
uninstall.sh --dry-run    exit 0   ← 正常路径不受影响
Chromium 探测             显式指定目录时选中该目录的 1237（不再是默认缓存的 1300）
zip 内 install.sh         755
```

### 🔒 第六轮：最后一道防线的补丁

对方又做了一次故障注入，这次打中的是「回滚本身失败」的情况。

**P2 · 回滚失败时会把唯一的备份删掉** ⚠️

上一轮的 `commit_keepdeps_files()` 在提交失败时会回滚，但代码是：

```bash
mv "$_dst/$_g.old.$$" "$_dst/$_g" || true     # 恢复失败被吞掉
...
rm -f "$_dst/$_f.old.$$"                        # 然后备份被删
```

三次 mv 故障注入后的实际结果：

```yaml
第一次 mv 成功 → 新版 playwrightmcp.py 上位
第二次 mv 失败 → 触发回滚
第三次 mv 失败 → 回滚也失败

现场：playwrightmcp.py 仍是新版，printing「已回滚」
      而 .old 备份已经被删——最后的恢复凭据没了
```

改成：逐个恢复、逐个检查结果。**只有全部恢复成功才清 `.old`**；任一失败就保留全部备份，并明确输出失败清单与备份目录。

**P3 · 安装器的 Chromium 探测还没跟转发器完全对齐**

上一轮改成了「显式设置 `PLAYWRIGHT_BROWSERS_PATH` 就独占」，但两边挑选 build 的策略仍不同：

```yaml
install.sh   → 选最大 build（1300）
Python 转发器 → 优先 PW_MCP_PREFERRED_BUILD（1237）
```

实测两个目录（1237 / 1300）时，安装器报 1300、实际用 1237。已让安装器也遵守 `PW_MCP_PREFERRED_BUILD`，未命中才退回「选最大」。

改完实测：

```yaml
安装器 dry-run → 选中 chromium-1237
Python 转发器  → 选中 chromium-1237
```

**P3 · 文档与代码描述不一致**

`PLAYWRIGHT_BROWSERS_PATH` 在三个地方仍被描述为「额外的浏览器搜索目录」：

```yaml
scripts/playwrightmcp.py  docstring
docs/DEPLOY.md            探测顺序表
docs/DEPLOY.md            环境变量表
```

统一改成「显式设置后只搜索该目录，目录不存在时告警但不回退」。

**P3 · 验证指南有四处过期内容**

文件清单写 27 个（实际 29）、一键验证列表漏了 `test_keepdeps_rollback.sh`、文件清单没列新测试、Node 说明容易被读成「只有 dry-run 需要 Node 20」。均已修正。

**测试新增用例3（17 断言）**

```yaml
用例1 正常提交            → exit 0，三文件更新，无残留
用例2 第二个 mv 失败      → 回滚成功，三文件全恢复，无残留
用例3 第二个+第三个都失败  → 回滚未完成提示，.old 备份全保留（3 个），.tmp 已清
```

### 🔒 第七轮：失败路径最后一点状态一致性

这轮没有 P1/P2 了，三个都是 P3——都是「失败之后状态没收干净」的细节。

**P3 · `--keep-deps` 没覆盖「升级前不存在的文件」**

备份阶段只备份已存在的文件：

```bash
if [ -f "$_dst/$_f" ]; then cp -p ...  fi
```

但回滚时对每个已提交的文件都去找 `.old`，于是：

```yaml
升级前：playwrightmcp.py 旧 / requirements.txt 不存在 / package.json 旧
结果：替换到 package.json 时失败

回滚后：playwrightmcp.py 恢复成功
       package.json 保持旧版
       新创建的 requirements.txt 留在正式目录 ← 多余文件
       并报告「找不到 requirements.txt 的备份」
```

改成：备份阶段记录 `_absent`（升级前不存在的文件）；回滚时这类文件**直接删除新建的那份**，并检查删除是否成功。

**P3 · 安装器探测不认识 `PLAYWRIGHT_CHROME_BIN`**

Python 转发器的优先级是：

```yaml
PLAYWRIGHT_CHROME_BIN → PLAYWRIGHT_BROWSERS_PATH → 默认缓存
```

但 `install.sh` 的 `find_chrome()` 只扫缓存目录。用户用 `PLAYWRIGHT_CHROME_BIN=/tmp/custom-chrome` 指定浏览器时，安装器会报「未发现本机 Chromium，将自动下载」，而实际运行时用的正是用户指定的那个——诊断信息与实际行为对不上。

已在 `find_chrome()` 开头加上同样的优先级（含 >1MB 的大小校验，与转发器一致）。

**P3 · 把 1237 称作「钉死」不准确**

实际代码是：默认优先选 1237 → 1237 不存在时回退选最大 → 选中已知坏 build（>=1246 且 != 1237）时运行时拒绝启动。这是**默认优先级策略**，不是硬编码钉死。

README / 验证指南里的措辞已统一改成「默认优先选用」。

**测试新增用例4（17 → 24 断言）**

```yaml
用例4 升级前某文件不存在 + 替换失败
  → py 恢复旧版、新建的 req 被删除、pkg 保持旧版、无 .old/.tmp 残留、无「回滚未完成」误报
```

### 🔒 第八轮：符号链接与文档同步

R7 已是发布候选，这轮只剩两处细节：

**P3 · `PLAYWRIGHT_CHROME_BIN` 是符号链接时安装器识别失败**

```bash
stat -c%s "$PLAYWRIGHT_CHROME_BIN"   # 普通 stat 不跟随符号链接
```

指向真实 chrome 的符号链接，读出来的是链接本身那几十字节的长度，于是被判「不是浏览器」，安装器报「未发现本机 Chromium」。

改成 `stat -L -c%s`（跟随链接），并且 build 号也改用 `realpath` 提取——否则 `chromium-1237/... -> chromium-1300/...` 会把 1300 误报成 1237。

实测：

```yaml
PLAYWRIGHT_CHROME_BIN=/tmp/sym_test/chromium-1237/chrome-linux/chrome  (-> chromium-1300)
安装器 → ✅ 复用已有 Chromium：.../chromium-1237/chrome-linux/chrome（build=1300）
```

**P3 · 验证指南三处没同步**

```yaml
材料引用       v1.1.0_review_R2.txt → REVIEW_R7.txt
末尾 md5       b8caf8af… → 771d62cb…
一键验证列表   漏了 test_keepdeps_rollback.sh
```

### 📖 文档：TROUBLESHOOTING 新增问题 14

把一份真实的排障记录（来自另一台设备，无 root、只能看 App 日志）提炼成「问题 14：插件启用了但 MCP 不响应 / 握手超时」：

- **先看 UI**：Operit 1.12.2+2（versionCode 53）起，启动失败时 UI 会直接给出真实原因（stderr / 缺环境变量 / 入口路径错误 / 进程崩溃），先看它就够，不必一上来就查进程
- **三查法**：进程 / App 日志 / `bootstrap.log`，按这个顺序（旧版必走，新版通常用不到）
- **硬判据**：进程表里出现第三条（`cli.js --headless ... --executable-path`）才算握手成功，只有桥进程不算
- **因果陷阱**：「文件是新的 ≠ 桥被拉起来了」——桥文件被释放和 App 去调用它是两件事，`/root/bridge` 不存在往往只是「App 没调桥」的结果，不是原因
- **启动链图示**：`Operit → spawn-helper.js → venv/bin/python -m playwrightmcp`
- **判别表**：四种进程组合分别对应什么结论、下一步做什么
- 附带两个常见误判：有 UI 权限 ≠ 无障碍服务在跑；只换文件不重启 App 桥不会重载

### 升级方法
解压后运行 `./install.sh`，装过的会自动升级。手动也行：`npm i -g @playwright/mcp@0.0.85`

---

## [1.0.9] - 2026-11-01

### 跟上上游 0.0.84

`@playwright/mcp` 从 0.0.83 升到 0.0.84，`playwright-core` 跟着从 `1.64.0-alpha-1790635538000` 走到 `1.65.0-alpha-2026-10-30`。

这次上游动的东西不算多，但对实际用起来挺有帮助：

- `browser_tabs` 加了 `isolatedContext`。传个名字进去就开一个独立的浏览器上下文，cookie 和 localStorage 都是分开的。以前想同时挂两个账号，得反复退登录清缓存，现在开两个 context 就互不干扰
- `browser_find` 加了 `maxResults`。之前页面上有几十个匹配项会全吐出来，现在能限个数，只找一个元素的时候省不少 token
- `browser_network_requests` 加了 `all`。以前页面一跳转，之前的请求记录就没了；现在打开这个开关能拿到整段会话的请求，排查接口问题方便些
- 新增启动参数 `--redact-url-params=access_token,code`，URL 里的敏感参数会被打码，免得 token 混进日志。这只是图个方便，别当成安全边界——真不该露的东西，本来就不该出现在 URL 里
- `target` 的写法也放宽了，JS、Python、Java、C# 四种风格的定位器都能认
- 新增 `--ignore-roots`：客户端声明了 workspace roots 但没法响应 `roots/list` 时，可以忽略这项检查

### Chromium 还是用 1237

上游 0.0.84 配套的 Chromium 是 1252（Chrome 157.0.8103.15），比 0.0.83 那会儿的 1247 又往前跳了 5 个。

但之前踩过坑：proot 环境里 rev1246 以上的 build 一启动就是 SIGTRAP（exit 133），根本起不来。所以 1237 继续留着用。

这次特意试了跨版本能不能跑——playwright 1.65 跟 Chromium 1237 差了 15 个 build，实测启动、渲染、截图、执行 JS 都正常，没报错。`PW_MCP_KNOWN_BAD_MIN=1246` 的拦截逻辑原样保留，自动下载万一跑到新 build 上还能拦住。

### 在 W200DS 上试了一遍

- `npm install @playwright/mcp@0.0.84` 只更新了三个包（mcp、playwright、playwright-core），4 秒左右完成，Chromium 不用重下
- 版本核对：mcp 0.0.84 / playwright 1.65.0-alpha-2026-10-30 / playwright-core 1.65.0-alpha-2026-10-30
- Chromium 冷启动 0.6 秒，机器忙的时候大概 3 秒，报出来的浏览器版本是 152.0.7977.8
- 打开页面、截图、取 DOM 内容、跑 JS 都正常，跟升级前没区别
- 新参数试了两个：`browser_find(maxResults=1)` 只回一条，输出里写着 showing first 1；`browser_tabs(isolatedContext="test-ctx")` 建出来的 tab 会标注 `[isolatedContext: test-ctx]`
- 工具数量还是 25 个，跟 0.0.83 一样

### 升级时注意

- 转发器里的 `MCP_VER` 默认值同步成 0.0.84 了。如果只升 npm 包不改转发器，启动时版本校验会发现对不上，然后自动把包装回 0.0.83，看起来就像“升级没生效”，其实是自愈逻辑在干活
- 全局目录里留着的旧版（比如 `/usr/lib/node_modules` 下的 0.0.80）不影响使用，转发器优先用插件目录里的那份

### 顺手把安装脚本的几处毛病理了理

这版除了跟上游，`install.sh` 里几个长期存在的问题也一起处理了。跟 0.0.84 没关系，是之前就有的：

- **结构校验失败却报成功**：以前只打一句「存在校验项失败」就继续往下走，最后照样打印「✅ 部署完成」。现在会直接报错退出，退出码非 0，自动化调用能正确判断
- **`--keep-deps` 不查版本**：以前不管现有依赖是什么版本都原样保留。从 0.0.83 升上来还带这个参数的话，会留下旧包，转发器启动时的版本校验又要把包装回去，白绕一圈。现在先查实际版本，对不上就走常规安装并明确提示
- **备份名同秒覆盖**：主配置备份以前精确到秒，同一秒连跑两次会互相覆盖。现在文件名带上了进程号
- **主配置非原子写入**：以前直接覆盖原文件，中途被杀掉或断电可能留下半截 JSON。现在先写临时文件再重命名，不会出现半个文件
- **参数写错误装**：命令行参数打错时，以前只提示「未知参数，已忽略」然后照常安装。现在直接拒绝、打印用法并退出（码 2）
- **非法 `PW_MCP_INSTALL_MODE`**：以前会被静默当成 `local`，现在明确报错
- **小加固两处**：Chromium 探测加上了可执行权限过滤；npm 安装前会先检查运行目录是否可写

### 插件 ID 统一成 playwrightmcp

这是个历史遗留问题：仓库里部署脚本用的 ID 是 `playwright_mcp`（带下划线），但 Operit 市场装出来和实机运行的目录都是 `playwrightmcp`（不带下划线）。

结果就是：手动跑 `install.sh` 会装出另一个 ID 的插件，跟市场版并存出现在列表里，用户不知道该用哪个；而且会把新版文件放到没人读取的目录，看起来像「升级了没生效」。

这版统一改成 `playwrightmcp`，转发器文件也跟着从 `scripts/playwright_mcp.py` 改名为 `scripts/playwrightmcp.py`，仓库里 14 个文件共 124 处引用一起对齐。

装过旧 ID 的人升级时，安装脚本会把 `mcpServers` 和 `pluginMetadata` 里的旧条目一并清掉，不会出现新旧两个条目同时被加载；卸载脚本也会两个 ID 都清。旧运行目录（`~/mcp_plugins/playwright_mcp`）不自动删，装的时候提示一句，确认没用了自己删就行。这条迁移路径也补了回归测试。


## [1.0.8] - 2026-09-30
### ⬆️ 上游同步
- 适配 `@playwright/mcp` **0.0.82 → 0.0.83**（上游 8 项 bugfix：`browser_find` 正则/文件名支持、navigate/reload 遇对话框报错、下载中关闭浏览器防崩、`wait_for` 超时明示、WebMCP 陈旧标签绑定、snapshot 正则名加引号等）
- `playwright-core` 同步 `1.64.0-alpha-1790635538000`
### 🔒 兼容性（决策保持不变）
- 新增 `PW_MCP_KNOWN_BAD_MIN`（默认 1246）：最终选中的 Chromium build >= 此值（且 != 1237）时**拒绝启动**（防 proot SIGTRAP；自动下载路径同样拦截；`PW_MCP_PREFERRED_BUILD=0` 时依旧生效）
- **Chromium build 偏好继续钉 1237**：上游 0.0.83 官方配套为 1247，但 proot 下 rev1246+ 启动即 SIGTRAP；1237 在旧/新驱动下均实测兼容，跨 build 复用策略不变（`PW_MCP_MIN_BUILD` / `PW_MCP_PREFERRED_BUILD` 保持 1237）
### ✅ 本机验证
- 全链路实测：npm 升级 → 重启 MCP → 25 工具在线 → navigate / snapshot / screenshot / wait_for / close 全通过

## [1.0.7] - 2026-09-23

### 🐛 修复（来自社区反馈）
- **「自动下载 Chromium」必然失败**：`install chromium` → **`install-browser chromium`**。
  `@playwright/mcp@0.0.82` 的 cli.js 只把 `install-browser` 映射给下游 Playwright，
  直接传 `install chromium` 会被顶层解析器拒掉（`too many arguments: install, chromium`）。
  受影响共 5 处：转发器下载调用、docstring、两处提示文本、DEPLOY 表格。
  ※ 本机已有 Chromium 的环境永远不会走到这条路径，属长期潜伏 bug —— 感谢 @bingfengcxl-crypto 报告（#4）

### 🛡️ 兼容性
- 新增排障条目 [问题 13](docs/TROUBLESHOOTING.md)：**proot 下新版 Chromium（rev1246+）启动即 SIGTRAP**
  （exit 133 / GPU process exit_code=5），并给出 chromium-1237 的回退与下载命令 —— 感谢 @bingfengcxl-crypto 报告（#5）
- 转发器新增 **`PW_MCP_PREFERRED_BUILD`**（默认 `1237`）：本机存在多个 build 时优先选已知可用版本，
  不再「选最新」（新版在 proot 下会崩）
- `PW_MCP_MIN_BUILD` 默认值 **1243 → 1237**（原值会让 1237 白刷一条 WARN；`install.sh` 同步）

### 📄 文档
- DEPLOY：Chromium 行补 `install-browser` 与 build 偏好说明；环境变量表补 `PW_MCP_PREFERRED_BUILD`

## [1.0.6] - 2026-09-19

### ⬆️ 上游跟进
- `@playwright/mcp` **0.0.80 → 0.0.82**
- 工具数订正：**24 → 25**（v1.0.0 ~ v1.0.5 文档漏列了 `browser_emulate_media`，实测 `tools/list` 一直是 25）
- 上游新特性：60fps 可样式化视频录制（`browser_start_video`，devtools opt-in）、WebMCP 工具、`--profile-dir-name`

### 🔧 install.sh
- `--keep-deps` 真正生效（此前会先 `rm -rf` 整个运行目录再谈"保留依赖"）
- 默认改用 **npm 官方源**（0.0.82 依赖 `playwright-core@1.64.0-alpha-*`，国内镜像未同步会报 `ETARGET`）
- 转发器下载：`.tmp` → 校验 → 原子替换（不再可能留半成品）
- 配置合并加类型校验（`mcpServers` / `pluginMetadata` 非对象时重置并告警，不静默）
- 主配置备份失败时明确中止；备份上限 5 份
- `uninstall.sh` 去掉 `eval`（消除字符串逃逸面）
- **patch 1**：`pluginMetadata.version` 改用**插件自身版本**（此前误用上游 MCP 版本 `0.0.82`）
- **patch 3**：`KEEP_DEPS_EFFECTIVE` 提升到全局初始化区 —— 修掉 `--dry-run` 下 `set -u` 的 `unbound variable` 崩溃
- **patch 3**：备份清理改用便携写法 `ls -1t`（原 `find -printf` 属 GNU 扩展，Termux 的 toybox `find` 不支持）
- **patch 3**：python3 缺失时，转发器下载校验自动降级为「shebang + 体积下限」，不再 100% 失败
- **patch 3**：`--keep-deps` 的文件复制循环由 `[ -f ] && cp` 改为 `if`，消除 `set -e` 返回值传染

### 🐍 转发器（scripts/playwright_mcp.py）
- 新增 node 版本校验（< 18 或解析失败则跳过该候选，日志可见）
- `bootstrap.log` 日志轮转（超 1MB 转 `.log.1`；`PW_MCP_LOG_MAX` 可调）
- **patch 3**：新增 `_int_env()` —— 非法整型环境变量（如 `PW_MCP_LOG_MAX=1m`）只告警并回退默认值，**不再 ValueError 崩溃**
- **patch 3**：`run()` 增加 `cwd` 参数；本地 `npm install` 显式传 `cwd=HERE`（不再隐式依赖进程 cwd）

### 📌 版本语义变更（升级必读）
- 自 **1.0.6** 起，`pluginMetadata.version` 表示**插件自身版本**（`1.0.6`），与上游 `@playwright/mcp` 版本（`0.0.82`）**解耦**
- 从旧版升级后，Operit 插件页显示的版本会由 `0.0.x` 变为 `1.0.6` —— **这是预期行为**，仅元数据变化，功能不受影响

### ✅ 验证记录
- **三轮代码审查**（作者自审 → 陌生视角 → 外部 AI → 作者终审），累计修复 **28 项**
- 实测覆盖：隔离安装 / 重复安装（幂等）/ `--dry-run` / `--dry-run --keep-deps` / `--keep-deps` / `uninstall` / 非法环境变量容错 / 备份上限清理
- 端到端：MCP 握手成功，`tools/list` 返回 **25** 个工具；Chromium 复用 `chromium-1237`（跨驱动兼容，无需重下）

## [1.0.5] 及更早
历史版本见 [Releases](https://github.com/x15907982411/playwright-mcp-for-operit/releases)。
