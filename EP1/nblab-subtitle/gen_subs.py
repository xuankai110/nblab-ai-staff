# -*- coding: utf-8 -*-
"""
从配音 + 原始台词生成字幕轨

⚠️ 关键设计：**文字用原稿，时间用 ASR**，两者对齐。

第一版直接拿 ASR 的转录文本当字幕，结果崩了：
  · TTS 合成的语音太干净，ASR 几乎不输出标点，而分行逻辑靠标点切句
    → 6 行、最长一行 102 字 / 22 秒，完全没法看
  · 还得维护一张"ASR 错听 → 正确写法"的修正表，永远修不完
    （同样的火/活、翻两次测/车、也会惨/踩……）

现在改成：ASR 只负责给时间，文字从原稿取。原稿标点齐全，分行自然就对；
用词也不会错。对齐用 difflib 在字符序列上做，ASR 认错几个字不影响整体对齐。

用法：
    python gen_subs_v2.py 配音.wav 台词.txt > subs_ep1.ts
"""
import sys, io, re, difflib
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

WAV, SCRIPT = sys.argv[1], sys.argv[2]

HI = [
    ("三个小时", "red"), ("二十分钟", "green"), ("一分钱不花", "green"),
    ("自媒体剪辑专家", "gold"), ("翻两次车", "red"), ("抄走", "gold"),
    ("有没有抽风", "red"), ("狗哥", "gold"), ("两个坑", "red"),
]

PUNCT = "，。！？、：；…—""''《》（）"
HARD = "。！？"
SOFT = "，、；："      # 可以在这里断行
MAX_CHARS = 24        # 人物变大了，一行别超过这个数，否则压不下
MAX_DUR = 4.5         # 一行最多停留这么久


def asr_chars(path):
    """返回 [(字, 起, 止)]，必须关静音过滤，否则小声的部分会缺时间"""
    from faster_whisper import WhisperModel
    m = WhisperModel("large-v3", device="cuda", compute_type="float16")
    segs, _ = m.transcribe(path, language="zh", beam_size=5, vad_filter=False,
                           condition_on_previous_text=False, word_timestamps=True)
    out = []
    for sg in segs:
        for w in (sg.words or []):
            t = re.sub(r"[\s%s]" % re.escape(PUNCT + ",.!?"), "", w.word)
            if not t:
                continue
            step = (w.end - w.start) / len(t)
            for i, c in enumerate(t):
                out.append((c, w.start + i * step, w.start + (i + 1) * step))
    return out


ac = asr_chars(WAV)
asr_s = "".join(c for c, _, _ in ac)

script = "".join(ln.strip() for ln in open(SCRIPT, encoding="utf-8") if ln.strip())
# 原稿里"可发音的字"序列（去标点），用来跟 ASR 对齐
sp_idx = [i for i, c in enumerate(script) if c not in PUNCT]
sp_s = "".join(script[i] for i in sp_idx)

print("// ASR %d 字, 原稿 %d 字" % (len(asr_s), len(sp_s)), file=sys.stderr)

# ── 对齐：原稿第 k 个可发音字 → ASR 的时间
t_start = [None] * len(sp_s)
t_end = [None] * len(sp_s)
for blk in difflib.SequenceMatcher(None, sp_s, asr_s, autojunk=False).get_matching_blocks():
    for k in range(blk.size):
        t_start[blk.a + k] = ac[blk.b + k][1]
        t_end[blk.a + k] = ac[blk.b + k][2]
matched = sum(1 for x in t_start if x is not None)
print("// 对齐成功 %d/%d (%.0f%%)" % (matched, len(sp_s), matched / max(len(sp_s), 1) * 100),
      file=sys.stderr)

# 没对上的字：用前后已知时间线性插值补
last = 0.0
for i in range(len(sp_s)):
    if t_start[i] is None:
        nxt = next((t_start[j] for j in range(i + 1, len(sp_s)) if t_start[j] is not None), None)
        t_start[i] = last if nxt is None else (last + nxt) / 2
        t_end[i] = t_start[i]
    last = t_end[i]

# ── 按原稿标点 + 长度 + 时长 分行
#    超长时**回头找最近的标点**再断，绝不在词中间切。
#    （第一版按字数硬切，切出「…的流程：语 / 音怎么…」「有没 / 有抽风」这种。）
lines, cur = [], []          # cur: [(script下标, 可发音序号)]
k = 0
for i, ch in enumerate(script):
    cur.append((i, k if ch not in PUNCT else None))
    if ch not in PUNCT:
        k += 1
    ks = [x for _, x in cur if x is not None]
    if not ks:
        continue
    dur = t_end[ks[-1]] - t_start[ks[0]]
    n = len(ks)
    if ch in HARD:
        lines.append(cur); cur = []
    elif n >= MAX_CHARS or dur >= MAX_DUR:
        # 回头找最后一个软标点（要留够半行，否则断得太碎）
        brk = -1
        for p in range(len(cur) - 1, 2, -1):
            if script[cur[p][0]] in SOFT and len([1 for _, x in cur[:p + 1] if x is not None]) >= 6:
                brk = p
                break
        if brk >= 0:
            lines.append(cur[:brk + 1]); cur = cur[brk + 1:]
        else:
            lines.append(cur); cur = []
if cur:
    lines.append(cur)

subs = []
for ln in lines:
    ks = [x for _, x in ln if x is not None]
    if not ks:
        continue
    t = "".join(script[j] for j, _ in ln).strip(PUNCT + " ")
    if not t:
        continue
    a, b = t_start[ks[0]], t_end[ks[-1]]
    if b - a < 0.25:
        continue
    hw = hc = None
    for key, c in HI:
        if key in t:
            hw, hc = key, c
            break
    subs.append(dict(a=round(a, 2), b=round(b, 2), t=t, hi=hw, hiColor=hc))

# 相邻行不许重叠
for i in range(len(subs) - 1):
    if subs[i]["b"] > subs[i + 1]["a"]:
        subs[i]["b"] = round(subs[i + 1]["a"] - 0.02, 2)

longest = max((s["b"] - s["a"] for s in subs), default=0)
maxlen = max((len(s["t"]) for s in subs), default=0)
print("// 由 gen_subs_v2.py 生成：文字取自原稿，时间取自 ASR 词级戳。时间不许手改。")
print("// 共 %d 行，最长行 %d 字 / %.1fs" % (len(subs), maxlen, longest))
print("export type Sub = { a: number; b: number; t: string; hi?: string; hiColor?: 'gold'|'green'|'red' }\n")
print("export const SUBS: Sub[] = [")
for s in subs:
    ex = ", hi: '%s', hiColor: '%s'" % (s["hi"], s["hiColor"]) if s["hi"] else ""
    print("  { a: %.2f, b: %.2f, t: '%s'%s }," % (s["a"], s["b"], s["t"].replace("'", "\\'"), ex))
print("]")
print("// 行数 %d  最长 %d 字 / %.1fs" % (len(subs), maxlen, longest), file=sys.stderr)
