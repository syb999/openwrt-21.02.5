module("luci.controller.rkllm", package.seeall)

function index()
	if not nixio.fs.access("/etc/config/rkllm") then
		return
	end

	local e = entry({"admin", "services", "rkllm"},
		alias("admin", "services", "rkllm", "settings"),
		_("RKLLM NPU"), 61)
	e.dependent = false

	entry({"admin", "services", "rkllm", "settings"},
		cbi("rkllm/settings"), _("Settings"), 10).leaf = true

	entry({"admin", "services", "rkllm", "guide"},
		template("rkllm/guide"), _("Model conversion"), 20).leaf = true

	entry({"admin", "services", "rkllm", "voice"},
		cbi("rkllm/voice"), _("Voice settings"), 25).leaf = true

	entry({"admin", "services", "rkllm", "assistant"},
		call("action_assistant"), _("Assistant page"), 30).leaf = true

	entry({"admin", "services", "rkllm", "restart"},
		call("action_restart")).leaf = true
end


function action_restart()
	local sys = require "luci.sys"
	sys.call("/etc/init.d/rkllm restart >/dev/null 2>&1 &")
	luci.http.redirect(luci.dispatcher.build_url("admin", "services", "rkllm", "settings"))
end

function action_assistant()
	luci.http.redirect("/rkllm.htm")
end
