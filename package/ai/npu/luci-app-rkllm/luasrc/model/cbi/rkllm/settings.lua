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

local running = (sys.call("ps w | grep -q '[r]kllm-server'") == 0)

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
o.rawhtml = true
o.cfgvalue = function()
	-- 用 iframe 里的 5 秒轮询读 /sys/kernel/debug/rknpu/load。
	-- CBI 的 cfgvalue 只在页面渲染时执行一次，不能做状态刷新。
	return '<iframe src="/rk_npu.html?v=2" title="NPU load" ' ..
		'style="border:0;background:transparent;width:100%;height:1.8em;' ..
		'font:inherit;color:inherit"></iframe>'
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

o = s:option(DummyValue, "_links", translate("Quick links"))
o.rawhtml = true
o.cfgvalue = function()
	local u1 = luci.dispatcher.build_url("admin", "services", "rkllm", "voice")
	return '<a class="cbi-button" style="margin-right:8px" href="/rkllm.htm">'
		.. translate("Assistant page") .. '</a>'
		.. '<a class="cbi-button" href="' .. u1 .. '">'
		.. translate("Voice settings") .. '</a>'
end

o = s:option(Value, "model", translate("Model file"))
o.datatype = "file"
o.placeholder = "/root/models/xxx.rkllm"
-- 允许先留空保存（例如刚刷固件还没下模型）。以前 rmempty=false 时，
-- 页面一保存就只弹一句“一个或多个选项值有误！”，看不出是模型没选。
o.rmempty = true
o.description = translate("Absolute path of a .rkllm model on this device. "
	.. "The model is loaded once at start-up; restart the service after "
	.. "changing it. 下载模型后点『设为当前』，或在下拉框里选择；留空时服务不会启动。")
o.value = function(self, section)
	local cur = self.map:get(section, "model") or ""
	local t = { cur }
	local p = io.popen("ls -1 /opt/rkllm/models/*.rkllm /root/models/*.rkllm 2>/dev/null")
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

s = m:section(NamedSection, "main", "rkllm", translate("Model download / upload"))
s.anonymous = true
s.addremove = false

o = s:option(DummyValue, "_modelmgr", translate("Model download / upload"))
o.rawhtml = true
o.cfgvalue = function()
	local html = [=[
<style>
#rkmm{border:1px solid #d6d6d6;border-radius:8px;padding:10px 12px;margin:4px 0;background:#fafafa;max-width:760px}
#rkmm .rk-h{font-weight:600;margin:2px 0 6px}
#rkmm .rk-row{border-top:1px solid #e3e3e3;padding:7px 0;font-size:13px}
#rkmm .rk-row:first-of-type{border-top:0}
#rkmm button{padding:4px 10px;margin-left:6px;cursor:pointer}
#rkmm .rk-prog{height:6px;background:#ddd;border-radius:3px;margin:5px 0;overflow:hidden}
#rkmm .rk-prog i{display:block;height:100%;background:#2d6cdf;width:0}
#rkmm .rk-dim{color:#777;font-size:12px}
#rkmm input[type=file]{max-width:100%}
</style>
<div id="rkmm">
 <div class="rk-h">模型下载</div>
 <div class="rk-dim">从 ModelScope / HuggingFace 下载预置的 RKLLM 模型；大文件写入 <code>/opt/rkllm/models</code>，下载完成后可在“服务设置”里选模型（也可以下载完点“设为当前”）。下载失败会在该行显示原因。</div>
 <div id="rkmm-list" class="rk-dim">读取中…</div>
 <div class="rk-dim">GGUF 是转换用源文件，不能直接给 rkllm-server 加载；下载后请在 x86_64 转换机转成 .rkllm 再传回。</div>
 <div class="rk-h" style="margin-top:12px">上传本地模型</div>
 <div class="rk-dim">选择 .rkllm 文件，分片上传到 <code>/opt/rkllm/models</code>，完成后自动设为当前模型并重启服务。</div>
 <input type="file" id="rkmm-file" accept=".rkllm">
 <button type="button" id="rkmm-up">上传并启用</button>
 <div class="rk-prog" id="rkmm-upbar"><i></i></div>
 <div id="rkmm-msg" class="rk-dim"></div>
</div>
<script>
(function(){
 var root=document.getElementById('rkmm'); if(!root||root.getAttribute('data-init'))return; root.setAttribute('data-init','1');
 var list=document.getElementById('rkmm-list'), msg=document.getElementById('rkmm-msg');
 var bar=document.querySelector('#rkmm-upbar i'), file=document.getElementById('rkmm-file');
 function api(u){return fetch(u,{cache:'no-store'}).then(function(r){
  return r.text().then(function(t){
   var j=null; try{j=JSON.parse(t);}catch(e){}
   if(!r.ok) throw new Error('HTTP '+r.status+(j&&j.error?': '+j.error:''));
   if(!j) throw new Error('返回不是 JSON: '+t.slice(0,120));
   return j;
  });
 });}
 function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
 function fmt(n){if(!n)return '0 B';var u=['B','KB','MB','GB'],i=0;while(n>=1024&&i<u.length-1){n/=1024;i++;}return n.toFixed(i?1:0)+' '+u[i];}
 function load(){
  api('/cgi-bin/rkllm_agent?model_status=1&_='+Date.now()).then(function(j){
   if(!j||!j.ok){msg.textContent='读取模型状态失败: '+((j&&j.error)||'未知错误');return;}
   var h='<div class="rk-row">当前模型: <code>'+esc(j.model.path)+'</code> '+(j.model.exists?'('+fmt(j.model.size)+')':'（不存在）')+'</div>';
   (j.downloads||[]).forEach(function(d){
    h+='<div class="rk-row"><b>'+esc(d.key)+'</b> '+fmt(d.total)+' ';
    if(d.dest && d.dest.slice(-5)==='.gguf') h+='<span style="color:#b45309">GGUF：仅用于转换，不能直接启动</span> ';
    if(d.done) {
      h+='<span style="color:#2e7d32">已下载</span>';
      if(!(d.dest && d.dest.slice(-5)==='.gguf'))
        h+='<button type="button" data-use="'+esc(d.dest)+'">设为当前</button>';
    }
    else if(d.running) h+='<span>下载中 '+d.pct+'% ('+fmt(d.bytes)+')</span>';
    else if(d.failed) h+='<span style="color:#c62828">下载失败：'+esc(d.error||'未知错误')+'</span> <button type="button" data-dl="'+esc(d.key)+'">重试下载</button><span class="rk-st" style="margin-left:8px;color:#555"></span>';
    else h+='<button type="button" data-dl="'+esc(d.key)+'">下载</button><span class="rk-st" style="margin-left:8px;color:#555"></span>';
    h+='</div>';
   });
   list.innerHTML=h;
   Array.prototype.forEach.call(list.querySelectorAll('button[data-dl]'),function(b){b.onclick=function(){
    var st=b.parentNode.querySelector('.rk-st');
    var key=b.getAttribute('data-dl');
    b.disabled=true; b.textContent='启动中…';
    if(st) st.textContent='正在启动下载…';
    msg.textContent='正在启动下载…';
    api('/cgi-bin/rkllm_agent?model_dl='+encodeURIComponent(key)+'&_='+Date.now()).then(function(x){
     if(x&&x.ok){ if(st) st.textContent=x.already?'文件已存在':'下载已开始'; msg.textContent=x.already?'文件已存在':'下载已开始'; setTimeout(load,1000); }
     else { var e=(x&&x.error)||'启动失败'; b.disabled=false; b.textContent='下载'; if(st) st.textContent=e; msg.textContent=e; }
    }).catch(function(e){ b.disabled=false; b.textContent='下载'; var m='启动失败: '+e.message; if(st) st.textContent=m; msg.textContent=m; });
   }; });
   Array.prototype.forEach.call(list.querySelectorAll('button[data-use]'),function(b){b.onclick=function(){b.disabled=true;var n=b.getAttribute('data-use').split('/').pop();msg.textContent='正在设为当前模型…';api('/cgi-bin/rkllm_agent?model_adopt=1&name='+encodeURIComponent(n)+'&_='+Date.now()).then(function(x){msg.textContent=x&&x.ok?'已启用，服务重启中':((x&&x.error)||'启用失败');if(x&&x.ok){setTimeout(function(){location.reload();},1800);}else{b.disabled=false;setTimeout(load,1500);}}).catch(function(e){b.disabled=false;msg.textContent='启用失败: '+e.message;});};});
   var running=(j.downloads||[]).some(function(d){return d.running;});
   if(running)setTimeout(load,2000);
  }).catch(function(e){list.textContent='读取失败: '+e.message;msg.textContent='读取模型状态失败: '+e.message;});
 }
 document.getElementById('rkmm-up').onclick=function(ev){ if(ev) ev.preventDefault();
  var f=file.files&&file.files[0]; if(!f){msg.textContent='先选择模型文件';return;}
  /* 4GB 模型：按 64MB 一段 POST 到 stream 接口，服务端按 offset 追加写
     /opt/rkllm/models。uhttpd 单请求约 120MB 上限，所以不能一次发 4GB，
     但 64 段远少于原来 512KB/4KB 的几千次请求。 */
  var CH=64*1024*1024, off=0, name=f.name;
  msg.textContent='上传中… 0%'; bar.style.width='0%';
  function nextChunk(attempt){
    if(off>=f.size){
      msg.textContent='上传完成，正在设为当前模型…'; bar.style.width='100%';
      api('/cgi-bin/rkllm_agent?model_adopt=1&name='+encodeURIComponent(name)+'&_='+Date.now())
        .then(function(x){msg.textContent=x&&x.ok?'已启用，服务重启中':((x&&x.error)||'启用失败');load();})
        .catch(function(){msg.textContent='上传完成，但启用失败';});
      return;
    }
    var blob=f.slice(off,Math.min(off+CH,f.size));
    var xhr=new XMLHttpRequest();
    xhr.open('POST','/cgi-bin/rkllm_agent?upload=1&raw=1&model=1&stream=1&offset='+off+'&name='+encodeURIComponent(name));
    xhr.upload.onprogress=function(e){
      if(e.lengthComputable){
        var done=off+e.loaded, p=Math.round(done*100/f.size);
        bar.style.width=p+'%';
        msg.textContent='上传中… '+p+'% ('+fmt(done)+' / '+fmt(f.size)+')';
      }
    };
    xhr.onload=function(){
      var j=null; try{j=JSON.parse(xhr.responseText);}catch(e){}
      /* uhttpd 2021 偶发在 CGI 启动竞争时回 413（同样是随机 1MB/64MB），
         不是分片大小问题；同一 offset 重试，最多 5 次，绝不缩到 4KB。 */
      if(xhr.status===413){
        if(attempt<5){ msg.textContent='服务端忙，重试第 '+(attempt+1)+' 次…'; setTimeout(function(){nextChunk(attempt+1);},400); return; }
        if(CH>16*1024*1024){ CH=Math.floor(CH/2); nextChunk(0); return; }
        msg.textContent='上传失败: HTTP 413（多次重试仍拒绝）'; return;
      }
      if(xhr.status!==200 || !j || !j.ok){
        msg.textContent='上传失败: '+((j&&j.error)||('HTTP '+xhr.status)); return;
      }
      off += blob.size; nextChunk(0);
    };
    xhr.onerror=function(){ msg.textContent='上传失败（网络中断）'; };
    xhr.send(blob);
  }
  nextChunk(0); return;
  var off=0,chunk=512*1024,name=f.name;
  msg.textContent='上传中…'; bar.style.width='0%';
  function next(){
   if(off>=f.size){
    msg.textContent='上传完成，正在设为当前模型…'; bar.style.width='100%';
    api('/cgi-bin/rkllm_agent?model_adopt=1&name='+encodeURIComponent(name)+'&_='+Date.now()).then(function(x){msg.textContent=x&&x.ok?'已启用，服务重启中':((x&&x.error)||'启用失败');load();});
    return;
   }
   var blob=f.slice(off,Math.min(off+chunk,f.size));
   fetch('/cgi-bin/rkllm_agent?upload=1&raw=1&model=1&name='+encodeURIComponent(name)+'&offset='+off,{method:'POST',body:blob})
    .then(function(r){return r.json().catch(function(){return {ok:0,error:'HTTP '+r.status};});})
    .then(function(j){
      if(!j||!j.ok){
        // uhttpd 对过大的 POST 会直接 413；自动缩小分片重试同一偏移
        if(chunk>16*1024 && /Large|413|分片/.test(String(j.error||''))){ chunk=Math.floor(chunk/2); msg.textContent='分片过大，改为 '+Math.round(chunk/1024)+' KB 重试…'; return next(); }
        throw new Error((j&&j.error)||'分片写入失败');
      }
      off+=blob.size;bar.style.width=Math.round(off*100/f.size)+'%';next();
    })
    .catch(function(e){msg.textContent='上传失败: '+e.message;});
  }
  next();
 };
 load();
})();
</script>
]=]
	return html
end

function m.on_after_commit(self)
	-- 启用了服务但还没选模型时，自动挑一个已下载的 .rkllm（最新的优先），
	-- 避免刚刷固件/刚下完模型还要手动选一次。
	local p = io.popen("uci -q get rkllm.main.model 2>/dev/null")
	local cur = p and (p:read("*l") or "") or ""
	if p then p:close() end
	if cur == "" then
		local q = io.popen("ls -1t /opt/rkllm/models/*.rkllm 2>/dev/null | head -1")
		local f = q and (q:read("*l") or "") or ""
		if q then q:close() end
		if f ~= "" then
			f = f:gsub("'", "'\\''")
			sys.call("uci -q set rkllm.main.model='" .. f .. "' && uci -q commit rkllm")
		end
	end
	sys.call("/etc/init.d/rkllm restart >/dev/null 2>&1")
end

return m
