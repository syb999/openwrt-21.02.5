local m, s, o

m = Map("pvpgn", translate("PvPGN server settings"),
	translate("PvPGN-PRO server parameters are saved by UCI. After saving, /etc/pvpgn/*.conf will be regenerated and the service will be restarted."))

s = m:section(NamedSection, "main", "pvpgn", translate("Running Status"))
local st = s:option(DummyValue, "_status", translate("Service status"))
function st.cfgvalue(self, section)
	if luci.sys.call("pidof bnetd >/dev/null 2>&1") == 0 then
		return translate("bnetd is running")
	end
	return translate("bnetd is not running")
end
local st2 = s:option(DummyValue, "_status_d2", translate("Diablo II / native D2GS status"))
function st2.cfgvalue(self, section)
	local r = {}
	r[#r + 1] = (luci.sys.call("pidof d2cs >/dev/null 2>&1") == 0) and translate("d2cs is running") or translate("d2cs is not running")
	r[#r + 1] = (luci.sys.call("pidof d2dbs >/dev/null 2>&1") == 0) and translate("d2dbs is running") or translate("d2dbs is not running")
	r[#r + 1] = (luci.sys.call("pidof d2gs-pvpgn >/dev/null 2>&1") == 0) and translate("d2gs-pvpgn is running") or translate("d2gs-pvpgn is not running")
	return table.concat(r, " / ")
end
local mf = s:option(DummyValue, "_menu_refresh", " ")
mf.template = "pvpgn/menu_refresh"

function m.on_after_commit(self)
	luci.sys.call("/etc/init.d/pvpgn restart >/dev/null 2>&1")
	luci.sys.call("[ -x /etc/init.d/d2gs-pvpgn ] && /etc/init.d/d2gs-pvpgn restart >/dev/null 2>&1")
end

s = m:section(NamedSection, "main", "pvpgn", translate("General Settings"))
s.addremove = false
s.anonymous = false

o = s:option(Flag, "enabled", translate("Enable service"))
o.default = "1"
o.rmempty = false
o.description = translate("bnetd/d2cs/d2dbs will not start even after shutting down and restarting.")

o = s:option(Value, "servername", translate("Server name"))
o.default = "PvPGN Realm"
o.rmempty = false

o = s:option(Value, "description", translate("Server description"))
o.default = "PvPGN Server"
o.rmempty = false

o = s:option(Value, "location", translate("Location"))
o.default = "LAN"

o = s:option(Value, "contact_email", translate("Contact email"))

s = m:section(NamedSection, "main", "pvpgn", translate("Network & Connections"))
s.addremove = false

o = s:option(Value, "bind", translate("listening address"))
o.default = "0.0.0.0"
o.description = translate("Generally keep 0.0.0.0 (all network cards)")

o = s:option(Value, "port", translate("bnetd port"))
o.datatype = "port"
o.default = "6112"
o.rmempty = false

o = s:option(Value, "w3route_port", translate("Warcraft III Router Port"))
o.datatype = "port"
o.default = "6200"
o.rmempty = false

o = s:option(Value, "w3route_ip", translate("Warcraft III routing listening address"))
o.description = translate("Leave it blank and follow the bnetd listening address; when crossing network segments/NAT, address translation can be done in address_translation.conf")

o = s:option(Value, "allowed_clients", translate("Allowed client types"))
o.default = "all"
o.rmempty = false
o.description = translate("all=all; or comma list: d2dv,d2xp,war3,w3xp,star,sexp,sshr,w2bn,drtl,dshr,chat,tsun,tsxp,ralt,ral2,dn2k,nox,noxq,rngd,rfds,yuri,ebfd")

o = s:option(Value, "w3_ladder_secs", translate("War3 ladder refresh interval (seconds)"))
o.datatype = "uinteger"
o.default = "300"
o.description = translate("Corresponds to war3_ladder_update_secs of bnetd.conf")

o = s:option(Value, "max_connections", translate("Maximum number of connections"))
o.datatype = "uinteger"
o.default = "200"
o.description = translate("Minimum 32")

o = s:option(Value, "max_conns_per_ip", translate("Maximum connections per IP"))
o.datatype = "uinteger"
o.default = "0"
o.description = translate("0 means no limit")

o = s:option(Value, "max_concurrent_logins", translate("Maximum number of simultaneous logins"))
o.datatype = "uinteger"
o.default = "0"
o.description = translate("0 means no limit")

o = s:option(Flag, "new_accounts", translate("Allow clients to register new accounts"))
o.default = "1"
o.rmempty = false

s = m:section(NamedSection, "main", "pvpgn", translate("Westwood Online (C&C series of games)"))
s.addremove = false

o = s:option(Flag, "wol_enabled", translate("Enable Westwood Online (WOLv1/WOLv2)"))
o.default = "1"
o.rmempty = false
o.description = translate("Supports Tiberian Sun/Firestorm, Red Alert, RA2, Yuri's Revenge, Renegade, Dune 2000, Nox, Emperor: Battle for Dune, etc.")

o = s:option(Value, "wolv1_port", translate("WOLv1 port"))
o.datatype = "port"
o.default = "4000"
o.description = translate("Official requirement for WOLv1 to use 4000")

o = s:option(Value, "wolv2_port", translate("WOLv2 port"))
o.datatype = "port"
o.default = "4005"
o.description = translate("Official requirement for WOLv2 to use 4005")

o = s:option(Value, "wgameres_port", translate("WOL game results service port"))
o.datatype = "port"
o.default = "4807"

o = s:option(Value, "apireg_port", translate("WOL API registration port"))
o.datatype = "port"
o.default = "5400"

o = s:option(Value, "wol_timezone", translate("WOL time zone"))
o.default = "-8"

o = s:option(Value, "wol_longitude", translate("WOL longitude"))
o.default = "36.1083"

o = s:option(Value, "wol_latitude", translate("WOL latitude"))
o.default = "-115.0582"

s = m:section(NamedSection, "main", "pvpgn", translate("Logging & Privacy"))
s.addremove = false

o = s:option(ListValue, "loglevel", translate("Log level"))
o:value("fatal,error,warn", translate("Compact (warn)"))
o:value("fatal,error,warn,info", translate("Normal (info)"))
o:value("fatal,error,warn,info,debug", translate("Debug (debug)"))
o:value("fatal,error,warn,info,debug,trace", translate("Verbose (trace)"))
o.default = "fatal,error,warn,info"
o.rmempty = false

o = s:option(Value, "track", translate("Tracking reporting interval (seconds)"))
o.datatype = "uinteger"
o.default = "0"
o.description = translate("0 Turn off sending information to external tracking servers")

s = m:section(NamedSection, "main", "pvpgn", translate("Diablo II Closed Realm (d2cs/d2dbs)"))
s.addremove = false

o = s:option(Flag, "d2cs_enabled", translate("Start d2cs/d2dbs"))
o.default = "1"
o.rmempty = false
o.description = translate("Character list/create character and closed-realm services; use with the native d2gs-pvpgn game server below to enter games.")

o = s:option(Value, "realm_name", translate("Realm name"))
o.default = "D2CS"
o.rmempty = false

o = s:option(Value, "realm_desc", translate("Description"))
o.default = "PvPGN Closed Realm"

o = s:option(Value, "realm_ip", translate("External/LAN IP"))
o.description = translate("Leave blank to automatically detect LAN IP; realm.conf and d2cs will use this address")

o = s:option(Value, "d2cs_port", translate("d2cs port"))
o.datatype = "port"
o.default = "6113"
o.rmempty = false

o = s:option(Value, "d2dbs_port", translate("d2dbs port"))
o.datatype = "port"
o.default = "6114"
o.rmempty = false

o = s:option(Flag, "d2gs_native_enabled", translate("Enable native D2GS (d2gs-pvpgn)"))
o.default = "1"
o.rmempty = false
o.description = translate("Start the native OpenWrt game server d2gs-pvpgn on this device. No Wine, Box64 or Docker is required; it uses the MPQ files in the MPQ directory.")

o = s:option(Value, "d2gs_native_port", translate("Native D2GS listen port"))
o.datatype = "port"
o.default = "4000"
o.rmempty = false
o.description = translate("Game clients connect to this port; keep it open in the firewall. Do not share it with WOLv1 when both are enabled.")

o = s:option(Value, "d2gs_native_max_games", translate("Native D2GS maximum games"))
o.datatype = "range(1,32)"
o.default = "16"
o.rmempty = false
o.description = translate("Concurrent game rooms (1-32). The patched Redivivus engine has 33 Fog memory-pool systems (1 global + 32 games). 16 is a safe default on RK3566; raise to 32 only if RAM/CPU allow.")

o = s:option(Flag, "d2gs_native_pandemonium", translate("Enable Pandemonium Event (Uber Tristram)"))
o.default = "1"
o.rmempty = false
o.description = translate("Enables the Redivivus Pandemonium Event: in Hell difficulty, combine Terror/Hate/Destruction keys in the Horadric Cube to open the three Uber levels and then Uber Tristram (Uber Mephisto, Diablo, Baal) for Torch/Standard rewards.")

o = s:option(Flag, "d2gs_native_event_enabled", translate("Enable enhanced event rooms"))
o.default = "1"
o.rmempty = false
o.description = translate("A game whose name starts with the event prefix below is an enhanced event room: random monster density x2, dead normal monsters respawn immediately on area re-entry, normal hostile monsters get a random strength profile, and all players get +500% magic find for item quality rolls. Works for normal online and ladder games.")

o = s:option(Value, "d2gs_native_event_prefix", translate("Enhanced event room name prefix"))
o.default = "EVENT"
o.rmempty = false
o.description = translate("Case-insensitive game name prefix that marks an enhanced room, e.g. EVENT or EVENT-01. Keep it short (Diablo II game names are at most 15 characters). Clear or disable above to turn the feature off.")

o = s:option(ListValue, "d2gs_native_log_level", translate("Native D2GS log level"))
o:value("0", translate("Error"))
o:value("1", translate("Warning"))
o:value("2", translate("Info"))
o:value("3", translate("Debug"))
o.default = "2"
o.rmempty = false

o = s:option(Value, "d2gs_mpq_dir", translate("D2 MPQ directory"))
o.default = "/opt/pvpgn/d2data"
o.rmempty = false
o.description = translate("Directory containing d2data.mpq, d2exp.mpq and patch_d2.mpq")

o = s:option(Flag, "allow_newchar", translate("Allow clients to create characters"))
o.default = "1"
o.rmempty = false

o = s:option(Value, "maxchar", translate("Maximum number of characters per account"))
o.datatype = "range(1,18)"
o.default = "8"
o.rmempty = false

o = s:option(ListValue, "d2_lod_realm", translate("Realm type"))
o:value("0", "Classic")
o:value("1", "Lord of Destruction")
o:value("2", "Classic + LOD")
o.default = "2"
o.rmempty = false

o = s:option(Value, "d2gs_list", translate("D2GS address list (gameservlist)"))
o.description = translate("One or more IPs, comma separated; blank uses the local IP automatically. For the native d2gs-pvpgn keep this empty or set to this device's IP; fill in an external D2GS host only when using one.")

o = s:option(Value, "d2gs_password", translate("D2GS connection password"))
o.password = true
o.description = translate("Only for an external Windows D2GS (must match D2Server.ini); the native d2gs-pvpgn does not require it. Leave blank for local use.")

o = s:option(ListValue, "d2_chat_encoding", translate("D2 chat event encoding"))
o:value("cp936", translate("GBK / CP936 (recommended for Simplified ACP=936)"))
o:value("cp950", translate("Big5 / CP950 (Traditional Windows client ACP=950)"))
o:value("auto", translate("Auto (by client language: zhTW=Big5, zhCN=GBK)"))
o:value("utf8", translate("UTF-8 pass-through"))
o:value("cp1252", translate("CP1252 (Western)"))
o:value("cp1251", translate("CP1251 (Russian)"))
o:value("cp949", translate("CP949 (Korean)"))
o:value("cp932", translate("CP932 (Japanese)"))
o.default = "cp936"
o.rmempty = false
o.description = translate("D2 1.14d chat events (talk/whisper/emote) are displayed using the system ANSI code page, while server notices use UTF-8; ")
	.. translate("The server only converts chat events. Use cp936 for Simplified Wine (ACP=936) and cp950 for Traditional Windows clients. ")
	.. translate("Emoji are not available in old D2 fonts and are converted to ASCII emoticons such as :D or <3.")

return m
