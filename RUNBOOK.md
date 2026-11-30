# 视频素材采集 · 无插件运行手册

**这份手册不需要任何工作流插件。** 目标环境只装了 DSH 本体也能跑。

两种跑法的区别：

| 你的环境 | 用哪个 |
|---|---|
| 装了 workflow-lite 类插件，能在工作流中心看到图 | `workflows/video-sourcing.json`，画布上一键跑 |
| **没有** 工作流插件 | **本文件**，让 agent 按下面的步骤做 |

如果目标环境没有工作流插件，那份 JSON 放进去也不会有任何组件读取它，别浪费时间。

---

## 开工前：把环境摆对

**只做一件事**：在仓库目录里跑一次环境自举。

macOS / Linux：

```bash
bash setup.sh
```

Windows（PowerShell）：

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

三个 setup 文件里逻辑只有一份 `setup.py`，`setup.sh` / `setup.ps1` 只是挑解释器去跑它。
它会检查 Python、把 ffmpeg 装到仓库内、建好 `.tmp/` `out/` 目录，并做一次联网自检。
看到「全部就绪」就可以往下走了。失败就按它打印的提示处理，然后重跑。

> Windows 补充：命令里的 `python3` 一律换成 `python` 或 `py -3`。
> ffmpeg 的真实路径记在 `bin/ffmpeg.path`，脚本自己会读，不用手动调 `bin/ffmpeg`。

两条注意：

1. **在这个仓库目录里启动 DSH。** 下面的步骤用的是相对路径 `tools/`、`out/`，
   它们相对的是 **DSH 的工作区**。在别的工作区打开会找不到脚本。
2. **不需要配 cookie。** 搜索支持匿名请求，`setup.sh` 的联网自检已经验证过。
   只有量大撞风控、想要更高配额时，才按 README 导一份到 `batch1/secrets/bili_cookies.txt`
   （脚本发现有 cookie 会自动用）。

## 开工前：先问用户这四个问题

不要跳过。把这四问原样拿去问，答案就是本次执行的全部配置。

| # | 问题 | 默认值 |
|---|---|---|
| 1 | 本次要找哪些词条的视频？（必填，可多行） | 无 |
| 2 | 评判合格片段的标准是什么？ | R2-11 级：视觉奇观 + 现代制作（2015 前后，2010 年 CG 动画按例放行）+ 主体是表演者且居中 + 不需背景知识。主体可放宽到精灵/魔法物件/群像，但奇观与年代两条不放 |
| 3 | 期望找到多少个合格片段？ | 先搜索评估实际可得数量，列出候选让我确认 |
| 4 | 视频输出的技术规格？ | ProRes 422 HQ, 3840×2160, 23.98fps, yuv422p10le, pcm_s24le 48kHz 24-bit |

问题 3 没给具体数字时：先做一批试探性召回，把「大概能拿到多少、覆盖哪几个」报给用户，
等他定了再进循环。不要自己替他定目标。

---

## 目录约定

所有产出写进 `out/`（自己建）。结构固定，不要另起名字：

```
out/
├── state.json                  当前进度 + 每批次一行记录（跨轮次维护）
├── qualified.json              累积的合格片段清单（跨轮次维护）
├── batch_<N>/results.json      第 N 批召回结果
├── batch_<N>/review.md         第 N 批审核报告
├── decision_<R>.md             第 R 轮判定记录
├── processed/manifest.json     优化后的片段清单
├── processed/optimization_log.md
├── videos/                     导出的视频
├── export_report.md
├── INDEX.md
├── final.json
└── FINAL_report.md
```

**`state.json` 和 `qualified.json` 是跨轮次累积的，其余每次覆盖。** 循环里最容易被漏掉的就是
这两个——少了它们，第二轮会不知道第一轮找到了什么，然后重复劳动。

`state.json` 的格式固定，现状区每次就地改写、记录表每批只加一行：

```json
{
  "progress": {
    "batches": 3, "recalled_total": 420, "reviewed_total": 180,
    "qualified_total": 7, "stage": "recall"
  },
  "batches": [
    {"n": 1, "recalled": 150, "reviewed": 60, "new_qualified": 3, "qualified_total": 3, "note": "迪士尼撑起大部分"}
  ]
}
```

---

## 执行流程

```
召回 → 审核 → 判定 ─┬─ pass → 优化 → 导出 → 索引
  ↑                 │
  └───── fail ──────┘
```

判定为 `fail` 就把 `batch_N` 的 N 加一，回到「批量召回」。没有轮次上限，靠判定收口。

---

### 步骤 1 · 批量召回

**做**：按词条范围构造搜索关键词，用 `tools/search.py` 召回，整理进本批次结果。

```bash
python tools/search.py --track A --query "关键词" --pages 2 --out out/batch_1/raw.jsonl
```

- 第一批建议 50–200 个候选，先探平台上有多少货
- 每条记录：BV 号、标题、时长、分辨率、建议查看的时间点、初步评估
- **只过滤明显不符的**（预告片、混剪、低分辨率、明显不是完整段落）。深度判断留给下一步
- 别在这一步反复换关键词硬凑数量，那不叫召回，叫重试

**产出**：`out/batch_<N>/results.json`

```json
[
  {"bv_id": "BV1xx", "title": "…", "duration": 218, "resolution": "2160p",
   "preview_times": [56, 128], "initial_note": "正片段落，画面干净"}
]
```

**顺手更新** `out/state.json` 的批次数和召回总数。

---

### 步骤 2 · 人工审核（产出审核页，用户亲自看）

**这一步的交付物是一张网页，不是一份清单。** 用户看不懂 BV 号、时间点、评级表格——
他要看画面才能判断「这段到底行不行」。只交 `review.md` 等于这一步没做。

**最重要的一条**：所有要用户拍板的事（口径问题、二选一的窗口、边缘候选）都放进审核页，
问题写成一句大白话，旁边直接放对应视频。**不要在对话里用列表、表格、选择题去问他。**

**做**：

1. 逐条对照第 2 问的标准核对候选，给精确时间窗（误差 ≤ 1 秒）和建议评级（S/A/B/C）。
   边缘情况单独标出，并给备选窗口。
2. 给拟合格、边缘、备选窗口各切一段预览片段到 `out/batch_<N>/review_cut/`：
   - 从已下载的预览源切，H.264、短边 ≤ 720、带音频、`-movflags +faststart`
   - **文件名必须是 `{BV号}_{起始秒取整}.mp4`**（例 `BV14h411e7vu_22.mp4`），
     审核页靠这个规则把视频和候选对上
   - 下载的临时文件放 `.tmp/review_batch<N>/`
3. 写 `out/batch_<N>/review_cands.json`：

```json
{
  "entry": "特效：速度类-速度变快",
  "standard_note": "R2-11 四条同时成立：视觉奇观 / 现代制作 / 主体居中 / 不需背景知识",
  "questions": ["2014 年算不算「2015 前后」？"],
  "candidates": [
    {"clip_id": "speed-up-001", "bv_id": "BV14h411e7vu", "title": "…",
     "start": 22.60, "end": 56.03, "rating": "S", "why": "一句话人话理由",
     "checks": [{"k": "视觉奇观", "v": "✓", "why": "冻结爆炸+暖橙火光"},
                {"k": "主体居中", "v": "△", "why": "开头 11s 居中，后段群像"}],
     "risks": ["29.4fps 为 24p 重复帧"],
     "alt": [{"start": 22, "end": 52, "label": "备选：收窄到强奇观段"}]}
  ],
  "rejected": [{"bv_id": "BV1ah411Q7xR", "title": "…", "reason": "全程右上水印"}]
}
```

4. 生成审核页并打开：

```bash
python tools/make_review_page.py \
  --cands out/batch_<N>/review_cands.json \
  --clips out/batch_<N>/review_cut \
  --out   out/batch_<N>/review.html \
  --title "batch_<N> 审核 · <词条>" --open
```

5. **打开后停下来等用户。** 把审核页的绝对路径给他，告诉他：
   逐条播放 → 点「通过 / 不通过 / 待定」→ 可以调评级、写备注 → 点「复制审核结果」。

**用户审完、把结果交回来之后**才继续：

- `decision=pass` → 追加进 `out/qualified.json`，**评级和窗口以用户的为准**
- `decision=reject` → 写进 `out/batch_<N>/dropped.json`
- 没表态的按待定处理，不写进 `qualified.json`，在回复里点出来
- `review.md` 改成终稿（开头写明用户的决定），更新 `out/state.json`

`qualified.json` 每项：

```json
[
  {"clip_id": "speed-up-001", "entry": "特效：速度类-速度变快", "bv_id": "BV14h411e7vu",
   "title": "…", "time_window": {"start": 22.60, "end": 56.03, "duration": 33.43},
   "rating": "S", "review_note": "…", "batch_num": 1}
]
```

**产出**：`review.html`（交付物）、`review_cut/`、`review_cands.json`、
`review.md`（存档用，不给用户看）。

---

### 步骤 3 · 判定进度

**做**：读 `qualified.json` 和 `state.json`，判断继续还是收口。

满足任一条即 **pass**：

- 已达到第 3 问给出的目标数量
- 词条范围已全覆盖，且每个至少 1 个合格片段
- 最近 3 批新增合格数 < 2，且总数 ≥ 目标的 70%（说明到瓶颈了）

还要看一眼：命中率是不是在往下掉、候选是不是开始大量重复（池子见底）。

**产出**：`out/decision_<R>.md`（判定结果 / 当前进度 / 逐条核对理由 / 下一步建议）。

**回复的最后一行必须写** `VERDICT: pass` 或 `VERDICT: fail`，两个词之一，不要别的写法。

- `pass` → 进步骤 4
- `fail` → 按建议调整搜索策略（换关键词、换译名、换排序、扩大范围），回步骤 1，
  批号加一。**已合格的片段在 `qualified.json` 里，别重复处理。**

---

### 步骤 4 · 优化处理

**做**：对 `qualified.json` 里每个片段做两件事。

**重定位时间窗**：按音频乐句、节拍、镜头切换找起止点。

- 起于完整镜头开头，不在镜头中间切入
- 止于同色镜头的剪切点，避免多出下一场几帧
- 时长控制在 28–32 秒（除非用户另行指定）

**处理字幕水印**：查是否有内嵌字幕或水印，优先找同版本无字幕源；去不掉就如实标注原因，
不要假装干净。

**产出**：`out/processed/manifest.json` + `out/processed/optimization_log.md`
（每条记「原窗口 → 新窗口 + 调整理由 + 字幕处理结果」）。

---

### 步骤 5 · 导出验证

**做**：按第 4 问的规格导出，再逐条自检。

```bash
python tools/batch/export_prores.py --src <原片> --start <秒> --dur <秒> --out out/videos/<名>.mov
python tools/batch/export_prores.py --probe out/videos/<名>.mov      # 只做合规检查
```

自检项：

- 首尾无黑场，中段也不该有黑闪
- 音画长度差 ≤ 0.07s
- 编码 / 位深 / 音频格式符合第 4 问
- 抽查关键帧，确认内容对

有 FAIL 就修，别把 FAIL 写进报告当成果交付。

**产出**：`out/videos/*.mov` + `out/export_report.md`（统计 / 文件清单表 / 问题汇总）。

---

### 步骤 6 · 生成索引

**做**：汇总成三份交付文档。

- `out/INDEX.md`：一句话结论、交付件清单、文档地图、判定口径、投入产出统计。≤ 60 行
- `out/final.json`：每个片段的完整元数据（含文件路径）
- `out/FINAL_report.md`：执行口径、达标清单、已交付、准达标、投入产出、下一步。≤ 150 行

INDEX.md 是给别人看的第一份文件，结论要写在最前面，别让人往下翻才看到结果。

---

## 中断后怎么继续

读 `out/state.json` 的 `progress`：

- `stage` 是 `recall` → 当前轮还没判定，看 `batches` 最后一条的批号，接着跑那一批
- `stage` 是 `optimize` 之后 → 判定已 pass，从 optimization 或更后面接着做

**不要**按步骤顺序找「第一个没做完的」——循环里每一步都跑过，那样会误判成已完成。

---

## 几条不能破的规矩

1. 不改源片，不改已经写好的产出文件
2. 每批次结果放在自己的 `batch_<N>/` 下，不要混写
3. **判定 pass/fail、确认合格片段这类决定，先摆依据再让用户拍板**，不要自己替他定
4. 标准定了就一路用到底，中途不放宽也不收紧
5. 用现成脚本前先看它怎么用（`--help`），不要重新写一个
