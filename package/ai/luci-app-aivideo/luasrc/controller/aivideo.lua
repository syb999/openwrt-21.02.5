module("luci.controller.aivideo", package.seeall)

function index()
	entry({"admin", "services", "aivideo"}, alias("admin", "services", "aivideo", "main"), _("AI 视频生成"), 64).dependent = false

	entry({"admin", "services", "aivideo", "main"}, template("aivideo/main"), _("生成"), 10).leaf = true

	entry({"admin", "services", "aivideo", "accounts"}, template("aivideo/accounts"), _("账号（即梦）"), 15).leaf = true

	entry({"admin", "services", "aivideo", "settings"}, cbi("aivideo/settings"), _("设置"), 20).leaf = true
end
