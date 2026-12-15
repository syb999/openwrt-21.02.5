#!/bin/sh
# 在 x86_64 转换机上把模型转成 RKLLM .rkllm（RK3576 / w4a16）
#
#   sh run.sh <模型> [输出.rkllm] [ctx]
#     <模型> 可以是：
#       *.gguf        —— 只支持 Q4_0 / F16 这类，Q8_0/Q4_K_M 会报不支持的量化类型
#       HF 目录       —— 含 config.json + safetensors 的原始权重（质量最好，吃内存）
#
# 例：
#   sh run.sh Qwen2.5-3B-Instruct-Q4_0.gguf
#   sh run.sh ./Qwen2.5-3B-Instruct out.rkllm 4096
set -e
cd "$(dirname "$0")"

MODEL="$1"
OUT="$2"
CTX="${3:-4096}"

[ -n "$MODEL" ] || { echo "usage: sh run.sh <model.gguf|hf_dir> [out.rkllm] [ctx]"; exit 2; }
[ -e "$MODEL" ] || { echo "找不到 $MODEL"; exit 1; }
[ -n "$OUT" ] || OUT="$(basename "$MODEL")_w4a16_rk3576.rkllm"
OUT="${OUT%.rkllm}.rkllm"

python3 -c "from rkllm.api import RKLLM" 2>/dev/null || {
    echo "!! 没有 rkllm-toolkit（它不在 PyPI，要装官方 whl，按 cp310/cp311/cp312 选）："
    echo "   curl -fL -o /tmp/rkllm_toolkit-1.3.1-cp310-cp310-linux_x86_64.whl \\"
    echo "     https://raw.githubusercontent.com/airockchip/rknn-llm/main/rkllm-toolkit/packages/rkllm_toolkit-1.3.1-cp310-cp310-linux_x86_64.whl"
    echo "   pip install /tmp/rkllm_toolkit-1.3.1-cp310-cp310-linux_x86_64.whl"
    exit 1
}
echo "== 输入: $MODEL"
echo "== 输出: $OUT   (ctx=$CTX)"

python3 convert.py -m "$MODEL" -o "$OUT" \
    --dtype-q w4a16_g32 --algo grq --npu-core 2 --ctx "$CTX"

ls -lh "$OUT"
md5sum "$OUT" | tee "$OUT.md5"
echo
echo "拷到设备： scp $OUT root@<设备IP>:/root/models/"
echo "然后在 LuCI「RKLLM 推理 → 服务设置」里选中它并保存（会自动重启服务）。"
