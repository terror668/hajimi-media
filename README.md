# hajimi-media · 哈基米全家桶

用你自己的 Google AI 会员额度，在 Claude Code、Codex 等 Agent 里一句话**生图、生视频、生音乐**。不用 API Key，也不走按量付费的 Gemini API。

> 非官方项目，和 Google 无关。用脚本操作网页可能不符合 Google 的服务条款，请自行评估风险，别高频跑。

## 安装

把下面这段话发给你的 Agent，它会自己装好：

```text
帮我安装 hajimi-media 这个 skill：
1. 把 https://github.com/terror668/hajimi-media 克隆到 skills 目录（Claude Code 是 ~/.claude/skills/hajimi-media；其他 Agent 放任意位置，读里面的 SKILL.md 就会用）。
2. 检查依赖：Python 3.9+、curl、OpenCLI（npm i -g @jackwener/opencli）和它的 Chrome 扩展。缺什么就装上或者告诉我怎么装，最后运行 opencli doctor，确认没有报错。
3. 提醒我在 Chrome 里用 Google AI Pro / Ultra 会员账号登录 https://flow.google.com ，新建一个项目，把项目地址设成环境变量 FLOW_PROJECT。
4. 运行 python3 scripts/flow.py credits，能读到 Flow 剩余点数就算装好了。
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

- 通过 [OpenCLI](https://github.com/jackwener/opencli) 借用你已经登录的 Chrome，在 Flow 页面里调用 Flow 网页自己的接口，读模型、价格、作品和余额，再下载原文件。
- 只有「提交」这一步是在输入框里打字、按一次 Enter，由 Flow 自己完成人机验证，脚本不碰 token。
- 结果只认这次请求返回的作品，按项目和提示词核对后才下载。数据只在本机和 Google 之间流动。

## 注意

- **提交时 Flow 页面必须可见**。窗口被挡住、最小化、在全屏桌面里或者锁屏都不行，脚本会原地等（默认 90 秒），窗口露出来就接着做。建议把 Chrome 里的「OpenCLI Browser」标签组放在一个普通（非全屏）窗口里。
- **每条命令只提交一次，不会自动重试**。退出码 3 表示可能已经扣点但结果没确认，这时别重跑，按错误提示里的命令取回。
- 运行时别动「OpenCLI Browser」里的标签页，同一个账号也别并行跑。
- 依赖 Flow 未公开的接口，Google 改版后可能失效。参考图、首尾帧只在中文界面测过，Flow Music 只在英文界面测过。
- 上传的参考图会留在 Flow 项目里（标题以 `hajimi-` 开头），需要的话手动清理。

## 测试

```bash
python3 -m unittest discover -s tests -v   # 离线测试，不碰浏览器和网络
```

## License

MIT
