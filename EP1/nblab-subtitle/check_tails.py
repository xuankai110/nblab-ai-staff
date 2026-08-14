# -*- coding: utf-8 -*-
"""
句尾残留检测 —— 窄窗口单独转录

⚠️ 这是今天最贵的一个教训：**全文 ASR 会替你掩盖问题。**

CosyVoice 合成会在句尾漏出参考音的碎片（「一个」「其中一个」）。用整段 ASR
回读验收时，Whisper 的语言模型发现「二十分钟一个全程在我…」读不通，
自动把「一个」当噪音丢掉了，转录文本干干净净——而人耳听得一清二楚。

能量扫描也抓不到：那截声音**被 ASR 识别成了词**，所以不算"有声音但没识别词"的孤儿段。

唯一可靠的办法：把每个句末后面那半秒**单独切出来转录**。窗口一窄，
上下文不够，语言模型没法"顺"，残留就原形毕露。

用法：
    python check_tails.py 音频或视频 [句末时间1 句末时间2 ...]
    不给时间就自己找（按静音间隔推断句末）
"""
import sys, io, os, tempfile, subprocess
import numpy as np
import soundfile as sf

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

src = sys.argv[1]
ends = [float(x) for x in sys.argv[2:]]

tmp = tempfile.mkdtemp(prefix="tail_")
wav = os.path.join(tmp, "a.wav")
subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src,
                "-vn", "-ac", "1", "-ar", "16000", wav], check=True)

from faster_whisper import WhisperModel
m = WhisperModel("large-v3", device="cuda", compute_type="float16")

y, sr = sf.read(wav)
if y.ndim > 1:
    y = y.mean(1)

if not ends:
    # 没给句末就自己找：静音超过 0.22 秒视为句子边界
    hop = int(sr * 0.02)
    db = np.array([20 * np.log10(np.sqrt((y[i:i + hop] ** 2).mean()) + 1e-12)
                   for i in range(0, len(y) - hop, hop)])
    sil = db < (np.percentile(db, 85) - 30)
    run = None
    for i, v in enumerate(sil):
        if v and run is None:
            run = i
        elif not v and run is not None:
            if (i - run) * 0.02 >= 0.22:
                ends.append(round(run * 0.02, 2))
            run = None
    print("自动找到 %d 个句末" % len(ends))

BAD = ("一个", "其中", "岗位", "而他", "只是五")
print("句末后 0.6 秒窄窗单独转录：")
hit = 0
for e in ends:
    a = max(0.0, e - 0.05)
    seg = y[int(a * sr):int((e + 0.55) * sr)]
    if len(seg) < sr * 0.1:
        continue
    p = os.path.join(tmp, "s.wav")
    sf.write(p, seg, sr)
    ts, _ = m.transcribe(p, language="zh", beam_size=5, vad_filter=False,
                         condition_on_previous_text=False)
    txt = "".join(x.text for x in ts).strip()
    pk = 20 * np.log10(np.abs(seg).max() + 1e-12)
    bad = any(k in txt for k in BAD)
    if bad:
        hit += 1
    print("  %6.2fs  峰值 %6.1f dB  -> [%s]%s" % (e, pk, txt[:24], "   <== 有残留" if bad else ""))

print()
print("检出 %d 处残留 / 共 %d 个句末" % (hit, len(ends)))
sys.exit(1 if hit else 0)
