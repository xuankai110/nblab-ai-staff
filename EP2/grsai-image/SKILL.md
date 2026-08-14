---
name: grsai-image
description: |
  Generate images via grsai (grsaiapi.com) GPT-Image API. Use when the user asks to:
  (1) 生成图片 / 出图 / 画一张 / 做封面 / 做大字报 / 做海报
  (2) Use grsai / gpt-image-2 / nano-banana to render text or design
  (3) Batch-produce 小红书 / 抖音 cover images from text prompts
  ALSO use proactively when the user provides a stylized prompt + 文案 expecting a visual output.
  This skill handles the Windows-curl UTF-8 pitfall correctly (writes JSON to file, uses --data-binary).
---

# grsai 图像生成

调用 grsai 平台的图像生成接口出图，自动处理 SSE 流和中文 UTF-8 编码。

## API Key

存放在 `~/.claude/skills/grsai-image/.env`：
```
GRSAI_API_KEY=sk-xxxxxxxxxxxxxxxx
```

如果 `.env` 不存在，问用户要 key，写入后再调用。**不要把 key 硬编码到脚本里。**

## 调用方式

```bash
python ~/.claude/skills/grsai-image/scripts/generate.py \
  --prompt "完整的图像描述+文案" \
  --aspect 3:4 \
  --model gpt-image-2 \
  --variants 1
```

参数：
- `--prompt`（必填）整段提示词。中文直接传，脚本会写文件再 POST。
- `--aspect`（默认 `3:4`）取值：`1:1` / `3:4` / `4:3` / `9:16` / `16:9` / `2:3` / `3:2`
- `--model`（默认 `gpt-image-2`）可选 `gpt-image-2-vip`（更稳，贵一倍）/ `nano-banana-pro`（中文文字渲染更准）
- `--variants`（默认 1）出图数量
- `--ref`（可选，可重复）参考图。**支持 URL 或本地文件路径**。本地路径会自动上传到 litterbox.catbox.moe（匿名图床、1 小时有效）拿到临时 URL 再传给 grsai。图生图用。
- `--host`（默认 `https://grsaiapi.com`）国内直连可换 `https://grsai.dakka.com.cn`

脚本执行后实时打印 progress，结束时输出最终图片 URL。

## ⚠️ 参考图必须走 COS，不能走 litterbox（血泪教训）

`--ref` 图生图时，**参考图托管在哪里至关重要**：

- ❌ **litterbox（免费图床）经常被 OpenAI 的图片抓取器拦截/限流**。grsai 调 gpt-image 时它抓不到参考图，于是模型要么渲染一个 "This image is unavailable because it is of an unsupported file type" 占位符，要么**完全凭提示词文字瞎编产品**（产品 logo/按键/造型全错）。
- ✅ **腾讯云 COS 稳定可达**，gpt-image 能正确读到。配了 COS_* 后，`resolve_ref` 会自动把本地图重编码成干净 RGB JPEG（去掉微信导出 PNG 的奇怪色彩配置）+ 传到 COS `/refs/`，返回稳定 URL。

> 排查口诀：**只要"产品被瞎编、和参考图对不上"，先怀疑参考图没送达**——换 COS 托管，十有八九立刻就对。微信/手机导出的 PNG 还要重编码成 JPEG（色彩配置/位深可能让 gpt-image 解码器拒绝）。

## 批量处理（达人返图工作流）

`scripts/batch_talent.py` —— 遍历一批文件夹，每个文件夹挑首图当**场景参考图**，油烟机锁死、其余配色随机替换，出图存 COS。

```bash
# PALETTE_OFFSET 控制配色偏移（多轮出图时换不同值避免同质化）
PALETTE_OFFSET=0 python scripts/batch_talent.py "<父目录>" "文件夹A" "文件夹B" ...
```

- 串行处理，单进程内交替用两个 key
- 想并发：把文件夹列表拆成几组，开多个后台进程同时跑（实测 4-5 路并发稳定）
- 失败原因两类：① gpt-image 随机内容审核（换 PALETTE_OFFSET 重跑通常能过）② SSL/502 网络抖动（直接重试）
- 单参考图比双参考图好——双图会让模型注意力分散

## 接入新产品（跨产品复用，无需改脚本）

`batch_files.py` 支持两个环境变量外挂，换产品只写文本文件：
- `PROMPT_FILE` — prompt 模板路径，正文含 `{palette}` 占位符。第一句锁死产品（逐项列出不可改的元素：logo/屏幕/按键/造型/贴纸），后面让周边随 `{palette}` 替换。
- `PALETTES_FILE` — 每行一组配色/材质描述（周边元素怎么换）。

```bash
PROMPT_FILE=templates/净水器_prompt.txt PALETTES_FILE=templates/净水器_palettes.txt \
PALETTE_OFFSET=0 python scripts/batch_files.py "<图片文件夹>" [文件名...]
```

已归档模板（`templates/`）：
- `净水器_prompt.txt` / `净水器_palettes.txt` — 美的智能净水龙头（黑色机身+LED水质屏+Midea logo+触控按键，锁龙头换台面/水槽/墙/道具）

新产品照抄套路：看一张实拍图 → 写产品锁定清单 → 写 6 行周边配色 → 跑。油烟机→净水器已验证无缝切换。

## 关键陷阱（这就是建这个 skill 的原因）

**绝对不要用 `curl -d '{...中文...}'` 内联 JSON。** Windows / Git Bash 下 shell 会把中文 UTF-8 编码搞坏，服务器收到乱码后**静默返回一张通用兜底模板图**——不报错、不告警，表现为"出图和 prompt 八竿子打不到一起"。

脚本已经走 `--data-binary @file` 路径，直接用就行。

## 排错清单

出图与 prompt 完全无关时按顺序查：
1. 用了原始 curl 而不是这个脚本？→ 用脚本
2. host 写成 `api.grsai.com`？→ 改 `grsaiapi.com`
3. 尺寸字段写成 `size`？→ 改 `aspectRatio`（脚本已处理）
4. 模型名写成 `gpt-image` / `gpt-image-1`？→ 用 `gpt-image-2`
5. 文字渲染中文出错？→ 换 `nano-banana-pro` 或 `gpt-image-2-vip`

## 厨房产品场景图 prompt 模板（用户高频场景）

把油烟机产品图放进真实厨房场景时，**必须** 用下面这段 4 层结构描述，否则 AI 会把上半部分顶罩画得过宽裸露在墙上，或者反过来把整个机身都塞进吊柜只剩一条扁线：

```
油烟机产品分 4 层结构，必须严格区分、不可合并：
1. 顶部深空灰金属方盒顶罩 → 完全嵌入吊柜底部内，不可见
2. 黑色玻璃水平控制条（带 QR 码标签和几颗触控按键）→ 紧贴吊柜下沿，水平细长，可见
3. 黑色玻璃斜面主吸烟面板（向外向下倾斜约 30 度的大面板，整块光面）
   → 必须完整可见，是产品最大的辨识特征
   → 高度约占露出部分的 70%，有明显厚度和体积感
4. 底部黑色金属细边 → 可见

露出部分（控制条 + 大斜面 + 底边）总高度应该至少是
吊柜下沿到台面距离的 60%，不能画成贴在吊柜下方的一条扁线。

灶台关闭状态：没有明火、没有烟雾、没有正在做饭的锅。
```

> **为啥要这么写**：原产品参考图是白底产品 4 视图（顶罩 + 控制条 + 斜面 + 底边 4 层都完整），AI 不知道哪些该露哪些该藏。如果只笼统说"上半部分嵌入吊柜，露出黑色面板和触控条"，AI 会把"黑色面板"等同于"控制条"，把斜面也一起塞进吊柜，结果产品被压扁。

## 缓存机制（自动）

`--ref` 传本地文件时，脚本会按文件内容哈希缓存图床 URL，**50 分钟内同一张图只上传一次**，10 路并发也只触发 1 次 litterbox 上传。第二次起命中缓存直接复用 URL。

cache 文件：`~/.claude/skills/grsai-image/.upload_cache.json`
lock 文件：`~/.claude/skills/grsai-image/.upload_lock`（任务结束自动清理）

## 大字报风格 prompt 模板（用户高频场景）

```
小红书爆款大字报封面，3:4 竖版，纯文字无图，
手写毛笔粗黑体带飞白撕裂感，做旧背景带颗粒噪点，
高饱和糖果色边框，文字错落居中堆叠，
关键词用荧光高亮划线，数字与情绪词用撞色突出，
整体街头公告风、信息轰炸、煽动性强
文案：<在此填入完整文案>
```

把这段 + 用户文案整体丢给 `--prompt`，让模型自己判断字号层级。
