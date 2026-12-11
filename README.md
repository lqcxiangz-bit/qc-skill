# qc-skill

我的 WisCode / Claude Code / Codex skill 合集。按子目录组织，每个目录一个独立 skill。

## 目录

| Skill | 说明 |
| --- | --- |
| [skill-teardown](./skill-teardown) | 把一个 skill / 文档 / 提示词拆解成一篇「批注式长卷 HTML」——先质量裁决、再还原运行画面、最后逐段英文原文 + 中文译文 + 可展开深度批注。 |
| [skill-learning](./skill-learning) | 看懂一个 skill，并判断它值不值得学。依次答四问：这是个什么东西 / 你可以怎么用它 / 它靠不靠谱 / 我能学走什么——第四问只对判为「值得」的才做。带两个脚本：`count.py` 数规矩取证，`render.py` 按行号切原文、渲染长卷并做交付前硬检查。 |
| [skill-anatomist-v3](./skill-anatomist-v3) | 面向初学者的 Skill 解剖教授：先讲清什么时候用、怎么用和会得到什么，再解释设计因果，最后对 `SKILL.md` 做全文逐段翻译与教授批注。 |
| [xm](./xm) | 把同一个任务并行交给本机的 Codex、Gemini（agy）和 Claude Code，保存完整答卷，并支持重复采样与匿名对照评判；附 Codex 生图用法。 |
| [conversation-organizer](./conversation-organizer) | 跨 Antigravity / Codex / Claude Code / WorkBuddy 的通用对话命名规整 Skill。零第三方依赖、不写死本地路径（支持指纹验证与动态寻址），支持多轮上下文分析、`【分类】` 统一重命名、进程锁检测与自动备份。 |

## 安装

把对应目录复制到目标工具的 skill 加载路径即可：

```bash
# WisCode 全局 skill 目录
cp -r skill-teardown ~/.wiscode/skills/

# Codex 用户级 skill 目录
cp -r skill-anatomist-v3 ~/.agents/skills/

# 安装完整的 xm skill，并让命令可直接调用
cp -r xm ~/.codex/skills/
mkdir -p ~/.local/bin
ln -sfn ~/.codex/skills/xm/bin/xm ~/.local/bin/xm
```

## 约定

- 每个 skill 是一个独立子目录，根目录至少有一个 `SKILL.md`。
- 大型 skill 可带 `references/`（按需加载的参考文档）、`assets/`（模板等输出资源）、`scripts/`（跑起来的工具，不是读进上下文的）和 `agents/`（界面元数据等）。
