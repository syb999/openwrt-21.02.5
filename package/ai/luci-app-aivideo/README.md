# luci-app-aivideo

LuCI 里的「AI 视频生成」：一句想法 → 本机模型写分镜 → **本机直接出片**（不依赖外部服务器）→ 页面内播放/下载。

## 结构

```
Makefile
luasrc/controller/aivideo.lua          菜单：服务 → AI 视频生成
luasrc/model/cbi/aivideo/settings.lua  LuCI 内配置页（登录可用时）
luasrc/view/aivideo/main.htm           LuCI 内的主页面
root/etc/config/aivideo                uci 默认值（不含任何凭据）
root/www/aivideo.htm                   免登录页（主入口，自带设置面板）
root/www/cgi-bin/aivideo               CGI（cfg/test/set/sess/idea/gen/job/outs/quota）
root/usr/lib/aivideo/gen.py            本机出片实现（python3 标准库直连即梦）
root/usr/share/rpcd/acl.d/...          ACL
```

## 为什么免登录页

RK35XX 刷完 root 常没密码，LuCI 直接拒绝登录。主入口是 `http://<板子IP>/aivideo.htm`：
CGI 不校验 session，设置也做在页面内（`op=set` 写 uci，`op=sess` 写登录态文件），完全不依赖 LuCI 登录。

## 出片在本机完成

不再有"出片服务地址"这一项。流程：

    浏览器 → /cgi-bin/aivideo?op=gen → 后台作业
                                     → /usr/lib/aivideo/gen.py（python3）
                                        ├─ POST /mweb/v1/aigc_draft/generate   提交任务
                                        ├─ POST /mweb/v1/get_history_by_ids    轮询（20/42/45 处理中，21/50 完成，30 失败）
                                        ├─ POST /mweb/v1/get_local_item_list   取下载地址（会员才有无水印原片）
                                        └─ 下载到 /www/aivideo_out/<名字>.mp4

- 每镜头一个后台作业，`/tmp` 被清或重启后 `op=job` 返回 `state:"lost"`，页面提示重做，不会无限转圈
- 产物存在本机 `/www/aivideo_out`，由 uhttpd 直接提供播放/下载
- 免费账号导出的片子右下角带「即梦AI」水印（`watermark_type=3`，`origin_video=null`），
  会员账号才会拿到无水印原片；代码已优先挑非水印地址，没有就退回

## 弹窗登录即梦（自动截获 sessionid）

- 「账号」页和 `/aivideo.htm` 第 4 段有「登录即梦（弹窗）」按钮：点击后新窗口打开
  路由器反向代理的即梦登录页（`http://<板子IP>:8088/ai-tool/login`），在页面里正常用
  手机验证码/即梦支持的登录方式登录即可
- 代理脚本 `/usr/lib/aivideo/jmlogin_proxy.py`（标准库，HTTP→HTTPS）会把登录页里的
  接口请求继续转发到 jimeng.jianying.com；上游响应的 `Set-Cookie` 中的 `sessionid`
  在代理端截获并写入 `/tmp/aivideo/jmlogin/<token>.sid`（600），同时做 `document.cookie`
  写入兜底捕获
- 页面每 2.5 秒轮询 `op=jmlogin_poll`，拿到 sessionid 后自动校验积分、创建账号
  （`/etc/aivideo/accounts/<id>.sess`），成功后自动关闭登录窗口并刷新账号列表
- 代理默认监听 8088，空闲 15 分钟自动退出；再次点击会先停掉旧代理；弹窗被浏览器
  拦截时页面会提示允许弹窗
- 登录代理只用于登录，不代理出片接口；账号备注名取账号页上方「备注名（可选）」输入框

## 登录态（只在设备上，不进包）

- 页面「设置 → 即梦 sessionid」粘贴，`op=sess` 写到 `/etc/aivideo/sessionid`（目录 700，文件 600）
- 不写进 uci、不写进源码、不在 ipk 里；读取时由环境变量传给 `gen.py`，命令行 argv 里不出现
- 过期就在 PC 浏览器登录 jimeng.jianying.com 重新拿 sessionid，再粘一次
- 校验：保存时会立刻查一次积分，失败会直接报错

## 模型后端：rkllm 和 llama.cpp 都支持

| backend | 行为 |
|---|---|
| `auto`（默认） | 探 8095(rkllm) → 8090(llama.cpp)，谁先答应用谁 |
| `rkllm` | 只探 8095（luci-app-rkllm） |
| `llama` | 只探 8090（luci-app-llama） |

模型名留空时自动从 `/v1/models` 取；key 文件填本机路径（rkllm 常见 `/etc/rkllm.key`），留空不鉴权。

## 实现要点 / 坑

- 板上**没有 setsid、也没有 timeout**：长任务用双 fork（`( ... & )`）脱离 uhttpd 进程组；
  `timeout` 只能靠 python 自己的等待上限
- 作业结果先写 `$ID.tmp` 再 `mv`，否则轮询读到空文件
- `get_history_by_ids` 返回的 `data` 是 `{history_id: record}`，不是 `history_list`
- 分镜 tokens 默认 900：4B 模型约 2 tok/s，加上长系统提示词的预填充，约 8~12 分钟；旧默认 320 会把每个镜头的画面描述截得很短
- 默认 `llm.timeout=1200` 秒：900 tokens + 长提示词预填充会超过旧的 300 秒超时；分镜作业不会再被 5 分钟掐断
- 提示词模板：`/usr/lib/aivideo/idea_prompt.txt`（一句想法→分镜）和 `novel_prompt.txt`（小说→分镜），
  要求每个镜头 110~170 字，写清主体/服装材质/表情、连续动作、环境层次、镜头景别+机位+运镜、光影色调、风格画质，
  并锁定同一人物外貌服装和统一画风；不要字幕/文字/水印/解释
- 小说默认每段 4 镜（`novel.shots_per_chunk`），配 900 tokens 时每镜约 180 token 预算，避免描述过短
- 显式选 `llama`/`rkllm` 时用固定端口 8090/8095，`llm.port` 只在 `auto` 下作为首选候选

## HTML / 输入安全

- 页面无 `innerHTML` 拼串，全部 `createElement` + `textContent`
- sessionid 输入框 `type=password`，回显为空；服务端校验 `^[A-Za-z0-9_%-]{16,128}$`
- 产物文件名只允许 `[0-9A-Za-z._\u4e00-\u9fa5-]`，只渲染 `.mp4`
- 设置字段逐项白名单（backend/端口/tokens/模型/画幅/时长），非法直接拒绝且只写显式提交的字段
- 免登录页带 CSP：`default-src 'self'`、`media-src 'self'`（成片同源）、`base-uri/form-action` 关闭

## 系列模式（每天免费积分刷新后自动续跑）

- 分镜脚本入队后由后台守护 `/usr/lib/aivideo/runner.sh`（procd 服务 `aivideo`）照看
- 每个镜头跑之前先查一次余额（走 `gen.py quota`，免费）；余额不够就不提交，
  作业状态置 `waiting`（页面显示「等待积分（明天自动续跑）」），**不扣也不报错**
- 守护每 20 秒扫一次队列、每 5 分钟查一次余额；积分恢复（次日 0 点后赠送）时
  自动把 `waiting` 改回 `pending` 继续跑，直到整条系列做完
- 上游返回 `1006 积分不足` 也会被识别成 `waiting`，不会当成硬失败
- 单镜头成本按 `video.cost_unit`（默认 10）算，10 秒翻倍；估算只用于"够不够跑一条"的前置判断，
  真实扣除以上游为准
- 状态：`pending` 排队 / `running` 执行中 / `waiting` 等待积分 / `done` 完成 / `error` 失败
- 关掉页面、重启路由器都不影响（队列落在 `/etc/aivideo/queue/`，服务开机自启）

## 多账号与节奏控制（防风控）

- 账号存在 `/etc/aivideo/accounts/<id>.sess`（600）+ `<id>.json`（记 last_used / last_balance），不进 uci、不进 ipk
- 每个镜头跑之前查所有账号余额，在「够本镜头」的账号里挑**最久没用过**的，自然轮换
- `video.acct_gap`（默认 600 秒）：换到另一个账号前的等待
- `video.task_gap`（默认 30 秒）：同账号连续出片之间的停顿
- 两者都带 ±20% 随机抖动（`jit_sleep`），不是死板整点
- 等待记录写进作业 JSON 的 `waits[]` 和 `note`，页面会显示「已累计等待 N 秒（防风控）」
- 余额不够 → `waiting`；`runner.sh` 每 5 分钟查一次，任一账号积分恢复就自动续跑
- `gen.py quota` 现在把 `ret != 0`（例如 1015 登录失效）报成 `ok:false`，不会再把死号当 0 余额账号用

## 小说 → 分镜（本机模型）

- 页面第 5 段：粘贴正文或选 `.txt`（浏览器本地读入，不上传服务器），填小说名/每段字数/每段镜头数/总镜头上限
- 落盘：`/etc/aivideo/novels/<id>.txt`（600）、`<id>.json`（进度）、`<id>.script`（生成结果）
- `/usr/lib/aivideo/novel.py` 按段落切块，**每次只送一个 chunk**（上限 `chunk_chars`，默认 800 字），
  `max_tokens` 取 `min(llm.max_tokens, max(360, 每段镜头数*180))` —— 输入输出两头都卡死，同时保证每个镜头的描述预算
- 系统提示带完整 2 镜头示例，要求 `# 镜头N 标题 / @ratio / @duration / 110~170 字描述`；解析出的镜头数不足时自动重试一次
- 断点续跑：进度写 `next_chunk`，设备重启/中断后点「继续转换」从断点接上
- 编号跨段连续（`norm(shots, prev_shots)`），标题为空或只有「镜头N」时用描述前 6 字兜底
- 时长预估：镜头数 × 5 秒；天数预估 = ceil(镜头数 / floor(daily_credits / cost_unit))
- 生成好点「载入脚本」直接进第 3 段的分镜框，再点「本机出片」入队，就是全自动链路

## 源码与账号数据分离

- 源码、模板、README 和提示词文件不包含任何 sessionid、手机号、user_id、cookie 或账号文件；
  账号只存在于设备运行时 `/etc/aivideo/`（`/etc/aivideo/accounts/*.sess`、可选 `/etc/aivideo/sessionid`）
- 登录代理只在运行时 `/tmp/aivideo/jmlogin/` 写临时 sid 文件，轮询建号后立即删除
- 打包前可 `find package/ai/luci-app-aivideo -name __pycache__ -prune -exec rm -rf {} +` 清理本地缓存
