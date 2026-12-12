# C Agent — RKLLM 本地 AI 助手

从 `luci-app-llama` 的 C agent 移植，路径和后端改为：

- agent：`/opt/rkllm/agent/agent-c`
- CGI：`/www/cgi-bin/rkllm_agent`
- 插件：`/opt/rkllm/agent/plugins/*.so`
- 工作目录：`/tmp/rkllm_agent`
- 产物：`/opt/rkllm_output/<YYYY-MM-DD>/<plugin>/`
- 模型服务：`/etc/config/rkllm`，默认端口 8095

## 目录

```text
agent.c        HTTP 客户端 / JSON / 插件加载 / 工具路由
cgi.c          ?task ?job ?env ?file ?upload ?stop_job ?auto* ?vprog
json.c json.h  轻量 JSON
plugin.h       插件接口
memcheck.c     内存记账
memstat.sh     汇总 [mem] 日志
media.c        8091 视频 Range 服务
desub_fill.c   时间域去字幕
desub_shot.c   按镜头去字幕（scan/apply）
omr_rknn.c     OMR RKNN 工具源码
tools/asr_sherpa.c  ASR 运行时源码
plugins/       16 个插件
```

## 编译

```sh
make
make install DESTDIR=/tmp/pkg
```

完整固件包由 `package/ai/npu/luci-app-rkllm/Makefile` 编译：

```sh
make package/ai/npu/luci-app-rkllm/compile V=s
```

## 说明

- ASR 运行时使用预编译的 `/opt/rkllm/asr/asr_sherpa`；
  对应源码在 `tools/asr_sherpa.c`。
- OMR 使用预编译的 `/opt/rkllm/omr/omr_detect`；
  对应源码在 `omr_rknn.c`，重新构建时需要 RKNN SDK 的 `librknnrt.so`。
- 插件停用名单：`/etc/rkllm.plugoff`。
