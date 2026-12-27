module("luci.controller.pvpgn", package.seeall)

local http = require "luci.http"
local sys = require "luci.sys"

function index()
	entry({"admin", "services", "pvpgn"}, alias("admin", "services", "pvpgn", "settings"), _("PvPGN server"), 65).dependent = false
	entry({"admin", "services", "pvpgn", "settings"}, cbi("pvpgn/settings"), _("Server Settings"), 10).leaf = true
	entry({"admin", "services", "pvpgn", "serverstatus"}, template("pvpgn/serverstatus"), _("Server Status"), 15).leaf = true
	entry({"admin", "services", "pvpgn", "accounts"}, template("pvpgn/accounts"), _("Account Management"), 20).leaf = true
	entry({"admin", "services", "pvpgn", "characters"}, template("pvpgn/characters"), _("Character Management"), 30).leaf = true
	entry({"admin", "services", "pvpgn", "backup"}, template("pvpgn/backup"), _("Backup & Migration"), 32).leaf = true
	entry({"admin", "services", "pvpgn", "games"}, template("pvpgn/games"), _("Supported Games"), 35).leaf = true
	entry({"admin", "services", "pvpgn", "logs"}, template("pvpgn/logs"), _("Log Viewer"), 40).leaf = true
	entry({"admin", "services", "pvpgn", "content"}, template("pvpgn/content"), _("Daily Note & Ad Banner"), 42).leaf = true
	entry({"admin", "services", "pvpgn", "scripts"}, template("pvpgn/scripts"), _("Script Download"), 45).leaf = true
	entry({"admin", "services", "pvpgn", "d2patch"}, template("pvpgn/d2patch"), _("D2 Chat Patch"), 47).leaf = true
	entry({"admin", "services", "pvpgn", "d2linux"}, call("d2linux_download")).leaf = true
	entry({"admin", "services", "pvpgn", "d2patchdl"}, call("d2patch_download")).leaf = true
	entry({"admin", "services", "pvpgn", "d2gateway"}, call("d2linux_download")).leaf = true
	entry({"admin", "services", "pvpgn", "adfile"}, call("adfile")).leaf = true
	entry({"admin", "services", "pvpgn", "backupdl"}, call("backup_download")).leaf = true
	entry({"admin", "services", "pvpgn", "backupimport"}, call("backup_import")).leaf = true
	entry({"admin", "services", "pvpgn", "api"}, call("api")).leaf = true
end

local function shquote(s)
	s = tostring(s or "")
	return "'" .. s:gsub("'", "'\\''") .. "'"
end

local function addopt(args, name, val)
	if val ~= nil and val ~= "" then
		args[#args + 1] = "--" .. name
		args[#args + 1] = shquote(val)
	end
end

function d2linux_download()
	local ok, out = pcall(sys.exec, "/usr/libexec/pvpgn/pvpgn-admin.py d2-gateway-script 2>/dev/null")
	if not ok or not out or out == "" then
		http.prepare_content("text/plain; charset=utf-8")
		http.write("failed to generate script\n")
		return
	end
	http.prepare_content("application/octet-stream")
	http.header("Content-Disposition", 'attachment; filename="pvpgn-d2-gateway.py"')
	http.header("Cache-Control", "no-store")
	http.write(out)
end

function d2patch_download()
	local path = "/usr/libexec/pvpgn/d2-chat-patch.py"
	local f = io.open(path, "rb")
	if not f then
		http.prepare_content("text/plain; charset=utf-8")
		http.write("failed to open patch script\n")
		return
	end
	local data = f:read("*a")
	f:close()
	http.prepare_content("application/octet-stream")
	http.header("Content-Disposition", 'attachment; filename="pvpgn-d2-chat-patch.py"')
	http.header("Cache-Control", "no-store")
	http.write(data)
end

function adfile()
	local name = http.formvalue("name") or ""
	name = tostring(name):match("([%w%._%-]+)$") or ""
	if name == "" or name:find("%.%.") then
		http.status(400, "Bad Request")
		http.write("bad file name\n")
		return
	end
	local path = "/opt/pvpgn/files/" .. name
	local f = io.open(path, "rb")
	if not f then
		http.status(404, "Not Found")
		http.write("not found\n")
		return
	end
	local data = f:read("*a")
	f:close()
	http.prepare_content("application/octet-stream")
	http.header("Content-Disposition", 'inline; filename="' .. name .. '"')
	http.header("Cache-Control", "no-store")
	http.write(data)
end

function backup_download()
	local ts = os.date("%Y%m%d-%H%M%S")
	local fname = "pvpgn-backup-" .. ts .. ".tar.gz"
	local path = "/tmp/" .. fname
	local cmd = "/usr/libexec/pvpgn/pvpgn-admin.py backup-export --file " .. shquote(path) ..
		" --filename " .. shquote(fname) .. " 2>/dev/null"
	local ok, out = pcall(sys.exec, cmd)
	local f = io.open(path, "rb")
	if not ok or not f then
		http.prepare_content("text/plain; charset=utf-8")
		http.write("failed to create backup\n")
		if f then f:close() end
		pcall(os.remove, path)
		return
	end
	local size = f:seek("end") or 0
	f:seek("set", 0)
	http.prepare_content("application/gzip")
	http.header("Content-Disposition", 'attachment; filename="' .. fname .. '"')
	http.header("Content-Length", tostring(size))
	http.header("Cache-Control", "no-store")
	while true do
		local chunk = f:read(65536)
		if not chunk then break end
		http.write(chunk)
	end
	f:close()
	pcall(os.remove, path)
end

function backup_import()
	local upload = {path = nil, filename = nil, size = 0, too_big = false}
	local max_size = 64 * 1024 * 1024
	if http.setfilehandler then
		http.setfilehandler(function(meta, chunk, eof)
			if not meta or not meta.file then return end
			if meta.name ~= "file" then return end
			if not upload.path then
				upload.filename = meta.file or meta.filename or "pvpgn-backup.tar.gz"
				upload.path = "/tmp/pvpgn-backup-upload-" .. tostring(os.time()) ..
					"-" .. tostring(math.random(1000000)) .. ".tar.gz"
			end
			if chunk and #chunk > 0 then
				upload.size = upload.size + #chunk
				if upload.size > max_size then
					upload.too_big = true
				elseif not upload.too_big then
					local f = io.open(upload.path, "ab")
					if f then f:write(chunk); f:close() end
				end
			end
		end)
	end
	local mode = http.formvalue("mode") or "merge"
	if type(mode) == "table" then mode = mode[#mode] or "merge" end
	if mode ~= "merge" and mode ~= "replace" then
		if upload.path then pcall(os.remove, upload.path) end
		http.prepare_content("application/json")
		http.write('{"ok":false,"error":"invalid import mode"}')
		return
	end
	if not upload.path or upload.size == 0 or upload.too_big then
		if upload.path then pcall(os.remove, upload.path) end
		http.prepare_content("application/json")
		if upload.too_big then
			http.write('{"ok":false,"error":"backup file too large (max 64MB)"}')
		else
			http.write('{"ok":false,"error":"no backup file uploaded"}')
		end
		return
	end
	local cmd = "/usr/libexec/pvpgn/pvpgn-admin.py backup-import --file " ..
		shquote(upload.path) .. " --mode " .. shquote(mode) .. " 2>/dev/null"
	local ok, out = pcall(sys.exec, cmd)
	pcall(os.remove, upload.path)
	http.prepare_content("application/json")
	if not ok or not out or out == "" then
		http.write('{"ok":false,"error":"pvpgn helper failed"}')
		return
	end
	http.write(out)
end

function api()
	local upload = {path = nil, filename = nil, size = 0, too_big = false}
	if http.setfilehandler then
		http.setfilehandler(function(meta, chunk, eof)
		if not meta or not meta.file then return end
		if meta.name ~= "file" then return end
		if not upload.path then
			upload.filename = meta.file or meta.filename or "upload.bin"
			upload.path = "/tmp/pvpgn-ad-upload-" .. tostring(os.time()) .. "-" .. tostring(math.random(100000))
		end
		if chunk and #chunk > 0 then
			upload.size = upload.size + #chunk
			if upload.size > 16 * 1024 * 1024 then
				upload.too_big = true
			elseif not upload.too_big then
				local f = io.open(upload.path, "ab")
				if f then f:write(chunk); f:close() end
			end
		end
		end)
	end
	local action = http.formvalue("do") or ""
	if type(action) == "table" then
		action = action[#action] or ""
	end
	local fv = function(k) return http.formvalue(k) end
	local args = nil
	local tmp_files = {}
	if upload.path and upload.path ~= "" then
		tmp_files[#tmp_files + 1] = upload.path
	end
	local cmd = "/usr/libexec/pvpgn/pvpgn-admin.py "

	if action == "status" or action == "games" or action == "serverstatus" then
		args = { action == "serverstatus" and "server-status" or action }
	elseif action == "accounts" then
		args = { "accounts" }
		addopt(args, "page", fv("page"))
		addopt(args, "per_page", fv("per_page"))
	elseif action == "motd-get" then
		args = { "motd-get", "--lang", shquote(fv("lang") or "zhTW") }
	elseif action == "motd-set" then
		local lang = fv("lang") or "zhTW"
		local text = fv("text") or ""
		if type(text) == "table" then text = text[#text] or "" end
		local tmp = "/tmp/pvpgn-motd-" .. tostring(os.time()) .. "-" .. tostring(math.random(100000)) .. ".txt"
		local f = io.open(tmp, "wb")
		if not f then
			http.prepare_content("application/json")
			http.write('{"ok":false,"error":"cannot write temp file"}')
			return
		end
		f:write(text)
		f:close()
		tmp_files[#tmp_files + 1] = tmp
		args = { "motd-set", "--lang", shquote(lang), "--file", shquote(tmp) }
	elseif action == "d2motd-get" then
		args = { "d2motd-get" }
	elseif action == "d2motd-set" then
		local text = fv("text") or ""
		if type(text) == "table" then text = text[#text] or "" end
		local tmp = "/tmp/pvpgn-d2motd-" .. tostring(os.time()) .. "-" .. tostring(math.random(100000)) .. ".txt"
		local f = io.open(tmp, "wb")
		if not f then
			http.prepare_content("application/json")
			http.write('{"ok":false,"error":"cannot write temp file"}')
			return
		end
		f:write(text)
		f:close()
		tmp_files[#tmp_files + 1] = tmp
		args = { "d2motd-set", "--file", shquote(tmp), "--convert", shquote(fv("convert") or "1") }
	elseif action == "ad-get" then
		args = { "ad-get" }
	elseif action == "ad-upload" then
		if not upload.path or upload.size == 0 or upload.too_big then
			if upload.path then os.remove(upload.path) end
			http.prepare_content("application/json")
			http.write('{"ok":false,"error":"' ..
				(upload.too_big and "file too large (max 16MB)" or "no file uploaded") .. '"}')
			return
		end
		local fname = fv("filename") or ""
		if type(fname) == "table" then fname = fname[#fname] or "" end
		if fname == "" or fname == "undefined" then fname = upload.filename or "custom-ad.smk" end
		args = { "ad-set", "--file", shquote(upload.path),
			"--filename", shquote(fname),
			"--url", shquote(fv("url") or ""),
			"--client", shquote(fv("client") or "NULL") }
	elseif action == "ad-clear" then
		args = { "ad-clear" }
	elseif action == "service" then
		local a = fv("action")
		if a ~= "start" and a ~= "stop" and a ~= "restart" and a ~= "reload" and a ~= "enable" and a ~= "disable" then
			http.prepare_content("application/json")
			http.write('{"ok":false,"error":"invalid service action"}')
			return
		end
		args = { "service", "--action", shquote(a) }
	elseif action == "account-create" then
		args = { "account-create" }
		addopt(args, "username", fv("username"))
		addopt(args, "password", fv("password"))
		addopt(args, "admin", fv("admin"))
		addopt(args, "email", fv("email"))
	elseif action == "account-setpass" then
		args = { "account-setpass" }
		addopt(args, "username", fv("username"))
		addopt(args, "password", fv("password"))
	elseif action == "account-setadmin" then
		args = { "account-setadmin" }
		addopt(args, "username", fv("username"))
		addopt(args, "admin", fv("admin"))
	elseif action == "account-setlock" then
		args = { "account-setlock" }
		addopt(args, "username", fv("username"))
		addopt(args, "lock", fv("lock"))
		addopt(args, "reason", fv("reason"))
	elseif action == "account-delete" then
		args = { "account-delete" }
		addopt(args, "username", fv("username"))
	elseif action == "chars" then
		args = { "chars" }
		addopt(args, "account", fv("account"))
		addopt(args, "q", fv("q"))
		addopt(args, "page", fv("page"))
		addopt(args, "per_page", fv("per_page"))
	elseif action == "char-create" then
		args = { "char-create" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
		addopt(args, "class", fv("class"))
		addopt(args, "expansion", fv("expansion"))
		addopt(args, "hardcore", fv("hardcore"))
		addopt(args, "ladder", fv("ladder"))
	elseif action == "char-delete" then
		args = { "char-delete" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
	elseif action == "char-update" then
		args = { "char-update" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
		addopt(args, "newname", fv("newname"))
		addopt(args, "class", fv("class"))
		addopt(args, "expansion", fv("expansion"))
		addopt(args, "hardcore", fv("hardcore"))
		addopt(args, "ladder", fv("ladder"))
		addopt(args, "level", fv("level"))
		local stat_keys = {
			"strength", "energy", "dexterity", "vitality",
			"statpoints", "skillpoints",
			"life", "maxlife", "mana", "maxmana", "stamina", "maxstamina",
			"experience", "gold", "stashgold",
		}
		for _, k in ipairs(stat_keys) do
			addopt(args, k, fv(k))
		end
	elseif action == "char-items" then
		args = { "char-items" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
	elseif action == "char-item-delete" then
		args = { "char-item-delete" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
		addopt(args, "index", fv("index"))
	elseif action == "char-item-move" then
		args = { "char-item-move" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
		addopt(args, "index", fv("index"))
		addopt(args, "dest", fv("dest"))
	elseif action == "runes-add" then
		args = { "runes-add" }
		addopt(args, "accounts", fv("accounts"))
		addopt(args, "all_accounts", fv("all_accounts"))
		addopt(args, "characters", fv("characters"))
		addopt(args, "runes", fv("runes"))
		addopt(args, "qty", fv("qty"))
		addopt(args, "dest", fv("dest"))
	elseif action == "equip-catalog" then
		args = { "equip-catalog" }
	elseif action == "equip-add" then
		args = { "equip-add" }
		addopt(args, "accounts", fv("accounts"))
		addopt(args, "all_accounts", fv("all_accounts"))
		addopt(args, "characters", fv("characters"))
		addopt(args, "code", fv("code"))
		addopt(args, "qty", fv("qty"))
		addopt(args, "dest", fv("dest"))
		addopt(args, "magic", fv("magic"))
		addopt(args, "ethereal", fv("ethereal"))
		addopt(args, "quality", fv("quality"))
		addopt(args, "set_id", fv("set_id"))
		addopt(args, "unique_id", fv("unique_id"))
		addopt(args, "sockets", fv("sockets"))
	elseif action == "char-item-socket" then
		args = { "char-item-socket" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
		addopt(args, "index", fv("index"))
		addopt(args, "sockets", fv("sockets"))
	elseif action == "belt-edit" then
		args = { "belt-edit" }
		addopt(args, "account", fv("account"))
		addopt(args, "name", fv("name"))
		addopt(args, "mode", fv("mode"))
		addopt(args, "code", fv("code"))
	elseif action == "backup-info" then
		args = { "backup-info" }
	elseif action == "logs" then
		args = { "logs" }
		addopt(args, "file", fv("file"))
		addopt(args, "lines", fv("lines"))
	elseif action == "logs-clear" then
		args = { "logs-clear" }
		addopt(args, "file", fv("file"))
	else
		http.prepare_content("application/json")
		http.write('{"ok":false,"error":"unknown action"}')
		return
	end

	local ok, out = pcall(sys.exec, cmd .. table.concat(args, " ") .. " 2>/dev/null")
	for _, p in ipairs(tmp_files) do
		if p and p ~= "" then pcall(os.remove, p) end
	end
	if not ok or not out or out == "" then
		http.prepare_content("application/json")
		http.write('{"ok":false,"error":"pvpgn helper failed"}')
		return
	end
	http.prepare_content("application/json")
	http.write(out)
end
