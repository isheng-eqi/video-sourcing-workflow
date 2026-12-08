# video-sourcing

[![deploy-test](https://github.com/isheng-eqi/video-sourcing-workflow/actions/workflows/deploy-test.yml/badge.svg)](https://github.com/isheng-eqi/video-sourcing-workflow/actions/workflows/deploy-test.yml)

一套在 DSH（DeepSeek Harness）里跑的**视频素材采集工作流**：给定一批词条，从视频平台
批量搜索、按统一标准筛选、重定位片段窗口、按规格导出，并产出完整的交付文档。

最初用于从 B 站找影视类的表演/奇观片段。换词条时主要改**筛选标准**，流程本身不用动。

标准分两层：**三关**（符合性 / 通用质量 / 优质关）决定能不能收，
**出彩判据**决定在同词条的一堆达标镜头里先看哪一条——
[`docs/出彩判据.md`](docs/出彩判据.md) 是这套判据的完整版。

## 先读这个

**[docs/playbook-v21.md](docs/playbook-v21.md) —— 当前最优工作流手册。**

一份能直接照着做的完整流程：开工前环境与片库、口径判据、11 步主循环、停止规则、
**踩过的 20 个坑（症状 → 原因 → 对策）**、审核回流、自检清单。
不装插件也能照着跑；装了插件就对应下面两张图。

## 两张图，两种活

| 图 | 什么时候用 |
|---|---|
| `workflows/video-scout-review.json` | **找片**：给一个词条，从零找候选、定窗口、出审核页、写交接。10 个步骤，含源核验（`probe`）与本地片库优先 |
| `workflows/named-clip-check.json` | **核片**：甲方已经点名了「某部片的某一段」，只需核准精确区间并切出可播片段。3 个步骤 |

`workflows/video-sourcing.json` 是早期版本，保留作参考。

2026-12-08 的迭代（取消零下载、加源核验、审核页规格写死等）见
[docs/workflow-changelog-1208.md](docs/workflow-changelog-1208.md)。

### 这一版的三条硬约束

1. **源优先级**：本地片库（`/Users/bilibili/mnt_nas/QT/电影/`，336 部正片 / 102 部 4K）优先，
   B站只作补充。允许为核证和交付下载片段、抽帧、切片。
2. **交任何页面/交接前必须核源可播性**：标清 已核可播 / 仅预览 / 取不到。会员片常只给几秒预览。
3. **审核页必须真的能看**：iframe 要带 `bvid` + `page`（真分P号）+ `t` + 宽高；本地源用 `<video>`。
   自查 `iframe 数 + video 数 = 卡片数`。

## 最快开始：把链接丢给 agent

在干净的 DSH 里，把本仓库链接发给 agent 就行，**不需要装任何插件**。

**macOS / Linux：**

```bash
git clone https://github.com/isheng-eqi/video-sourcing-workflow.git
cd video-sourcing-workflow && bash setup.sh
```

**Windows（PowerShell）：**

```powershell
git clone https://github.com/isheng-eqi/video-sourcing-workflow.git
cd video-sourcing-workflow
powershell -ExecutionPolicy Bypass -File setup.ps1
```

三个 setup 文件里，真正的逻辑只有一份：`setup.py`。`setup.sh` / `setup.ps1` 只是帮你挑一个
能用的 Python 解释器去跑它，所以两个平台的行为必然一致。

`setup` 会把 Python、ffmpeg、目录全部摆好（ffmpeg 只装在仓库内的 `.venv`，不动系统），
幂等、可重跑，成功时打印「全部就绪」。之后 agent 按 `AGENTS.md` → `RUNBOOK.md` 走。

没有 `git` 也行：macOS/Linux 下 tarball（`curl -L .../archive/refs/heads/main.tar.gz | tar xz`），
Windows 直接在仓库页 Code → Download ZIP，解压后进目录跑 setup。

**为什么不需要用户做任何配置**：搜索支持匿名请求（实测可用，不强制 cookie），
ffmpeg 由脚本自动装到仓库内，所有产出写进仓库的 `out/`。唯一需要用户输入的
就是开工前那 4 个问题（词条范围、筛选标准、目标数量、输出规格）。

### 平台支持

| 平台 | 入口 | 说明 |
|---|---|---|
| macOS | `bash setup.sh` | ✅ CI 每次推送在 `macos-latest` 真机验证 |
| Linux | `bash setup.sh` | ✅ CI 在 `ubuntu-latest` 验证 |
| Windows 10/11 | `setup.ps1` | ✅ CI 在 `windows-latest` 真机验证 |

验证内容：干净机器（无 ffmpeg）→ setup 装好平台对应 ffmpeg → 解析成功 → **真实 ProRes 导出并通过合规检查** → 匿名搜索返回 20 条且字段完整 → 无密钥无本机路径。
另有「无 git 部署」job，验证下载 ZIP/tarball 解压后 `setup` 同样可用的路径。

徽章是绿的即表示三平台最新提交都通过了。

Windows 上三处特别处理：软链需要管理员权限 → 改用 `bin/ffmpeg.path` 记录真实路径；
没有 `python3` 命令 → `setup.ps1` 依次尝试 `python` / `py -3` / `python3`；
控制台默认非 UTF-8 → 脚本内统一把 stdout/stderr 改成 utf-8，避免中文报错。

## 先看这里：两种跑法，选一个

**画布上跑需要额外装一个工作流插件。** 没装的话，那份 JSON 放进去不会有任何组件读取它。

| 你的 DSH 里有工作流插件 | 用什么 | 怎么开始 |
|---|---|---|
| **有**（工作流中心能看到图） | `workflows/video-sourcing.json` | 装 JSON → 画布上点执行 |
| **没有**（只有 DSH 本体，默认情况） | **`RUNBOOK.md`** | 让 agent 读 `RUNBOOK.md`，按步骤做 |

不确定就选 `RUNBOOK.md`：它不依赖任何插件，把 6 个步骤、产出格式、判定条件和循环规则
全写在一份文件里，DSH 本体就能照着跑。两份内容等价。

## 仓库结构

```
AGENTS.md                       agent 拿到链接后的第一份指引
RUNBOOK.md                      无插件运行手册（不依赖任何插件，默认路径）
setup.py                        环境自举的全部逻辑（跨平台只有这一份）
setup.sh / setup.ps1            挑解释器去跑 setup.py 的薄启动器
workflows/video-sourcing.json   工作流图（需要 workflow-lite 类插件才能加载）
docs/workflow_migration_guide.md 迁移指南：怎么装、怎么配、常见问题
docs/出彩判据.md                出彩判据：同词条内怎么比出「精彩」，审核与判定都要按它走
tools/search.py                 B 站搜索召回（支持匿名，cookie 可选）
tools/make_review_page.py       人工审核页：把候选片段变成可播放、可点决定的网页
tools/batch/export_prores.py    ProRes 422 HQ 导出 + 合规检查
tools/batch/common.py           上面两个脚本共用的路径与工具配置
shotmatch/                      视频指纹匹配（PyAV + OpenCV + torch，可选）
requirements.txt                shotmatch 的 Python 依赖
```

## 工作流长什么样

```
召回 → 审核 → 判定 ─┬─ pass → 优化 → 导出 → 生成索引
  ↑                 │
  └───── fail ──────┘
```

| 步骤 | 做什么 | 产出 |
|---|---|---|
| 批量召回 | 按词条搜索，收集候选（建议每批 50–200） | `batch_N/results.json` |
| 人工审核 | 逐条核对并**产出可播放的审核页**，用户亲自看完点通过/不通过 | `batch_N/review.html`（交付物）、`review_cut/`、累积进 `qualified.json` |
| 判定进度 | 评估是否达标/是否边际递减 | `decision_N.md`，给出 pass / fail |
| 优化处理 | 重定位窗口、处理字幕水印、记录源信息 | `processed/manifest.json` |
| 导出验证 | 转码并按规格自检（黑场、音画同步、编码） | `videos/`、`export_report.md` |
| 生成索引 | 汇总成交付文档 | `INDEX.md`、`final.json`、`FINAL_report.md` |

执行时会问四个问题：词条范围、筛选标准、目标数量、输出规格。后三个都有默认值。

## 环境要求

- Python 3.10+（代码语法兼容到 3.9；CI 在 3.10 / 3.11 / 3.13 上验证）
- **搜索和导出这两个核心脚本是纯标准库，不需要装任何 pip 包**
- ffmpeg：`setup.sh` / `setup.ps1` 会自动装到仓库内（`.venv` + `bin/ffmpeg.path`），不动系统。
  已经有 ffmpeg 的话脚本会直接复用。也支持 `QT_FFMPEG` 手动指定。
- 只有 `shotmatch/` 需要 `pip install -r requirements.txt`（torch / opencv 体积较大，
  不做视频指纹匹配就别装）

## 配置

两个脚本的路径都能用环境变量覆盖，不写就是「相对仓库根目录」的默认值：

| 变量 | 作用 | 默认值 |
|---|---|---|
| `QT_ROOT` | 工作区根目录 | 脚本所在仓库根目录 |
| `QT_COOKIE` | B 站 cookie（Netscape 格式） | `$QT_ROOT/batch1/secrets/bili_cookies.txt` |
| `QT_BATCH` | 当前批次目录名 | `batch1` |
| `QT_FFMPEG` | ffmpeg 路径 | 依次找 `bin/ffmpeg.path` → `bin/ffmpeg(.exe)` → imageio-ffmpeg → PATH |
| `QT_PY` | 子进程用的 Python | `$QT_ROOT/.venv312/bin/python`，不存在则用当前解释器 |

### 准备 B 站 cookie（可选）

**跑基本流程不需要 cookie** —— `tools/search.py` 支持匿名请求，实测可用。
只有在量大撞风控、想要更高配额时才需要导一份登录态：

用 yt-dlp 从浏览器导出一次即可：

```bash
mkdir -p batch1/secrets
python -m yt_dlp --cookies-from-browser edge \
  --cookies batch1/secrets/bili_cookies.txt \
  --skip-download --no-warnings "https://www.bilibili.com/video/BV1GJ411x7h7"
chmod 600 batch1/secrets/bili_cookies.txt
```

`edge` 换成你实际登录 B 站的浏览器（`chrome` / `firefox` / `safari`）。

> ⚠️ cookie 等于账号登录态。`.gitignore` 已经把 `batch1/secrets/` 和 `*_cookies.txt`
> 排除掉了，**不要**去掉这两条，也不要手动 `git add -f` 这些文件。

## 用法

```bash
# 搜索召回：每行一条 JSONL
python tools/search.py --track A --query "交响乐 现场" --pages 2 --out batch1/recall/raw.jsonl

# 导出片段
python tools/batch/export_prores.py --src 原片.mp4 --start 2048 --dur 31 --out 输出.mov

# 只做合规检查
python tools/batch/export_prores.py --probe 输出.mov
```

## 装进 DSH（有工作流插件的情况）

**前置条件：你的 DSH 里已经装了能读 `~/.dsh/workflow-lite/` 的工作流插件。** 没有这个插件，
下面这步做完画布上什么都不会出现——那种情况请直接用 `RUNBOOK.md`，跳过本节。

```bash
mkdir -p ~/.dsh/workflow-lite/workflows
cp workflows/video-sourcing.json ~/.dsh/workflow-lite/workflows/
```

放进去就能在工作流中心看到 `video-sourcing`，**不用重启**。本仓库只含图，不含插件本身。

### ⚠️ 一定要在克隆下来的目录里启动 DSH

图里「工具目录」资源写的是相对路径 `tools/`、`shotmatch/`、`.tmp/`，它们相对的是
**DSH 的工作区**。在别的工作区里打开 DSH，跑到「批量召回」就会找不到 `tools/search.py`。

正确做法：先 `cd video-sourcing-workflow`，再从这个目录启动 DSH（或把 DSH 工作区设成它）。

这条对 `RUNBOOK.md` 同样成立——它里面写的也是相对路径。

## 需要知道的几个点

- **图里引用了 `batch6/`**：`生成索引` 一步的说明里写着「参考 batch6/INDEX.md 的结构」。
  那是原工作区的一份示例产出，本仓库没带。这只影响文风参考，不影响执行——同一处已经
  写明了 INDEX.md 和 FINAL_report.md 各自要包含哪些段落。
- **`shotmatch/` 目前没有命令行入口脚本**：原始工作区里有个 `shotmatch.sh` 启动器，依赖
  固定的 `.venv312` 目录，没放进这个仓库。它是可选的视频指纹匹配工具，不是工作流的必需环节。
- **审核是人工环节**：工作流会把候选清单和判定依据摆出来等确认，不是全自动跑完就出片。
  这是有意的——筛选标准里「奇观够不够」「主体是不是表演者」这类判断需要人拍板。

## 许可

内部流程工具，未附开源许可。复用前先问一下原作者。
