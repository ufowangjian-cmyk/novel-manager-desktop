# AGENTS.md

给在这个仓库里工作的 AI 助手。动手前先把这一页读完。

---

## 这是什么项目

Windows 桌面单机的本地小说管理器。Flask + **单文件主程序** + 纯 JSON 存储，无数据库、无 ORM、无前端构建、无 SPA。

设计目标是「单人本地管几千本书」。所以请不要引入更重的基础设施——不是懒，是这个规模不需要。

---

## 先读哪份文档

| 你要做的事 | 去读 |
|---|---|
| 只是想跑起来 | `README.md` → 快速开始 |
| 改代码、二次开发 | `DEVELOPMENT.md`（`data/` 各文件语义、扫描机制、常见改动位置都在里面） |
| 要写 / 校对书的元数据 | `DEVELOPMENT.md` → 「TXT 元数据书写规范」（三条硬约束、全角冒号、封面来源；全量细则在 Docker 版同名章节） |
| 改阅读页排版 | 不在本仓库。规则与 Docker 版同源，见 Docker 版仓库 `DEVELOPMENT.md` 的「阅读页渲染」一节 |
| 被要求部署 | `DEVELOPMENT.md` 末节「自动化部署（给 AI 助手）」 |
| 动两版共用的规则（`novel_core.py`、词表、空章节口径），或确认某功能在两版怎么对齐 | `双版对照与改动指南.md` |

**不要在本文件里重复上面已经讲过的内容。** 这里只记「读了文档仍然容易踩错」的部分。

---

## 三条硬约束

### 1. 服务由使用者启动，AI 不要 kill 进程或拉新实例

程序是常驻托盘的桌面应用，由使用者双击 `start_novel_manager.vbs` 启动。

- 不要杀进程、不要自己起一个副本、不要用后台任务托管
- 原因不是权限：**旧进程占着 5000 端口时，新实例会静默退出**——看起来「重启了」，其实没换
- 正确做法：改完告诉使用者「改了哪几个文件、需要重启」，由他重启后再验证效果

改 `*.py` 需重启；改 `templates/` / `static/` 刷新页面即可（静态资源由 Flask 直接返回、未设显式 `max-age`，HTML 里用 `?v={{ css_version }}` 做版本指纹；必要时 Ctrl+F5）。

### 2. 不要直接删 `data/`

里面是阅读记录、标签规则、表情映射等使用者长期积累的数据。

要删先移到 `_to_delete/` 并说明原因，等使用者确认。不要 `rm -rf`、不要清空目录。

### 3. 不要改造成服务器 / 容器 / 多用户

`pystray` 托盘图标、socket 单实例锁、无登录鉴权——三个设计决定都是围绕「桌面单人使用」做的。

使用者要在服务器 / NAS / 容器上跑时，引导他用 [Docker 版](https://github.com/ufowangjian-cmyk/novel-manager)，**不要试图改造本版**。改造量比看起来大得多。

---

## 环境陷阱

- `requirements.txt` 五个包**全是硬依赖**，主程序顶层无条件 `import`，没有 `try/except` 降级。少一个就是直接起不来。
- `chardet` 缺失时**启动一秒即挂**，日志几乎没有线索，极易误判成「代码被改坏了」。先自检：
  ```bash
  python -c "import chardet, psutil, pystray, PIL, flask"
  ```
- 某些打包的 Python 发行版（IDE 或助手自带的解释器）不带 `chardet`。跑不起来先怀疑解释器，别急着改代码。
- 语法检查：`python -m py_compile novel-manager.py`；`static/js/` 下的脚本用 `node --check`。
- 改模板可以不起服务验证：用 `spec_from_file_location` 载入主程序，加 `app.test_request_context()` 直接调视图函数，检查渲染出的 HTML。

---

## 代码约定

- **主程序是单文件、上万行。** 不要整体重写。先 `grep` 定位函数，读上下文再改。
- 模板里的 `?v={{ css_version }}` 是**手写**的，本版没有 `url_for` 全局替换。别处的写法照抄过来会 404。
- 列表状态（页码、`search` / `author` / `tag` / `site` 筛选、`sort` / `order`）必须一路透传。返回按钮统一用 Jinja 全局函数 `list_back_url()`，**不要在模板里手拼** `/?page=xx&search=yy`——会漏参数，中文和 `&` 不编码还会被截断。
- 阅读页的引号括号高亮、跨行配对、正文缩进必须与 Docker 版保持一致。分岔就等于放弃「同一章在两版渲染结果可互相校验」这层能力。
- 扫描缓存按 `mtime` + 内容哈希复用。**改了提取规则必须重扫才生效**，旧书不会自动重算。
- 作者写的颜文字、表情符号保持原样，不要补图、不要替换。

---

## 提交

- 提交信息用中文，格式 `type(scope): 说明`，例：`fix(intro): 冒号式裸词标题太长被判成正文`
- `data/` 下除 `emoji_mapping.json` 外全部忽略，不要 `git add -f`
- `.pat` / `*.token` / 含真实路径的配置一律不入库
- **改默认值、加配置键、增删页面，回头对齐 `README.md`**（配置表 + 界面概览 + 功能列表）。
  这几份 md 历史上就是靠「几个版本不更新」慢慢失真的：文档写得比代码旧，比没有更害人。

---

## TXT 体检 → EmEditor 高亮

- `emeditor_highlight.jsee` 是**只读宏模板**，不要给它加 `Replace`。后端把
  `var LINES = /*__NM_LINES__*/[];` 整行替换成真实行号后另存临时宏，再交给 `/mf`。
  **替换必须匹配整行**：注释里也提到过占位串，只 replace 一次会改到注释上、代码里的 `LINES` 不变。
- 宏里 `LINES`（书架 `check_txt_health` 的栈配对结果）是**定位 + 书签的唯一依据**；
  `PATTERN`（引号异常正则，抄自使用者「精校组排版脚本」第 415 行）只作附加绿色高亮。
  别让宏自己用正则定位——两套口径会打架，出现过「网页报括号、编辑器跳到引号」。
  书签用 `document.selection.SetBookmark()`（设置），不要用 Toggle，重复跑会互相抵消。
- **不要把那个排版脚本直接挂 `/mf` 跑**：它带 `CreatePopupMenu()` 和几十处 `Replace`，会弹菜单并改写正文。
- 后端 `/open_file_ajax` 收到 `highlight=true` 时按单文件重跑 `checks=['brackets']`（全量扫描结果不带 `brackets` 明细），再拼 `/mf`；不传时行为完全不变，且要求 `editor_path` 指向 EmEditor。
- 全量体检结果里**没有** `brackets` 明细字段，前端要判断有没有符号问题得看 `issues[].category === 'brackets'`。
- **配色不在代码里**：书签行 / 搜索字符串的染色由 EmEditor 显示主题决定，宏不设颜色。深底盖住文字时去 `工具 → 当前配置属性 → 显示 → 指定部分`，改「书签」「搜索字符串」相关项的背景色或文本色。这是本机设置，换机器或重装 EmEditor 要重配（2026-11-13 使用者已在本机改好）。

---

## 章节检测 → 行号跳行

- **序号连续性必须按上级标题分段**（2026-11-15 使用者纠正的核心逻辑错误）：
  `detect_chapter_missing()` 用 `level_lines` 收集各层级标题行，二级（章/篇）按一级
  （卷/部/册/集）分段，三级按一、二级分段。不同卷的「第N章」各自从 1 重新编号，
  跨卷比序号会把「第一卷末章 → 第四卷首章」误判成回退和假缺号。
  跨段重新编号**不算回退**，只有同段内序号变小才记 `restarts`。
  `groups[].scopes` / `scope_lines` / `restart_count` 是分段依据，前端按 `restart_count`
  显示回退次数，**不要用 `segments - 1`**（`segments` 现在是所有段的段数总和）。
  分段本身是正常排版结构、**不是问题**，别在结果列表里展示「分成 N 段」或边界行号，
  也别用 `badge-warning` 标它（2026-11-15 使用者明确要求：没问题的东西不要列出来）。
- `/open_file_ajax` 的 `highlight=true`（TXT 体检，跑 `/mf` 只读高亮宏）与 `line=N`（章节检测，拼 EmEditor `/l N`）**互斥**：宏里 `SetActivePoint` 会覆盖 `/l` 的定位。两个都不传时行为与原来完全一致；`line` 仅在 `editor_path` 指向 EmEditor 时生效。
- `detect_chapter_missing()` 的 `groups[].restarts` 记序号回退切段的前后两行，`gaps[].after_line` 记缺号**前一章**所在行（`line` 是后一章）。前端 `chapter_check.html` 的 `lineLink()` 把这些行号统一渲染成可点按钮。
- 章节检测每次全量重跑、无缓存，新增字段重新检测即可见；改 `*.py` 需重启。
- **无序号章节名（前传/外传/后传/楔子/番外…）只有一份定义**：`novel_core._BARE_CHAPTER_WORDS`。
  `LEVEL2_PATTERN`、`_BARE_CH_TITLES`、`_CH_HEAD_RES[2]`、`_CH_HEAD_CHARS` 全部从它派生，加词只改这一处
  （改完两版 `novel_core.py` 必须重新字节一致，见 `双版对照与改动指南.md`）。
  前端不再手抄词表：后端经 `bare_chapter_alt=` 注入 `window.NM_BARE_CHAPTER_ALT`，
  `reader-ui.js` 用 `new RegExp()` 拼接，文件里的字面量只作兜底，不需要手工同步。
  历史坑：`_CH_HEAD_CHARS` 曾经手写漏了「外」，导致「外传 xxx」连候选都进不去、排版检测整类漏报（2026-11-20 修）。
- 写请求有全局 CSRF 校验，`common.js` 顶部用 `window.fetch` 包装 merge `X-CSRF-Token`；在 `init.headers` 里设 `Content-Type` 不会把它冲掉。用 `test_client` 测 POST 时要自己塞 session token，否则 403。

---

## 一句话总结

改得动就改，改完说清「改了哪些文件、要不要重启」，然后**停下来等使用者验证**。
