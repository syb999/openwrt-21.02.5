# luci-app-llama → luci-app-rkllm 插件移植

框架已经从 luci-app-llama 的 C agent 复制过来，只把路径/模型换成 rkllm：

- `agent-c`：`/opt/rkllm/agent/agent-c`（模型/端口从 `/etc/config/rkllm` 读，CGI 用环境变量传给子进程）
- `cgi`：`/www/cgi-bin/rkllm_agent`
- 插件目录：`/opt/rkllm/agent/plugins/*.so`
- 工作目录：`/tmp/rkllm_agent`
- 产物归档：`/opt/rkllm_output/<日期>/<插件>/`

## 状态

已移植并编译（16 个插件 + 框架/工具）：

| 插件 | 状态 | 依赖/说明 |
|---|---|---|
| sys | ✅ | 无 |
| net | ✅ | busybox nc/nslookup |
| netcap | ✅ | tcpdump |
| owrt | ✅ | iwinfo、iw |
| sysmon | ✅ | 无 |
| math | ✅ | 无 |
| table | ✅ | 无 |
| batch | ✅ | 无 |
| jsonq | ✅ | /usr/bin/jq |
| curl | ✅ | /usr/bin/curl + /opt/rkllm/agent/curl_loop.py |
| image | ✅ | realesrgan-rk3566；demoire.py 装到 /opt/rkllm/agent |
| doc | ✅ | /opt/ppocr + python-docx/pptx/pypdf/openpyxl/pillow |
| music | ✅ | ffmpeg-rkrga + /opt/ppocr；OMR 资产在 /opt/rkllm/omr |
| video | ✅ | desub-rk3566 + sr-rk3566 + ffmpeg-rkrga；desub_fill/mediad 在 agent |
| voice | ✅ | tts-rk3566；ASR 运行时自带在 /opt/rkllm/asr |
| browser | ✅ | chromedriver + chrome-headless-shell + python3-selenium |

训练/模型转换类功能全部跳过。

语音识别模型不预置：页面/API 下载后放 `/opt/rkllm/asr/models/<name>/`；ASR 二进制 `/opt/rkllm/asr/asr_sherpa` 由本包安装，`lib` 指向 `/opt/tts-rk3566/lib`。

## 其他 ai/ 包的依赖审计

结论：**不要直接把 luci-app-llama 依赖进来**；ai/ 下大部分运行时包是通用路径，只有少量东西要单独适配。

| 插件 | 用到的外部包/路径 | 处理 |
|---|---|---|
| sys/net/sysmon/math/table/batch/jsonq/curl | 无 ai/ 包；curl 只用 /usr/bin/curl | 不需新包 |
| netcap | /usr/bin/tcpdump | 已加 +tcpdump |
| owrt | /usr/bin/iwinfo、/usr/bin/iw | 已加 +iwinfo +iw |
| image | realesrgan-rk3566（/opt/realesrgan） | 直接复用；插件里 `/opt/llama/agent/demoire.py` 回退要删掉 |
| video | desub-rk3566、sr-rk3566、ffmpeg-rkrga、字体、/opt/rkllm/agent/desub_fill | 运行时包复用；desub_fill 源码搬进 rkllm agent；sr 脚本里 `/opt/llama/out` 只是输入搜索候选，插件显式传路径，不用改包 |
| voice | tts-rk3566（/opt/tts-rk3566）；ASR 运行时已自带 | 直接复用；asr_sherpa 装 `/opt/rkllm/asr/`，lib 软链到 tts |
| doc | rk35xx-npu-ocr（/opt/ppocr）+ python-docx/python-pptx | OCR 复用；python 包按需加，不需要新 ai 包 |
| music | ppocr（简谱）；OMR 资产 | 已把 omr_detect + best.rknn 装到 `/opt/rkllm/omr/`，不另做包 |
| browser | chromium/selenium（/opt/chrome-root） | 已接；依赖 chromedriver + chrome-headless-shell + python3-selenium |

另外两个脚本要跟着 agent 走，不要做独立包：

- `/opt/rkllm/agent/desub_fill`（video 去字幕逐帧修复）
- `/opt/rkllm/agent/mediad`（8091 端口，支持 HTTP Range 的视频播放服务；由 rkllm-runtime init 启动）
- `/opt/rkllm/agent/demoire.py`（image 去摩尔纹，realesrgan 包也有同名文件，优先用包里的）
- `/opt/rkllm/agent/meeting_minutes.py`、`minutes_run.sh`、`curl_loop.py`（voice/curl 后台脚本）
- `/opt/rkllm/asr/asr_sherpa`、`/opt/rkllm/omr/omr_detect`（随主包安装，不单独打 ai 包）

## 编译产物

```sh
make package/ai/npu/luci-app-rkllm/compile V=s
# bin/packages/aarch64_cortex-a53/base/luci-app-rkllm_3.1.8_aarch64_cortex-a53.ipk
```

ipk 里已核对包含：

- `/opt/rkllm/agent/agent-c`
- `/opt/rkllm/agent/plugins/{sys,net,netcap,owrt,sysmon,math,table,batch,jsonq,curl,image,doc,music,video,voice,browser}.so`
- 插件停用名单改为 `/etc/rkllm.plugoff`（不再和 llama 共用）
- 会议/长录音链路彻底改 rkllm：`uci get rkllm.main.*`、`/etc/init.d/rkllm`、`pidof rkllm-server`、默认端口 8095
- py_browse.h 的截图/脚本目录改 `/tmp/rkllm_agent`，browser 截图能被 `?file=` 找到
- batch 插件优先读框架注入的 `_host/_port/_model`，rkllm 端口不是 8090 也不会跑错
- `/opt/rkllm/agent/{curl_loop.py,meeting_minutes.py,minutes_run.sh,desub_fill,desub_shot,mediad,memstat.sh,demoire.py}`
- `/opt/rkllm/asr/asr_sherpa`、`/opt/rkllm/omr/`、`/opt/rkllm/simhei.ttf`
- 源码：`omr_rknn.c`、`rknn_api.h`、`tools/asr_sherpa.c`、`media.c`、`desub_shot.c`、`memstat.sh` 已同步
- `src/README.md` 已按 rkllm 路径重写
- `src/tests/` 已从 llama 搬迁并批量替换为 rkllm 路径（`/opt/rkllm`、`/tmp/rkllm_agent`、`/cgi-bin/rkllm_agent`、`rkllm.htm`）
- `/www/cgi-bin/rkllm_agent`
- 原有 `/www/cgi-bin/rkllm`、`/www/rkllm.htm` 不动

## 前端

`/rkllm.htm` 已接 Agent 模式（2.1.0）：

- 右上角新增「Agent 插件」按钮（机器人图标，点亮表示开启）
- 开启后输入框的请求走 `/cgi-bin/rkllm_agent`：后台 agent + 插件，不再是纯聊天
- 结果按插件卡片显示：answer/value、错误、下载文件链接
- 运行中「停止」按钮会调 `?stop_job=1` 终止 agent 任务
- 普通模式仍直连 `/v1/chat/completions` 流式聊天
- curl/jq 结果卡片里有「🔁 循环匹配新请求」：字段自动填、`{{id}}` 高亮、后台进度、可中止、JSON+CSV 下载
- 右上角回形针按钮：文件上传到 `/tmp/rkllm_agent/uploads/`，>5MB 自动 4MB 分片；上传后路径自动填进输入框
- 右上角麦克风按钮：TTS 合成（音频播放/下载）+ ASR 模型列表（下载/设为当前/卸载，带进度轮询）
- 右上角 JSON/表格按钮：探测结构、导出表格+CSV、按路径取一段、自定义 jq 表达式；结果直接显示并给下载
- 右上角插件按钮：列出全部插件，勾选启停；保存写 `/etc/rkllm.plugoff`，下次任务生效
- 语音面板里新增「会议记录」：填音频路径/上传后开始转写，实时看阶段+进度+转写预览，完成下载纪要 MD/DOCX 和转写稿，可中止
- 新增「PPT/Word/PDF」按钮：AI 从零生成（主题/类型/四种风格/页数）或把现有 Markdown 直接交给 doc 插件生成文件（style=project/tutorial/art/report）
- 新增「视频」按钮：竖屏/压缩/转封装/黑白特效/截取，结果卡片自动进度条
- 新增「图片」按钮：修复/放大、去摩尔纹、去阴影、OCR 识别文字，结果直接预览+下载
- 新增「网页」按钮：自动填账号密码登录、探测登录框/按钮/验证码、返回截图/cookie/curl
- 新增「表格」按钮：CSV/TXT 按列排序取 TOP N（走 table 插件）
- 顶部输出占用统计：/opt/rkllm_output + /opt/rkllm/out 的总 MB/文件数，最近 3 天分项，点击刷新
- 插件启停面板显示每个插件的用途描述（来自 agent ?env=1）
- 插件卡片支持截图预览（shot_before/shot_after/image/shots）和音频播放（mp3/wav/ogg/m4a）
- video 异步任务卡片自动轮询 `?vprog=`，显示百分比并在完成后给下载链接
- video 结果优先走 mediad:8091 `<video>`（可拖进度），8091 不可用时回退 cgi 下载链接
- video 结果带 `src` 时显示「原片 / 处理后」双播放器对比
- 上传图片后直接给修复/去摩尔纹/去阴影/OCR 快捷卡片；上传音频后给转文字/会议纪要快捷卡片
- 支持 `$行内$` / `$$块级$$` LaTeX 轻量渲染，含 frac/sqrt/上下标和常见数学符号
- TTS 面板支持从自定义 URL 安装 tar 模型包，带进度
- 视频面板新增「按镜头去字幕（desub_shot）」：scan 找镜头底板，apply 回填，支持长视频后台任务

## 注意

- 这是原 C agent 的移植，模型调用仍然是 `/v1/chat/completions`；rkllm-server 的上下文比 llama 小，工具表/提示词后续要按 rkllm 的 ctx 再压一版。
- 插件是 aarch64 .so，和 luci-app-llama 的插件二进制不能混用。
- 前端 `/rkllm.htm` 已经接 agent/job/文件下载、TTS 模型下载（含进度）、ASR 模型下载/切换、会议记录、插件启停等。
