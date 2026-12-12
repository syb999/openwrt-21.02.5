local m, s, o

m = Map("aivideo", "AI 视频生成",
	"本机模型把小说/想法扩成分镜，再由本机直接调即梦出片。" ..
	"<br/>即梦登录态（sessionid）不在这里填：去「账号」页添加，支持多个账号轮换；" ..
	"文件存在 /etc/aivideo/accounts/（600），不进配置、不进源码。")

-- ---------------- 本地模型 ----------------
s = m:section(NamedSection, "llm", "llm", "本地模型（写分镜 / 小说转分镜）")
s.anonymous = false
s.addremove = false

o = s:option(ListValue, "backend", "后端类型")
o:value("auto", "自动：先探 rkllm(8095) 再探 llama.cpp(8090)")
o:value("rkllm", "固定 rkllm（luci-app-rkllm，8095）")
o:value("llama", "固定 llama.cpp（luci-app-llama，8090）")
o.default = "auto"
o.description = "两种后端都是 OpenAI 兼容的 /v1/chat/completions，用哪套都行。自动模式谁先应答用谁。"

o = s:option(Value, "host", "模型服务地址")
o.datatype = "host"
o.default = "127.0.0.1"
o.rmempty = false
o.description = "模型服务和 LuCI 在同一台板子上时保持 127.0.0.1。"

o = s:option(Value, "port", "端口")
o.datatype = "port"
o.default = "8095"
o.rmempty = false
o.description = "rkllm 默认 8095，llama.cpp 默认 8090。自动模式只把它当作首选探测端口。"

o = s:option(Value, "model", "模型名")
o.description = "留空＝自动从 /v1/models 取。rkllm 常见 qwen3-4b_w4a16_rk3576；llama.cpp 填你的 gguf 名。"

o = s:option(Value, "key_file", "API Key 文件路径")
o.datatype = "file"
o.description = "模型服务需要鉴权时填 key 文件绝对路径（rkllm 常见 /etc/rkllm.key）；" ..
	"留空表示不鉴权。密钥只留在设备文件里，不进 uci、不进 ipc。"

o = s:option(Value, "max_tokens", "单次生成上限（tokens）")
o.datatype = "range(128,2048)"
o.default = "320"
o.description = "4B 模型约 2 tokens/秒：320 大约 2 分钟内出稿；越大越慢。小说转分镜会再按每段镜头数自动收紧。"

o = s:option(Value, "timeout", "模型请求超时（秒）")
o.datatype = "range(30,900)"
o.default = "300"
o.description = "单次调用最多等多久，超时按失败处理（不会扣视频积分）。"

-- ---------------- 出片 ----------------
s2 = m:section(NamedSection, "video", "video", "出片（本机直连即梦）")
s2.anonymous = false
s2.addremove = false

o = s2:option(ListValue, "model", "视频模型")
o:value("3.0-fast", "3.0 Fast（5 秒约 10 积分，最省）")
o:value("3.0", "3.0 标准")
o:value("3.0-pro", "3.0 Pro")
o:value("1.5-pro", "1.5 Pro")
o.default = "3.0-fast"
o.description = "免费额度下建议 3.0 Fast：速度快、单价低。其它模型可能更贵或需要会员。"

o = s2:option(ListValue, "ratio", "画幅")
o:value("16:9")
o:value("9:16")
o:value("1:1")
o:value("4:3")
o:value("21:9")
o.default = "16:9"
o.description = "分镜里用 @ratio 可按镜头覆盖。用了首帧参考图时，画幅要和图片比例接近，否则上游报 18062。"

o = s2:option(ListValue, "duration", "每镜头时长（秒）")
o:value("5")
o:value("10")
o.default = "5"
o.description = "分镜里用 @duration 可按镜头覆盖。10 秒大约双倍积分。"

o = s2:option(Value, "cost_unit", "5 秒镜头积分成本（估算）")
o.datatype = "range(1,999)"
o.default = "10"
o.description = "只用于「余额够不够跑下一个镜头」的前置判断，真实扣费以上游为准。"

o = s2:option(Value, "daily_credits", "每日免费积分（估算）")
o.datatype = "range(1,9999)"
o.default = "60"
o.description = "只用于页面估算「这么多镜头 ≈ 几天额度」。即梦官方每天给的额度会有变化，按你账号实际填。"

o = s2:option(Value, "acct_gap", "切换账号间隔（秒）")
o.datatype = "range(0,86400)"
o.default = "600"
o.description = "换到另一个账号前先等这么久（实际带 ±20% 随机抖动），降低被风控的概率。默认 10 分钟。"

o = s2:option(Value, "task_gap", "同账号镜头间隔（秒）")
o.datatype = "range(0,3600)"
o.default = "30"
o.description = "同一个账号连续出片之间停顿，避免秒级连发。默认 30 秒。"

o = s2:option(Value, "keep_count", "产物保留个数")
o.datatype = "range(1,999)"
o.default = "20"
o.description = "每次队列跑完自动清理，只留最新 N 个 mp4。"

o = s2:option(Value, "keep_days", "产物保留天数")
o.datatype = "range(1,365)"
o.default = "14"
o.description = "超过 N 天的产物（含参考图）自动删除。"

o = s2:option(Value, "ref_keep", "参考图保留个数")
o.datatype = "range(1,99)"
o.default = "10"
o.description = "主角参考图只留最新 N 张。"

o = s2:option(ListValue, "dryrun", "试运行（不提交、不扣积分）")
o:value("0", "关闭（正常出片）")
o:value("1", "开启（只构造请求、做参数校验）")
o.default = "0"
o.description = "没积分时用来验证队列/清理/参考图链路，不会调用上游、不会花额度。"

-- ---------------- 小说转分镜 ----------------
s3 = m:section(TypedSection, "novel", "小说转分镜")
s3.anonymous = true
s3.addremove = false

o = s3:option(Value, "chunk_chars", "每次送模型字数上限")
o.datatype = "range(100,2000)"
o.default = "800"
o.description = "严格限制每次塞给本地模型的正文长度：按自然段切块，一块不超过这个字数。" ..
	"越大越省调用次数，但单次更容易超时；4B 模型建议 300~800。"

o = s3:option(Value, "shots_per_chunk", "每段生成镜头数")
o.datatype = "range(1,20)"
o.default = "8"
o.description = "每块正文要求出几个镜头。还会按它自动收紧 tokens（每镜头约 90）。"

o = s3:option(Value, "max_shots", "单本小说镜头总上限")
o.datatype = "range(1,2000)"
o.default = "400"
o.description = "防止长篇一次跑到天亮：达到上限就停在 partial，随时点「继续转换」接着来。"

return m
