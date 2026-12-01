---
name: hajimi-media
description: 用自己的 Google AI 会员（Pro / Ultra）一句话生图、生视频、生音乐：生图走 Flow 的 Nano Banana Pro（不扣点，可带参考图），生视频走 Flow 的 Veo 3.1（扣 Flow 点数，可给首帧 / 尾帧做图生视频），生音乐走 Flow Music（实验性）。用户说「生图 / 生成图片 / 参考图 / 角色一致 / 生视频 / 图生视频 / 首尾帧 / 做个背景视频 / 生一首 BGM / 配乐 / 查 Flow 点数 / Nano Banana / Veo」并且手上有 Google AI 会员时使用。底层通过 OpenCLI 在已登录的 Chrome 里调用 Flow 页面自己的接口，不需要 API Key。
---

# 哈基米全家桶：会员额度生图 · 生视频 · 生音乐

## 它解决什么

Google AI 会员每月附带的 Flow（生图、生视频）和 Flow Music（生音乐）只能在网页里用。这个 skill 把它们变成命令：

```bash
python3 scripts/flow.py image "提示词" -o out.jpg      # Nano Banana Pro，0 点
python3 scripts/flow.py image "提示词" --ref 角色.png -o out.jpg            # 带参考图（最多 3 张，重复 --ref）
python3 scripts/flow.py video "提示词" -o out.mp4      # Veo 3.1 Lite，8 秒，10 点
python3 scripts/flow.py video "提示词" --start 首帧.jpg --end 尾帧.jpg -o out.mp4   # 图生视频，可只给一个
python3 scripts/flow.py credits                         # 剩余 Flow 点数和重置时间
python3 scripts/music.py "提示词" -o out.m4a           # Flow Music，整首歌（实验性）
```

- **成功**：退出码 0，stdout 只有一行 JSON，例如 `{"ok": true, "kind": "image", "file": "/abs/out.jpg", "format": "jpeg", "media_id": "…", "via": "api", "price_cap": 0, "inputs": [{"slot": "ref", "media_id": "…"}], "credits_spent": 0, "credits_left": 832, "seconds": 21}`。
  - `inputs` 是这次上传进 Flow 的参考图 / 首尾帧的作品 ID，没给图时为 `null`。
  - `price_cap` 是提交前用来和 `--max-credits` 比较的报价上限；`credits_spent` 是整个账号提交前后的余额差，仅供参考（别处同时在用 Flow、退款、重置都会影响它），读不到时为 `null`。
- **失败**：stderr 写原因。退出码含义：

| 码 | 含义 | Agent 该怎么做 |
|---|---|---|
| 1 | 失败，结果明确（没提交 / 确认生成了但没存下来） | 按 stderr 处理；没存下来时照提示跑 `fetch-* --media-id` |
| 2 | 参数错误 | 改参数 |
| 3 | **可能已提交，结果不明**（包括 Flow 回了错误：错误码没有公开文档，不能保证一定没生成） | **不要重试**。Flow：错误提示里给出了 `fetch-* --media-id <id>` 恢复命令的，用这个 ID 和原来的 `-o` 取回；没有 ID 的，请使用者在 Flow 项目里确认是哪一件，再按它的 ID 取回，**不要用 `--nth`**。Music：提示里给了 `--session-url <地址>` 的用它取回；没给的，请使用者在 Flow Music 里确认是哪个会话 |
| 130 | 被中断 | 提示里写了是不是提交后中断的；是的话同 3 |

`music.py` 的退出码含义相同，恢复用 `--session-url`。

- **文件**：就是 Flow 里的原始文件。从签名地址直接下载的（`via: "api"`）核对过文件头、扩展名和字节数；从卡片菜单下载的（`via: "ui"`）只核对文件头和扩展名。

## 怎么做到的

- **走接口**：模型和价格、设置、认领结果、等视频、下载、查余额，都在 Flow 页面里调用 Flow 自己用的只读接口。
- **提交**：在 Flow 的输入框里打字，按一次 Enter，reCAPTCHA 交给 Flow 自己处理。**这一步要求页面可见**。
- **认领**：只认这次提交的那个请求的回复里出现的新作品，再核对项目和提示词，绝不拿「最新一张」充数。带图时，这个请求里还必须带着这几张图的作品 ID。
- **参考图 / 首尾帧**：脚本自己把本地图片上传进 Flow 项目（不用手动拖），文件名换成唯一的 `hajimi-ref-…` / `hajimi-start-…`，等 Flow 确认收到后**刷新页面**，再在素材面板里按这个名字选中放进输入框，核对数量和位置都对才提交。刷新是必须的：上传时脚本临时改过页面，Flow 发现页面被改过会拒绝生成（「发现了一些异常活动」，不扣点）。上传的图会留在 Flow 项目里。
- **备用路**：只有图片下载有备用路（作品卡片菜单 → 下载 → 原始尺寸，同样要求页面可见）。价格、设置读不准就不提交。视频模型只能从 Flow 保存的设置里核对（按钮上不显示）。

## 一次性准备

脚本有两种驱动浏览器的方式（环境变量 `HAJIMI_BROWSER`，默认 `auto`：装了 `ego-browser` 就用 ego，否则用 OpenCLI 扩展），命令、参数、输出和退出码完全一样：

| 方式 | 说明 |
|---|---|
| **ego**（推荐） | [ego lite](https://lite.ego.app) 浏览器。每个会话名在 ego 里有一个任务空间，命令之间接着用同一个标签页；空闲超过 30 分钟的会自动关掉。不开新窗口、不抢焦点、没有「正在调试此浏览器」提示条，ego 不用在前台，只要别最小化 |
| **opencli** | OpenCLI 的 Chrome 扩展，借用日常 Chrome，在「OpenCLI Browser」标签组里操作；Flow 页面要露在屏幕上 |

1. 两种方式都要装 [OpenCLI](https://github.com/jackwener/opencli) 命令行（`npm i -g @jackwener/opencli`）：ego 方式也直接用它的页面操作代码。
   - **ego 方式**：装 ego lite（`ego-browser` 能运行即可），在 ego 里用会员账号登录 Flow / Flow Music。ego 有多个配置时，用哪个由 ego 决定（本地的 agent 规则固定了某个配置时以规则为准），要在那个配置里登录。
   - **opencli 方式**：执行 `opencli doctor`，确认没有报错。**Chrome 扩展要使用者自己装**，Agent 装不了：[Chrome 应用商店搜 OpenCLI](https://chromewebstore.google.com/detail/opencli/ildkmabpimmkaediidaifkhjpohdnifk)，装在登录会员账号的那个 Chrome 配置文件里，并在 `chrome://extensions` 里启用。`opencli doctor` 报扩展没连上时，先提醒使用者装或启用扩展，再重试。多个 Chrome 配置都连着扩展时，用 `opencli profile list` 找到登录会员账号的那个，`export OPENCLI_PROFILE=<名字>` 锁定（断开时直接报错；`opencli profile use` 只是偏好，断开后可能回退到别的配置）。
   - `credits` 能读到余额只说明页面通了，不代表是对的账号，要请使用者确认 Flow 里登录的账号。
2. 在所用的浏览器里打开 https://flow.google.com 和 https://www.flowmusic.app ，用有会员的 Google 账号登录。
3. 在 Flow 里新建一个项目，把项目地址填进环境变量（不填就用会话标签页当前所在的项目：上次停在哪个、或两次命令之间手动切到哪个就用哪个；新会话用首页第一个项目。想固定项目就一定要填）：
   ```bash
   export FLOW_PROJECT="https://flow.google.com/project/<你的项目ID>"
   export FLOW_SESSION="hajimi-media"   # 会话名，随意（ego 任务空间 / OpenCLI 会话）
   export HAJIMI_BROWSER="auto"         # auto（默认）/ ego / opencli
   export FLOW_WINDOW="background"      # 仅 opencli；页面被挡住时脚本会等着窗口被切出来（FLOW_VISIBLE_WAIT，默认 90 秒）
   ```

**使用者已经有别的浏览器工具**（Chrome DevTools MCP、Playwright MCP、Claude in Chrome 等）：
- **代替不了 ego / OpenCLI**：不要拿它们去跑这些脚本，脚本只认这两种方式。
- **可以共存**：只是跑 skill 时，别用别的工具操作同一个浏览器配置里的 Flow，哪个标签页都不行。Flow 的生成设置在同一个配置里共享，别处改了模型或输出数量，会影响脚本这次提交。
- **使用者明确两种都不装**：可以用现有工具手动走一遍 Flow。
  - 步骤：打开项目 → 选图片 / 视频 → 输入提示词 → 回车 → 等生成完 → 从作品菜单下载原始尺寸（不要选放大 / 1080p / 4K 之类，可能扣点）。
  - 先说清楚：没有提交前报价检查、结果核对和自动下载。
  - 生图前确认当前图片模型显示 0 点；生视频前，按页面当前模型的单条报价乘以输出数量算出总点数，报给使用者，等确认后再按回车。
  - 提交后超时或状态不明：先在项目里找结果，绝不再提交一次。
  - 那个浏览器必须已经登录会员账号。用的是独立配置的工具（如 Chrome DevTools MCP 默认），要使用者先在里面登录。

Flow 的中文、英文界面都支持（2026-11-26 实测文生图、文生视频）；参考图、首尾帧（上传）只在中文界面实测过。提示词中英文都行：Flow 会自己改写（中文会翻译成英文），脚本核对时用你输入的原文。Flow Music 只测过英文界面。

## 常用参数

| 参数 | 说明 |
|---|---|
| `-o 文件` | 生图只能是 `.jpg`（Flow 出的原图都是 JPEG），生视频是 `.mp4`；扩展名不对在生成前就报错 |
| `--aspect 9:16` | 画幅，默认 9:16。生图可选 16:9 / 4:3 / 1:1 / 3:4 / 9:16；生视频只有 16:9 / 9:16 |
| `--model "Nano Banana Pro"` | 模型名，按 Flow 模型菜单里显示的文字填（不区分大小写，可以不带 🍌）。填错了，报错信息里会列出所有可用的名字 |
| `--model "Veo 3.1 - Lite"` | 生视频默认用最便宜的 Lite；还有 `Veo 3.1 - Fast`（20 点）、`Veo 3.1 - Quality`（100 点） |
| `--max-credits N` | 提交前的报价门槛，默认生图 0、生视频 10：按模型目录里所有会员档、所有变体的最高价比较，超过或读不懂价格就拒绝提交。它管的是提交前的报价，管不了服务端实际扣多少：脚本只按一次 Enter，但按键代码（OpenCLI 的，两种方式都用它）在原生按键报错时会改用页面事件再发一次，若第一次其实已送达，页面可能收到两次（退出码 3，按恢复流程处理） |
| `--timeout 600` | 提交之后最多等多少秒。这是等待预算：最后一次页面读取可能让实际等待多出几十秒；那次读取若拿到了已确认属于这次的成品，照样保存并返回成功 |
| `--ref 图片` | 仅生图（2026-11-27 中文界面实测）：参考图（JPEG / PNG / WebP），最多 3 张，重复写 `--ref`。角色一致靠它：把角色原图当参考图，提示词里写「the character from the reference image」 |
| `--start 图片` / `--end 图片` | 仅生视频（2026-11-27 中文界面实测：只给首帧 3 次、首尾帧 1 次，都认领成功）：首帧 / 尾帧（JPEG / PNG / WebP），可以只给一个。做连续镜头时，下一段的首帧用上一段视频真实的最后一帧（例如 `ffmpeg -sseof -0.05 -i a.mp4 -frames:v 1 last.jpg`），不要重新生成 |
| `--overwrite` | 允许覆盖已存在的 `-o` 文件；不加时，已存在就直接报错，而且是在生成之前报。覆盖是用新文件原子替换旧文件（和 `mv` 一样）：保留原文件的权限位，不保留 ACL 等扩展属性 |
| `fetch-video / fetch-image --media-id <id> -o 文件` | 不重新生成，按作品 ID 取回。成功结果里一定有 ID；失败时，脚本已经确认了 ID 的才会在提示里给出 |
| `fetch-video / fetch-image --nth 0 -o 文件` | 按位置取回项目里第 n 个 Flow 生成的作品（0 = 最新，上传的图不算）。**不要用它找回退出码 3 的那次生成**：最新的一件可能是以前的作品 |
| `music.py --session-url <会话地址>` | 生音乐超时或中断时，从已有会话里把歌取回来 |

## 用量和花费（2026-11 实测）

- **生图**：Nano Banana Pro 0 点，每张约 15–40 秒。
- **生视频**：Veo 3.1 Lite 每条 8 秒、720p（竖屏 720×1280，带音轨），扣 10 点，约 1–3 分钟（2026-11-26 实测 57 秒）。
  - Pro 每月 1000 点，每月 1 日前后重置，`credits` 能查到具体时间。
- **生音乐（实验性）**：扣 Flow Music 自己的点数，和 Flow 是两套。一首约 3 分钟，生成约 1–2 分钟。
  - 下载整首 m4a（AAC 约 105 kbps、48 kHz），就是 Flow Music 播放用的那份。这个下载地址 Google 没有公开说明，随时可能变。不提供 WAV：菜单里的 WAV 下载没法确认是哪首歌的。
  - 提示词按「情绪 + 曲风 + 速度 + 乐器」写；做 BGM 时开头加 `Instrumental only, no vocals.`

**批量生视频之前，先用 `credits` 查余额，算好总点数，告诉使用者，等对方同意再跑。** 只有生视频会扣 Flow 点数。

## 给 Agent 的规矩

- 运行期间别动脚本的标签页（ego：名字以 `hajimi-media` 开头的任务空间；opencli：「OpenCLI Browser」标签组），也别在别处往同一个 Flow 项目里生成；开跑前把这条转告使用者。核对和动作之间仍有一次浏览器往返，期间的人为操作可能导致退出 3（不会重复提交）。
- 一个会话名同一时间只能跑一个命令（有文件锁，第二个会直接报错）。批量任务按顺序一个个跑，别开多个会话名对同一个账号并行跑：它们共用 Flow 的输入框设置。
- 日志出现 `the Flow page is hidden; show …`：页面不可见，脚本在原地等（默认 90 秒），不会刷新也不会重开。ego 方式下多半是屏幕睡眠 / 锁屏或 ego 被最小化，请使用者唤醒屏幕、把 ego 恢复出来（不用放到前台）；opencli 方式请使用者把放着「OpenCLI Browser」标签组的 Chrome 窗口切到前面。露出来它就接着做。等满了会报 `not submitted (safe to run again): the page stayed hidden`，说明什么都没提交、没扣点，窗口切出来后再跑即可。下载阶段出这个错时作品已生成，只按错误里的 `fetch-* --media-id` 取回。
- **退出码 3 一律不要重新生成**，避免重复扣点，恢复按上面退出码表分流：
  - `flow.py`：错误提示里给出了 `fetch-* --media-id <id>` 恢复命令的，作品已确认是这次的，（视频可以过几分钟）用这个 ID 和原来的 `-o` 取回；没给的，请使用者去 Flow 项目里确认是哪一件，再按它的 ID 取回。
  - `music.py`：提示里给了 `--session-url <地址>` 的，用它和原来的 `-o` 取回；没给的，请使用者在 Flow Music 里确认是哪个会话。音乐提示词不要以 `Generating ` 或 `Creating "` 开头：那样取回时会一直被当成「还在生成」，只能请使用者在会话里手动下载。
- `--media-id` 必须是完整的作品 ID；从结果里没取到 ID 就别跑 fetch，空值会报参数错误。恢复只用 `fetch-*` 或 `music.py --session-url`。以下组合都会报参数错误（退出码 2），绝不会重新生成：`image` / `video` / `credits` 带 `--media-id` 或 `--nth`（这两个只给 `fetch-*` 用）；`fetch-*` 带提示词；`--media-id` 和 `--nth` 同时给；`credits` 带提示词或 `-o`；`--session-url` 带提示词或为空。
- 要让某个角色出镜的视频：先用 `image --ref 角色原图` 生成首帧（或尾帧），再用 `video --start / --end` 生成视频。视频模式本身不收参考图。
- 视频提示词写清镜头运动（slow push-in / orbit / dolly），末尾加上 `no text`，否则画面里容易出现乱码文字。
- 生成画面里有真人形象时，发布要标注「AI 生成」。
