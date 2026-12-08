#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Qwen2.5-7B-Instruct → RKLLM (w4a16 / grq / rk3576) 转换脚本

在 x86 机器上跑（不需要 GPU，CPU 即可，但要有足够内存）：
    python3 convert.py -m ./Qwen2.5-7B-Instruct -o qwen2.5-7b_w4a16_rk3576.rkllm

关键参数（都可命令行覆盖）：
    --dtype  float16   7B 的 fp16 权重约 14GB；float32 会翻倍到 28GB，别用
    --algo   grq       w4a16 官方推荐算法（grq 只支持 4bit）
    --npu-core 2       rk3576 的 num_npu_core 只有 [1,2]
    --ctx    4096      max_context，必须是 32 的倍数，上限 16384
"""
import argparse
import os
import sys
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-m", "--model", required=True,
                    help="本地 HF 模型目录（含 config.json / *.safetensors）")
    ap.add_argument("-o", "--out", default="qwen2.5-7b-instruct_w4a16_rk3576.rkllm")
    ap.add_argument("--dtype", default="float16",
                    choices=["float16", "bfloat16", "float32"])
    ap.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    ap.add_argument("--dataset", default="./data_quant.json",
                    help="校准集 json；w4a16 是权重量化，通常只是走个流程")
    ap.add_argument("--dtype-q", default="w4a16",
                    choices=["w4a16", "w4a16_g32", "w4a16_g64", "w4a16_g128",
                             "w8a8", "w8a8_g128", "w8a8_g256", "w8a8_g512"])
    ap.add_argument("--algo", default="grq",
                    help="none|normal|normal_r1~r64|grq|grq_r1~r64（grq 只支持 4bit）")
    ap.add_argument("--npu-core", type=int, default=2, choices=[1, 2])
    ap.add_argument("--ctx", type=int, default=4096)
    ap.add_argument("--opt-level", type=int, default=1, choices=[0, 1])
    ap.add_argument("--hybrid-rate", type=float, default=0)
    args = ap.parse_args()

    is_gguf = args.model.lower().endswith(".gguf")
    if is_gguf:
        if not os.path.isfile(args.model):
            sys.exit(f"GGUF 文件不存在: {args.model}")
    elif not os.path.isdir(args.model):
        sys.exit(f"模型目录不存在: {args.model}")
    if args.ctx % 32 or args.ctx > 16384:
        sys.exit("--ctx 必须是 32 的倍数且 <= 16384")

    from rkllm.api import RKLLM

    t0 = time.time()
    llm = RKLLM()
    if is_gguf:
        print(f"[1/3] load_gguf: {args.model}", flush=True)
        ret = llm.load_gguf(model=args.model)
        if ret != 0:
            sys.exit(f"load_gguf 失败: {ret}")
    else:
        print(f"[1/3] load_huggingface: {args.model}  dtype={args.dtype} device={args.device}",
              flush=True)
        ret = llm.load_huggingface(model=args.model, model_lora=None,
                                   device=args.device, dtype=args.dtype,
                                   custom_config=None, load_weight=True)
        if ret != 0:
            sys.exit(f"load_huggingface 失败: {ret}")
    print(f"      ok, {time.time()-t0:.0f}s", flush=True)

    t1 = time.time()
    print(f"[2/3] build: {args.dtype_q} / {args.algo} / rk3576 / npu_core={args.npu_core} "
          f"/ ctx={args.ctx}（这一步最慢，CPU 上 7B 以小时计）", flush=True)
    def _build(**kw):
        return llm.build(optimization_level=args.opt_level,
                         target_platform="rk3576",
                         num_npu_core=args.npu_core,
                         extra_qparams=None,
                         hybrid_rate=args.hybrid_rate,
                         max_context=args.ctx, **kw)

    ret = -1
    if is_gguf:
        # 实测：GGUF（MOSTLY_Q4_0/Q8_0）必须 do_quantization=True，否则 toolkit 直接
        # 报 "do_quantization must be True, when GGMLQuantizationType is MOSTLY_Q4_0"。
        # Q4_0 的 block=32 → w4a16_g32；Q8_0 走 w8a8_g128 也能过，先试 g32。
        attempts = [
            dict(do_quantization=True, quantized_dtype="w4a16_g32",
                 quantized_algorithm="grq", dataset=args.dataset),
            dict(do_quantization=True, quantized_dtype="w4a16",
                 quantized_algorithm="grq", dataset=args.dataset),
        ]
    else:
        attempts = [dict(do_quantization=True, quantized_dtype=args.dtype_q,
                         quantized_algorithm=args.algo, dataset=args.dataset)]

    for i, kw in enumerate(attempts, 1):
        print(f"      build 尝试 {i}/{len(attempts)}: "
              f"do_quantization={kw.get('do_quantization')} "
              f"dtype={kw.get('quantized_dtype')}", flush=True)
        ret = _build(**kw)
        print(f"      -> ret={ret}", flush=True)
        if ret == 0:
            break
    if ret != 0:
        sys.exit("build 全部尝试都失败（把上面几行 ret 贴给我）")
    print(f"      ok, {time.time()-t1:.0f}s", flush=True)

    t2 = time.time()
    print(f"[3/3] export_rkllm: {args.out}", flush=True)
    ret = llm.export_rkllm(args.out)
    if ret != 0:
        sys.exit(f"export 失败: {ret}")

    size = os.path.getsize(args.out)
    print(f"\n完成: {args.out}  {size/1e9:.2f} GB  总耗时 {(time.time()-t0)/60:.1f} 分钟", flush=True)


if __name__ == "__main__":
    main()
