# astrbot_plugin_eh_setu

关键词触发，从 **e-hentai** 的 tag `m:"males only$"`（male:males only，男性向/全男性角色）下随机抽一本画廊、随机抽一页，把图片发到群聊或私聊。

- 群聊：默认需要 **@机器人**（可关闭）
- 私聊：直接发关键词即可
- 支持一次多张：`涩图 x3`
- 支持透传 tag：`涩图 language:chinese socks`、`涩图 -furry`
- 全部网络请求走 **插件自己的代理**，图片由插件下载后再发给 QQ —— **NapCat 不需要翻墙**

---

## 1. 安装

### 方式 A：AstrBot 面板上传（推荐）

面板 → 插件 → 安装插件 → 上传插件包 → 选择 `astrbot_plugin_eh_setu_v1.0.0.zip` → 安装。

若面板提示装依赖失败，看第 5 节排错表（`aiohttp-socks` 只到 `0.12.0`，别写 `>=2.x`）。

### 方式 B：手动放置

把整个 `astrbot_plugin_eh_setu` 目录放到 AstrBot 的 `data/plugins/` 下，然后重启：

```
data/plugins/astrbot_plugin_eh_setu/
├── main.py
├── metadata.yaml
├── _conf_schema.json
├── requirements.txt
└── README.md
```

依赖：`aiohttp` AstrBot 自带，**用 http 代理时不需要装任何东西**。只有用 socks5 代理才需要：

```bash
pip install "aiohttp-socks>=0.11.0"
```

Docker 里：

```bash
docker exec -it <容器名> pip install "aiohttp-socks>=0.11.0"
```

装完记得在插件设置里把 `proxy_url` 填好，然后用 `/eh` 自检（见第 4 节）。

---

## 2. 用之前必须知道的三件事（都是实测结论）

### 2.1 代理写法

| 写法 | 实测 |
|---|---|
| `http://127.0.0.1:7890` | ✅ 可用，且**零额外依赖** |
| `socks5h://127.0.0.1:7890` | ✅ 可用（代理端解析 DNS），需要 `aiohttp-socks` |
| `socks5://127.0.0.1:7890` | ❌ 本机 DNS 解析不到 e-hentai → `getaddrinfo failed` |
| 留空 | 直连，国内基本连不上 |

Docker：`http://172.17.0.1:7890` 或 `http://host.docker.internal:7890`。代理是否需要账号密码无所谓（实测 Clash 类代理不校验，写了也不报错）。

### 2.2 表站 / 里站

| 配置 | 是否需要 Cookie | 实测 |
|---|---|---|
| `site=e-hentai`（默认） | 不需要 | 搜索、画廊列表、单页、取图全通；tag 总数正常显示（`Found about 116,668 results.`） |
| `site=exhentai` | **必须** | 匿名访问 exhentai 一律 302 空页（0/24 成功）；带 Cookie 后与表站取到同一张图 |

里站的价值：实测里站样本里约 12% 在表站已被删（表站随机取样会撞空）。要全量就 `site=exhentai` + 填 Cookie。搜索与画廊列表页**始终走表站**（里站的列表页拿不到页内图片 token），只有取图会按 `site` 切换。

Cookie 怎么拿：浏览器 F12 → Network → 任意 e-hentai 请求 → 复制整串 `Cookie` 头，粘进设置。插件会自动只留 `ipb_member_id / ipb_pass_hash / ipb_session_id / igneous / sk` 等有用项，并丢弃跟浏览器指纹绑定的 `cf_clearance`（脚本复用必失效）。`igneous` 缺失时插件会从响应头自动补。

### 2.3 画质（这条最容易踩）

| `image_mode` | 拿到的是什么 | 条件 |
|---|---|---|
| `resample`（默认） | 单页最长边 ≤1280，几十~几百 KB（webp/jpg） | 匿名即可 |
| `original` | 整页原图，可能几 MB（页面标注见过 2139x3056 / 6.38 MiB） | **必须填 Cookie** |

实测原因：匿名表站的单页 `#img` 就是 `xres=1280` 的缩放图；页面上的原图直链 `/fullimg/...` 匿名请求会返回 HTML 而不是图片。填 Cookie 后 `#img` 直接变成 `xres=org`。所以 `image_mode=original` 而 Cookie 为空时，插件启动会在日志里警告，实际效果等同 `resample`。

QQ 提示：几 MB 的原图在 QQ 上容易被吞或触发重新压缩，想稳就用 `resample`，或给 `max_file_mb` 设个上限（例如 8）。

### 2.4 实际发给协议端的格式（实测，决定 webp 还是 jpg）

**默认 `image_format=auto` 就是「E站 给什么就发什么」，而 E站 的 `#img` 经常是 webp。** 同一会话里两组各 8 次取样：

| 模式 | 实测格式分布 |
|---|---|
| `resample`（默认） | webp 7/8、6/8（另 1/4 是 jpg） |
| `original` + Cookie | webp 6/8；另一轮是 jpg 3/4 + png 1/4 |

链路是：插件下载字节 → `Image` 组件 → AstrBot 的 aiocqhttp 适配器（`aiocqhttp_message_event.py` 第 40-48 行）把 Image 段**统一转成 `base64://` 载荷**交给 NapCat（顺带说明：所以 `image_transfer` 的 file / base64 对 NapCat 几乎等价）→ NapCat 的 `napcat-image-size` 按文件头识别（PNG/JPEG/GIF/BMP/WEBP/TIFF 都在表里）→ `UploadGroupImage` 用 `picFormat: img.picType` 上传。也就是说 **AstrBot 和 NapCat 都不转格式，webp 就原样进 QQ**。QQ 各端能不能直接显示 webp 取决于客户端版本，这部分我在这台机器上没法验证。

所以加了 `image_format`：

| 值 | 行为 | 实测代价 |
|---|---|---|
| `auto`（默认） | 原样发（多为 webp） | 体积最小 |
| `jpg` | Pillow 把 webp/png 转 JPEG（透明铺白底），QQ 最通用 | 4 张里 3/4 转成功；`original` 4/4 成功；字节和原样差不多（1.48MB vs 1.36MB） |
| `png` | 转 PNG，保留透明 | **照片体积会涨几倍**（一张 webp 转成 2.3MB PNG），别给照片用 |

`gif` 永不转换（转了就丢动画）。转码失败时插件**自动退回原格式，不会丢图**——失败几乎都因为 hath CDN 把流切断（webp 被切一半后 Pillow 连解码器都建不起来，实测 `OSError: could not create decoder object`），插件会先严格重取一次再试，仍失败就发原字节，日志里能看到 `图片流被提前切断`。

### 2.5 临时图片的文件名（配置项 `file_name_mode`）

以前落盘叫 `eh_<gid>_<page>.webp` —— 这个名字直接把 E站 画廊编号写进了文件名。现在**默认改名后再发送**：

| `file_name_mode` | 实际文件名 | 说明 |
|---|---|---|
| `camera`（默认） | `IMG_20261202_093726_e4ef.jpg` | 模仿普通相机名，后缀随机 4 位保证互不覆盖 |
| `hex` | `3c3355036b63a666.webp` | 16 位随机十六进制，像 QQ 自己保存下来的文件 |
| `keep` | `eh_4371086_2.webp` | 旧行为，便于你按 gid 对账调试；同名会自动加 `_2` 不覆盖 |

必须如实说明的边界：走 aiocqhttp（NapCat）时，AstrBot 会把 Image 段统一转成 `base64://` 再交给协议端（见 2.4），**图片文件名通常并不会传给 QQ**。名字真正会被看到的场合是：AstrBot 开了文件服务（`callback_api_base`）时的 URL、用 `File` 组件发文件、以及其他平台（Telegram 之类会带 `filename`）。所以这条改动的价值是：不往任何可见位置写来源、落盘不留可识别痕迹、以及你手工转发/另存时文件名干净。

顺带提醒：QQ 那边更容易命中审查的其实是**图片本身**和 `send_caption=true` 时那条标题文本（画廊标题常带日文/中文本名），文件名是次要的。要最保守就 `send_caption=false`（默认）。

---

### 2.6 直接发图 vs 伪造转发（配置项 `send_mode`）

`send_mode` 两个值：

| 值 | 发出去的东西 |
|---|---|
| `image`（默认） | 普通图片消息，N 张挤在一条里 |
| `forward` | 一张「聊天记录」卡片（OneBot 的 node / 合并转发），QQ 里显示成「来自 XXX 的聊天记录」，点开才看图 |

转发模式内部：图片一律走 `base64://`（**不落盘**，实测临时目录零残留），每张图一个 `Node`（`forward_layout=each`）或全部塞进一个 `Node`（默认 `single`）。卡片上显示的名字/QQ 号由 `forward_name` / `forward_uin` 决定 —— 名字随便填（默认「图集」），QQ 号留空就用机器人自己的（填别人的号只是卡片上的文本，部分协议端会校验，校验失败会退回直接发图）。

**实测到什么程度，说清楚：**

- 已实测：`Node` / `Nodes` 组件在 AstrBot v4.29.4 里存在（`astrbot/core/message/components.py` 的 `Node(content, **kwargs)` 把 `Image|Record` 自动转成 `base64://`，注释写明这是为了「跨 bot 转发时 base64 更可靠」）；`astrbot/core/platform/sources/aiocqhttp/aiocqhttp_platform_adapter.py` 见到 `Nodes` 就调 `call_api("send_group_forward_msg")`（私聊调 `send_private_forward_msg`），**所以群聊和私聊都支持，不需要 NapCat 开任何特殊功能**；旧的 `Image` 走 `call_api("send_group_message", {"file": "base64://..."})`，所以转发并不是 NapCat 专属能力。
- 未实测（也测不了，我这里没有你的 QQ）：**转发到底比直接发图少被吞多少**。这取决于对方客户端版本、图片尺寸、账号权重，属于只能你自己在群里观察的东西。插件只保证两件事：开了 `forward` 就一定走卡片；卡片构造失败或平台不认 node 段（比如 Telegram）**自动退回直接发图**，不会整条消息消失。
- 转发的真实好处是确定的：卡片里的图是内联 base64，**协议端不需要再去下载或读本地文件**，链路比 `file` 短；另外卡片里的图不会作为独立图片消息进入 QQ 的图片审核流程（它以聊天记录的附件形式存在）。至于最终能不能显示，QQ 说了算。

代价也要知道：卡片要点开才看得到图，封面只显示前几条预览；有些客户端/老版本 QQ 对 node 支持不好（这时会看到退回的直接发图）。只对 OneBot 系协议端有效（`aiocqhttp` / `onebot` / `napcat`）。

---

## 3. 触发写法

| 消息 | 效果 |
|---|---|
| 私聊 `涩图` | 发 1 张 |
| 群聊 `@机器人 涩图` | 发 1 张（默认要求 @） |
| 群聊 `涩图`（没 @） | 不触发（把 `group_need_at` 设为 false 才触发） |
| `色图` / `涩涩` | 同 `涩图`（关键词列表可改） |
| `涩图 x3` / `涩图3` / `3张涩图` | 一次 3 张，来自 3 本不同画廊 |
| `涩图 language:chinese` | 追加 tag，只要汉化本 |
| `涩图 socks solo_male` | 追加多个 tag |
| `涩图 -furry` | 排除 tag（写 `-` 或写进设置里的 `exclude_tags` 都行） |

关键词只要**包含**就触发，所以「来张涩图谢谢」也会响应。消息里的网址不会被当成 tag。

### 3.1 分类过滤（配置项 `categories`）

E站 有 10 个分类，用配置项 `categories` 开关：**列表里保留哪些就只取哪些**；把某一项从列表里删掉就不再取它；留空或写全 10 个 = 不过滤（默认）。

| 配置里写 | E站 显示名 | 位值 | `m:"males only$"` 下大约有多少本（实测，E站 自己给的约数） |
|---|---|---|---|
| `doujinshi` | Doujinshi | 2 | 45,000–46,000 |
| `manga` | Manga | 4 | 6,500 |
| `artistcg` | Artist CG | 8 | 5,000 |
| `gamecg` | Game CG | 16 | 300 |
| `image_set` | Image Set | 32 | 2,600 |
| `cosplay` | Cosplay | 64 | 90–100 |
| `asian_porn` | Asian Porn | 128 | **0**（这个 tag 下一本都没有） |
| `non_h` | Non-H | 256 | 2,600–2,800 |
| `western` | Western | 512 | 11,000 |
| `misc` | Misc | 1 | 5,500–6,000 |
| — | 不过滤合计 | 1023 | 116,668 |

- 配置里也认中文和变体写法：`同人志`、`漫画`、`欧美`、`杂项`、`非H`、`图集`、`Artist CG`（带空格）、`non-h`、`image set` 都能识别；写错的名字会被忽略并在日志里提示，不会让插件崩。
- 实现上分两层：请求里加 `&f_cats=<被排除分类的位值之和>` 让服务端过滤（实测 `f_cats=1021` 只剩 Doujinshi、`511` 只剩 Western、`1022` 只剩 Misc），再按每行的 `cn ctN` 分类标记本地校验一次，列表页的 `Category:` 兜底一次。**不能**用 `category:doujinshi` 这种 tag 写法，实测搜不到任何东西。
- 常见用法：只要汉化同人 → `categories: ["doujinshi","manga"]` + `base_tags` 加 `language:chinese`；只要欧美术画 → `["western","artistcg"]`；不要 Cosplay/杂项 → 把这两项删掉即可。
- Cosplay(90)、Game CG(300) 这类本数极少的分类在 gid 空间里很稀疏：随机游标那一页很可能一本都没有。插件会自动升级策略「随机 gid → 最新 1/4 的 gid → 该分类最新一页」，所以仍能出图，只是样本集中在近期画廊。


---

## 4. 内置指令

| 指令 | 作用 |
|---|---|
| `/eh` | 自检：打印代理、Cookie、搜索串、画质/发送/取页方式、**启用的分类与 `f_cats` 排除掩码**、tag 命中总数、首屏各行的分类、一次真实取图的 gid/页码/尺寸/体积/耗时 + 分类校验、去重记录数、临时目录 |
| `/ehclear` | 清空「已发过的画廊」记录与缓存 |
| `/ehclear` | 清空「已发过的画廊」记录与缓存 |

第一次装好请先 `/eh`，它会把代理、Cookie、tag 三个问题一次性暴露出来。

---

## 5. 配置项（`_conf_schema.json`，共 33 项）

| 键 | 默认 | 说明 |
|---|---|---|
| `site` | `e-hentai` | `e-hentai` 表站 / `exhentai` 里站（里站必须 Cookie） |
| `cookie` | 空 | 浏览器 Cookie 整串，`secret` 字段，不进日志 |
| `proxy_url` | `http://127.0.0.1:7890` | `http://`、`socks5h://`、`socks5://`、`socks4://`，留空直连 |
| `base_tags` | `["m:\"males only$\""]` | 基础搜索串，按 E站 搜索语法写，可多条 |
| `extra_tags` | `[]` | 固定追加的 tag |
| `categories` | 全部 10 类 | **分类开关**：列表里保留哪些就只取哪些，删掉一项即关闭；留空或写全 10 项 = 不过滤。认中文名（详见 3.1） |
| `keywords` | `["色图","涩图","涩涩"]` | 触发关键词 |
| `enable_group` | `true` | 允许群聊 |
| `group_need_at` | `true` | 群聊必须 @机器人（或唤醒前缀/引用机器人消息） |
| `enable_private` | `true` | 允许私聊 |
| `max_images` | `3` | 单次最多几张 |
| `image_mode` | `resample` | `resample` ≤1280 / `original` 原图（需 Cookie） |
| `image_transfer` | `file` | `file` 临时文件 / `base64` 不落盘。走 NapCat 时 AstrBot 反正会转成 `base64://`，两者几乎等价（详见 2.4） |
| `image_format` | `auto` | **发前的格式处理**：`auto` 原样（E站 多为 webp）/ `jpg` 转 JPEG（QQ 最通用）/ `png` 转 PNG（照片会胖几倍，别用）。gif 永不转 |
| `file_name_mode` | `camera` | **临时图片的文件名**：`camera` 随机相机名 `IMG_20261202_093726_e4ef.jpg` / `hex` 16 位随机十六进制 / `keep` 旧的 `eh_<gid>_<page>`（调试用）。详见 2.5 |
| `send_mode` | `image` | **`image` 直接发图片 / `forward` 伪造合并转发**（聊天记录卡片，抗吞，详见 2.6）。`forward` 失败或平台不认会自动退回 `image` |
| `forward_name` | `图集` | 卡片显示的名字（「来自 图集 的聊天记录」），随便伪装 |
| `forward_uin` | 空 | 卡片显示的 QQ 号；留空 = 机器人自己号最稳 |
| `forward_layout` | `single` | `single` 所有图放一页 / `each` 每张图一页（配 `send_caption` 时每页带标题） |
| `page_pick` | `random` | `random` 画廊内随机一页（先随机 25 页分组）/ `first` 永远第一页 |
| `min_image_kb` | `40` | 小于此体积的页视为版权页/文字页，自动换页；`0` 不筛 |
| `max_file_mb` | `0` | 单张体积上限，`0` = 不限（内部硬上限 40MB） |
| `exclude_tags` | `[]` | 排除 tag，写的时候不用带负号 |
| `send_caption` | `false` | 附带「标题 · 第 N/M 页 · gid」文本（标题可能含日文本名） |
| `dedup` | `true` | 记住已发过的 gid，存 `data/plugin_data/astrbot_plugin_eh_setu/seen_ids.json`，上限 4000 |
| `content_guard` | `true` | 只拦 `child/loli/shota/incest` 等违法题材 tag（与尺度无关），用户透传的 tag 也会被拦 |
| `stop_event` | `true` | 命中后阻止其他插件对同一条消息响应 |
| `error_notice` | `true` | 失败时发一条 `⚠️` 提示而不是沉默 |
| `max_attempts` | `8` | 换画廊重试次数（表站已删、无页链接、体积过小都会换） |
| `request_timeout` | `30` | 单请求超时（秒） |
| `api_min_interval_ms` | `300` | 请求最小间隔；E站 有自动 DoS 防护，别太激进 |
| `gid_max` | `0` | 随机 gid 上限，`0` = 自动取最新一本的 gid（实测约 437 万） |
| `temp_ttl_minutes` | `30` | 临时图片兜底清理时间（正常由 AstrBot 发送后删除） |

---

## 6. 排错

| 现象 | 原因 / 处理 |
|---|---|
| 群里发了关键词没反应 | `group_need_at=true` 时必须 @机器人；或 AstrBot 的 `wake_prefix` 设置干扰；先用私聊验证插件本身 |
| `无法连接 e-hentai.org（代理不可达？）` | 代理地址/端口错，或用了 `socks5://`（改 `socks5h://` 或 `http://`） |
| `getaddrinfo failed` | 用了 `socks5://`，本机 DNS 解析不了该域名 → 换 `socks5h://` |
| `ModuleNotFoundError: aiohttp_socks` | 用 socks 代理需要 `pip install "aiohttp-socks>=0.11.0"`；或改用 `http://` 代理 |
| 面板装依赖报 `PipInstallError: Installation failed with error code 1` | ①版本约束写错（`aiohttp-socks` 最高 `0.12.0`）②`externally-managed-environment` → 设置里 `pip_install_arg` 填 `--break-system-packages` ③索引连不上 → 改 `pypi_index_url` 或在 `pip_install_arg` 加 `--proxy` |
| 一直 `⚠️ E站取图失败：候选画廊都被 dedup 跳过了` | `dedup` 记满了小范围 tag；`/ehclear` 清空，或加宽 `base_tags` |
| 收到的图很小/是文字页 | 提高 `min_image_kb`（例如 80） |
| 群里收到黑图或收不到图 | 原图太大被 QQ 吞：`image_mode=resample`，或给 `max_file_mb` 设上限 |
| 图能收到但要下载才能看 / 某些客户端显示成空白 | 多半是 webp：把 `image_format` 改成 `jpg` 再试（详见 2.4） |
| 日志一直出现 `图片流被提前切断` | hath CDN 经代理常少发 3-5% 字节，属正常，插件会按已收到的部分发送；开了 `image_format=jpg` 时它还会严格重取一次，仍失败就退回原格式（图不会丢） |
| 想按画廊号对账 / 担心文件名被审查 | 默认已是随机相机名（见 2.5）；调试要旧名字才把 `file_name_mode` 改 `keep`。真正更容易触发审查的是图片本身和 `send_caption=true` 的标题文本，文件名是次要因素 |
| 收不到图但日志说发送成功 | NapCat 与 AstrBot 不同机 → `image_transfer=base64` |
| `site=exhentai` 全部失败 | Cookie 没填或已失效（里站匿名一律 302 空页） |
| 首次取图很慢（十几秒） | 随机取样撞上空画廊会换本，正常；想快就 `page_pick=first`、`min_image_kb=0`、`max_attempts` 调小 |
| 被 E站 拦（DoS-Guard / Auto-Moderation） | 提高 `api_min_interval_ms`（例如 800），降低 `max_images` |
| 只开了某个分类却一直「没有结果」 | 该分类在本 tag 下本数极少或为 0（实测 `m:"males only$"` 下 Cosplay 90 本、Asian Porn 0 本）。先 `/eh` 看「总数」和「首屏分类」，再加宽分类或换 `base_tags` |
| 分类写了中文名没生效 | 名字认不认看日志里的 warning；可用 `doujinshi/manga/artistcg/gamecg/image_set/cosplay/asian_porn/non_h/western/misc`，中文名与带空格写法也支持 |

---

## 7. 实现要点（为什么这么设计）

1. **官方 API 不能搜索。** `https://api.e-hentai.org/api.php` 只接受 `gdata` 和 `gtoken` 两个 method（其余一律 `Unsupported method provided`），只能按已知 `gid` 反查元数据。所以搜索走搜索页 HTML。
2. **随机取样用 gid 游标。** 搜索页的 `f_page=<N>` 已被服务器忽略（实测 0/1/5/100/500/1000/2000 返回完全相同的第一本），分页只剩游标制：`&next=<gid>` 取「gid 之前」的 25 本，`&prev=<gid>` 取之后，`&prev=1` 是最后一页。于是随机 `gid ∈ [4132, gid_max]` + `&next=gid` = 一次请求拿到 25 本随机画廊。
3. **画廊列表页与搜索页一律匿名表站请求。** 带 Cookie 时列表页不再给出 `/s/<ptoken>/<gid>-<page>` 链接（实测 `hl=1`、`p=2`、`inline_set=dm_l/dm_e/dm_m`、`act=lowres` 全都 0 条链接），而单页 `/s/` 请求才带 Cookie 才能拿原图。
4. **>25 页的画廊先随机分组。** 列表页每 25 页一组（`/g/{gid}/{token}/{group}/`），`page_pick=random` 时先随机分组再随机页，避免永远只从前 25 页里取。
5. **图片由插件下载。** 直接给 QQ 端一个 hath.network 的 URL，NapCat 抓不到（它通常没有代理），所以统一 `Image.fromFileSystem` / `Image.fromBytes`（老版本 AstrBot 自动回退 `fromBase64`）。
6. **`m:"males only$"` 的语义。** 它是 tag `male:males only` 的精确匹配（画廊 tag 里显示为 `m:males only`），不是 E站的某个「分类」。
7. **hath CDN 经常少发几个百分比的字节。** 实测经代理下载时，约一半的图会出现 `ContentLengthError`（例如 123476 字节只收到 118260）。插件不会因此反复重试整本画廊，而是保住已收到的部分（≥90% 或 ≥32KB）直接发送并在日志里 `[warn] 图片流被提前切断`；若是原图模式还会自动退回匿名缩放图再试一次。日志里出现这条 warn 是正常现象，不是配置错误。
8. **分类过滤走 `f_cats` 掩码，不走 tag。** 搜索 URL 加 `&f_cats=<被排除分类的位值之和>`，掩码是「排除」语义（只留 Doujinshi → `1021`；只留 Western → `511`；只留 Misc → `1022`；`1023` 与 ≥2046 会被服务器忽略 = 不过滤）。实测 `tag` 写法 `category:doujinshi` 搜不到任何东西。除此之外，插件还会读每行的 `cn ctN` 分类标记本地校验一次、并用列表页的 `Category:` 兜底一次，防止服务端漏网。
9. **稀疏分类会升级取样策略。** `&next=<gid>` 的语义是「取 gid 小于游标的最近 25 本命中」，所以本数少的分类（Cosplay 在本 tag 下只有 90 本）在低位 gid 处整页为空（实测 `cursor=1000059` → 0 行）。插件按「随机 gid → 最新 1/4 的 gid → 该分类最新一页（不带 `&next`）」三级重试，最多三次；Asian Porn 与 `male:males only` 组合实测为 0 本，这种组合会直接报「没有结果」而不是空回复。

---

## 8. 免责

插件只按 tag 随机取图，不做年龄/真实性判断。`content_guard` 只拦明确的违法题材 tag，**默认开启**；请自行确认所在地的法律法规与所在群组的规则。QQ 对 NSFW 图片有风控，后果由使用者承担。
