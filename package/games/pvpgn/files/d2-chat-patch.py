#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PvPGN Diablo II 1.14d 聊天中文补丁 (pvpgn-d2-chat-patch)

作用：给原版 Diablo II 1.14d Game.exe 打补丁，实现聊天频道中文显示支持：
- 聊天行显示服务端 UTF-8 中文（不再字间 ?/乱码）
- 输入栏正确显示中文（GBK 输入按 CP936 解码并简转繁显示）
- 发送中文时 GBK→Unicode→简体转繁体→UTF-8
- 去掉客户端本地回显行（由服务端统一回传，避免 ???? 行）
- 支持角色名显示（账号不泄露）
- 全局界面字符串简转繁：修复 zhTW 客户端里使用简体译文的界面文本
  （例如阿卡拉任务奖励的“重置属性/技能点数”、赦免徽章说明）中个别字显示为 ?

用法：
  Linux:   python3 pvpgn-d2-chat-patch.py [--gameexe 路径] [--restore] [--force]
  Windows: python pvpgn-d2-chat-patch.py [--gameexe 路径] [--restore] [--force]
默认自动查找 /opt/diablo2/Game.exe、Wine 前缀中的 Diablo II/Game.exe、
Windows 注册表 InstallPath、Program Files 下的 Diablo II/Game.exe 等。
首次打补丁会自动备份原文件为 Game.exe.pvpgn.bak；旧版补丁会基于该备份自动升级。
"""
import argparse
import base64
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys

ORIG_SIZE = 3618792
ORIG_SHA256 = "631066c1649c4ea9ffe48bf97e24c00bca1f7a6759c21150f1a79982589adaaf"
NEW_SIZE = 3633152
NEW_RVA = 0x5ba000
SECTION_RAW_SIZE = 0x3000
SECTION_DATA = base64.b64decode("""VYnlU1ZXi0UIi00Mi1UQUlBq/1FqAGioAwAA6Dp1z/9QhcB+OonCi00IhdJ+MQ+3AYXAdCq+AKSb
AL+YCgAAhf90Fg+3HjnDdAh3DYPGBE/r7Q+3RgJmiQGDwQJK68tYicaLTQxqAGoAaP8AAABRav+L
TQhRagBo6f0AAP8VlMFsAInwX15bXcIMAJCQkJCQkJCQkJCQkJCQkJCQkJCQkFWJ5YPsDFNWV4nW
ic+JTfQPtwaFwA+EgwAAAD2BAAAAcm49/gAAAHdnD7deAoXbdF+D+0ByWoH7/gAAAHdSiEX8iF39
jU34agFRagKNTfxRagBoqAMAAOhedM//hcB+MA+3Rfi6AKSbALmYCgAAhcl0Ew+3GjnDdAh3CoPC
BEnr7Q+3QgJmiQeDxwKDxgTrgGaJB4PHAoPGAuly////ZscHAACLRfRfXluJ7F3DkJCQVYnlU1ZX
g+wYic6Jz4tFCIlF8IXAdHAPtwqDbfABhcl0aYH5AE4AAHJIgfn/nwAAd0DHRewAAAAAx0XomAoA
AItF7DtF6HMqA0Xo0egPtxyFAKSbADnLchF3Cg+3DIUCpJsA6w2JRejr1o1YAYld7OvOZokPg8cC
g8ICg33wAHWWg23wAesEg23wAYN98P90EYtN8IPBATHA0enzqxHJZvOrifCDxBhfXltdwgQA9moB
UWoCjU30UWoAaKgDAADoRnPP/4XAfjYPt0X2ugCkmwC5mAoAAIXJdBMPtxo5w3QIdwqDwgRJ6+0P
t0ICZokHg8cCg8YE/0386XD///9miQeDxwKDxgL/TfzpX////4tFCItN+I0MQTnPcwpmxwcAAIPH
Auvyi0X4X15biexdwgQAkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQ
kJCQkJCQkJCQkJCQkJCQkJCQkJBTVldVieWD7BCJTfyJzr8ApJsAD7cKhcl0VYH5AE4AAHJCgfn/
nwAAdzrHRfgAAAAAx0X0mAoAAItF+Itd9DnYcyIB2NHoD7cchznLcg53Bw+3TIcC6w2JRfTr3I1Y
AYld+OvUZokOg8YCg8IC66RmxwYAAItF/IPEEF1fXlvDkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQ
kJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQ
kJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQ
kJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQUFZHM5CQkJCQkJCQkJCQkDc0
jFA5NHY0PTRRUEc0czRINDJQVDRvNGk0OFHlNI9S8DSDUgk1mlKKNVpWnjWOVQ42GjavNgQ3wDaw
WuM2DzfkNktbxjcPOOU3fl1OOFNeGDluOT055GFqOXphzzmGY9A5czrROZ1k3znTZPA5/WQrOlw6
TjvhaE87MmlkOyJqdDsramk8sGtuPKhrvzwHcNQ852/VPGFw4Dy+b+E8xG/9PDBwCz1ab4k9Ap62
PfZxvT1xcY0+cXPFPq90JUB7QFZAnHe1QL14xUD+eElBD3pfQUd68kF0e2RCVHw2Q7dCN0MsfThD
M345Q0V9OkPZQjtD2kI8Q5B9PUO1fT5D+0I/Q/lCQEN/fkFDeH5gQ2ZDrEOxQ91DnoHTRLWF1USz
hdZE7YXoREN/1kWuh0xGYUZTRmyJI0ciiiRHwZ8nRwBHKUeMi1lHmYyNR3xHkEfwjOJHjo56Sf6R
fUn6k35JcUmCSUdJg0kvlIVJJZSGSYGUtkmbSbdJn0lESmaXxEsnmsVLwEudTH1Mn0yjm6BMBpyh
TAycokwnnKNMd0wTTf6cFE1BnRVNN50WTYSdF02qnRhNyZ0ZTQqerk2RnwdOLIQOTgeCEU6ckRNO
CFwaTm1pG07iUxxOcWcdTnJ9Ik4fTiROaVElTrRWJ06qVSpOC1AwTlCMNE7ogTpOMnI9TpeePk4J
gkhOvJ5JTql/TE7PcFBOAmpUTqxVYE7Sf2FOCZFmTvhmcE63jHFOgk6JTi1yjk68ZY9OZ4aRTvKW
mE6ZTppOnk6nTiJ1qU5ddbJOqom1TjuJuE6yVr9OBFHFTsVQxk7VUM5Onl/RTpZP004JUOpOAFHs
ThFQ9075UBdPRogYTypRGU8lWRpPA2cbT7RQHk+YUB9PSVAgT7NQIU/lTyNP1E8kT7dQJU8AUCZP
K1AnT5ZQKk/eUCtPR09TT9SaWU8YmWNPrVBlT8lQoE/gT6NPtk+lT+VQpk91UKdPdFCoT9FQqU8I
UapPFVGsTwJRrU8YUeNPwU/mTxRR6E88UelPBlDqTzdR608IUO1PCVE6ULVQPlC+UGxQr1B7UMJQ
flDoUH9QH1GkUA5RpVA7UadQEFGoUDJRqVA6UT9RUlFRUUxRVlFXUVpR6J5wUS2Gc1HclXRRCIJ5
UTKDe1EKmX1ReHOBUcVWhVFnUYhRoVyMUYpRmVHrW5tRzY6cUbKPr1GumbJRXYizUXpstVHBbLtR
zVHAUehtxFG9YMZRlm7JUbxtz1EbbtFRSm7bUdxR4FF+XuRR85zrUeec7VGRYe9R8VH2UUdR+1HK
ZP9Rf5QNUruCElKDUhhSiVIZUkdSGlJbUhtSdVIgUipSK1IlUixSV1ItUkRSOVJOUj1SilI+Uug0
P1KMUkBSdFJCUpFSUFJuUlFSjVJlUl1SZ1KHUp1S+FKeUqaPoVLZUqJS8VKoUtVSsVL1UrJSwVKz
Ut5Sv1LiUstS81LaUulSAFP7UiZTLVMuUzFTOlNAUztTq5FOU++DT1NUU1VTrlVWU+OMYFNUT2JT
53ZkU/duZ1PlgWtTW4h0U3tTelP5XYJT4F6FU/NehlN3a4lTslOLU9NYjFOtU41TmVOQU46flVPB
XphT0JGiU8Jeo1O0U6ZTyF6oU9peqVPEXq5T3V6/UyN+wVPEU8JTw1PGU0mXx1NGl8xT2ZbRU3x2
2FOKi9lTWGXgU4p18FP6gfZTSYT3U1+G+VMGVv1TMFYBVHJ8A1SrVQ5UjF8TVIdWFVRCVBdUzlUo
VHhWLFR9gC9UU1U0VDNUUFQ2VFJUOFZTVMhWVVQUVlZUplZXVARVWFThVFlUvFRbVMZVXFTaVY9U
YIqZVKhWm1SAVp1UXVakVBJUqFTuirhUeZ7NVP+X0VReVdJUYFbTVDVW1FT2VdVUZlbXVEGL2VRy
VtxUjFbdVGVW31SyVQdVI4EbVRxWHVXKVSBVLlYhVWJVIlXpVSRVmlVnVRZWbFXHVW1VwFZuVWef
b1UTVnBVyVZ0VT1WeFUvVrdVdFa9VQ1WvlWzVutVwVbzVW9WGFZTViRWtlYxVtFWXFaVVqNWwlbi
VhhX7VYSV/FW6lb0Vg1X9VYHV/1WC1f+VhZXBlcTVyNXVoA5V9lYOlc0WE9X3lhXV0pYWlcFWFtX
x1hcV+JYXVfpWF5XYlhfV7NYYFecWIRX31iFV+BYhlfaWJJX2FimV75YqVcKWKtXilitV+FXr1e2
WLFXy1iyV09YtFcWWNhXUljZV85Y2lcdWBFYeVgVWK5YRljqWJlYRnLuWO9Y8FhygPNYvGv2WPpY
+Fj8WARZVYYHWZlQDVmpXx9ZIFk0WS2YOFmHijlZPlk6WWpZQVlpWUJZUFlLWW5ZVllOc2VZZ1mG
WZ1Zh1lmWohZvVqpWfVaqlnXWqtZAFvXWc1Z+Vl8WQRaQVoFWm1aBloIWwdaDFsIWkxbMVobWjJa
p1o0Wvpac1r/WnRaMFt1Wgtbdlo4W6pavFqtWgNb0lohW9RaKlvxWhlbN1skW1lba1tmW3hbalt/
W4Fb51udW/ZbnlvmW6Bb9VuhW+lbqluyYatbrlu9W+xbvlvTjN1b4lv5Ww1c+1sLXPxbDlz/W/1Y
BlwHXBRcPnIYXHVYHVwXVidcL1g0XDdcOFxNXD1c4XZCXGRcQ1xTXElcXFxKXEZcXlxsXGFcYlxm
XGhcf1y8XYFccmuCXEiMllyHXZdcF12YXPRcmlxQXZtc9lypXNZdrVy6XbNcvV29XCxdv1zLXcNc
qF3EXKdd4Vz9XONcol3kXKBd5VwiXeZc0l3wXO9cAl2XXQNdDV0EXa5dLV2EXVhduF1aXZRdXV2B
XcVd1F3pXY+X713wXQFeY14FXiVeCF4rXg9eQ14QXjNeGF4+fBxeX14mXjZeJ15AXi5ea14xXmxe
O15YXjxeV15CXqpRcl55XnZeJk5/XuNehF6Kg4ZedmGKXkBykF7sXpFe4V6TXqtelF7JYZle316e
XpCfn17iXrxezl7qXuleAF+LlQJfcHUDX8RoEV8SXyBfNV8lX0xfKl8zXy9fTl85X0hfOl83X1Jf
eGtTX3Z1VV8Ek19fYF9mX2VfaF9yX3tfuV+BX7VfhF+RX5VfoF/GX7Zhz1/6YedfgmH+Xz5hAGD3
YQFgS2ECYGthA2CuYQRgamEFYLVgBmA0YRxgkGE7YD1+PGDfYT9gzGFLYABiUmBGYHNgx2F2YOFg
eGBfYXlg6GF6YDdhe2D7YHxg8WB9YPJgpmCFYKtgKGGsYPhhrWBzYa5gnmCvYKthymBamudg/GHo
YFhh6WDyYetgimHsYBxh7WBaYe5gmmHvYGNhIGFNYSRhpGEmYZJhP2FYmFFh/mFtYZZh0WHjYdJh
9mHUYc1hBmIHYgtiFGIPYjJiF2InYhhiMGIsYiliL2IxYjdiNmJRYrJkZ2L3V2li9GRqYmtja2KD
Y2xi2mNwYv5kmmKrZJtiy2KfYnZkoGJzZKFihGOiYjZkpGJ3i6ViMVjFYtRk32LsZOJiD2XjYsBj
5WLBZOZiFGXnYvBk6GKlZOlix2QCY5tjGmNvZBtjI2UcY5djHWO+ZB5ju2QfYz5jIGOTZCFjy2Qi
Y59kI2OZYyRj4GQlY+5jJmOPZF1jKWNeY4hkX2MNZGFjv2RiY9tjY2MXZG5j2mSzY8RktGNRZLdj
8mS4Y6NkumN7ZLxjXGT9Yyxl/mM1ZP9js2QAZBllAWTxZAJkX2QEZO9jBWQqZTpkHGVEZB1lRWQE
ZUZk+mRHZBZkSGTvZEpkJGWEZBZlkWSQZLVkBmW3ZPdkuGT8ZLpkG2XcZHU63mT7ZBJlImVMZXVl
WmVTZVtlgmVpZYZlcGV4ZYtlS5+TZZVll2Ulm6llrGWtZbdl4GUhcedlCoL2ZUJm92XgZvhlmGYZ
ZsdmNWaxZjxmXWY9ZuhmPmZvmEtmSWZSZuxmU2bJZlRmxGZVZohmVmaJZoJmq2anZtZmL2dTiDRn
OGo6Z19qQGe6a0Jn3JZDZwprYGfTaWFnnWhlZ4ZPaGdKaWlnqmlwZ5FQgWd1aYRny2meZwVqomce
aqNn12ilZ+pqp2eYaKhn1miqZ81pq2dTaa1nn2jcZ8Nq4Ge4av1niWoAaJRoBWj1ZwdoGWoIaOdo
CWjbagpo82oLaN9oDGjoag5o32oPaARrEWg5ahZo8mg3aCNqPmgSa2BoD2lhaEhqYmhoaWNolGpk
aL9pZWhLamZoOmpnaJxqaGjzaWloAWpqaDNqpmgiWbxormq+aPZov2jkacBoomrBaLJowmgeawFp
6GkdafxpH2ndaiBp52kiafZpJGkPaytpP2otaWJqLmnuaXxpE2qEaRZrhWmyaYdp7GqIadpqiWn4
ap1pJ2raaZ9q22m7at9ps2rgaedqKmprai9qo2oxavtqZWrranFq5Wp5atNqfGreaqlqgWoia2Fr
JGtfaydrUGt8a7JrgWt/a4drpGuLa5hrkmuea5Nrrmuaa6troWuva7RrxmvBa8BrwmtCj9VrYnXZ
a4Nl4WsIbPVr/2sHbAxsFGwjbCJsK2wpbCxsMmwzbEdsL1NJbCJvZGxvbnlsNm2EbJBvn2ydbqFs
kmyjbENwpGwab6VsHXCmbOptp2zEbqhsIm6pbFlvqmzsbt5s2G/qbNpt9mypb/dsJ3D4bBhw+mz8
b/tsCXD8bFFv/Wykb/5sh20BbVRvEm1RcDxtqnpDbXltRW36bUZtP29HbYZvSG1ebkltrm5KbcFv
S20sbk1trm9Obd9vT20PcFBt+25RbT5uUm34blNtw29UbW9vVW3cb4JtV1iMbWdumm2XbZtt5G+d
bYdvnm32bZ9tI2+gbX9voW0mbqJts26jbRlupG3MbqZtZG+nbZdvqG0yb6ltgG/AbbFvCm71bQxu
5W0NbixvDm4GcBBuOG8RbqBvFG4BbxZuC3AXbvJuKW6rbjhuSpB+bmNwf268boFu2m+DbnBvhW76
b4ZuNW+Hbgpv1253b9pu/m7ebu9u325pcOBuRHDhbv9u4m4FcORu/m/lbutv5m5kcOhu8W/pblhw
6m6mb0ZvIHBHbx9wS28ycE1v8G9cb1tvdG8mcJtvAnCcbz5w0W8ocNJvFXBPcF1wbXDFbm9wyHF1
cEiXdnDIen5wfXB/cOZxgHBscYlwEHKWcMlxnHBScZ1wl3G5cN6evHBJcb1wvnHBcA1ywnAbcsNw
9HDbcO1x33BZceZwaXHncNJx6HDBcelw9HHrcNlx7HD8ce1wsXEVcWVxFnHccRhx/nF0cYVxj3H7
cTFyG2E3cjpyTXJYcmZym3J1cn1yenKncopyonK2csByt3J3c7hyQXO5cjZzyHL9ct1ybnPecnBz
7HJoc+1y+XLuckVz73Jqc/ByGXPxckRz8nI7cwNza3MOc3VzFXN8cyFzgHMqc2yMK3OTjCxzX4cu
c3tzbXN6c5Fzo3SZc7V0mnNSdJtzanSuc0t0r3OwdLBz/nOxc3J0unO9dNBzOnTRc8908HOrdPJz
P3QOdKF0D3SJdBB0Y3Q8dMp0dnRkdHd0pnR4dLh0jnTUdNJ02nTudBV173QMdTV1+5Y7dWt1RXWi
ZnR1h3WWdWR2l3VCdp91J3agdVh2oXUNdqx1Z3atdTJ2rnUhdq91C3axdbB2tHX+dch1cHbJddl1
0nVidtZ1AnbodUZ26nUTdut1R3b0dWF2BXZJdgZ2LnYXdh52GHY7dip2X3YrdnF2PnZudj92bXZe
dml2Y3Zsdmt2cnaCdoF2kXaadrF2unaydrh2z3bedtB2fZ7RduN21nbLhNd23HbYduR2DXeYdyZ3
JXcsd9N3QXdcd1B3XndRd7x3hne2d5J3nnepd9p363fvd/Z373j+dyx5/3cmeQB4rXgBeLx4Fnja
eBd4aHgaeG94HHi4eDp4Knk7eDF5PngreUB4DnlBeFx4VXipeFZ4ZHhXeP14WXjReFp4BHlueLp4
dXjgeI14GXmbeOd4nHjjeLF4fJ48ea55Q3mheU55lXliebB5b3mOeXd5sXl4eY15gHkfeoR5f3mF
eap5u3nilsN5v3nGeQh6zXkueth5VXnveU168Hkxev15Ynr+eWB6Bnpteg56BXojekx6M3ppelF6
YXpeem16d3queoN6ynqNesV6jnq1epF6r3qcesR6nXqpeqV6unqmesd6rXq2etZ6TozeevZ6A3vk
ewt7TXsUe0Z7FXtnezp7i3s8e2B8PntpfFF7yXtae/N7W3vpe1x7OXxde497eXtMfHx71Ht+e2R8
f3vge4B7IXyTe1l8pnsAfKd7y3uoe1x8qXtufKp7Hnyreyt80XsjfNN7DXzue0N873tbfPF7bHwW
fGp8QXxffHR89Hx7fF6YfHzIeZx89nydfPJ8pHy1fKp83nyufOd8vXzJfMF83XzHfDGZzXwImSd9
yn13fTZ+/H0VfgZ+6n2ffvl8oH7+fKF+Bn2ifgV9o34CfaR+ln6lfgd9pn4Efad+Gn2ofgh9qX6K
fqp+AH2rfgl9rH7vfa1+HH2ufhh9r34UfbB+FX2xfhd9sn6xfbN+DX20fh19tX4xfrZ+uH23fht9
uH4Zfbl+C326fiF9u341fbx+Fn29fhB9vn4Tfb9+2n3Afjp9wX4yfcJ+MX3DfvR9xH5EfcV+M33G
fjB9x35Ufsh+Qn3JfhB+yn5Gfct+PH3MfkB9zX45fc5+eX7PfpN90H4/fdF+gX3Sfmh9035QfdR+
XX3Vfl5+1n5wfdd+Tn3Yfmp+2X5mfdp+Yn3bfnN93H5hfd1+VX3efl59335xfeB+hn3hfoN94n55
feN+YX7kfox95X6PfeZ+W33nfnx+6H6Ifel+Pn7qftJ9636+fex+033tfox+7n66fe9+y33wfr19
8X6dl/J+xH3zfml+9H6tffV+v332fqx9935Dfvh+on35fq99+n65fft+o338fpx9/X67ff5+sH3/
fqB9AH+0fQF/x30Cf9l9A3/XfQR/2H0Ff+x9Bn+cfgd/+X0If/J9CX/dfQp/FX4Lf2J+DH/mfQ1/
nn0Of959D3/2fRB/2n0Rf/F9En8LfhN/6X0Uf+B9FX83fhZ/6H0Xf+F9GH/jfRl/CX4afxt+G38f
fhx/HX4dfyt+Hn8Xfh9/Hn4gf49+IX8tfiJ/Cn4jfxF+JH99fiV/OX4mfzV+J38yfih/k34pfy5+
Kn9Gfit/RX4sf4h+LX9afi5/VX4vf1J+MH9ufjF/fn4yf3B+M39vfjR/c341f5h+Qn9Mf1F/sn1X
f4V/Wn9wf2J/d390f4Z/gX+If59/pX+hf6h/pH+jf9h/+X/Zf/1/2n/sfyKALoAngCyAOIBzgDuA
ZWBCgHaAS4B+gEyAd4BNgHmAVIBvgGmAdYBqgHCAg4CFgKCAeIGkgJqBroCvmrSAGpm+gE6Bv4Br
gcCAOYHBgAWBxoC9gdyA3VLngCdn6IBWgeqA2oHrgBuB9oCggQmBCIENgb6BD4HSmhCBzYERgWaB
E4G/gRSB4IEagXOBMYErgTaBYYE4gcmBSoHYgUyBg5FYgZWBbYF2n3uBqYF8gWaXfYGDgX6BMJqR
gc+Bu4G2f9yB4oEGgj+PI4JkgjCCZoIxglmCO4JrgnCCcYJzglSMeoLdhYKCwHuIgot/l4KMhZyC
aoWmggaGwYLvhMeCZoTIgvaFy4Kng8yCB4TNgryEzoLngs+CB4bngrSF+YILhgODxHsOg5aDD4Mi
hhGDJoUUg0tYFYNicSeDbX5Gg0qDUIOmhVmDmIVag6KDW4NYhVyD/YRdgzSEXoNOhV+DiIVgg7qF
YYNphWODrmlkg3eEZYPObmaDlnJng5JxaINBhWmDzoVqg8CEa4MthWyDUoVtg1KEboNkhG+D5YWF
g56EsYMKhLKD7oSzg5SEtIM1hLaDn4W3g3JzuINVhbmDaXS6g6+dvIP0hBqEAIYdhD+GJISihyWE
33EmhAh+J4RthSiEqYVxhCWFgISVhIeERoWJhGKFi4QjhYyEHoWPhJ+R3YTNhd+EioXghDqG44R3
heWEo5PmhECaAoVGhjeFlIU5hR6GOoX6hTyF+YVwhYCFcoUEhnSFCoauheqF04UahvSFCoYWhvFq
T4ZchlGGbmFahluGa4byh2yGb4ZuhuOHcYZoh32G1pZ+hmaHf4YGiICGVYeBhvuHgoaeh4OGAYiV
hjaInYYUiKyGBofKhjGIzoYjiM+G9ofuhjuI8IbEh/GG+obyhu+H84aEh/SGEIgVh/uGF4d4hyGH
H4hHhwWISIfIh0mH7IdOhw2IfIe7h36HEYiAh7+HqIfOh8+HKIhFiMGRVIickmWI3IhsiG+Jboie
iISIVomFiMtahogYiZyIaomtiHKJr4hPicWI3YjGiGCJyIgMieKIM4njiF2J5IgyieWISYkbiTiJ
NIlkiVWJdInBiYuJwonAicOJjonEiY+JxYmTicaJlonHiZiJyIm9icmJuonKiayJy4mhicyJv4nN
iaWJzommic+Jr4nQibKJ0Ym3id6J9InmifiJ74n2iRqKvopfiouLiYp9i4qKBIugiwGKoYsIiqKL
AoqjiwOKpIuNiqWLT4umixCKp4sMiqiLDoqpi5OLqosViquLFoqsixeKrYsTiq6LcIuviwqKsIsY
irGLEoqyixuLs4vxirSLM4u1i06KtosdireLJYq4izGKuYsbirqL1oq7iymKvIsfir2L94q+iy2K
v4sqisCLI4rBi0mLwotBisOLNorEi1WKxYtbisaLWIvHi1eKyItQismLNIrKizqKy4tGisyLBYvN
i16KzotYis+LVIrQi1aK0Ytvi9KLUorTi4aK1IuEitWLZorWi3+K14tpitiLcIrZi3yK2ougituL
hYrci3WK3Ytxit6LlYrfi2yK4ItuiuGLbYrii2KK44tjiuSLzYrli3KK5otziueLa4roi+KK6Yth
iuqLeIvri6GK7Iujiu2Lnorui5qK74ukivCLpYrxi5iK8ouoivOLkYr0i6qK9YumivaLkor3i8uK
+Iv4ivmLz4r6i/6K+4uAi/yL0Yr9i7mK/ouyiv+LyYoAjNuKAYywigKM14oDjL+KBIzCigWM0ooG
jMSKB4y2igiMx4oJjIWLCoy8iguMAIsMjPaKDYzcig6MCosPjOuKEIznihGMFIsSjAGLE4wCixSM
5IoVjO2KFoz8iheMkosYjO6KGYzzihqM+oobjOaKHIwOix2M3ooejN2KH4woiyCMnIshjBaLIowd
iyOMIIskjBeLJYzhiiaMGYsnjBCLKIw5iymMPosqjCuLK4x+iyyMLIstjFqLLoxWiy+MWYswjJWL
MYxcizKMToszjJ6LNIx0izWMa4s2jJaLbox2jB2NnYwejZ6MH42gjCCNn4whjaKMIo2hjCONrIwk
jeKMJY1XZSaN7IwnjaiMKI3qjCmNqYwqjaqMK42njCyNtowtjfyMLo2vjC+Nq4wwjbOMMY3kjDKN
wYwzjbCMNI28jDWNtIw2jbqMN424jDiNv4w5jbuMOo3AjDuNvYw8jcqMPY0EjT6NyIw/jcSMQI2y
jEGNw4xCjcKMQ40TjUSNx4xFjcWMRo0QjUeN1YxIjdGMSY3ajEqN0oxLjeaMTI3tjE2NTp9OjRaN
T43ejFCN3IxRjRSNUo3ZjFON4YxUjeCMVY3njFaN9IxXjfWMWI0FjVmN+4xajfqMW439jFyN/oxd
jReNXo0KjV+NB41gjQiNYY0NjWKND41jjRuNao1sjXWNmY12jZWNi42ojbGNso24jYmOw42NjsSN
TI7WjWCO3o2SjvWNEI72jYKO9416jviNVY75jZqO+42LjgyOio4qjmSOLI6Tji+OkY5RjqGOUo5j
jnCOlY5/jqWOj46qjpyOpo6vjsCOPI9Aj2aPyo5nj8uOaI/MjmmP0o5qj9GOa4/UjmyPSY9tj9uO
bo8qj2+P345wj1+PcY/yjnKP+45zj2SPdI/4jnWP+Y52j/yOd4/kjniP6455j2KPeo/6jnuPFY98
j/6OfY8Jj36PCo9/j06PgI8Ij4GPB4+CjwWPg48Dj4SPEo+FjxSPho8bj4ePJo+IjymPiY8dj4qP
JY+Ljx6PjI8sj42PH4+OjxyPj48zj5CPO4+Rjy+Pko9Aj5OPOI+Uj2GPlY9Fj5aPRI+Xjz6PmI9G
j5mPTY+aj1SPno+tj5+P4pWpj6+Pq4+uj7mPipC9j3yQvo9UkMGPd5DHj06QyI+BkNCPS5DYj4SQ
2Y8ZkNuPMpDcj2CQ3Y9VkN6PI5Dfj3KQ6Y+HkPOPFZD5j+GNApBpkAmQeJAKkFyQEpBekCaQkJA7
kI+QV5B6kGWQWZCTkCeRnZA6kayQFJGukPWQuZASkbqQNJG7kDCRwZAxm8+Q35DQkDaR0ZAtkdOQ
BpHmkEiR55AWkfiQMpFCkUeRXZGekWaRsZFxkayRfZHFkX6Rw5F/kcCRlpGekceRoWPKkcuRzJHP
iHSSUZSukn6UPpPok4WU0pGGlNORh5TUkYiU3ZGJlNiRipTXkYuU2ZGMlNWRjZT3kY6U+pGPlOeR
kJTkkZGUEpKSlOmRk5TjkZSURpOVlPmRlpRak5eU9ZGYlAOSmZQjkpqUCJKblCaSnJRFkp2UDZKe
lBSSn5R+k6CUCZKhlMeSopT8kqOUEZKklBCSpZRwlKaUPWunlB6SqJSik6mUZJKqlCeSq5QBkqyU
JZKtlASSrpQVkq+UAJKwlDqSsZQik7KUZpKzlFeStJQ3krWUYpK2lDOSt5RVkriUPZK5lDiSupRe
kruUfZS8lGySvZRtkr6UQJK/lD+SwJQ+ksGUNZTClFGSw5Q0ksSUYJTFlFuSxpRakseUS5LIlDCS
yZRJksqUSJLLlE2SzJQuks2UOZLOlDiUz5R2ktCUrJLRlKCS0pR6ktOU6ZLUlA+T1ZSqktaU7pLX
lM+S2JTjktmUA5TalI2S25Q6lNyUhZLdlMGS3pSxkt+UppLglKeT4ZRYk+KUlpLjlJGS5JTMkuWU
qZLmlJuS55T1k+iUk5LplKmT6pR/kuuUmpLslHuS7ZSYku6UGpPvlKuS8JR4kvGUpZLylN+T85SD
kvSUC5T1lKiS9pSAkveUo5L4lESU+ZQSlPqU6pL7lNmS/JQ4k/2U8ZL+lMiT/5TXkwCVt5IBlZaT
ApXwkgOV5ZIEleSSBZVLkwaV75IHleiSCJX9kwmVvJIKld2SC5XSkgyVxZINlfaSDpUmlA+VJ5QQ
lbOSEZW7khKVw5ITld+SFJXmkhWVEpMWlQaTF5V6kxiVaZMZlS+TGpUokxuVG5MclSGTHZVAkx6V
AZMflRWTIJUpkyGVK5MilS6TI5V8lCSVGJMllRCTJpUmkyeVVZQolUGTKZUIkyqVQ5MrlQeTLJUf
ky2VIJMulXWTL5X4kjCVM5MxlRmTMpVlkzOVSJM0lUeTNZXYkzaVdpM3lVSTOJVkkzmVbJM6lX6T
O5VbkzyVqpM9lWCTPpVwkz+VhJNAlU2TQZWCk0KV5JNDlaGTRJUolEWVh5NGlcyTR5Wuk0iVm5NJ
lZiTSpV3lEuVgpRMlSuUTZWzk06Vv5NPlaaTUJWsk1GVipNSlbCTU5W1k1SVTJRVlZSTVpXik1eV
3JNYld2TWZXNk1qV8JNbld6TXJXhk12V0ZNelcOTX5XHk2CV0JNhlRSUYpWBlGOVEJRklfeTZZVl
lGaVE5RnlW2UaJUglGmVeZRqlfmTa5UZlGyVSpRtlTOUbpU2lG+VMpRwlS6UcZU/lHKVVJRzlWOU
dJVelHWVcZR2lXKUf5V3leiVgJXplYKV6pWDleuVhpXslYiV7ZWJle6VT1XvldaV8JWPlfGVyJXy
lZKV85WOlfSVk5X1lZSV9pWMlfeVtmD4lZiV+ZUnm/qVqJX7lV6A/JXllf2VqZX+la2V/5XTlQCW
pZUBlqOVApahlQOWq5UEli6bBZaxlQaWrJUHls2VCJa+lQmWuZUKlraVC5YpmwyWv5UNlr2VDpa7
lQ+WvJUQluGVEZbMlRKWw5UTluCVFJbKlRWWy5UWltSVF5bQlRiW0pUZltWVGpbelRuW5JUfloqW
M5Z9ljSWcJY1lmOWNpaOlkWWm5ZGlniWR5a0lkiWc5ZJlliWVZZdlmaWr5ZnlomWaJaVlmmWqpaP
lqiWkJaxlraWuJa9lsuWvpbjlseW8VDPltuW4JaOi/OWQpf+lieXAZc9lwmX9J4hlyKXLZdEl1OX
WpdUl12XWZdcl2WXaJeRl8OXkpe9l6+XyZeyl92X5pfLl+eXzJfol82X6ZfTl+qX2Zfrl96X7Jfc
l/WX+5d1mAGYdpgCmHeYA5h4mAeYeZgFmHqYBph7mAiYfJgKmH2YEZh+mGeYf5gTmICYDpiBmBKY
gpgMmIOYD5iEmBCYhZhxmIaYGJiHmBeYiJg4mImYIZiKmDCYi5gymIyYHJiNmEFvjpiycY+YJpiQ
mCSYkZg7mJKYLpiTmDmYlJg3mJWYNJiWmE56l5hGmJiYTJiZmFKYmphOmJuYU5icmE+YnZhNmJ6Y
c5ifmGKYoJhbmKGYWZiimGWYo5iHfqSYa5ilmGyYpphwmKeYdJjOmKiYz5i6mNCYrZjRmK6Y0piv
mNOYtpjUmLiY1Zi8mNaYu5jXmMCY2JjEmNmYxpjamMiY3pjbmOiYV5kNmVyZY5ngmGSZ45hlmeKY
ZpnlmGeZM5lomemYaZk8mWqZ6phrmeuYbJntmG2Z75humfKYb5kemXCZ/phxmf2Ycpn8mHOZ/5h0
mfSYdZkMmXaZUpl3mQmZeJkEmXmZDpl6mQOZe5kPmXyZBZl9mRGZfpkWmX+ZE5mAmRiZgZkSmYKZ
FZmDmRyZhJkbmYWZIZmGmSiZh5k3mYiZS5mJmTaZipk/mYuZXpmMmUGZjZlDmY6ZOpmPmT6ZkJlI
mZGZSZmSmUWZk5lKmZSZTJmVmWKZbJqsmW2arZlumrGZb5q0mXCas5lxmkWacpq5mXOawZl0mmKa
dZrUmXaa25l3mt+ZeJrZmXma0pl6mjaae5rQmXya3Zl9mtGZfprVmX+aW5qAmtiZgZpNmoKadX+D
mvCZhJpVmoWaSpqGmvGZh5rtmYia4pmJmmuaippqmouaAZqMmleajZoCmo6a+JmPmv+ZkJoPmpGa
DpqSmg2ak5oFmpSaDJqVmkyalppCmpeaGZqYmi2amZokmpqaN5qbmhaanJpBmp2aLpqemiuan5o4
mqCaQ5qhmj6aoppEmqOaT5qkml+apZplmqaaZpqnmmSaxZrPmsua1prMmtWaE5simzabOZtHm1ib
SZtOm3ycWpt9nFubfpxim3+cd5uAnGibgZxvm4KcdJuDnD5MhJx6m4WcgZuGnIObh5yOm4iceJyJ
nIubipyTm4uckpuMnIqbjZyRm46cX5yPnI2bkJyQm5GcrZuSnJqbk5yzm5ScqpuVnJ6blpymm5ec
ApyYnJybmZxgnJqcbZybnKubnJyum52cupuenNebn5xYnKCcwZuhnHqcopwxnKOcOZyknMmbpZwj
nKacN5ynnMCbqJzKm6mcx5uqnLabq5z9m6yc0putnNabrpzqm6+c1ZuwnOubsZzhm7Kc5JuznOeb
tJzdm7Wc4pu2nPCbt5zbm7ic6Ju5nDqcupz0m7uc1Ju8nF2cvZwInL6cD5y/nGicwJz3m8GcLpzC
nAOcw5wTnMScd5zFnA2cxpwSnMecCZzInAGcyZxCnMqc/5vLnCCczJwynM2cLZzOnCicz5wlnNCc
KZzRnB+c0pwcnNOcM5zUnD6c1ZxInNacSZzXnDuc2Jw1nNmcRZzanIFM25w8nNycVpzdnFSc3pxX
nN+cUpzgnG+c4ZxknOKcZ5zjnGOc5JyYTB+e5ZwgnumcIZ7eliKe9pwjnvScJJ7ynCWe150mngmd
J56snSieB50pngadKp4jnSueh50snhWeLZ4onS6eHp0vniadMJ4SnTGeH50ynh2dM54bnTSe/Z01
nhWdNp7lnTee2Z04ni+dOZ4wnTqeQp07njSdPJ5DnT2eP50+nh6eP547nUCeUJ1BnlOdQp4dnkOe
UZ1EnmCdRZ5dnUaeUp1HnvOdSJ5cnUmeYZ1KnnKdS56TnUyeap1Nnn6dTp5vnU+ebJ1Qnm6dUZ6J
nVKeip1TnnedVJ7rnVWemJ1WnqGdV56anVieu51ZnpadWp7AnVuepZ1cnqmdXZ7KnV6ewp1fnrKd
YJ65nWGeup1insGdY568nWSetJ1lntadZp4anmee051ontqdaZ7vnWqe5p1rnvKdbJ74nW2e+p1u
nglNb54HnnCe+Z1xngyecp4PnnOeG550nhiefp56nqaepZ64nqmeuZ60nrqeqp69nryexJ7Dnsme
zJ7hnvae6Z73nuqe8p7+nv2eC5//ngyfAp8NnwmfOZ80n1CfSp9Rn0+ff59Sn4CfVJ+Bn1Wfgp9X
n4OfX5+En2GfhZ9Zn4afYJ+Hn1yfiJ9mn4mfbJ+Kn2qfi59yn4yfd5+Zn42fmp+Un5uflZ+fn5yf
zp/uQM+fUUnSn9Of1J+2kw==
""")

# (call site VA, expected bytes, target stub VA)
CALL_PATCHES = [
    (0x51af82, "e8d9c91a00", 0x9ba000),
    (0x4fe852, "e8897f0200", 0x9ba0a0),
    (0x4ff6f2, "e8e9700200", 0x9ba0a0),
    (0x50009c, "e83f670200", 0x9ba0a0),
    (0x4fff5e, "e82d680200", 0x9ba150),
]
NOP_AT = (0x442864, "e887590000")
# wide_copy (FUN_005267e0, ECX dst, EDX src) is used by list/label/button controls
# across the whole UI, including the NPC menu that shows Akara's respec option.
# Redirect it to the S2T-aware copy stub in the added section (9ba2c0).
WIDE_COPY_PATCH = (0x5267e0, "8bc1568bf0", 0x9ba2c0)
# Bounded wide copy (FUN_00526790, ECX dst, EDX src, stack max units, ret 4)
# builds the NPC dialog box lines, including Akara's respec confirmation heading.
BOUNDED_COPY_PATCH = (0x526790, "558bec8b45", 0x9ba150)
PATCH_MARKER = b"PVG4"
CANDIDATES = [
    "/opt/diablo2/Game.exe",
    os.path.expanduser("~/.wine-d2/drive_c/Program Files/Diablo II/Game.exe"),
    os.path.expanduser("~/.wine/drive_c/Program Files/Diablo II/Game.exe"),
    os.path.expanduser("~/.wine-d2/drive_c/Program Files (x86)/Diablo II/Game.exe"),
    os.path.expanduser("~/Diablo II/Game.exe"),
    os.path.expanduser("~/diablo2/Game.exe"),
    os.path.join(os.getcwd(), "Game.exe"),
]


def _safe_stdio():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def _win_reg_install_paths():
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    out = []
    specs = [
        (winreg.HKEY_CURRENT_USER, r"Software\Blizzard Entertainment\Diablo II", 0),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Blizzard Entertainment\Diablo II", 0),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Blizzard Entertainment\Diablo II", 0),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Blizzard Entertainment\Diablo II",
         getattr(winreg, "KEY_WOW64_32KEY", 0)),
    ]
    for hive, subkey, flag in specs:
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | flag) as k:
                val, _ = winreg.QueryValueEx(k, "InstallPath")
            if val:
                p = os.path.join(str(val), "Game.exe")
                if p not in out:
                    out.append(p)
        except OSError:
            pass
    return out


def _candidate_paths():
    vals = list(CANDIDATES)
    if os.name == "nt":
        vals = _win_reg_install_paths() + vals
        pf86 = os.environ.get("ProgramFiles(x86)")
        pf = os.environ.get("ProgramFiles")
        sysdrive = os.environ.get("SystemDrive", "C:")
        bases = [pf86, pf,
                 os.path.join(sysdrive + os.sep, "Diablo II"),
                 os.path.join(sysdrive + os.sep, "Games", "Diablo II")]
        for base in bases:
            if base:
                vals.append(os.path.join(base, "Diablo II", "Game.exe") if base in (pf86, pf)
                            else os.path.join(base, "Game.exe"))
        vals.append(os.path.join(sysdrive + os.sep, "Diablo II", "Game.exe"))
    else:
        env = os.environ.get("WINEPREFIX")
        if env:
            for sub in ("drive_c/Program Files/Diablo II",
                        "drive_c/Program Files (x86)/Diablo II",
                        "drive_c/Diablo II"):
                vals.insert(0, os.path.join(env, sub, "Game.exe"))
        home = os.path.expanduser("~")
        for prefix in (".wine-d2", ".wine"):
            base = os.path.join(home, prefix)
            for sub in ("drive_c/Program Files/Diablo II",
                        "drive_c/Program Files (x86)/Diablo II",
                        "drive_c/Diablo II"):
                vals.append(os.path.join(base, sub, "Game.exe"))
    seen, out = set(), []
    for p in vals:
        try:
            p = os.path.abspath(os.path.expanduser(os.path.expandvars(p)))
        except Exception:
            continue
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def is_game_running():
    if os.name == "nt":
        try:
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq Game.exe"],
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            txt = out.decode("mbcs", errors="replace")
            return bool(re.search(r'(?im)^"Game\.exe"', txt))
        except Exception:
            return False
    try:
        if shutil.which("pgrep"):
            return subprocess.run(["pgrep", "-x", "Game.exe"],
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL).returncode == 0
    except Exception:
        pass
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                comm = open("/proc/%s/comm" % pid, "rb").read().strip()
            except OSError:
                continue
            if comm == b"Game.exe":
                return True
    except Exception:
        pass
    return False


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_gameexe(arg):
    if arg:
        return os.path.abspath(os.path.expanduser(os.path.expandvars(arg)))
    for p in _candidate_paths():
        if os.path.isfile(p):
            return p
    return None


def patched_version(d):
    try:
        e = struct.unpack_from("<I", d, 0x3c)[0]
        n = struct.unpack_from("<H", d, e + 6)[0]
        opt = e + 24
        optsz = struct.unpack_from("<H", d, e + 20)[0]
        st = opt + optsz
        for i in range(n):
            o = st + i * 40
            if bytes(d[o:o + 8]).rstrip(b"\0") == b".pfix":
                raw = struct.unpack_from("<I", d, o + 20)[0]
                if raw + 0x3f4 <= len(d):
                    marker = bytes(d[raw + 0x3f0:raw + 0x3f4])
                    if marker == b"PVG4":
                        return 4
                    if marker == b"PVG3":
                        return 3
                    if marker == b"PVG2":
                        return 2
                return 1
    except Exception:
        pass
    return 0


def already_patched(d):
    return patched_version(d) != 0


def patch(path):
    backup = path + ".pvpgn.bak"
    cur = open(path, "rb").read()
    ver = patched_version(cur)
    if ver == 4:
        print("Game.exe 已经是最新版 PvPGN 聊天补丁，跳过。")
        return 0
    if ver in (1, 2, 3):
        if not os.path.isfile(backup):
            print("错误：Game.exe 已打过旧版聊天补丁，但找不到备份文件 %s，无法升级。" % backup)
            print("请先恢复原版 Game.exe 再运行本脚本。")
            return 1
        data = bytearray(open(backup, "rb").read())
        if len(data) != ORIG_SIZE or hashlib.sha256(data).hexdigest() != ORIG_SHA256:
            print("错误：备份文件不是受支持的 Diablo II 1.14d 原版文件，拒绝升级。")
            return 1
        print("检测到旧版 PvPGN 聊天补丁，使用原版备份升级到新版（修复有界文本复制入口偏移 0x50 导致的崩溃）...")
    else:
        data = bytearray(cur)
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != ORIG_SIZE or digest != ORIG_SHA256:
            print("错误：Game.exe 不是受支持的 Diablo II 1.14d 原版文件。")
            print("  文件大小: %d (期望 %d)" % (len(data), ORIG_SIZE))
            print("  SHA-256 : %s" % digest)
            print("  期望值  : %s" % ORIG_SHA256)
            print("未修改任何文件。")
            return 1
        if not os.path.exists(backup):
            shutil.copy2(path, backup)
            print("已备份原文件：%s" % backup)
    e = struct.unpack_from("<I", data, 0x3c)[0]
    nsec = struct.unpack_from("<H", data, e + 6)[0]
    opt = e + 24
    optsz = struct.unpack_from("<H", data, e + 20)[0]
    secst = opt + optsz
    base = struct.unpack_from("<I", data, opt + 28)[0]
    secalign = struct.unpack_from("<I", data, opt + 32)[0]
    filealign = struct.unpack_from("<I", data, opt + 36)[0]
    sizeimg = struct.unpack_from("<I", data, opt + 56)[0]
    text_off = text_va = None
    for i in range(nsec):
        o = secst + i * 40
        name = bytes(data[o:o + 8]).rstrip(b"\0")
        vsz, va, rsz, raw = struct.unpack_from("<IIII", data, o + 8)
        if name == b".text":
            text_va, text_off = va, raw
    if text_va is None:
        print("错误：无法定位 .text 节。")
        return 1
    for call_va, expect, target in CALL_PATCHES:
        off = text_off + (call_va - (base + text_va))
        if bytes(data[off:off + 5]) != bytes.fromhex(expect):
            print("错误：补丁点 0x%x 字节不匹配（可能不是原版文件）。" % call_va)
            return 1
        rel = (target - (call_va + 5)) & 0xffffffff
        data[off:off + 5] = b"\xe8" + struct.pack("<I", rel)
    off = text_off + (NOP_AT[0] - (base + text_va))
    if bytes(data[off:off + 5]) != bytes.fromhex(NOP_AT[1]):
        print("错误：本地回显补丁点 0x%x 字节不匹配。" % NOP_AT[0])
        return 1
    data[off:off + 5] = b"\x90" * 5
    for func_va, expect, target in (WIDE_COPY_PATCH, BOUNDED_COPY_PATCH):
        off = text_off + (func_va - (base + text_va))
        if bytes(data[off:off + 5]) != bytes.fromhex(expect):
            print("错误：文本复制补丁点 0x%x 字节不匹配（可能不是原版文件）。" % func_va)
            return 1
        rel = (target - (func_va + 5)) & 0xffffffff
        data[off:off + 5] = b"\xe9" + struct.pack("<I", rel)
    new_rva = (sizeimg + secalign - 1) & ~(secalign - 1)
    if new_rva != NEW_RVA:
        print("错误：新节地址不符（得到 0x%x）。" % new_rva)
        return 1
    raw_off = (len(data) + filealign - 1) & ~(filealign - 1)
    rsz = (len(SECTION_DATA) + filealign - 1) & ~(filealign - 1)
    sh_off = secst + nsec * 40
    if sh_off + 40 > 0x400:
        print("错误：PE 节表头空间不足。")
        return 1
    data[sh_off:sh_off + 40] = b"\0" * 40
    struct.pack_into("<8sIIIIIIHHI", data, sh_off, b".pfix\0\0\0",
                     len(SECTION_DATA), new_rva, rsz, raw_off, 0, 0, 0, 0, 0x60000020)
    if len(data) < raw_off:
        data += b"\0" * (raw_off - len(data))
    data += b"\0" * rsz
    data[raw_off:raw_off + len(SECTION_DATA)] = SECTION_DATA
    data[raw_off + 0x3f0:raw_off + 0x3f4] = PATCH_MARKER
    struct.pack_into("<H", data, e + 6, nsec + 1)
    new_sizeimg = (new_rva + len(SECTION_DATA) + secalign - 1) & ~(secalign - 1)
    struct.pack_into("<I", data, opt + 56, new_sizeimg)
    mode = os.stat(path).st_mode
    tmp = path + ".pvpgn.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        if os.name != "nt":
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        print("错误：写入 %s 失败：%s" % (path, e))
        print("请确认游戏已经完全退出（Game.exe 未运行），并检查文件权限后重试。")
        if os.name == "nt":
            print("Windows 下如果游戏安装在 Program Files，请以管理员身份运行命令提示符或 PowerShell。")
        return 1
    print("补丁完成：%s" % path)
    print("  新大小: %d 字节" % len(data))
    print("  SHA-256: %s" % hashlib.sha256(data).hexdigest())
    print("请重新启动 Diablo II 并登录频道测试中文聊天。")
    return 0


def restore(path):
    backup = path + ".pvpgn.bak"
    if not os.path.isfile(backup):
        print("找不到备份文件：%s" % backup)
        return 1
    try:
        shutil.copy2(backup, path)
    except OSError as e:
        print("错误：恢复 %s 失败：%s" % (path, e))
        print("请确认游戏已经完全退出（Game.exe 未运行），并检查文件权限后重试。")
        return 1
    print("已从备份恢复：%s" % path)
    return 0


def main():
    _safe_stdio()
    ap = argparse.ArgumentParser(description="PvPGN Diablo II 1.14d 聊天中文补丁（Linux / Windows）")
    ap.add_argument("--gameexe", help="Game.exe 路径（默认自动查找，支持 Linux 与 Windows）")
    ap.add_argument("--restore", action="store_true", help="从 Game.exe.pvpgn.bak 恢复原文件")
    ap.add_argument("--force", action="store_true", help="即使检测到 Game.exe 正在运行也继续")
    args = ap.parse_args()
    path = find_gameexe(args.gameexe)
    if not path or not os.path.isfile(path):
        print("错误：找不到 Game.exe，请用 --gameexe 指定路径。")
        print("  Linux 示例: python3 pvpgn-d2-chat-patch.py --gameexe /opt/diablo2/Game.exe")
        print('  Windows 示例: python pvpgn-d2-chat-patch.py --gameexe "C:\\Program Files (x86)\\Diablo II\\Game.exe"')
        return 1
    print("目标文件：%s" % path)
    if not args.force and is_game_running():
        print("错误：检测到 Game.exe 正在运行，请先完全退出 Diablo II 后再运行本脚本。")
        print("如果确定要继续，可加 --force 参数。")
        return 1
    if args.restore:
        return restore(path)
    return patch(path)


if __name__ == "__main__":
    sys.exit(main())
