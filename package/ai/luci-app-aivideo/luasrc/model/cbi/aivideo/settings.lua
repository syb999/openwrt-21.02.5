local m, s, o

m = Map("aivideo", "AI 视频生成",
	"本机模型把一句想法扩成分镜，再由本机直接调即梦生成视频。" ..
	"登录态保存在 /etc/aivideo/sessionid（600），不写进配置和源码；" ..
	"API Key 也只从文件读。")

s = m:section(NamedSection, "llm", "llm", "本地模型（写分镜）")
s.anonymous = false
s.addremove = false

o = s:option(ListValue, "backend", "后端类型")
o:value("auto", "自动（rkllm 8095 → llama.cpp 8090）")
o:value("rkllm", "只用 rkllm (luci-app-rkllm)")
o:value("llama", "只用 llama.cpp (luci-app-llama)")
o.default = "auto"
o.description = "两种后端都是 OpenAI 兼容的 /v1/chat/completions；auto 时按端口探测。"

o = s:option(Value, "host", "模型服务地址")
o.datatype = "host"
o.default = "127.0.0.1"
o.rmempty = false

o = s:option(Value, "port", "端口")
o.datatype = "port"
o.default = "8095"
o.rmempty = false

o = s:option(Value, "model", "模型名")
o.description = "留空则从 /v1/models 自动取；rkllm 常见 qwen3-4b_w4a16_rk3576，llama.cpp 常见 gguf 名。"

o = s:option(Value, "key_file", "API Key 文件")
o.datatype = "file"
o.description = "填本机的 key 文件路径（例如 rkllm-server 生成的那个）；留空表示不鉴权。密钥只在设备上，不进源码。"

o = s:option(Value, "max_tokens", "分镜 token 上限")
o.datatype = "range(128,2048)"
o.default = "420"

o = s:option(Value, "timeout", "模型超时（秒）")
o.datatype = "range(30,900)"
o.default = "300"

s2 = m:section(NamedSection, "video", "video", "出片（本机直连即梦）")
s2.anonymous = false
s2.addremove = false

o.datatype = "string"
o.default = ""
o.rmempty = false
o.description = "跑即梦流水线的那台机器，例如 http://<出片机IP>:18086（webui.py）。"

o = s2:option(ListValue, "model", "视频模型")
o:value("jimeng-video-3.0-fast", "3.0 Fast（10 积分/5 秒）")
o:value("jimeng-video-3.0", "3.0 标准")
o:value("jimeng-video-3.0-pro", "3.0 Pro")
o.default = "jimeng-video-3.0-fast"

o = s2:option(ListValue, "ratio", "画幅")
o:value("16:9")
o:value("9:16")
o:value("1:1")
o.default = "16:9"

o = s2:option(ListValue, "duration", "时长（秒）")
o:value("5")
o:value("10")
o.default = "5"

o = s2:option(Value, "keep_count", "产物保留个数")
o.datatype = "range(1,999)"
o.default = "20"

o = s2:option(Value, "keep_days", "产物保留天数")
o.datatype = "range(1,365)"
o.default = "14"

o = s2:option(Value, "ref_keep", "参考图保留个数")
o.datatype = "range(1,99)"
o.default = "10"

o = s2:option(ListValue, "dryrun", "试运行（不提交、不扣积分）")
o:value("0", "关闭")
o:value("1", "开启：只构造请求")
o.default = "0"
o.description = "开启后出片只做参数校验和请求构造，不调上游、不消耗积分，用于验证队列/清理流程。"

return m
