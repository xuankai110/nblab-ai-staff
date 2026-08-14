# nblab-ai-staff

《超级 AI 员工打造之路》每一期用到的 skill，都放在这里。

一个人、一台电脑，每期给 AI 派一份真实岗位的活，看它能干到什么程度。
**翻车照样播，账单照样贴。**

## 目录

| | 岗位 | 这期用的 skill | 干了什么 |
|---|---|---|---|
| [EP1](EP1/) | 自媒体剪辑专家 | `nblab-subtitle` | 字幕按 ASR 词级时间戳对齐，文字取自原稿不取识别结果 |
| [EP2](EP2/) | 资深设计师 | `grsai-image` | 出图通道：SSE 流、中文编码、参考图上传 |
| [EP3](EP3/) | 广告导演 | `image-order` | 说人话 → 展开成完整出图提示词（14 条模板） |

## 怎么用

这些是 [Agent Skills](https://docs.claude.com/en/docs/agents-and-tools/agent-skills) 格式，
拷进你的 `~/.claude/skills/` 就能用：

```bash
git clone https://github.com/<你的用户名>/nblab-ai-staff.git
cp -r nblab-ai-staff/EP3/image-order ~/.claude/skills/
```

之后直接说人话就行，不用提 skill 名字：

```
把 D:\pics\anime.png 变成真人
```

## 几句实在话

- **需要 API key 的地方都写了 `.env.example`**，里面是空的，填你自己的。
  仓库里没有任何密钥，`.gitignore` 也把 `.env` 挡住了。
- **每条提示词都标了来源**：哪些是原样收录、哪些是我自己补写的、
  哪些没经过验证，全写在文件里。
- **样片是真跑出来的**，不是找的。见 [EP3 的对照样片](EP3/image-order/samples/)。

## 许可

MIT。随便拿去用，出了问题自己担着。
