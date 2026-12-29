# Silence! Radio 元数据与歌词（LRC）工作流

> 状态（2026-12-29）：元数据（标签 / 改名 / 日期 / 封面）与歌词（中文口播 LRC，18 期有内容 + 4 期无口播仅头部）均已完成；英文歌曲歌词（D-opt）经评估放弃；简介按用户要求全部留空。
> 文档日期：2026-12-29

## 1. 目标与范围

- 素材：本目录 22 个 `.m4a`（`#036`–`#080` 偶数期，缺 `#044`），约 1.7 GB、约 21.3 小时，均为整期电台节目（口播 + 歌曲演唱）。
- 需求：
  1. 为每个音频**原地写入元数据**并**同步改名为统一格式**；
  2. 为每个音频生成**独立 `.lrc` 歌词文件**（sidecar，同名同目录）：**仅收录中文口播字幕**；歌曲内清晰英文唱词为可选增强（效果/成本不达标则放弃）；中文唱词与其他语言唱词不收录。
- 不做：不重编码音频、不改音频流；简介暂不写入（待提供后增量补写）。

## 2. 已确认的规格（2026-12-29 确认）

| 项目 | 规则 | 示例 |
|---|---|---|
| 标题 `©nam` | `【Silence! Radio】 #NNN`（期号三位补零，原节目名与特辑名不进标题） | `【Silence! Radio】 #036` |
| 文件名 | 与标题一致 | `【Silence! Radio】 #036.m4a` |
| LRC 文件名 | 与标题一致，同目录 sidecar | `【Silence! Radio】 #036.lrc` |
| 艺术家 `©ART` / 专辑艺术家 `aART` | `MagnivincentW` | |
| 专辑 `©alb` | 常规：`Silence! Radio`；特辑：`Silence! Radio 特辑` | |
| 特辑分组 `©grp` | 仅特辑填写特辑名 | `五一特辑`、`地平线6特辑`、`迈阿密热线特辑`、`圣诞特辑` |
| 期号 `trkn` | 阿拉伯数字 `(期号, 0)` | `(36, 0)` |
| 日期 `©day` | B 站该期视频的发布时间（北京时间，`YYYY-MM-DD`），`tools/fetch_dates.py` 抓取写入 `manifest.csv` 的 `date` 列；标题期号 + 时长双重核对一一对应 | 2026-02-20 ~ 2026-12-24 |
| 简介 `©cmt` | 暂留空；`description` 列 | |
| 封面 `covr` | `cover/` 中的 AVIF 经 ffmpeg 转成 JPEG（`-q:v 2`）后嵌入 `covr`（FORMAT_JPEG）。文件名含 `#NN` 的是该期特定封面（#064 地平线6特辑、#068 迈阿密特线特辑、#070、#080 圣诞特辑），其余 18 期用默认「充电封面」。AVIF 本身不能作为 m4a 封面（生态只认 JPEG/PNG） | 见 `cover/*.jpg` |
| 歌词 | 单独 `.lrc` 文件，**不内嵌**进 m4a | |
| 写入方式 | 元数据**原地改写** m4a；LRC 为独立文件 | |

特辑 4 期：`#046 五一特辑`、`#064 地平线6特辑`、`#068 迈阿密热线特辑`、`#080 圣诞特辑`。

LRC 头部：`[ti:【Silence! Radio】 #NNN]`、`[ar:MagnivincentW]`、`[al:专辑名]`、`[offset:0]`。

## 3. 工具链与选型

| 用途 | 选型 | 版本/位置 |
|---|---|---|
| 环境 | `uv` 管理的 Python 3.12 虚拟环境 | `.venv/`（已 gitignore） |
| 语音识别 | **faster-whisper**（CTranslate2，GPU CUDA） | 1.2.1，ctranslate2 4.9.5 |
| 模型 | `large-v3`（主用，3.09 GB）、`large-v3-turbo`（快 2–3 倍，备用） | `models/faster-whisper-large-v3/`、`models/faster-whisper-large-v3-turbo/`（gitignore） |
| 模型下载源 | `hf-mirror.com`（直连 huggingface.co 不通） | `tools/download_models.py` |
| GPU 运行库 | `nvidia-cublas-cu12` 12.9.2.10、`nvidia-cudnn-cu12` 9.29.0.40（pip wheel） | 脚本启动时自动加入 DLL 搜索路径 |
| 元数据读写 | **mutagen** | 1.48.1 |
| 繁→简 | opencc-python-reimplemented | 0.1.7 |
| ffmpeg | imageio-ffmpeg 0.8.2 自带 ffmpeg 9.0.2，复制到 `.venv/Scripts/ffmpeg.exe`（激活 venv 即可用，不污染系统 PATH） | |
| 解码/重采样 | faster-whisper 内置 PyAV（无需系统 ffmpeg）；**av 固定 16.1.0**（19.x 移除 `metadata_errors` 参数会报错，14.x 无 cp312 Windows wheel） | |

**为何不用 py-roller / lrcgen**：py-roller 是「给定歌词文本 → 对齐时间轴」的工具，无文稿的电台节目用不上，且中英混唱官方标注尚待验收、Windows 需 C++ 编译器；lrcgen 只是 openai-whisper 的薄封装（默认 medium、无 VAD/词级时间戳/防幻觉参数、清掉中文标点）。二者底层都是 Whisper，直接脚本化 faster-whisper 更快、更可控。

## 4. 目录结构（准备完成后）

```
Silence! Radio/
├── .gitignore               # 忽略 .venv/ models/ work/ __pycache__/
├── .venv/                   # Python 3.12 环境（ffmpeg.exe 在此 Scripts/）
├── models/                  # faster-whisper 模型（下载后存在）
├── work/                    # 转写中间产物：ep_NNN.srt / ep_NNN.json（gitignore）
├── manifest.csv             # 22 期元数据清单（自动生成；date/description/cover 手工维护）
├── WORKFLOW.md              # 本文档
├── tools/
│   ├── requirements.txt
│   ├── radio_common.py      # 公共：命名规则、中文数字解析、清单读写
│   ├── build_manifest.py    # ① 扫描音频 → 生成/更新 manifest.csv（不动音频）
│   ├── apply_metadata.py    # ② 备份 + 原地写标签 + 改名（默认 dry-run）
│   ├── fetch_dates.py       # ②a B 站投稿发布时间 → manifest.csv 的 date 列
│   ├── prepare_covers.py    # ②b cover/*.avif → JPEG 并把封面分配到 manifest.csv 的 cover 列
│   ├── transcribe_lrc.py    # ③a D2 原始转写 pass（--raw-only）→ work/ep_NNN.json
│   ├── classify_audio.py    # ③ D1 YAMNet 声学分段（口播/歌唱/音乐）→ work/ep_NNN.timeline.json
│   ├── detect_lang.py       # ③b D2b 逐行语言检测（zh/en…）→ work/ep_NNN.lid.json
│   ├── build_lrc.py         # ③c D3 过滤组装最终中文口播 LRC
│   ├── download_models.py   # 下载模型到 models/（whisper 两个 + yamnet）
│   └── check_env.py         # 环境/模型/资产状态检查（只读）
├── 【Silence! Radio】 #036.m4a   # 最终音频
└── 【Silence! Radio】 #036.lrc   # 最终歌词（中文口播字幕，sidecar，与音频同名）
```

备份目录：`..\_backup_SilenceRadio\`（仓库外，`#NNN__原文件名`）。

## 5. 完整流程

> 以下命令在 Git Bash 中、仓库根目录执行；PowerShell 把 `.venv/Scripts/python.exe` 换成 `.venv\Scripts\python.exe`。

### 阶段 A：环境准备（已完成，可复现）
```bash
uv venv .venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -r tools/requirements.txt
cp .venv/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-*.exe .venv/Scripts/ffmpeg.exe
.venv/Scripts/python.exe tools/download_models.py     # 走 hf-mirror，约 4.7 GB
.venv/Scripts/python.exe tools/check_env.py           # 自检
```

### 阶段 B：清单（已完成预览，可随时重建）
```bash
.venv/Scripts/python.exe tools/build_manifest.py
```
- 自动识别旧命名（中文期号 / `#NNN - audio.m4a`）与新命名，生成 `manifest.csv`（utf-8-sig，可用 Excel 直接编辑）。
- 你只需在 `manifest.csv` 中手工维护 `date` / `description` / `cover` 三列；重建清单时这三列按**期号**保留。
- 新下载一期放进目录后重跑该命令即可追加。

### 阶段 C：写标签 + 改名（先预览，再执行）
```bash
.venv/Scripts/python.exe tools/apply_metadata.py                  # 全量 dry-run 预览
.venv/Scripts/python.exe tools/apply_metadata.py --apply --only 36  # 拿 1 期试跑
.venv/Scripts/python.exe tools/apply_metadata.py --apply --verify   # 全部执行
```
每期顺序：**备份原文件 → mutagen 原地写标签 → 改名为 `【Silence! Radio】 #NNN.m4a` → 重读验证**。幂等，可反复运行；已存在的备份不覆盖。
- 后续补日期/简介/封面：填好 `manifest.csv` 对应列 → 再跑 `--apply`（已改名文件会被重新定位并更新标签）。
- 回滚：`git checkout -- <文件>` / `git lfs pull` 恢复原文件；或从备份目录取回。

### 阶段 D：歌词流水线（新口径：仅中文口播；D1 → D2 → D2b → D3 四步，每步可断点续跑）
```bash
.venv/Scripts/python.exe tools/classify_audio.py --only 36        # D1 声学分段（CPU，~10s/期）
.venv/Scripts/python.exe tools/classify_audio.py                  # 全部 22 期
.venv/Scripts/python.exe tools/transcribe_lrc.py --raw-only --only 36   # D2 原始转写（GPU）
.venv/Scripts/python.exe tools/transcribe_lrc.py --raw-only             # 其余（已有 json 跳过）
.venv/Scripts/python.exe tools/detect_lang.py --only 36           # D2b 逐行语言检测（GPU，~15-30s/期）
.venv/Scripts/python.exe tools/detect_lang.py                     # 全部
.venv/Scripts/python.exe tools/build_lrc.py --only 36 --show-dropped 20  # D3 过滤组装（秒级，可反复调参）
.venv/Scripts/python.exe tools/build_lrc.py --force               # 全部重做
```
- 产出：`【Silence! Radio】 #NNN.lrc`（根目录，最终交付）、`work/ep_NNN.srt`（过滤后校对用）；`work/` 中保留 `ep_NNN.json`（D2 原始）、`ep_NNN.timeline.json`（D1）、`ep_NNN.lid.json`（D2b）、`ep_NNN.raw.lrc/.raw.srt`（D2 未过滤版）。
- D3 只读 `work/`，调过滤规则后重跑秒级完成，无需重跑 GPU 步骤。
- 无中文口播的期（纯音乐/混音集）最终只输出 4 行头部（`[ti][ar][al][offset]`）。

### 阶段 E：验收
```bash
.venv/Scripts/python.exe tools/check_env.py           # 统计 已改名/已打标签/已有 lrc 数量
.venv/Scripts/python.exe tools/apply_metadata.py --verify   # 或 Mp3tag 打开抽查
```
- 抽查 LRC：行数/每小时、首行时间、结尾是否完整、有无大段空白或重复行；用 Subtitle Edit 打开 `work/ep_NNN.srt` 看波形校对；播放器（foobar2000 / MusicBee / PotPlayer）加载同名 `.lrc` 预览。

### 阶段 F：提交（待用户确认后）
```bash
git add WORKFLOW.md .gitignore manifest.csv tools/ "【Silence! Radio】"*.lrc
git add -A              # 22 个 m4a 改名+改标签 → LFS 新增约 1.7 GB 对象
git commit -m "metadata + lrc ..."
```
- `.lrc`/清单/脚本为纯文本走普通 git；`.m4a` 走 LFS（`*.m4a filter=lfs` 已配置）。
- 建议：标签写好后**一次性提交**，避免反复提交造成 LFS 多次膨胀。

## 6. 歌词流水线规则（D1 → D2 → D2b → D3；口径：仅中文口播）

**口径（2026-12-29 确认）**：LRC 仅收录**中文口播字幕**；歌曲唱词（中/英）与纯音乐不收录；歌曲内清晰英文歌词为可选增强，评估后放弃（见 §7）。

### D1 声学分段（`classify_audio.py`，YAMNet ONNX，CPU，约 10 s/期）
- 模型：`models/yamnet/`（jafet21/yamnetonnx，16 MB ONNX + class map），输入 16 kHz 原始波形，**整期一次性推理**（帧中心 `(i+1)*0.48 s`；不分块避免 0.48 s 步长不对齐导致的累积漂移）。
- 每帧取 521 类概率的三组最大值：`speech`（Speech/Male/Female speech/Conversation/Narration/Shout/Whispering…）、`singing`（Singing/Vocal music/Choir/Rapping/Humming…）、`music`（Music/* music/Song…）。
- 帧标签：`speech`（speech≥0.30 且 ≥singing）/ `singing`（singing≥0.10 且 >speech）/ `music`（music≥0.2）/ `other`；5 帧（2.4 s）多数平滑后合并为段（<1.5 s 并入邻段）。
- 产出 `work/ep_NNN.timeline.json`：逐帧三分 + 分段。**注意**：本栏目主持常垫乐口播，YAMNet speech 分数在垫乐口播里只有 0.0–0.2，不能当硬阈值用；分段主要用于统计、QA 与后续参考。

### D2 原始转写（`transcribe_lrc.py --raw-only`，faster-whisper large-v3，GPU）
1. **模型/解码**：float16 GPU，Silero VAD 过滤（`min_silence_duration_ms=500`，实测把大部分演唱段挡掉），`word_timestamps=True`，`beam_size=5`，`condition_on_previous_text=False`（防重复循环），`initial_prompt` 引导简体，`no_speech_threshold=0.6 / log_prob_threshold=-1.0 / compression_ratio_threshold=2.4`。
2. **过滤**：`no_speech_prob>0.65 且 avg_logprob<-0.9` 的段丢弃；常见 Whisper 幻觉模板（"请不吝点赞/订阅转发/字幕由…提供/Amara.org/谢谢观看"等）丢弃；纯标点行丢弃；背靠背完全相同的段/连续重复行去重。
3. **断行**：以 Whisper 段为自然短语单元，段内基于词级时间戳——句末标点（。！？；）必断；逗号/顿号/冒号类且行已 ≥14 字断；词间停顿 ≥0.8 s 断；单行超过 24 字（且已 ≥4 字）断。随后**跨段碎片合并**：间隔 ≤0.3 s、合并后 ≤24 字，且满足「上一行 ≤4 字碎片 / 下一行是 ASCII 续词（如 `'s go`）/ 上一行以逗号类标点结尾」之一时并回一行。
4. **文本**：OpenCC `t2s` 繁转简；去 CJK 之间多余空格；英文词间保留空格；中文后的半角 `, ? ! ; :` 转全角。
5. 产出 `work/ep_NNN.json`（行 + 段/词级原始时间戳）+ `ep_NNN.raw.lrc/.raw.srt`（未过滤调试版）。
6. **已知局限**：`--language zh` 会把非中文人声（英文歌词/念白）翻译成中文（如 #076），并偶发 initial_prompt 泄漏（如 #070/#074）——交给 D2b/D3 剔除。

### D2b 逐行语言检测（`detect_lang.py`，Whisper 编码器，GPU，约 15–30 s/期）
- 相邻候选行（间隔 ≤2 s 且簇跨度 ≤26 s）聚成一簇，共用 1 个 30 s 窗口（从簇首行前 5 s 起）提取 mel 特征并批处理（batch 8/16）编码，`detect_language` 得到语言与概率；整簇行继承该语言标签。
- 产出 `work/ep_NNN.lid.json`。作用：识别英文歌曲/念白（如 #050 1515–1558s 的英文唱词、#076 整段英文念白、#068/#070/#074 纯音乐集），供 D3 只保留 zh 行。

### D3 过滤组装（`build_lrc.py`，纯 CPU 秒级）
逐候选行检查，满足任一即剔除（带原因统计）：
1. `long`：行时长 > 25 s（畸形/塌缩行）；
2. `prompt`：与 initial_prompt 的 bigram 重合 ≥0.5，或短行是 prompt 子串，或含特征短语（以下是/普通话录音/与嘉宾聊天/中英文歌曲演唱/中间穿插）。比较前先从 prompt 剔除节目名 `Silence! Radio`、`MagnivincentW`、`电台节目`（避免误伤提到节目名的真实口播）；
3. `boiler`：套话/幻觉模板（中文字幕/字幕由…提供/Amara.org/谢谢观看/Thanks for watching/Outro Music/订阅转发…）；
4. `lang:xx`：语言非 zh（如 en 的英文唱词、口头禅 "Let's go"、英文念白）；
5. `singing`：mean singing ≥0.30 且 mean speech <0.30。
- **不对 YAMNet speech 分数设硬阈值**（垫乐口播会被误杀）。
- 产出 `【Silence! Radio】 #NNN.lrc`（UTF-8，`[mm:ss.xx]`，分钟位可 ≥60；头部 `[ti][ar][al][offset:0]` 取自清单）+ `work/ep_NNN.srt`。
- 无中文口播的期（已核实 #068/#070/#074/#076 为纯音乐/混音/英文人声集，Silero VAD 几乎测不到语音）：输出仅含 4 行头部的空 LRC。

## 7. 歌曲内英文歌词（D-opt，可选增强）：评估后放弃

- 按约定做了时间盒评估：Silero VAD 只放行少量英文人声片段（如 #050 的英文唱词 "When I close my eyes at night…"、#076 的英文念白），这些确实可被语言检测标出；但要系统覆盖歌曲内清晰英文唱词，需要对整期音乐段**另跑关闭 VAD 的 `language=en` 全量转写**（约 21 小时音频、GPU 约 1 小时+）并设计严格质量门，且 VAD 是否放行因歌而异 → 覆盖不稳定、人工调参成本高，属于「工作量显著增大且效果不确定」。
- 结论：按用户口径**放弃 D-opt**，最终 LRC 不包含歌曲唱词。

## 8. 增量维护

- **新一期**：音频放入根目录（任意旧/新命名）→ `build_manifest.py` → `apply_metadata.py --apply` → `classify_audio.py` → `transcribe_lrc.py --raw-only` → `detect_lang.py` → `build_lrc.py`（各步均自动跳过已完成期号）。
- **补字段**：编辑 `manifest.csv` 的 `date`/`cover`（`description` 目前留空）→ `apply_metadata.py --apply`。
- **重做歌词**：删对应 `.lrc` 或 `build_lrc.py --force`（仅重做过滤）；若改了转写参数则 `transcribe_lrc.py --raw-only --force` 后依次重跑 D2b/D3。

## 9. 风险、回滚与体积

| 风险 | 应对 |
|---|---|
| 原地改写损坏文件 | 写前备份到 `..\_backup_SilenceRadio\`；原文件已在 git/LFS 历史中可恢复；mutagen 只改容器索引不重编码 |
| LFS 体积翻倍（+1.7 GB） | 标签一次写好只提交一次；`.venv/models/work` 已 gitignore |
| 非中文人声/英文歌词混入 | D2b 语言检测（保留 zh 簇）+ D3 prompt 泄漏/套话过滤；实测剔除了 #050 英文唱词、#076 英文念白与幻觉段；纯音乐/混音集只输出头部 LRC |
| 垫乐口播被误删 | D3 不设 speech 分数硬阈值，仅用语言+套话+歌唱/畸形规则；QA 确认 6 条提节目名的真实口播未被误删 |
| 显存不足（8 GB） | 默认 float16 可跑 large-v3；必要时 `--compute-type int8_float16` 或 `--model large-v3-turbo` |
| 模型下载慢/中断 | 重跑 `download_models.py` 续传；已存在 model.bin 自动跳过 |

## 10. 当前准备状态（2026-12-29 更新：前期准备全部完成）

- [x] ffmpeg 9.0.2（`.venv/Scripts/ffmpeg.exe`）、Python 3.12 venv、全部依赖（含 PyAV 固定 16.1.0）
- [x] 模型下载完成：`models/faster-whisper-large-v3`（3.09 GB）、`models/faster-whisper-large-v3-turbo`（1.62 GB，共约 4.4 GB）
- [x] GPU 自检通过（CUDA 设备 1）；#036 整期端到端冒烟（输出在仓库外临时目录，已清理）：
  49.4 分钟音频 → 175 行 LRC/SRT/JSON，转写内容与时间轴正常。
  实测速度 8.3x–64x 实时不等（取决于电源/性能模式；插电高性能模式更快）——全部 21.3 小时预计 20 分钟–2.5 小时。
- [x] `tools/` 五个脚本 + 公共模块 + requirements + .gitignore
- [x] `manifest.csv` 预览（22 期解析正确：4 特辑、缺 #044）
- [x] 标签写入/更新/封面/清空可选字段在 #078 临时副本上验证通过，ffmpeg 可正常读取
- [x] 本文档
- [x] **阶段 C**（2026-12-29）：22 期改名 + 基础标签已执行并提交（`92f9898`），备份在 `..\_backup_SilenceRadio\`
- [x] **日期与封面补充**（2026-12-29）：`fetch_dates.py` 抓取 B 站 22 期发布时间写入 `date`；`prepare_covers.py` 将 5 张 AVIF 转 JPEG 并按 `#NN` 规则分配（4 期特定 + 18 期默认）；`apply_metadata.py --apply` 已写入 `©day` + `covr`，22/22 校验通过
- [x] **阶段 D 歌词流水线**（2026-12-29）：D1 声学分段 22 期 + D2 原始转写 22 期 + D2b 逐行语言检测 22 期 + D3 过滤组装 22 期 全部完成。
  结果：18 期含中文口播（111–438 行，共 3860 行）；#068/#070/#074/#076 经核实为纯音乐/混音/英文人声集，无中文口播，LRC 仅含 4 行头部。
  QA：全部 LRC 头部/时间格式正确、时间单调递增、最长行 ≤25 字；无 initial_prompt 泄漏或套话残留；提到节目名的真实口播未被误删；#050 的英文唱词段整段剔除。
- [x] **D-opt 英文歌曲歌词**：经评估（需整段无 VAD 英文重跑 + 调参，工作量显著增大且覆盖不稳定）按口径放弃，见 §7
- [x] **简介**：用户确认全部留空，不写入 `©cmt`
- [x] **git**：每个阶段完成后提交并推送（见提交历史）
