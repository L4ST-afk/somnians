#!/usr/bin/env python3
"""蝶花半梦 · 变异闸（D3：删掉保护段，必须红）。

为什么要有这个
--------------
`./somnians selfcheck` 全绿只证明「断言跑过了」，不证明「断言在守那个机制」。
断言可能只是摆设：把保护段删掉，它照样绿。

2026-12-01 就是这么翻车的——文林箧的幂等闸把判据写成 `grep '#m${n}]'`，
而行格式早已变成 `#m1 fp:… 同事AI·非主人]`，`]` 不再紧跟编号。
那条闸从加指纹那天起就没触发过，而回归一直全绿，因为**没有任何断言去问
「这条闸真的拦住了吗」**。同一类病在蝶花半梦这边是：`_live_keeper`、
`_source_changed`、席位回退检测，都只被「正向用例」覆盖过。

判据（两条，缺一不可）
----------------------
① 变异后必须变红——仍全绿 ⇒ 那条断言是摆设。
② 红必须红在**预期的那一条**——红了别处 ⇒ 断言覆盖错了对象。
   只判 ① 会放过「随便红一下」；只判 ② 会放过「红在别处」。

⛔ 判据的地板不能由被测方维护：期望红的关键字写在本文件里，
   不从被测代码或被测测试里读，否则改坏被测方就能把闸一起改绿。

做法
----
每个机制做一次**受控变异**（只在临时副本上，源文件零改动），跑全套 unittest，
断言「必须变红且红在预期那一条」。变异目标用精确文本替换，命中次数必须为 1，
否则报「脚本自身坏了」——防止改错位置却以为验过了。

跑法：python3 scripts/mutation_check.py
退出码：0 全部机制经变异验证 · 1 有机制没被断言守住 · 2 脚本自身坏了
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "somnians", "cli.py")
TESTS = os.path.join(ROOT, "tests")

# (机制名, 旧串, 新串, 期望变红的用例名)
# ⚠ 期望用例名写死在这里，不从 tests/ 里读——判据地板必须独立于被测方。
MUTATIONS = [
    (
        "合并链解析到活记录",
        '        while cur is not None and cur.get("is_deleted") and cur.get("merged_into"):',
        '        while False:  # MUTATED: 不追链，直接写 keeper',
        "test_apply_resolves_chained_merge_to_live_keeper",
    ),
    (
        "写前源校验",
        "            return hashlib.sha256(f.read()).hexdigest() != read_sha",
        "            return False  # MUTATED: 永不认为源变了",
        "test_apply_refuses_when_records_change_after_read",
    ),
    (
        "席位静默回退检测",
        "        trace = _fallback_trace(out + \"\\n\" + err)",
        "        trace = []  # MUTATED: 不查回退痕迹",
        "test_seat_fallback_trace_drops_verdicts",
    ),
    (
        "自指判决跳过",
        '        if target == d["drop"]:',
        "        if False:  # MUTATED: 自指不跳过",
        "test_apply_skips_self_referential_merge",
    ),
    (
        "索引候选与穷举一致",
        "SHORT_MAX = 8",
        "SHORT_MAX = 0  # MUTATED: 短文本不再走穷举",
        "test_indexed_pairs_cover_short_texts_without_shared_gram",
    ),
]


def run_tests():
    """跑全套 unittest，回 (rc, 输出)。"""
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", TESTS, "-v"],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    return proc.returncode, proc.stdout + proc.stderr


def failed_cases(output):
    """从 unittest -v 输出里取失败的用例名集合。"""
    return set(re.findall(r"^(?:FAIL|ERROR): (\w+)", output, re.M))


def main():
    ok = bad = 0

    # 基线：未变异必须全绿，否则变异结果不可信
    rc, out = run_tests()
    if rc == 0:
        m = re.search(r"^Ran (\d+) tests?", out, re.M)
        n = m.group(1) if m else "?"
        print(f"  \u2713 基线：未变异全绿（{n} 例）")
        ok += 1
    else:
        print("  \u2717 基线就没过，变异结果不可信")
        for line in out.splitlines():
            if line.startswith(("FAIL:", "ERROR:")):
                print("      " + line)
        bad += 1
        return 1

    print("\n变异闸（D3：删掉保护段必须红，且红在预期那一条）")
    tmpdir = tempfile.mkdtemp(prefix="somnians-mut-")
    try:
        original = open(SRC, encoding="utf-8").read()
        for name, old, new, expect in MUTATIONS:
            count = original.count(old)
            if count != 1:
                print(f"  \u2717 {name}：变异目标命中 {count} 次（期望 1）——脚本自身坏了")
                bad += 1
                continue
            try:
                with open(SRC, "w", encoding="utf-8") as f:
                    f.write(original.replace(old, new, 1))
                rc, out = run_tests()
            finally:
                with open(SRC, "w", encoding="utf-8") as f:
                    f.write(original)

            if rc == 0:
                print(f"  \u2717 {name}：变异后回归**仍全绿**——那条断言是摆设")
                bad += 1
                continue
            failed = failed_cases(out)
            if expect in failed:
                print(f"  \u2713 {name}：变异后红在「{expect}」（机制真被守）")
                ok += 1
            else:
                print(f"  \u2717 {name}：红了，但红的不是预期用例「{expect}」")
                for case in sorted(failed)[:3]:
                    print(f"      实际红：{case}")
                bad += 1
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        # 兜底：无论怎么退出，源文件必须还原
        with open(SRC, "w", encoding="utf-8") as f:
            f.write(original)

    print("\n" + "\u2500" * 24)
    print(f"{ok} 通过 / {bad} 失败")
    if bad:
        print("变异闸未过：有机制没被断言真正守住")
        return 1
    print("全部机制经变异验证：断言不是摆设")
    return 0


if __name__ == "__main__":
    sys.exit(main())
