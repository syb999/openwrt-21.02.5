local m, s, o
local sys = require "luci.sys"
local fs  = require "nixio.fs"

m = Map("rkllm", translate("RKLLM NPU Service"),
	translate("Large language model inference on the Rockchip NPU. The service "
		.. "loads the .rkllm model once and exposes an OpenAI-compatible HTTP "
		.. "API (/v1/chat/completions) that other pages and clients can use."))

-- ------------------------------------------------------------------ status
s = m:section(NamedSection, "main", "rkllm", translate("Status"))
s.anonymous = true
s.addremove = false

local running = (sys.call("ps | grep -q '[r]kllm-server'") == 0)

o = s:option(DummyValue, "_status", translate("Service state"))
o.rawhtml = true
o.cfgvalue = function()
	if running then
		return '<span style="color:#2e7d32;font-weight:bold">' ..
			translate("RUNNING") .. "</span>"
	end
	return '<span style="color:#c62828;font-weight:bold">' ..
		translate("STOPPED") .. "</span>"
end

o = s:option(DummyValue, "_model", translate("Model"))
o.cfgvalue = function(self, section)
	local p = self.map:get(section, "model") or ""
	if p == "" then
		return "-"
	end
	local st = fs.stat(p)
	if st then
		return string.format("%s (%d MB)", p, math.floor(st.size / 1048576))
	end
	return p .. " (" .. translate("file missing") .. ")"
end

o = s:option(DummyValue, "_api", translate("API endpoint"))
o.cfgvalue = function(self, section)
	local port = self.map:get(section, "port") or "8095"
	return string.format("http://<this device>:%s/v1/chat/completions", port)
end

o = s:option(DummyValue, "_engine", translate("Inference engine"))
o.cfgvalue = function()
	return translate("Rockchip RKNPU (RK3576, 2 cores, 6 TOPS) - all matmuls run "
		.. "on the NPU, not on the CPU")
end

o = s:option(DummyValue, "_speed", translate("Measured speed"))
o.cfgvalue = function()
	return translate("about 3.2 tokens/s for the Qwen2.5-3B w4a16 model, limited by "
		.. "the 32-bit DDR bandwidth (1.87 GB of weights are read for every "
		.. "token at ~6.8 GB/s), not by NPU compute")
end

o = s:option(DummyValue, "_last", translate("Last request"))
o.cfgvalue = function()
	local f = io.open("/tmp/rkllm.log", "r")
	if not f then
		return translate("no request yet")
	end
	local last
	for line in f:lines() do
		if line:find("generate") then last = line end
	end
	f:close()
	return last or translate("no request yet")
end

o = s:option(DummyValue, "_restart", translate("Restart service"))
o.rawhtml = true
o.cfgvalue = function()
	local u = luci.dispatcher.build_url("admin", "services", "rkllm", "restart")
	return '<a class="cbi-button cbi-button-apply" href="' .. u ..
		'" onclick="return confirm(\'' .. translate("Restart now? The model is reloaded and the API is unavailable for about 20 seconds.") .. '\')">' ..
		translate("Restart") .. '</a>'
end

o = s:option(DummyValue, "_npu", translate("NPU load"))
o.cfgvalue = function()
	local f = io.open("/sys/kernel/debug/rknpu/load", "r")
	if not f then
		return translate("not available")
	end
	local line = f:read("*l") or ""
	f:close()
	return line
end

o = s:option(DummyValue, "_drv", translate("Driver version"))
o.cfgvalue = function()
	local f = io.open("/sys/kernel/debug/rknpu/version", "r")
	if not f then
		return translate("not available")
	end
	local line = f:read("*l") or ""
	f:close()
	return line
end

-- ------------------------------------------------------------------ config
s = m:section(NamedSection, "main", "rkllm", translate("Service settings"))
s.anonymous = false
s.addremove = false

o = s:option(Flag, "enabled", translate("Enable"))
o.rmempty = false
o.default = "1"
o.description = translate("Start rkllm-server on boot and keep it running.")

o = s:option(DummyValue, "_guide", translate("Model conversion"))
o.rawhtml = true
o.cfgvalue = function()
	local u = luci.dispatcher.build_url("admin", "services", "rkllm", "guide")
	return '<a class="cbi-button" href="' .. u .. '">' ..
		translate("How to convert a model into .rkllm") .. '</a>'
end

o = s:option(Value, "model", translate("Model file"))
o.datatype = "file"
o.placeholder = "/root/models/xxx.rkllm"
o.rmempty = false
o.description = translate("Absolute path of a .rkllm model on this device. "
	.. "The model is loaded once at start-up; restart the service after "
	.. "changing it.")
o.value = function(self, section)
	local cur = self.map:get(section, "model") or ""
	local t = { cur }
	local p = io.popen("ls -1 /root/models/*.rkllm 2>/dev/null")
	if p then
		for line in p:lines() do
			if line ~= cur then
				t[#t + 1] = line
			end
		end
		p:close()
	end
	return t
end

o = s:option(Value, "port", translate("HTTP port"))
o.datatype = "port"
o.default = "8095"
o.rmempty = false

o = s:option(Value, "ctx", translate("Context size"))
o.datatype = "uinteger"
o.default = "4096"
o.description = translate("Maximum context length baked into the model. "
	.. "Larger values cost memory.")

o = s:option(Value, "max_tokens", translate("Max tokens per reply"))
o.datatype = "uinteger"
o.default = "1024"
o.description = translate("Default upper bound for one reply, used by the web page "
	.. "and as the fallback for API clients. 1024 tokens is about 1400 Chinese "
	.. "characters and takes roughly 5 minutes at 3.2 tokens/s, so keep it "
	.. "moderate unless you really need long answers.")

o = s:option(Flag, "thinking", translate("Thinking mode"))
o.rmempty = false
o.default = "0"
o.description = translate("Qwen3 and newer models first write a long reasoning block "
	.. "before answering. It doubles the tokens (and doubles the wait at ~3 tokens/s) "
	.. "with little gain for plain chat, so leave it off unless you need the "
	.. "reasoning trace.")
o.enabled = "1"
o.disabled = "0"

o = s:option(Value, "temperature", translate("Temperature"))
o.datatype = "range(0,2)"
o.default = "0.7"
o.description = translate("Sampling temperature. Lower is more deterministic.")

o = s:option(Value, "top_p", translate("Top-p"))
o.datatype = "range(0,1)"
o.default = "0.9"

o = s:option(Value, "top_k", translate("Top-k"))
o.datatype = "uinteger"
o.default = "1"
o.description = translate("1 means greedy decoding (fastest, most literal).")

o = s:option(Value, "repeat_penalty", translate("Repeat penalty"))
o.datatype = "range(1,2)"
o.default = "1.1"

o = s:option(Value, "key_file", translate("Access key file"))
o.datatype = "string"
o.placeholder = "/etc/rkllm.key"
o.rmempty = true
o.description = translate("Optional. When the file exists and is not empty, "
	.. "clients must send it as a Bearer token. The key is read from the file "
	.. "at start-up, so it never shows up in ps.")

function m.on_after_commit(self)
	sys.call("/etc/init.d/rkllm restart >/dev/null 2>&1")
end

return m
