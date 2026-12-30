"""可选的浮点副本编解码。原始 JSON 是真值，不量化、不近似、不持有跨请求坐标。"""

from __future__ import annotations

from array import array
from base64 import b64decode
from hashlib import sha256
import json
import math
import sys
import zlib

MIN_DIMENSIONS = 768
MAX_DIMENSIONS = 8192
_MAX_BYTES = MAX_DIMENSIONS * 8
# 原文摘要 32 字节、校验和 32 字节、版本/编码 1 字节，其余是小端 binary64。
# 校验和覆盖原文摘要和完整编码体，防止旧副本和新摘要拼错后仍被接受。
SPLIT_MIN = 1536
SPLIT_HEADER = 97
MAX_PACKED = SPLIT_HEADER + _MAX_BYTES


def _split(raw: bytes, digest: bytes) -> bytes:
    """把每个小端双精度的高三字节集中放在前面，其余五字节逐位保留。

    高位按字节平面排列，便于单页批量还原。前缀单独绑定原文摘要，读取时
    不需要为了校验前缀再取出低位；完整副本仍由原来的外层校验和保护。
    """
    high = raw[5::8] + raw[6::8] + raw[7::8]
    return b"S" + sha256(digest + high).digest() + high + b"".join(raw[i::8] for i in range(5))


def valid_prefix(prefix: bytes, width: int) -> bool:
    """原文摘要与当前数据库行的比对属于仓储；这里只校验高位平面的完整性。"""
    return (
        len(prefix) == SPLIT_HEADER + 3 * width
        and prefix[64:65] == b"S"
        and sha256(prefix[:32] + prefix[SPLIT_HEADER:]).digest() == prefix[65:SPLIT_HEADER]
    )


def pack_vector(values: list[float]) -> bytes | None:
    """只为有限纯浮点数组保留副本，整数和混合类型仍按原有 JSON 规则处理。

    与数据库默认 JSON 序列化一致。即使驱动将来改变空格或指数格式，库内
    比对也只会退回原文。压缩收益小时直接保留定长数组，避免随机向量解压。
    """
    if not MIN_DIMENSIONS <= len(values) <= MAX_DIMENSIONS:
        return None
    if not all(type(v) is float and math.isfinite(v) for v in values):
        return None
    data = array("d", values)
    if sys.byteorder != "little":
        data.byteswap()
    raw = data.tobytes()
    compressed = zlib.compress(raw, level=1)
    canonical = json.dumps(values, allow_nan=False).encode("utf-8")
    digest = sha256(canonical).digest()
    if len(compressed) * 4 < len(raw) * 3:
        body = b"Z" + compressed
    elif len(values) >= SPLIT_MIN:
        body = _split(raw, digest)
    else:
        body = b"D" + raw
    # 同时兼容旧的 Base64 读法，按较大的传输预算保守判断，避免改变写入规则。
    if (64 + len(body)) * 14 >= len(canonical) * 10:
        return None
    return digest + sha256(digest + body).digest() + body


def unpack_vector(payload: str | bytes) -> tuple[array[float], bytes] | None:
    """解析数据库短投影。任何坏副本返回 None，让仓储按相同权属回读 JSON。

    只接受受限长度、单一完整压缩流和有限双精度数。禁止无限制展开或
    使用反序列化对象；数组仅供当前行使用，原文摘要由数据库对当前行核实。
    """
    if len(payload) > MAX_PACKED * 2:
        return None
    try:
        # 原生 bytea 和旧版 Base64 只在最外层传输编码上不同。以下校验、解压
        # 上限、字节序和有限性检查完全共享，不因驱动返回 bytes 就信任内容。
        packed = (
            payload if isinstance(payload, bytes) else b64decode(payload.replace("\n", ""), validate=True)
        )
        if not 65 < len(packed) <= MAX_PACKED:
            return None
        digest, checksum, body = packed[:32], packed[32:64], packed[64:]
        if sha256(digest + body).digest() != checksum:
            return None
        if body[:1] == b"Z":
            stream = zlib.decompressobj()
            raw = stream.decompress(body[1:], _MAX_BYTES + 1)
            if not stream.eof or stream.unused_data or stream.unconsumed_tail:
                return None
        elif body[:1] == b"D":
            raw = body[1:]
        elif body[:1] == b"S":
            width, remainder = divmod(len(packed) - SPLIT_HEADER, 8)
            if remainder or width < SPLIT_MIN or not valid_prefix(packed[: SPLIT_HEADER + 3 * width], width):
                return None
            # 逆置换只复制字节，保留负零、次正规数和极近分数的全部低位。
            restored = bytearray(8 * width)
            for plane in range(8):
                start = SPLIT_HEADER + plane * width
                restored[(plane + 5) % 8 :: 8] = packed[start : start + width]
            raw = bytes(restored)
        else:
            return None
        if not MIN_DIMENSIONS * 8 <= len(raw) <= _MAX_BYTES or len(raw) % 8:
            return None
        data = array("d")
        data.frombytes(raw)
        if sys.byteorder != "little":
            data.byteswap()
        # 校验和只防意外损坏；即使编码体校验正确，也不接受非有限坐标。
        import numpy as np

        if not np.isfinite(np.frombuffer(data, dtype=np.float64)).all():
            return None
        return data, digest
    except (ValueError, zlib.error):
        return None
