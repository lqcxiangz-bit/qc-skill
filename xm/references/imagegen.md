# 用 Codex 生图 —— 实测笔记

Codex CLI 自带生图工具(`$imagegen` 技能 / built-in `image_gen`),经 `xm` 派出去就能用。
实测环境:`codex-cli 0.162.1` / `xm 2.4.0`,macOS。额度和尺寸这类数字是实测值,会随版本变。

## 最短流程

**1. 写任务书** `task.md`:

```markdown
请使用你的 `$imagegen` 技能(built-in image_gen,默认路径,不要走 CLI fallback)生成图片。
只调用一次 image_gen,出一张就结束,不要自己重画。不要传 size 参数。

## 画什么
(主体、动作、画风、构图。横竖和尺寸直接写在文字里,例如「竖幅 1024×1536」)

## 参考图(先用看图工具打开,再作为 image_gen 的参考输入;最多 5 张)
- `/绝对路径/ref.png`:拿它当什么的标准

## 交付
不需要复制文件。最后只回复:图名、生成文件的绝对路径(找不到就写「未知」)、一句话 QA。
不要贴图片或 base64。
```

**2. 派出去**:

```bash
xm run -a codex -m codex=gpt-6-luna \
  --arg codex=-c --arg 'codex=model_reasoning_effort="low"' \
  -f task.md -t 1800 -o xm > run.json
```

**3. 收图**。图在 `~/.codex/generated_images/<session id>/`,session id 在这次运行的 stderr 里:

```bash
rid=$(python3 -c 'import json;print(json.load(open("run.json"))["run_id"])')
sid=$(grep -m1 '^session id:' "xm/$rid/agents/01-codex/stderr.log" | awk '{print $3}')
mkdir -p raw
k=0; for f in $(ls -tr ~/.codex/generated_images/$sid/*.png); do
  k=$((k+1)); cp "$f" "raw/task_g$k.png"
done
```

**不要信回复里报的路径**:Codex 常常看不到自己生成的图,也拿不到路径;
并行时没真生成出图的那个会话,可能把别人的图报成自己的。按 session id 捞,
再打开图按画面内容核对。

沙箱用默认的只读就够(图由生图工具自己落盘),不需要 `--sandbox workspace-write`。

## 模型从低档试起

| 顺序 | 模型 | 推理强度 |
|---|---|---|
| 1 | `gpt-6-luna` | `low` |
| 2 | `gpt-6-luna` | `medium` |
| 3 | `gpt-6.1-terra` | |
| 4 | `gpt-6.1-sol` | |

出图的是同一个生图工具,低档和高档画风没有差别,高档只是更费对话额度。
**推理强度必须在命令里写明**(两个 `--arg`),否则沿用 `~/.codex/config.toml` 的全局设置。

唯一明显的弱项:「以前一张图为底做整幅编辑」,`low` 两次不行就升 `medium`。

## 生图工具的限制

- **参考图最多 5 张**。超了整个请求被拒,一张不出。
- **没有 `size` 参数**,传了就不出图。尺寸和横竖写在提示词里。
- 最大约 1536×1024(竖幅 1024×1536)。要铺满全屏的大图不要几格合在一张里,放大会糊。
- 一张约 1–3 分钟,`-t` 给 1800 比较稳。超时了先去 `generated_images` 里找,图往往已经生成。

## 两道额度

| 额度 | 撞上的表现 | 说明 |
|---|---|---|
| 对话额度(按 token) | 5 小时窗口 / 周额度用完 | 整个账号共用,换低档模型能多出几张 |
| 生图张数 | stderr 里 `usage_limit_reached`(HTTP 429) | 24 小时窗口,从窗口第一张起算,到点整窗清零 |

撞了就停下报告,不要换法子绕。批量跑时每个任务结束后 `grep usage_limit_reached` 它的
stderr,命中就停掉后面的队列。

## 批量

- 一组相关的图(同一人物的几个动作、几个小物件)让它平铺在一张里,出来再裁,省张数。
- 同时开 3–4 路比较稳。
- 一个任务一个任务名;重画用新名字(`xxx_r2`),别覆盖上一版。
- 多个任务共用的画风和人物规矩放一个公共文件,派之前拼进每份任务书。
- 要抠图的素材写明「均匀纯绿 #00FF00 背景,主体上不用绿色,彼此不重叠」。
