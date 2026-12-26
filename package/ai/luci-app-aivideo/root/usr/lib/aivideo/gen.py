#!/usr/bin/env python3
"""本机（OpenWrt）直接调即梦出片：只用标准库。
用法:
  gen.py quota
  gen.py gen --prompt "..." [--ratio 16:9] [--duration 5] [--model 3.0-fast] [--out /www/aivideo_out/x.mp4]
登录态从文件读（默认 /etc/aivideo/sessionid），不进命令行、不进源码。
"""
import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.request
import uuid

BASE = "https://jimeng.jianying.com"
AID = 513695
APPVR = "5.8.0"
PF = "7"
WEB_VERSION = "7.5.0"
DA_VERSION = "3.3.20"
SESS_FILE = os.environ.get("AIVIDEO_SESS", "/etc/aivideo/sessionid")

MODELS = {
    "3.0-fast": "dreamina_ic_generate_video_model_vgfm_3.0_fast",
    "3.0": "dreamina_ic_generate_video_model_vgfm_3.0",
    "3.0-pro": "dreamina_ic_generate_video_model_vgfm_3.0_pro",
    "1.5-pro": "dreamina_ic_generate_video_model_vgfm_3.5_pro",
    "s2.0": "dreamina_ic_generate_video_model_vgfm_lite",
}

WEB_ID = random.randrange(int(7e17), int(8e17))
USER_ID = str(uuid.uuid4())

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")


def read_session():
    try:
        with open(SESS_FILE) as f:
            s = f.read().strip()
    except OSError:
        s = ""
    if not s:
        raise SystemExit("missing sessionid file: %s" % SESS_FILE)
    return s


def cookie_header(sid):
    ts = int(time.time())
    return "; ".join([
        "_tea_web_id=%d" % WEB_ID, "is_staff_user=false", "store-region=cn-gd",
        "store-region-src=uid",
        "sid_guard=%s%%7C%d%%7C5184000%%7CMon%%2C+03-Feb-2025+08%%3A17%%3A09+GMT" % (sid, ts),
        "uid_tt=%s" % USER_ID, "uid_tt_ss=%s" % USER_ID,
        "sid_tt=%s" % sid, "sessionid=%s" % sid, "sessionid_ss=%s" % sid,
    ])


def sign(uri, device_time):
    return hashlib.md5(("9e2c|%s|%s|%s|%s||11ac" % (uri[-7:], PF, APPVR, device_time)).encode()).hexdigest()


def api(path, data=None, extra_params=None, timeout=30):
    sid = read_session()
    ts = str(int(time.time() * 1000))
    params = {"aid": AID, "device_platform": "web", "region": "CN", "webId": WEB_ID}
    params.update(extra_params or {})
    qs = "&".join("%s=%s" % (k, v) for k, v in params.items())
    url = "%s%s?%s" % (BASE, path, qs)
    body = json.dumps(data if data is not None else {}, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    hdrs = {
        "Accept": "application/json, text/plain, */*",
        "Accept-language": "zh-CN,zh;q=0.9",
        "Appid": str(AID), "Appvr": APPVR, "Pf": PF,
        "Content-Type": "application/json",
        "Origin": BASE, "Referer": BASE,
        "User-Agent": UA,
        "Cookie": cookie_header(sid),
        "Device-Time": ts, "Sign": sign(path, ts), "Sign-Ver": "1",
    }
    for k, v in hdrs.items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _parse_credit(r):
    resp = r.get("response")
    if isinstance(resp, str):
        try:
            resp = json.loads(resp)
        except Exception:
            resp = {}
    if not isinstance(resp, dict) or not resp:
        resp = r.get("data") if isinstance(r.get("data"), dict) else {}
    credit = (resp or {}).get("credit") or {}
    gift = int(credit.get("gift_credit") or 0)
    vip = int(credit.get("vip_credit") or 0)
    buy = int(credit.get("purchase_credit") or 0)
    return gift + vip + buy, gift, vip, buy


def quota():
    """查积分；登录失效（ret != 0）要明确报错，不能返回 balance=0 冒充。
    余额为 0 时顺手领取即梦每日免费额度（/commerce/v1/benefits/credit_receive，
    source=2 表示 Web 端），否则刚登录的账号会一直显示 0 积分。"""
    try:
        r = api("/commerce/v1/benefits/user_credit")
    except Exception as e:
        return {"ok": False, "error": "查询积分失败: %s" % str(e)[:100], "balance": None}
    if str(r.get("ret")) != "0":
        return {"ok": False, "error": r.get("errmsg") or ("ret=" + str(r.get("ret"))),
                "balance": None}
    bal, gift, vip, buy = _parse_credit(r)
    received = 0
    if bal == 0:
        try:
            rr = api("/commerce/v1/benefits/credit_receive", data={"source": 2})
            if str(rr.get("ret")) == "0":
                dd = rr.get("data") if isinstance(rr.get("data"), dict) else {}
                received = int(dd.get("receive_quota") or dd.get("cur_total_credits") or 0)
                r2 = api("/commerce/v1/benefits/user_credit")
                if str(r2.get("ret")) == "0":
                    b2, g2, v2, p2 = _parse_credit(r2)
                    if b2 >= bal:
                        bal, gift, vip, buy = b2, g2, v2, p2
        except Exception:
            pass
    out = {"ok": True, "balance": bal, "gift": gift, "vip": vip, "purchase": buy}
    if received:
        out["received"] = received
    return out


def build_draft(model_key, prompt, ratio, duration_ms, ref_uri=None):
    cid = str(uuid.uuid4())
    now_ms = int(time.time() * 1000)
    return {
        "type": "draft", "id": str(uuid.uuid4()), "min_version": "3.0.5",
        "is_from_tsn": True, "version": DA_VERSION,
        "main_component_id": cid,
        "component_list": [{
            "type": "video_base_component", "id": cid, "min_version": "1.0.0",
            "metadata": {"type": "", "id": str(uuid.uuid4()), "created_platform": 3,
                         "created_platform_version": "", "created_time_in_ms": now_ms,
                         "created_did": ""},
            "generate_type": "gen_video", "aigc_mode": "workbench",
            "abilities": {"type": "", "id": str(uuid.uuid4()), "gen_video": {
                "id": str(uuid.uuid4()), "type": "",
                "text_to_video_params": {
                    "type": "", "id": str(uuid.uuid4()), "model_req_key": model_key,
                    "priority": 0, "seed": random.randrange(2500000000, 3500000000),
                    "video_aspect_ratio": ratio,
                    "video_gen_inputs": [dict({
                        "duration_ms": duration_ms, "fps": 24, "id": str(uuid.uuid4()),
                        "min_version": "3.0.5", "prompt": prompt, "resolution": "720p",
                        "type": "", "video_mode": 0 if ref_uri else 2,
                    }, **({"first_frame_image": {
                        "format": "", "height": 0, "id": str(uuid.uuid4()),
                        "image_uri": ref_uri, "name": "", "platform_type": 1,
                        "source_from": "upload", "type": "image",
                        "uri": ref_uri, "width": 0,
                    }} if ref_uri else {}))],
                },
                "video_task_extra": json.dumps({"enterFrom": "click", "isDefaultSeed": 1,
                                                "promptSource": "custom", "isRegenerate": False,
                                                "originSubmitId": str(uuid.uuid4())}),
            }},
        }],
    }


def build_omni_draft(model_key, prompt, ratio, duration_ms, ref_uri):
    """主体参考（omni_reference）：跨镜头锁住同一个人/物的外观。"""
    cid = str(uuid.uuid4())
    now_ms = int(time.time() * 1000)
    material = {"type": "", "id": str(uuid.uuid4()), "material_type": "image",
                "image_info": {"type": "image", "id": str(uuid.uuid4()),
                               "source_from": "upload", "platform_type": 1, "name": "",
                               "image_uri": ref_uri, "uri": ref_uri,
                               "width": 0, "height": 0, "format": ""}}
    meta_list = [{"meta_type": "image", "text": "", "material_ref": {"material_idx": 0}},
                 {"meta_type": "text", "text": " " + prompt}]
    metrics = json.dumps({"enterFrom": "click", "isDefaultSeed": 1, "isRegenerate": False,
                          "originSubmitId": str(uuid.uuid4()),
                          "functionMode": "omni_reference",
                          "sceneOptions": json.dumps([{
                              "type": "video", "scene": "BasicVideoGenerateButton",
                              "modelReqKey": model_key, "videoDuration": duration_ms // 1000,
                              "materialTypes": [1]}])}, ensure_ascii=False)
    return {
        "type": "draft", "id": str(uuid.uuid4()), "min_version": "3.3.9",
        "min_features": ["AIGC_Video_UnifiedEdit"], "is_from_tsn": True,
        "version": DA_VERSION, "main_component_id": cid,
        "component_list": [{
            "type": "video_base_component", "id": cid, "min_version": "1.0.0",
            "aigc_mode": "workbench", "generate_type": "gen_video", "process_type": 1,
            "metadata": {"type": "", "id": str(uuid.uuid4()), "created_platform": 3,
                         "created_platform_version": "", "created_time_in_ms": str(now_ms),
                         "created_did": ""},
            "abilities": {"type": "", "id": str(uuid.uuid4()), "gen_video": {
                "id": str(uuid.uuid4()), "type": "",
                "text_to_video_params": {
                    "type": "", "id": str(uuid.uuid4()), "model_req_key": model_key,
                    "priority": 0, "seed": random.randrange(2500000000, 3500000000),
                    "video_aspect_ratio": ratio,
                    "video_gen_inputs": [{
                        "type": "", "id": str(uuid.uuid4()), "min_version": DA_VERSION,
                        "prompt": "", "video_mode": 2, "fps": 24,
                        "duration_ms": duration_ms,
                        "unified_edit_input": {"type": "", "id": str(uuid.uuid4()),
                                               "material_list": [material],
                                               "meta_list": meta_list},
                        "idip_meta_list": [],
                    }],
                },
                "video_task_extra": metrics,
            }},
        }],
    }, metrics


def submit(prompt, ratio, seconds, model, ref_uri=None, ref_mode="first"):
    model_key = MODELS.get(model, MODELS["3.0-fast"])
    submit_id = str(uuid.uuid4())
    commerce = {"benefit_type": "basic_video_operation_vgfm_v_three",
                "resource_id": "generate_video", "resource_id_type": "str",
                "resource_sub_type": "aigc"}
    if ref_uri and ref_mode == "omni":
        draft, metrics = build_omni_draft(model_key, prompt, ratio, seconds * 1000, ref_uri)
    else:
        draft = build_draft(model_key, prompt, ratio, seconds * 1000, ref_uri)
        metrics = json.dumps({"enterFrom": "click", "isDefaultSeed": 1,
                              "promptSource": "custom", "isRegenerate": False,
                              "originSubmitId": submit_id})
    data = {
        "extend": {"root_model": model_key, "m_video_commerce_info": commerce,
                   "m_video_commerce_info_list": [commerce]},
        "submit_id": submit_id,
        "metrics_extra": metrics,
        "draft_content": json.dumps(draft, ensure_ascii=False),
        "http_common_info": {"aid": AID},
    }
    if os.environ.get("AIVIDEO_DRYRUN"):
        sys.stderr.write("DRYRUN submit payload\n")
        return {"ret": "0", "dryrun": True, "payload": data}
    r = api("/mweb/v1/aigc_draft/generate", data,
            {"aigc_features": "app_lip_sync", "web_version": WEB_VERSION,
             "da_version": DA_VERSION, "web_component_open_flag": 1}, timeout=60)
    return r



def pick_record(resp, history_id):
    """即梦返回 data = {history_id: record}，也兼容 history_list / history_records。"""
    d = resp.get("data") or {}
    if not isinstance(d, dict):
        return None
    if isinstance(d.get(history_id), dict):
        return d[history_id]
    for key in ("history_list", "history_records"):
        lst = d.get(key)
        if isinstance(lst, list) and lst:
            return lst[0]
    for v in d.values():
        if isinstance(v, dict) and ("status" in v or "item_list" in v):
            return v
    return None


def item_ids(items):
    out = []
    for it in items or []:
        ca = it.get("common_attr") or {}
        iid = ca.get("local_item_id") or ca.get("id") or it.get("item_id") or it.get("id")
        if iid:
            out.append(str(iid))
    return out


def local_clean_url(items):
    """走 /mweb/v1/get_local_item_list（is_for_video_download）拿无水印原片。"""
    ids = item_ids(items)
    if not ids:
        return None
    try:
        r = api("/mweb/v1/get_local_item_list", {
            "item_id_list": [ids[0]],
            "pack_item_opt": {"scene": 1, "need_data_integrity": True},
            "is_for_video_download": True,
        }, timeout=40)
    except Exception:
        return None
    return pick_url(r)


# ---------------- 图片上传（主角参考图） ----------------
import datetime
import hmac
import random as _rand
import string
import zlib

IMAGEX = "https://imagex.bytedanceapi.com/"
SERVICE_ID = "tb4s082cfz"


def _sigv4(ak, sk, token, method, params, body_str=""):
    """即梦网页端用的 AWS SigV4 变体（canonical path 固定 '/', 不带 host 头）。"""
    amz = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    day = amz[:8]
    hdrs = {"X-Amz-Date": amz, "X-Amz-Security-Token": token}
    if body_str:
        hdrs["X-Amz-Content-Sha256"] = hashlib.sha256(body_str.encode()).hexdigest()
    keys = sorted(hdrs.keys())
    signed = ";".join(k.lower() for k in keys)
    canon_hdrs = "".join("%s:%s\n" % (k.lower(), hdrs[k]) for k in keys)
    qs = "&".join("%s=%s" % (k, v) for k, v in params)
    body_hash = hashlib.sha256((body_str or "").encode()).hexdigest()
    canon = "\n".join([method.upper(), "/", qs, canon_hdrs, signed, body_hash])
    scope = "%s/cn-north-1/imagex/aws4_request" % day
    sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope,
                      hashlib.sha256(canon.encode()).hexdigest()])

    def _hm(k, m):
        return hmac.new(k, m.encode(), hashlib.sha256).digest()

    k = _hm(("AWS4" + sk).encode(), day)
    k = _hm(k, "cn-north-1")
    k = _hm(k, "imagex")
    k = _hm(k, "aws4_request")
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    hdrs["Authorization"] = ("AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s"
                             % (ak, scope, signed, sig))
    return hdrs


def upload_image(path):
    """把本地图片传到即梦，返回 image_uri（用于首帧/参考图）。"""
    with open(path, "rb") as f:
        data = f.read()
    if not data:
        raise SystemExit("图片为空: %s" % path)
    auth = None
    for scene in (2, "video_cover"):
        try:
            r = api("/mweb/v1/get_upload_token",
                    {"scene": scene},
                    {"aid": AID, "da_version": "3.2.2", "aigc_features": "app_lip_sync"})
            cand = r.get("data") or r
            if cand.get("access_key_id"):
                auth = cand
                break
        except Exception:
            continue
    if not auth:
        raise SystemExit("获取上传凭证失败（登录态可能失效）")
    ak, sk, tok = auth["access_key_id"], auth["secret_access_key"], auth["session_token"]
    crc = format(zlib.crc32(data) & 0xFFFFFFFF, "x")

    rnd = "%011d" % _rand.randrange(10 ** 10, 10 ** 11)
    params = [("Action", "ApplyImageUpload"), ("FileSize", len(data)),
              ("ServiceId", SERVICE_ID), ("Version", "2018-08-01"), ("s", rnd)]
    qs = "&".join("%s=%s" % (k, v) for k, v in params)
    hdrs = _sigv4(ak, sk, tok, "GET", params)
    req = urllib.request.Request(IMAGEX + "?" + qs, headers=hdrs)
    res = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
    addr = (res.get("Result") or {}).get("UploadAddress") or {}
    store = (addr.get("StoreInfos") or [{}])[0]
    host = (addr.get("UploadHosts") or [""])[0]
    if not host or not store.get("StoreUri"):
        raise SystemExit("申请上传地址失败: %s" % json.dumps(res, ensure_ascii=False)[:200])

    up = urllib.request.Request(
        "https://%s/upload/v1/%s" % (host, str(store["StoreUri"]).lstrip("/")),
        data=data, method="POST",
        headers={"Authorization": store.get("Auth", ""), "Content-Crc32": crc,
                 "Content-Type": "application/octet-stream"})
    r2 = json.loads(urllib.request.urlopen(up, timeout=60).read().decode())
    if r2.get("code") != 2000:
        raise SystemExit("上传失败: %s" % json.dumps(r2, ensure_ascii=False)[:200])

    cparams = [("Action", "CommitImageUpload"), ("FileSize", len(data)),
               ("ServiceId", SERVICE_ID), ("Version", "2018-08-01")]
    cbody = json.dumps({"SessionKey": addr.get("SessionKey", "")}, separators=(",", ":"))
    chdrs = _sigv4(ak, sk, tok, "POST", cparams, cbody)
    chdrs["Content-Type"] = "application/json"
    cqs = "&".join("%s=%s" % (k, v) for k, v in cparams)
    creq = urllib.request.Request(IMAGEX + "?" + cqs, data=cbody.encode(),
                                  headers=chdrs, method="POST")
    r3 = json.loads(urllib.request.urlopen(creq, timeout=30).read().decode())
    uri = ((r3.get("Result") or {}).get("Results") or [{}])[0].get("Uri")
    if not uri:
        raise SystemExit("提交上传失败: %s" % json.dumps(r3, ensure_ascii=False)[:200])
    return uri

PICK = re.compile(r'https://[^"\s\\]+')


def pick_url(obj):
    s = json.dumps(obj, ensure_ascii=False)
    urls = [u.replace("\\u0026", "&") for u in PICK.findall(s)]
    urls = [u for u in urls if "fplay" not in u]
    mp4 = [u for u in urls if "mime_type=video_mp4" in u or ".mp4" in u or "/video/tos/" in u]
    urls = mp4 or urls
    if not urls:
        return None
    def score(u):
        # 先看是否带水印（display_watermark / lr=display），再比码率
        bad = 1 if ("display_watermark" in u or "watermark" in u) else 0
        m = re.search(r"[?&]br=(\d+)", u)
        return (bad, -(int(m.group(1)) if m else 0))
    urls.sort(key=score)
    return urls[0]


def wait_result(history_id, limit=900, gap=4):
    t0 = time.time()
    while time.time() - t0 < limit:
        time.sleep(gap)
        r = api("/mweb/v1/get_history_by_ids", {"history_ids": [history_id]})
        if os.environ.get("AIVIDEO_DEBUG"):
            sys.stderr.write("POLL %s\n" % json.dumps(r, ensure_ascii=False)[:400])
        rec = pick_record(r, history_id)
        if not rec:
            continue
        status = int(rec.get("status") or 0)
        if status == 30:
            raise SystemExit("生成失败: fail_code=%s" % rec.get("fail_code"))
        if status in (21, 50):
            items = rec.get("item_list") or []
            url = local_clean_url(items) or pick_url(items or rec)
            if url:
                return url
        # 20/42/45 继续等
    raise SystemExit("等待超时（%ds）" % limit)


def download(url, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": BASE + "/"})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=180) as r, open(tmp, "wb") as f:
        while True:
            c = r.read(1 << 16)
            if not c:
                break
            f.write(c)
    os.replace(tmp, dest)
    return os.path.getsize(dest)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("quota")
    g = sub.add_parser("gen")
    g.add_argument("--prompt", required=True)
    g.add_argument("--ratio", default="16:9")
    g.add_argument("--duration", type=int, default=5)
    g.add_argument("--model", default="3.0-fast")
    g.add_argument("--out", required=True)
    g.add_argument("--ref", default="", help="主角参考图（本地路径）")
    g.add_argument("--ref-mode", default="first", choices=["first", "omni"],
                   help="first=首帧（默认，便宜）；omni=主体参考（跨镜头锁主体）")
    g.add_argument("--dry-run", action="store_true", help="只构造请求并打印，不真的提交/扣积分")
    a = ap.parse_args()

    if a.cmd == "quota":
        print(json.dumps(quota(), ensure_ascii=False))
        return 0

    if a.dry_run:
        os.environ["AIVIDEO_DRYRUN"] = "1"
    t0 = time.time()
    ref_uri = None
    if a.ref:
        ref_uri = upload_image(a.ref)
        sys.stderr.write("ref uploaded: %s\n" % ref_uri[:40])
    r = submit(a.prompt, a.ratio, a.duration, a.model, ref_uri, a.ref_mode)
    if r.get("dryrun"):
        print(json.dumps({"ok": 1, "dry_run": True, "ref_mode": a.ref_mode,
                          "has_ref": bool(ref_uri),
                          "draft_keys": list(json.loads(r["payload"]["draft_content"]).keys()),
                          "metrics_mode": json.loads(r["payload"]["metrics_extra"]).get("functionMode", "-")},
                         ensure_ascii=False))
        return 0
    if str(r.get("ret")) not in ("0", "None") and not (r.get("data") or {}).get("aigc_data"):
        print(json.dumps({"ok": 0, "error": "提交被拒: %s" % json.dumps(r, ensure_ascii=False)[:300]},
                         ensure_ascii=False))
        return 1
    ad = (r.get("data") or {}).get("aigc_data") or {}
    hid = ad.get("history_record_id") or (ad.get("task") or {}).get("task_id")
    if not hid:
        print(json.dumps({"ok": 0, "error": "没拿到任务ID: %s" % json.dumps(r, ensure_ascii=False)[:300]},
                         ensure_ascii=False))
        return 1
    url = wait_result(hid)
    size = download(url, a.out)
    print(json.dumps({"ok": 1, "file": a.out, "bytes": size, "url": url,
                      "elapsed": round(time.time() - t0, 1)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
