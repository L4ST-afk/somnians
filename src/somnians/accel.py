"""可选加速层：检测到就换引擎，检测不到就留在标准库，读数同一套。

本模块只管一件事——**把「有没有更快的 JSON 解析器」变成一次探测**，
而不是散在调用点上的 try/except。核心路径永远只用标准库 `json`；
探测到 orjson／ujson 时只换解析实现，⛔ 不换语义、不换输出、不换错误形态。

判据（三层）：
  ① 核心：`json.loads` / `json.dumps`，零依赖，pip 装不装都成立。
  ② 增强：`orjson` 或 `ujson` 在盘时启用，只影响解析速度。
  ③ 降级：都不在盘 → 静默留在标准库，只在 `describe()` 里记一行
     「增强未启用：缺 orjson/ujson」，⛔ 不打印、不警告、不改退出码。

⛔ 增强版不得伪造核心版没有的数字或状态：两条路径解析出的对象必须相等，
否则本次调用退回标准库并把原因记进 `describe()`。这是「同一套真值」的
物理保证——不是靠约定，是靠逐次比对。

用法：
    from somnians.accel import loads, dumps, describe
    data = loads(line)          # 与 json.loads 等价
    print(describe())           # {'backend': 'stdlib', 'enhanced': False, 'why': '缺 orjson/ujson'}
"""
from __future__ import annotations

import json

# 探测结果只算一次：import 阶段不触发任何 I/O，也不联网。
_BACKEND = None
_WHY = None


def _probe():
    """按固定顺序试可选解析器；任何一个导入失败都只是「没装」，不是错误。"""
    global _BACKEND, _WHY
    if _BACKEND is not None:
        return
    for name in ("orjson", "ujson"):
        try:
            module = __import__(name)
        except Exception:
            continue
        # 有的发行版把 loads 放在子模块里；拿不到就当没装，别硬凑。
        if not hasattr(module, "loads"):
            continue
        _BACKEND = (name, module)
        _WHY = None
        return
    _BACKEND = (None, None)
    _WHY = "缺 orjson/ujson"


def _fallback(reason):
    """增强路径出岔子时退回标准库，并把原因留在 describe() 里。"""
    global _BACKEND, _WHY
    _BACKEND = (None, None)
    _WHY = reason


def loads(text):
    """解析一行 JSON。增强与降级返回的对象必须相等，否则本次退回标准库。"""
    _probe()
    name, module = _BACKEND
    if module is None:
        return json.loads(text)
    try:
        fast = module.loads(text)
    except Exception:
        # 增强解析器对某些输入更严格（例如拒绝 NaN）。这不是「更快」，是「不同」，
        # 所以退回标准库，让行为与核心路径一致。
        _fallback("%s 解析失败，已退回标准库" % name)
        return json.loads(text)
    try:
        same = fast == json.loads(text)
    except Exception:
        same = False
    if not same:
        # 同一份输入两个引擎读出不同对象＝真值分叉，宁可慢也不能分叉。
        _fallback("%s 与标准库读数不一致，已退回" % name)
        return json.loads(text)
    return fast


def dumps(obj, **kwargs):
    """序列化。增强解析器不保证输出形态一致，故一律走标准库，⛔ 不在这里加速。"""
    return json.dumps(obj, **kwargs)


def describe():
    """诊断用读数：后端名、是否增强、未启用的原因。"""
    _probe()
    name, module = _BACKEND
    return {
        "backend": name or "stdlib",
        "enhanced": module is not None,
        "why": _WHY,
    }
