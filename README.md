# hajimi-media · 哈基米全家桶

用你自己的 Google AI 会员额度，在 Claude Code、Codex 等 Agent 里一句话**生图、生视频、生音乐**。

- 生图：Flow 的 Nano Banana Pro，不扣点
- 生视频：Flow 的 Veo 3.1，按 Flow 点数扣（Lite 每条 8 秒 10 点）
- 生音乐：Flow Music（实验性）
- 查余额：剩余 Flow 点数和重置时间

用的是会员自带的 Flow 额度，不是按量付费的 Gemini API，所以不需要 API Key。脚本借用你已经登录的 Chrome 完成操作。

> 非官方项目，和 Google 无关。用脚本操作网页可能不符合 Google 的服务条款，请自行评估风险，别高频跑。

## 需要什么

- Google AI 会员（Pro 或 Ultra），能打开 https://flow.google.com
- Chrome，以及 [OpenCLI](https://github.com/jackwener/opencli) 和它的 Chrome 扩展（测试用的是 CLI 2.0.0、扩展 1.0.27）
- Python 3.9+（只用标准库）和 `curl`
- macOS 上测试过；Linux 应该可用；Windows 没测过

## 安装

```bash
# Claude Code：放进 skills 目录，Agent 会自动发现
git clone <本仓库地址> ~/.claude/skills/hajimi-media

# 其他 Agent：放在任意位置，直接调用 scripts/ 下的命令即可
```

一次性准备：

1. `opencli doctor` 确认没有报错。
2. 在 Chrome 里打开 https://flow.google.com 和 https://www.flowmusic.app ，用会员账号登录。
3. 在 Flow 里新建一个项目，把地址设成环境变量（不设就用会话标签页当前所在的项目，也就是上次停在哪个项目、或者你在两次命令之间手动切到了哪个项目，这次就用哪个；新会话用首页第一个项目。想固定项目就一定要设）：

```bash
export FLOW_PROJECT="https://flow.google.com/project/<项目ID>"   # 英文界面可以加 ?hl=en
export FLOW_SESSION="hajimi-media"   # OpenCLI 会话名，随意
export FLOW_WINDOW="background"      # 默认；页面被挡住时脚本会等你把窗口切出来，见「已知限制」
```

## 用法

```bash
python3 scripts/flow.py image "A paper crane on a white desk, soft daylight, no text" -o crane.jpg --aspect 1:1
python3 scripts/flow.py video "Slow push-in on a cozy desk at night, warm lamp light, no text" -o desk.mp4 --aspect 9:16
python3 scripts/flow.py image "The character from the reference image, reading by a window, no text" --ref hero.png -o hero_read.jpg
python3 scripts/flow.py video "She looks up and smiles, slow push-in, no text" --start hero_read.jpg --end hero_smile.jpg -o smile.mp4
python3 scripts/flow.py credits
python3 scripts/flow.py fetch-video --media-id <id> -o desk.mp4   # 取回某个作品，不重新生成
python3 scripts/flow.py fetch-image --nth 0 -o last.jpg           # 或者按位置取，0 = Flow 最新生成的一张（上传的图不算；只用于手动取图，别用来找回某次生成）
python3 scripts/music.py "Instrumental only, no vocals. Chill lofi, 85 BPM, soft piano and vinyl crackle" -o bgm.m4a
```

在 Agent 里直接说「用哈基米生一张 xxx 的图」「生一段 8 秒的背景视频」「查一下 Flow 还剩多少点」就行。

成功时 stdout 只有一行 JSON：

```json
{"ok": true, "kind": "video", "file": "/abs/path/desk.mp4", "format": "mp4", "media_id": "…", "via": "api",
 "price_cap": 10, "credits_spent": 10, "credits_left": 822, "seconds": 182}
```

- `price_cap`：提交前用来和 `--max-credits` 比较的报价上限，即 Flow 模型目录里这个模型在所有会员档、所有时长和分辨率里最贵的那个价。
- `credits_spent`：提交前后**整个账号**的余额差，仅供参考：同一时间在别处用 Flow、退款、月度重置、余额更新有延迟，都会让它不等于这次的花费；读不到余额时是 `null`。
- `inputs`：这次上传进 Flow 的参考图 / 首尾帧，每项是 `{"slot": "ref" | "start" | "end", "media_id": …}`；没给图时是 `null`。
- `via`：文件是从签名地址直接下的（`api`），还是从作品卡片菜单下的（`ui`，只有图片有这条备用路）。

退出码：

| 码 | 含义 | 该怎么办 |
|---|---|---|
| 0 | 成功 | |
| 1 | 失败，而且结果明确：没提交；或者作品确认生成了但没存下来 | 看 stderr；没存下来时，提示里有 `fetch-* --media-id <id>` 命令 |
| 2 | 参数错误 | |
| 3 | **可能已经提交，但结果不明**：按下 Enter / Send 之后没能确认结果，包括 Flow 回了错误（错误码没有公开文档，不能保证一定没生成） | **不要重试**。`flow.py`：提示里有 `fetch-* --media-id <id>` 的，用它和原来的 `-o` 取回；没有的，先在 Flow 项目里确认是哪一件，再按它的 ID 取回，**不要用 `--nth` 兜底**（最新的一件可能是以前的作品）。`music.py`：提示里有 `--session-url <地址>` 的，用它取回；没有的，先在 Flow Music 里确认是哪个会话 |
| 130 | 被中断 | 提示里写了是不是在提交之后中断的；是的话同 3 |

完整参数见 [SKILL.md](SKILL.md)。

## 原理

Flow 网页自己和服务器通信，用的是 flow.google.com 上的 batchexecute 接口。脚本在 Flow 页面里发出同样的只读请求，带的是你自己的登录态。数据只在本机的 Chrome、OpenCLI、Python、curl 和 Google 之间流动，不经过任何第三方服务器。

| 步骤 | 怎么做 | 页面需要可见吗 |
|---|---|---|
| 选模型、读价格 | 读模型目录（`HTrJv`），拿到模型 ID 和各档会员的价格。取最高价和 `--max-credits` 比，超过或者价格结构看不懂，就拒绝提交 | 不需要 |
| 设置画幅和模式 | 写入 Flow 自己保存设置的 localStorage 项，刷新页面，再从存储和输入框旁的设置按钮两处核对 | 不需要 |
| 参考图 / 首尾帧 | 本地图片复制成唯一文件名（`hajimi-ref-<随机>.jpg`），从素材面板的「上传媒体」传进项目：Flow 用 `input.click()` 打开文件选择框，脚本只拦这一次（不弹系统对话框），再由 OpenCLI 通过被拦截的文件选择器把文件交给它。等项目列表（`Zzl0ze`）里出现这个名字，才删掉临时文件。然后刷新页面，在素材面板里按名字选中，点「添加到提示」，核对输入框里参考图的数量、首尾帧的位置都对得上 | **需要** |
| 提交 | 在 Flow 的输入框里打字，核对文字无误，按 Enter 前最后核对一次设置和可见性，再按一次 Enter。每次生成都要过 reCAPTCHA，这一步交给 Flow 自己做，脚本不碰 token | **需要** |
| 认领结果 | 提交前在页面里给 `fetch` 装一个只读的旁路，记下页面自己发出的请求和收到的回复。找到请求体里带着这次提示词的那个生成请求，从它的回复里拿新作品 ID，再用作品详情核对：同一个项目、提示词完全一致、只有一个 | 不需要 |
| 认领结果（续） | Flow 会改写提示词（中文会被翻译成英文），作品详情里同时存着改写后的和你输入的原文，核对用的是原文 | 不需要 |
| 等视频、下载 | 查作品详情（`as29s`），等原文件的签名地址出现，用 curl 下载（地址从 stdin 传给 curl，不出现在进程列表里），再核对文件头、扩展名和字节数 | 不需要 |
| 查余额 | `nzlxg` | 不需要 |

接口编号都是 Flow 内部未公开的。每一步都会检查返回的结构，看不懂就报错停下，不猜。只有一处备用路：图片的签名地址下载失败，或者 `fetch-image --media-id` 读不到作品详情时，从作品卡片菜单里选「下载 → 原始尺寸」，认领文件名里带着作品 ID 前 8 位（Flow 起的文件名里只有这么多）、而且是点击之后才下载完的那个文件（只核对文件类型，菜单下载拿不到字节数来比对）。这一步要求页面可见。设置、价格、余额没有界面备用路：价格读不准就不提交，比点错了扣点强。

视频的设置按钮上不显示模型名，所以视频模型只能从 Flow 保存的设置里核对；图片会同时核对设置和按钮上的模型名。`credits` 也要先打开项目页（`FLOW_PROJECT`，或者会话标签页当前所在的项目、首页第一个项目）。标签页已经在这个项目上就直接用，不会重新打开，因为接口要在 Flow 页面里调。

防重复扣点、防误写文件：
- 脚本只发一次提交命令（一次 Enter），绝不自动重试（底层 OpenCLI 的例外见「已知限制」）。按 Enter 之前，最后再核对一次项目、设置、可见性和输入框焦点。按下之后，只要 Flow 没有给出明确答复，退出码都是 3。
- 结果只认这次提交的那个请求的回复：按 Enter 之后发出的、带着这次提示词（带图时还要带着这几张图的作品 ID）的生成请求必须恰好一个（下载前再查一遍），回复里的新作品再按项目和提示词核对，也必须恰好一个，否则不下载、退出码 3。请求旁路在提交前装上，结束后卸掉。
- 生视频时每次都重新写入设置并刷新页面，因为视频的设置按钮上看不到模型名，不能让页面沿用之前加载的模型。
- 带图时，上传之后一定刷新页面再提交：上传那一下临时改过页面（拦截文件选择框），Flow 发现页面被改过会拒绝生成，提示「发现了一些异常活动」（这种失败不扣点）。刷新也清掉了输入框里之前残留的图；提交前核对输入框里的图正好是这次给的。
- 生音乐时，点 Send 之后新打开的会话里必须有一条消息的全文正好是这次的提示词，才认这个会话；歌只从会话正文里的歌曲卡片取（页面底部播放条里的歌不算），按歌曲 ID 下载。
- `-o` 在生成之前就检查过；已存在的文件（包括失效的软链接）不会被覆盖，除非加 `--overwrite`。写文件时先写临时文件，再原子地放到位，不会留下半个文件；覆盖时保留原文件的权限位，不保留 ACL 等扩展属性（和 `mv` 一样）；目标文件夹所在的文件系统不支持硬链接（不加 `--overwrite` 时做不到原子的「不存在才创建」）就直接报错。
- 同一个 OpenCLI 会话同时只允许一个命令运行（文件锁在 `~/.cache/hajimi-media/`）。不同会话名之间不互斥，但它们共用同一个 Chrome 配置，也就共用 Flow 的输入框设置，所以别对同一个 Google 账号并行跑。
- 脚本改过的输入框设置（画幅、模型、模式）会留在 Flow 里，你下次手动打开 Flow 时看到的是脚本最后一次的设置。
- 所有输出都会过滤：日志和结果里来自页面的文字（如歌名）中的邮箱、长 token、签名地址的查询参数都会被替换掉；文件路径和作品 ID 原样输出，保证能用；OpenCLI 的报错只保留错误码；页面数据不会原样打印。请求旁路只记请求里的 `f.req` 部分（不记页面的防伪 token）。

只有 `scripts/_bridge.py` 里的 `ob()` 调用 OpenCLI。换成别的浏览器驱动，只需要提供「打开网址、执行 JS、输入文字、按键、悬停点击、给文件选择框塞文件、等下载」这几样能力，前提是那个浏览器里登录着你的 Google 账号。

离线回归测试（不用浏览器，不用网络）：

```bash
python3 -m unittest discover -s tests -v
```

测试里任何对 `opencli` 的调用都会直接失败，保证离线测试不会碰到你的浏览器。

## 已知限制

- **打开图片选择框、按 Enter 提交（以及图片的备用下载）要求页面可见**（Flow 只从可见的页面发出生成请求）。以下情况都算不可见：
  - Chrome 窗口最小化，或者被其他窗口**完全**挡住（macOS 上 Chrome 会把被挡住的窗口当成不可见）；
  - 窗口在另一个桌面（Space）或全屏桌面里；
  - 屏幕熄灭或锁屏。

  其余步骤（改设置、上传文件、填提示词、按签名地址下载）在后台照常做；只有图片的备用下载（作品卡片菜单）也要页面可见。会话标签页已经在目标项目上时直接接着用，不会再打开一遍。

  遇到页面不可见，脚本先把会话标签页切成它所在窗口的当前标签。还是不可见，就在日志里提示「把放着 OpenCLI Browser 标签组的 Chrome 窗口切到前面」，然后等着（默认 90 秒，`FLOW_VISIBLE_WAIT` 可改）。窗口一露出来就从原地接着做。它不会刷新页面，也不会重新打开，已经做完的步骤不用重来。为什么不自动拉到前面：OpenCLI 的标签页都在一个叫「OpenCLI Browser」的标签组里，这个组在哪个窗口，页面就在哪个窗口；你在用别的 App 时，macOS 不允许 Chrome 自己跳到最前面，实测强行重开只会反复刷新页面。

  最省事的做法是把「OpenCLI Browser」标签组拖到一个普通（非全屏）窗口里，并让这个窗口别被完全挡住。全屏窗口在单独的桌面里，最容易被判成不可见。

  等满了还不可见，会报 `not submitted (safe to run again): the page stayed hidden …`。这时什么都没提交，也没扣点，把窗口切到前面再跑一次即可。下载阶段报这个错时作品已经生成，只按错误里给的 `fetch-* --media-id` 取回，别重跑生成。脚本不会动你自己开的标签页。
- 依赖 Flow 未公开的内部接口和页面结构，Google 改版后可能需要更新。最近一次验证在 2026-11-26，中文和英文界面都测过。参考图、首帧 / 首尾帧生视频（2026-11-27）只在中文界面实测过（首帧 3 次、首尾帧 1 次，都认领成功）。
- 按 Enter（生成）和点 Send（音乐）用的是 OpenCLI 的 `keys` / `click`。OpenCLI 2.0 在原生按键或点击报错时会改用页面事件再发一次；如果第一次其实已经送达、只是回执出错，页面可能收到两次。脚本本身只发一次命令，命令报错按「状态不明」退出 3，但这一层的行为取决于 OpenCLI 和 Flow，离线无法确认。退出码 3 时按恢复流程处理，不要重跑。
- **运行期间别动「OpenCLI Browser」标签组里的标签页**（别切项目、别改输入框、别手动放图），也别在别的标签页或设备上往同一个项目里生成东西（会让选图器列表变动；同一账号别并行跑，见上文）。脚本在关键点都会再核对一遍：上传前核对还在这个项目（页面里交文件前再看一次），按 Enter 前用一次页面读取同时核对地址、提示词、焦点和可见性，Flow Music 点发送前要连续两次读到首页、草稿正确、发送键可用、页面可见。但核对和动作之间总还隔着一次浏览器往返，这期间的人为操作可能让结果对不上而退出 3（不会重复提交）。有两处是「先找序号、再点击」，期间列表变了就可能点错：放图时在选图器里按名字找选项（点错会把别的图放进输入框，生成后认领时发现、退出 3，这次的点数就白扣了），以及图片备用下载时在菜单里找「原始尺寸」。
- 上传的参考图、首尾帧会留在 Flow 项目里（标题是 `hajimi-…`），需要的话手动清理。
- 视频模式只能放首帧和尾帧，不能放角色参考图：要角色出镜，先用 `image --ref` 生成首帧或尾帧。
- 提交前核对的是参考图的数量、首尾帧槽位是否放好，没有逐张核对槽位里是哪一张。有人在同一个自动化标签页里手动把首尾帧对调，脚本发现不了。
- 如果 Flow 改了生成请求里引用图片的方式，脚本在带有这次提示词的请求里找不到上传的图，无法核验，会在提交后报退出码 3，不会认领任何作品；这时去项目里确认是哪一件，再用 `--media-id` 取回。
- 生音乐是实验性的：只测过英文界面。用 `--session-url` 取回时脚本不知道原提示词，如果提示词本身以 `Generating ` 或 `Creating "` 开头，会被当成「还在生成」一直等到 `--timeout`，重试同一条命令也一样。这时在 Flow Music 里打开那个会话，从歌曲菜单手动下载；写提示词时避开这两个开头即可。下载用的是 Flow Music 页面自己播放的那份 m4a，地址格式 Google 没有公开说明。不提供 WAV：歌曲菜单里的 WAV 下载没法确认是哪首歌的（Chrome 的下载事件是整个浏览器共用的），同名歌曲可能被认错，所以只按歌曲 ID 下载 m4a。

## License

MIT
