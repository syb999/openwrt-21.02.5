# SPDX-License-Identifier: GPL-2.0-only
#
# 从 rockchip-linux/kernel develop-6.1 的 drivers/crypto/rockchip/rkcrypto 拿过来的
# crypto-v3/v4 驱动（rk3576 用的就是 v4，注释里写明 "crypto v4 same with crypto-v3"）。
#
# 改动两处，其它保持上游原样：
#   1) 模块名从 rk_crypto.o 改成 rk_crypto_v4.o —— 本树里 drivers/crypto/rockchip/
#      还有主线那份 rk3288 驱动（也叫 rk_crypto.o），同名会在链接期撞车。
#   2) 只编 v3/v4 这条路径（本树目标 SoC 是 rk3576），v1/v2 的对象不参与，
#      免得为了它们再引入 CPU_RK3288/CPU_RK3568 这些厂商专用符号。

obj-$(CONFIG_CRYPTO_DEV_ROCKCHIP_V3) += rk_crypto_v4.o

rk_crypto_v4-objs := rk_crypto_core.o \
		rk_crypto_utils.o \
		rk_crypto_ahash_utils.o \
		rk_crypto_skcipher_utils.o \
		rk_crypto_v3.o \
		rk_crypto_v3_ahash.o \
		rk_crypto_v3_skcipher.o \
		rk_crypto_v2_akcipher.o \
		rk_crypto_v2_pka.o \
		rk_crypto_ecc.o \
		rk_sm2signature.asn1.o \
		rk_ecdsasignature.asn1.o \
		rk_crypto_bignum.o

$(obj)/rk_sm2signature.asn1.o: $(obj)/rk_sm2signature.asn1.c $(obj)/rk_sm2signature.asn1.h
$(obj)/rk_ecdsasignature.asn1.o: $(obj)/rk_ecdsasignature.asn1.c $(obj)/rk_ecdsasignature.asn1.h
$(obj)/rk_crypto_v2_akcipher.o: $(obj)/rk_sm2signature.asn1.h $(obj)/rk_ecdsasignature.asn1.h
