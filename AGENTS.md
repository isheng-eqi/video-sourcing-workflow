# 给 agent：拿到这个仓库后怎么做

用户把本仓库链接发给你，意思是：**用这套流程帮他找视频素材。**

按下面三步做，不要跳，也不要先读别的文件。

---

## 第 1 步：装环境

先判断是什么系统，**两条命令不一样**。

**macOS / Linux：**

```bash
git clone https://github.com/isheng-eqi/video-sourcing-workflow.git
cd video-sourcing-workflow
bash setup.sh
```

**Windows（PowerShell）：**

```powershell
git clone https://github.com/isheng-eqi/video-sourcing-workflow.git
cd video-sourcing-workflow
powershell -ExecutionPolicy Bypass -File setup.ps1
```

Windows 上必须带 `-ExecutionPolicy Bypass`，否则默认策略会拒绝运行脚本。

**没有 `git` 的话**，下 tarball 解开也一样：macOS/Linux 用 `curl -L <仓库>/archive/refs/heads/main.tar.gz | tar xz`，
Windows 在浏览器里打开仓库页 → Code → Download ZIP，解压后进目录跑 setup。

三个 setup 文件里逻辑只有一份：`setup.py`，`setup.sh` / `setup.ps1` 只是挑解释器去跑它。
它会自己把 Python、ffmpeg、目录都摆好（ffmpeg 只装在仓库内的 `.venv`，不动系统），
最后打印「全部就绪」。它是幂等的，失败就重跑。

**判据**：退出码 0。非 0 时把它的输出原样告诉用户，不要自己乱试。

> Windows 上注意：`bin/ffmpeg` 是个软链，Windows 建不了，所以 `setup.ps1` 会把真实路径写进
> `bin/ffmpeg.path`，脚本自己会读它。**不要**让用户去手动跑 `bin/ffmpeg`。
> Python 命令在 Windows 上通常是 `python` 或 `py -3`，不是 `python3`。

## 第 2 步：读 RUNBOOK.md，按它执行

`RUNBOOK.md` 是完整的执行手册，**不依赖任何 DSH 插件**。里面有：

- 开工前必须问用户的 4 个问题
- 6 个步骤各自做什么、产出什么、写到哪个路径
- 判定条件和 `VERDICT: pass / fail` 的写法
- 循环怎么回去、中断后怎么续跑

另外必读 [`docs/出彩判据.md`](docs/出彩判据.md)：三关只决定**能不能收**，
它决定同词条的一堆达标镜头里**先看哪一条**。审核和判定两步都要按它走，缺了它就会交一堆
「人齐、清楚、构图好」的及格镜头上去。

**不要自己重新设计流程。** 流程、产出路径、文件格式都在 RUNBOOK 里定死了，
偏离会导致下一轮接不上。

## 第 3 步：开工前先把 4 个问题问清楚

RUNBOOK 第一节就是这 4 个问题。**问完再动手**，尤其是筛选标准——它决定整个流程怎么判断
合格，猜错等于白跑。

用户没给具体目标数量时，先做一批试探性召回，把「大概能拿到多少」报给他，等他定了再进循环。

---

## 硬性要求

1. **工作区就是克隆下来的这个目录。** 手册里 `tools/`、`out/` 都是相对仓库根的。
2. **不要装工作流插件。** 本仓库的 `workflows/video-sourcing.json` 是给已经装了插件的人用的，
   你没有插件也能完整跑完，用 RUNBOOK 就够了。
3. **不要改 `tools/` 下的脚本。** 它们已经验证可用；真想改先把原因说给用户。
4. **不要替用户决定哪些片段算合格。** 审核环节把清单和理由摆出来，让他拍板。
5. **不要跳过审核直接出片。** 这条流程的价值就在那个判定环节。
6. **同词条内必须打擂台，不能把一堆都达标的镜头并列交上去。** 按 `docs/出彩判据.md`：
   每个词条只留一个首选，写清「同类做不到的那一点」和精彩秒点；落败者写清输在哪一秒。
   只有一个窗口的，标「同类仅此一条，无从比较」，不得称首选。
7. **审核环节必须产出网页给用户看，不能只给清单。** 用户看不懂 BV 号和时间点，他要看画面。用 `tools/make_review_page.py` 生成 `review.html` 并打开，然后停下来等他点「通过/不通过」——不要自己在对话里用表格问他要不要通过。

## 常见情况

| 情况 | 怎么办 |
|---|---|
| setup 说 pip 装 imageio-ffmpeg 失败 | 让用户手动装 ffmpeg：macOS `brew install ffmpeg`，Windows `winget install Gyan.FFmpeg`，然后重跑 setup |
| Windows 上 `setup.ps1` 被拦 | 确认用了 `powershell -ExecutionPolicy Bypass -File setup.ps1` |
| Windows 上 `python3` 找不到 | 用 `python` 或 `py -3`；setup.ps1 自己会找，后续命令照它选的用 |
| 联网自检没过（搜索返回 0 条） | 可能是风控或平台接口变动。先退避重试；仍不行就告诉用户，不要硬刷 |
| 搜索量大后被拒 | 让用户按 README 导出 cookie 放进 `batch1/secrets/bili_cookies.txt`，脚本会自动用 |
| 用户想要更多/更少 | 改的是他的目标数量和筛选标准，不是流程 |

## 干完交付什么

在 `out/` 下：`INDEX.md`（先看这个）、`final.json`、`FINAL_report.md`、`videos/`。
跟用户汇报时先给结论和文件路径，不要把过程日志倒给他。
