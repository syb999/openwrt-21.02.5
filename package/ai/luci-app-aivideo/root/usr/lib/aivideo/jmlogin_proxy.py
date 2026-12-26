#!/usr/bin/env python3
"""即梦登录反向代理（只用标准库）。

用途：把 https://jimeng.jianying.com 的登录页镜像到本机一个端口上，
让用户在浏览器里正常完成即梦登录；代理在转发响应时把 Set-Cookie 里的
sessionid 截获并写到 --sid-file（600），供 luci-app-aivideo 自动建账号。
只用于登录，不代理出片接口。
"""
import argparse
import http.server
import os
import re
import socketserver
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UPSTREAM = "https://jimeng.jianying.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")

# 读取上游响应时忽略这些逐跳头
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailers", "transfer-encoding", "upgrade", "content-encoding",
       "content-length"}


def clean_set_cookie(h):
    """把上游 Cookie 改成对代理源可用的 host-only cookie。"""
    parts = [p.strip() for p in h.split(";")]
    if not parts:
        return h
    keep = [parts[0]]
    for p in parts[1:]:
        low = p.lower()
        if low.startswith("domain=") or low.startswith("secure") or low.startswith("partitioned"):
            continue
        if low.startswith("samesite=none"):
            continue
        keep.append(p)
    return "; ".join(keep)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "jmlogin-proxy/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        try:
            sys.stderr.write("[jmlogin] %s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
            sys.stderr.flush()
        except Exception:
            pass

    def _save_sid(self, sid):
        try:
            sid = (sid or "").strip()
            if not sid:
                return
            tmp = self.server.sid_file + ".tmp"
            with open(tmp, "w") as f:
                f.write(sid)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.server.sid_file)
            self.log_message("captured sessionid -> %s", self.server.sid_file)
        except Exception as e:
            self.log_message("write sid failed: %s", e)

    def _proxy(self, method):
        # JS 读不到 HttpOnly cookie 时的兜底上报入口
        if self.path.startswith("/__jm_capture"):
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                sid = (q.get("sid") or [""])[0]
                if sid:
                    self._save_sid(sid)
            except Exception:
                pass
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        # 已经带在 Cookie 头里的 sessionid 也顺手捕获（浏览器重定向后常见）
        try:
            ck = self.headers.get("Cookie") or ""
            m = re.search(r"(?:^|;\s*)sessionid=([^;]+)", ck)
            if m:
                self._save_sid(m.group(1))
        except Exception:
            pass
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None
        url = UPSTREAM + self.path
        base = "http://" + (self.headers.get("Host") or ("127.0.0.1:%d" % self.server.server_port))
        hdrs = {}
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in HOP or lk in ("host", "content-length"):
                continue
            if lk == "cookie":
                # 去掉我们自己的 token cookie，不转给上游
                v = "; ".join([c.strip() for c in v.split(";")
                               if c.strip() and not c.strip().lower().startswith("jm_token=")])
                if not v:
                    continue
            if lk in ("origin", "referer"):
                v = v.replace(base, UPSTREAM)
                if lk == "origin":
                    v = UPSTREAM
            if lk == "accept-encoding":
                continue
            hdrs[k] = v
        hdrs["User-Agent"] = UA
        hdrs["Accept-Encoding"] = "identity"
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        ctx = ssl.create_default_context()
        try:
            resp = urllib.request.urlopen(req, timeout=40, context=ctx)
        except urllib.error.HTTPError as e:
            resp = e
        except Exception as e:
            msg = ("proxy upstream error: %s" % e).encode()
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(msg)
            return

        code = getattr(resp, "status", None) or resp.getcode()
        ctype = resp.headers.get("Content-Type", "")
        # 先处理 cookie 捕获（包括 302 响应）
        setcookies = resp.headers.get_all("Set-Cookie") or []
        captured = None
        for sc in setcookies:
            m = re.search(r"(?:^|;\s*)sessionid=([^;]+)", sc)
            if not m:
                m = re.search(r"(?:^|;\s*)sessionid_ss=([^;]+)", sc)
            if m and m.group(1).strip():
                captured = m.group(1).strip()
        if captured:
            self._save_sid(captured)

        data = resp.read()
        if "text/html" in ctype.lower() and data:
            try:
                txt = data.decode("utf-8", "replace")
                txt = txt.replace("https://jimeng.jianying.com", base)
                txt = txt.replace("//jimeng.jianying.com", "//" + base.split("//", 1)[1])
                # 页面里的 SDK 会用 https://<当前hostname> 拼 API 地址（不带端口），
                # 在 HTTP 代理下会打不到；注入脚本把发往本机 443 的请求改回代理端口。
                host = base.split("//", 1)[1].split(":", 1)[0]
                inject = (
                    "<script>(function(){var P=%r,H=%r;"
                    "function fix(u){try{u=String(u);"
                    "if(u.indexOf('https://'+H)===0||u.indexOf('http://'+H)===0)return P+u.slice(u.indexOf(H)+H.length);"
                    "if(u.indexOf('//'+H)===0)return P+u.slice(2+H.length);"
                    "}catch(e){}return u;}"
                    "var of=window.fetch;if(of){window.fetch=function(i,o){"
                    "if(typeof i==='string')i=fix(i);else if(i&&i.url)i=new Request(fix(i.url),i);"
                    "return of.call(this,i,o);};}"
                    "var oo=XMLHttpRequest.prototype.open;"
                    "XMLHttpRequest.prototype.open=function(m,u){var a=Array.prototype.slice.call(arguments);"
                    "a[1]=fix(u);return oo.apply(this,a);};"
                    "try{var od=Object.getOwnPropertyDescriptor(Document.prototype,'cookie');"
                    "if(od&&od.set){Object.defineProperty(Document.prototype,'cookie',{"
                    "get:function(){return od.get.call(this)},"
                    "set:function(v){od.set.call(this,v);"
                    "try{var m=/sessionid(_ss)?=([^;]+)/.exec(String(v));"
                    "if(m){var f=window.fetch;f('/__jm_capture?sid='+encodeURIComponent(m[2]));}}catch(e){}}});}}catch(e){}"
                    "})();</script>"
                ) % (base, host)
                if "<head" in txt:
                    idx = txt.find(">", txt.find("<head")) + 1
                    txt = txt[:idx] + inject + txt[idx:]
                else:
                    txt = inject + txt
                data = txt.encode("utf-8")
            except Exception:
                pass

        self.send_response(code)
        for k, v in resp.headers.items():
            lk = k.lower()
            if lk in HOP or lk == "set-cookie":
                continue
            if lk == "location":
                v = v.replace(UPSTREAM, base)
            if lk == "content-security-policy":
                continue
            if lk == "content-type" and "text/html" in ctype.lower():
                v = "text/html; charset=utf-8"
            self.send_header(k, v)
        for sc in setcookies:
            self.send_header("Set-Cookie", clean_set_cookie(sc))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def do_GET(self):
        self._proxy("GET")

    def do_POST(self):
        self._proxy("POST")

    def do_HEAD(self):
        self._proxy("HEAD")

    def do_OPTIONS(self):
        self._proxy("OPTIONS")


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8088)
    ap.add_argument("--sid-file", required=True)
    ap.add_argument("--idle", type=int, default=600)
    ap.add_argument("--pid-file", default="")
    a = ap.parse_args()
    os.makedirs(os.path.dirname(a.sid_file), exist_ok=True)
    if a.pid_file:
        try:
            with open(a.pid_file, "w") as f:
                f.write(str(os.getpid()))
        except Exception:
            pass
    srv = Server(("0.0.0.0", a.port), Handler)
    srv.sid_file = a.sid_file
    last = [time.time()]

    def tick():
        while True:
            time.sleep(30)
            # 超过 idle 秒没有任何访问就退出
            if time.time() - last[0] > a.idle:
                try:
                    srv.shutdown()
                except Exception:
                    pass
                return

    # 记录访问时间：挂一层简单处理
    orig = Handler.handle_one_request

    def h(self):
        last[0] = time.time()
        return orig(self)
    Handler.handle_one_request = h
    t = threading.Thread(target=tick, daemon=True)
    t.start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if a.pid_file:
            try:
                os.remove(a.pid_file)
            except Exception:
                pass


if __name__ == "__main__":
    main()
