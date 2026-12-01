# hajimi-media · 哈基米全家桶

用你自己的 Google AI 会员额度，在 Claude Code、Codex 等 Agent 里一句话**生图、生视频、生音乐**。不用 API Key，也不走按量付费的 Gemini API。

> 非官方项目，和 Google 无关。用脚本操作网页可能不符合 Google 的服务条款，请自行评估风险，别高频跑。

## 安装

浏览器二选一（装了 ego 就自动用 ego，也可以用 `HAJIMI_BROWSER=ego|opencli` 指定）：

- **ego lite（推荐）**：装 [ego lite](https://lite.ego.app)，在里面用会员 Google 账号登录 Flow。脚本在 ego 的后台任务空间里操作，不弹窗口、不抢焦点，ego 不用放在前台。
- **OpenCLI 的 Chrome 扩展**：借用你日常的 Chrome。这一步要你自己在浏览器里点，Agent 替你装不了：
  - 在 [Chrome 应用商店](https://chromewebstore.google.com/detail/opencli/ildkmabpimmkaediidaifkhjpohdnifk) 搜 **OpenCLI**，点「添加至 Chrome」，装在你登录会员 Google 账号的那个 Chrome 配置文件里，然后在 `chrome://extensions` 确认已启用。
  - 有多个 Chrome 配置都装了这个扩展的话，运行 `opencli profile list` 看连着哪几个，再 `export OPENCLI_PROFILE=<名字>` 锁定登录会员账号的那个。这样那个配置断开时会直接报错，不会悄悄换到别的账号。`opencli profile use` 只是偏好，断开后可能回退。
  - 应用商店打不开的话，到 [OpenCLI Releases](https://github.com/jackwener/opencli/releases) 下载 `opencli-extension-v*.zip` 并解压，在 `chrome://extensions` 打开「开发者模式」→「加载已解压的扩展程序」。

两种方式都需要 OpenCLI 命令行（`npm i -g @jackwener/opencli`），ego 方式也直接用它的页面操作代码。

其余的，把下面这段话发给你的 Agent，它会自己装好：

```text
帮我安装 hajimi-media 这个 skill：
1. 把 https://github.com/terror668/hajimi-media 克隆到 skills 目录（Claude Code 是 ~/.claude/skills/hajimi-media；其他 Agent 放任意位置，读里面的 SKILL.md 就会用）。
2. 检查依赖：Python 3.9+、curl、OpenCLI 命令行（npm i -g @jackwener/opencli）。浏览器：装了 ego lite（ego-browser 命令能运行）就用 ego；否则 OpenCLI 的 Chrome 扩展要我自己装，你提醒我去 Chrome 应用商店搜 OpenCLI 安装并启用，再运行 opencli doctor，确认扩展已连上、没有报错。缺什么就装上或者告诉我怎么装。
3. 提醒我在所用的浏览器（ego 或 Chrome）里用 Google AI Pro / Ultra 会员账号登录 https://flow.google.com ，新建一个项目，把项目地址设成环境变量 FLOW_PROJECT。
4. 运行 python3 scripts/flow.py credits，能读到 Flow 剩余点数，并且我确认 Flow 页面右上角登录的是会员账号，就算装好了。
```

## 能做什么

- **文生图**：Nano Banana Pro，不扣点，支持 16:9、4:3、1:1、3:4、9:16
- **参考图生图**：最多 3 张参考图，用来保持角色一致
- **文生视频**：Veo 3.1，按 Flow 点数扣（Lite 一条 8 秒 10 点，也可以选 Fast、Quality）
- **图生视频**：可以给首帧、尾帧，或者两个都给
- **生音乐**：Flow Music 整首歌，输出 m4a（实验性）
- **查点数、取回作品**：查剩余点数和重置时间，按作品 ID 重新下载已生成的作品

装好后直接对 Agent 说就行，比如「用哈基米生一张赛博朋克猫的图」「拿这张图当首帧生一段 8 秒视频」「生一首轻松的 lofi BGM」「Flow 还剩多少点」。完整参数见 [SKILL.md](SKILL.md)。

## 原理

- 借用你已经登录的浏览器（[ego lite](https://lite.ego.app)，或经 [OpenCLI](https://github.com/jackwener/opencli) 扩展的 Chrome），在 Flow 页面里调用 Flow 网页自己的接口，读模型、价格、作品和余额，再下载原文件。
- 只有「提交」这一步是在输入框里打字、按一次 Enter，由 Flow 自己完成人机验证，脚本不碰 token。
- 结果只认这次请求返回的作品，按项目和提示词核对后才下载。数据只在本机和 Google 之间流动。

## 注意

- **提交时 Flow 页面必须可见**。ego：别最小化 ego、别锁屏，不用放在前台。Chrome：窗口被挡住、最小化、在全屏桌面里或者锁屏都不行，建议把「OpenCLI Browser」标签组放在一个普通（非全屏）窗口里。不可见时脚本会原地等（默认 90 秒），露出来就接着做。
- **每条命令只提交一次，不会自动重试**。退出码 3 表示可能已经扣点但结果没确认，这时别重跑，按错误提示里的命令取回。
- 运行时别动脚本的标签页（ego 里以 `hajimi-media` 开头的任务空间，或 Chrome 里的「OpenCLI Browser」标签组），同一个账号也别并行跑。ego 里空闲超过 30 分钟的任务空间会自动关掉。
- 依赖 Flow 未公开的接口，Google 改版后可能失效。参考图、首尾帧只在中文界面测过，Flow Music 只在英文界面测过。
- 上传的参考图会留在 Flow 项目里（标题以 `hajimi-` 开头），需要的话手动清理。

## 已经在用别的浏览器工具？

比如 Chrome DevTools MCP、Playwright MCP、Claude in Chrome：

- **代替不了 ego / OpenCLI**：脚本只会用这两种方式驱动浏览器。
- **可以共存**：
  - Chrome DevTools MCP、Playwright MCP 默认打开自己的独立浏览器配置，不碰你日常的 Chrome。
  - OpenCLI 扩展装在你日常登录会员账号的 Chrome 里就行（或者用 ego）。
  - 跑 skill 的时候，别用别的工具操作同一个浏览器配置里的 Flow，哪个标签页都不行：Flow 的生成设置（模型、输出数量等）在同一个配置里是共享的，别处一改，脚本提交时就可能用上改过的设置。
- **两种都不想装**：可以让 Agent 用你现有的浏览器工具手动操作 Flow。
  - 步骤：打开项目 → 选图片或视频 → 输入提示词 → 回车 → 等生成完 → 下载时只选「原始尺寸」，不选放大之类的选项（可能扣点或要排队）。
  - 这样就没有 skill 的保护了：提交前的报价检查、只认本次结果、自动下载。
  - 生图前确认当前模型显示 0 点（比如 Nano Banana Pro）；生视频前看这个模型的单条报价，乘以输出数量算出总价，确认了再提交。
  - 提交后等太久、不确定成没成，先去项目里找结果，别再按一次回车。
  - 那个浏览器里也得登录会员账号。有的工具（比如 Chrome DevTools MCP）默认开独立的浏览器配置，要先在它打开的窗口里登录，个别情况下谷歌可能不让这种浏览器登录。

## 测试

```bash
python3 -m unittest discover -s tests -v   # 离线测试，不碰浏览器和网络
```

## License

MIT
