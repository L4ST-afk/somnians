import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

# 源码仓直跑口径：没 pip install 也能 discover（与 tests/test_accel.py 同一引导）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from somnians import cli


class CliBehaviorTests(unittest.TestCase):
    def test_selfcheck_marker_is_safe_for_cp1252_stdout(self):
        output = io.BytesIO()
        stdout = io.TextIOWrapper(output, encoding="cp1252")
        with contextlib.redirect_stdout(stdout):
            cli._selfcheck_line(True, "equivalent ≡")
            cli._selfcheck_line(False, "probe")
            stdout.flush()
        self.assertEqual(
            output.getvalue().decode("cp1252").splitlines(),
            [r"[OK] equivalent \u2261", "[FAIL] probe"],
        )

    def test_normalization_and_verdict_parser(self):
        self.assertEqual(cli.norm("记忆- a! 12"), "记忆a12")
        self.assertEqual(
            cli.parse_verdicts("G01｜不并\nG02｜并\nG03｜不合并", {"G01", "G02", "G03"}),
            {"G01": "不并", "G02": "并", "G03": "不并"},
        )
        self.assertEqual(cli.parse_verdicts("G1000｜并", {"G1000"}), {"G1000": "并"})

    def test_adapter_start_failure_returns_empty_verdicts(self):
        with patch("somnians.cli.subprocess.run",
                   side_effect=FileNotFoundError("missing adapter")):
            got, note = cli._call_adapter(["missing-seat"], "brief", 30, {"G01"})
        self.assertEqual(got, {})
        self.assertIn("missing adapter", note)

    def test_seat_fallback_trace_drops_verdicts(self):
        """标称模型静默回退 auto：回执里的判决不计入，只留失效提示。"""
        proc = Mock(returncode=0,
                    stdout='Model "GLM-5.2" is not available; using "auto" instead\nG01｜并',
                    stderr="")
        with patch("somnians.cli.subprocess.run", return_value=proc):
            got, note = cli._call_adapter(["seat.sh"], "brief", 30, {"G01"})
        self.assertEqual(got, {})
        self.assertIn("not available", note)

    def test_normal_seat_is_not_flagged(self):
        proc = Mock(returncode=0, stdout="G01｜并", stderr="")
        with patch("somnians.cli.subprocess.run", return_value=proc):
            got, note = cli._call_adapter(["seat.sh"], "brief", 30, {"G01"})
        self.assertEqual(got, {"G01": "并"})
        self.assertEqual(note, "")

    def test_indexed_pairs_match_exact_pairs(self):
        records = [
            {"id": "a", "text": "归档之前必须保留数据库快照"},
            {"id": "b", "text": "归档之前必须保留数据库快照，并记录背景"},
            {"id": "c", "text": "上线后检查审计表和日志目录"},
            {"id": "deleted", "text": "归档之前必须保留数据库快照", "is_deleted": True},
        ]
        live = [record for record in records if not record.get("is_deleted")]

        def accepted_pairs(pair_generator):
            return {
                (i, j): round(score, 4)
                for i, j in pair_generator
                if (score := cli.match(live[i]["text"], live[j]["text"], 0.62)) is not None
            }

        self.assertEqual(
            accepted_pairs(cli._pairs_indexed(live, cap=1000)),
            accepted_pairs(cli._pairs_exact(live)),
        )

    def seed_rollback_batch(self, root):
        records = root / "records.jsonl"
        merged_record = {
            "id": "drop",
            "text": "A record to restore",
            "is_deleted": True,
            "merged_into": "keeper",
            "source": "test",
        }
        records.write_text(
            json.dumps({"id": "keeper", "text": "Keeper", "is_deleted": False}) + "\n"
            + json.dumps(merged_record) + "\n",
            encoding="utf-8",
        )
        db = root / "audit.db"
        con = cli._db(str(db))
        undo = {"id": "drop", "text": "A record to restore", "is_deleted": False}
        con.execute(
            "INSERT INTO audit_merge VALUES(?,?,?,?,?,?)",
            ("drop", "keeper", "batch-1", 0.9, "batch", "now"),
        )
        con.execute(
            "INSERT INTO audit_change(entry_id,op,batch,undo_json,created_at) "
            "VALUES(?,?,?,?,?)",
            ("drop", "soft_delete", "batch-1", json.dumps(undo), "now"),
        )
        con.commit()
        con.close()
        return records, db

    def audit_counts(self, db):
        con = cli._db(str(db))
        counts = (
            con.execute(
                "SELECT COUNT(*) FROM audit_change WHERE op='rollback' AND batch='batch-1'"
            ).fetchone()[0],
            con.execute(
                "SELECT COUNT(*) FROM audit_merge WHERE batch='batch-1'"
            ).fetchone()[0],
        )
        con.close()
        return counts

    def run_rollback(self, records, db, batch="batch-1"):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return cli.cmd_rollback(Namespace(
                records=str(records), db=str(db), batch=batch,
            ))

    def test_rollback_precommit_failure_restores_original_file_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            records, db = self.seed_rollback_batch(Path(directory))
            original = records.read_bytes()

            with patch.dict(os.environ, {"SOMNIANS_FAULT": "rollback_before_commit"}):
                result = self.run_rollback(records, db)

            self.assertEqual(result, 4)
            self.assertEqual(records.read_bytes(), original)
            self.assertEqual(self.audit_counts(db), (0, 1))
            self.assertEqual(sorted(path.name for path in Path(directory).iterdir()),
                             ["audit.db", "records.jsonl"])

    def test_rollback_postcommit_failure_keeps_committed_restore_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            records, db = self.seed_rollback_batch(Path(directory))

            with patch.dict(os.environ, {"SOMNIANS_FAULT": "rollback_after_commit"}):
                result = self.run_rollback(records, db)

            restored = [json.loads(line) for line in records.read_text(encoding="utf-8").splitlines()]
            restored_drop = next(record for record in restored if record["id"] == "drop")
            self.assertEqual(result, 4)
            self.assertFalse(restored_drop["is_deleted"])
            self.assertNotIn("merged_into", restored_drop)
            self.assertEqual(restored_drop["source"], "test")
            self.assertEqual(self.audit_counts(db), (1, 0))
            committed_file = records.read_bytes()
            self.assertEqual(self.run_rollback(records, db), 0)
            self.assertEqual(records.read_bytes(), committed_file)
            self.assertEqual(self.audit_counts(db), (1, 0))

    def test_rollback_missing_record_refuses_without_writing_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            records, db = self.seed_rollback_batch(Path(directory))
            records.write_text(
                json.dumps({"id": "keeper", "text": "Keeper"}) + "\n",
                encoding="utf-8",
            )
            result = self.run_rollback(records, db)
            self.assertEqual(result, 2)
            con = cli._db(str(db))
            self.assertEqual(con.execute(
                "SELECT COUNT(*) FROM audit_change WHERE op='rollback' AND batch='batch-1'"
            ).fetchone()[0], 0)
            self.assertEqual(con.execute(
                "SELECT COUNT(*) FROM audit_merge WHERE batch='batch-1'"
            ).fetchone()[0], 1)
            con.close()

    def test_apply_rejects_reused_batch_before_creating_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "Drop", "is_deleted": False},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "keeper", "drop": "drop",
                "score": 0.9, "verdict": "并",
            }) + "\n", encoding="utf-8")
            db = root / "audit.db"
            con = cli._db(str(db))
            con.execute(
                "INSERT INTO audit_change(entry_id,op,batch,undo_json,created_at) "
                "VALUES(?,?,?,?,?)", ("drop", "soft_delete", "reuse",
                                       "{}", "now"))
            con.commit()
            con.close()
            result = cli.cmd_apply(Namespace(
                records=str(records), decisions=str(decisions), db=str(db),
                batch="reuse",
            ))
            self.assertEqual(result, 2)
            self.assertFalse(Path(str(records) + ".bak-reuse").exists())
            self.assertFalse(Path(str(records) + ".tmp-reuse").exists())

    def test_indexed_pairs_cover_short_texts_without_shared_gram(self):
        # "abcd" 与 "axcd" 序列相似度 0.75，但一个 3-gram 都不共用（2026-11-23 补）
        live = [{"id": "a", "text": "abcd"}, {"id": "b", "text": "axcd"}]
        pairs = set(cli._pairs_exact(live))
        self.assertIn((0, 1), pairs)
        self.assertEqual(set(cli._pairs_indexed(live)), pairs)
        self.assertIsNotNone(cli.match(live[0]["text"], live[1]["text"], 0.62))

    def test_apply_refuses_when_journal_from_previous_run_remains(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "Drop", "is_deleted": False},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "keeper", "drop": "drop",
                "score": 0.9, "verdict": "并",
            }) + "\n", encoding="utf-8")
            journal = root / "records.jsonl.journal-halfway"
            journal.write_text("{}", encoding="utf-8")
            result = cli.cmd_apply(Namespace(
                records=str(records), decisions=str(decisions),
                db=str(root / "audit.db"), batch="halfway",
            ))
            self.assertEqual(result, 5)
            self.assertTrue(journal.exists())
            self.assertFalse(Path(str(records) + ".bak-halfway").exists())

    def test_apply_after_journal_removes_staged_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "Drop", "is_deleted": False},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "keeper", "drop": "drop",
                "score": 0.9, "verdict": "并",
            }) + "\n", encoding="utf-8")
            with patch.dict(os.environ, {"SOMNIANS_FAULT": "after_journal"}):
                result = cli.cmd_apply(Namespace(
                    records=str(records), decisions=str(decisions),
                    db=str(root / "audit.db"), batch="staged",
                ))
            self.assertEqual(result, 4)
            self.assertFalse(Path(str(records) + ".tmp-staged").exists())

    def test_invalid_batch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            records.write_text("", encoding="utf-8")
            result = cli.cmd_rollback(Namespace(
                records=str(records), db=str(root / "audit.db"), batch="../bad",
            ))
            self.assertEqual(result, 2)

    def test_numeric_argument_boundaries_are_rejected(self):
        for parser, value in (
            (cli._probability, "-0.1"),
            (cli._probability, "1.1"),
            (cli._positive_int, "0"),
            (cli._positive_timeout, "0"),
        ):
            with self.subTest(parser=parser.__name__, value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    parser(value)

    def test_bad_jsonl_is_rejected_without_writing_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            decisions = root / "decisions.jsonl"
            db = root / "audit.db"
            decisions.write_text(json.dumps({"group": "G01", "keeper": "keeper",
                                             "drop": "drop", "verdict": "并"}) + "\n",
                                 encoding="utf-8")
            records.write_text("{not json\n", encoding="utf-8")
            rc = cli.cmd_apply(Namespace(records=str(records), decisions=str(decisions),
                                         db=str(db), batch="bad"))
            self.assertEqual(rc, 2)
            self.assertFalse(Path(str(records) + ".bak-bad").exists())

    def test_missing_field_in_decisions_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            decisions = root / "decisions.jsonl"
            db = root / "audit.db"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "Drop", "is_deleted": False},
            ])
            decisions.write_text(json.dumps({"group": "G01", "keeper": "keeper",
                                             "drop": "drop"}) + "\n", encoding="utf-8")
            rc = cli.cmd_apply(Namespace(records=str(records), decisions=str(decisions),
                                         db=str(db), batch="miss"))
            self.assertEqual(rc, 2)
            self.assertFalse(Path(str(records) + ".bak-miss").exists())

    def test_rollback_restores_original_merged_into(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "Drop", "is_deleted": True,
                 "merged_into": "old-keeper"},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "keeper", "drop": "drop",
                "score": 0.9, "verdict": "并",
            }) + "\n", encoding="utf-8")
            db = root / "audit.db"
            self.assertEqual(cli.cmd_apply(Namespace(
                records=str(records), decisions=str(decisions),
                db=str(db), batch="redo")), 0)
            merged = next(r for r in (json.loads(x) for x in records.read_text(encoding="utf-8").splitlines())
                          if r["id"] == "drop")
            self.assertTrue(merged["is_deleted"])
            self.assertEqual(merged["merged_into"], "keeper")

            self.assertEqual(self.run_rollback(records, db, "redo"), 0)
            restored = next(r for r in (json.loads(x) for x in records.read_text(encoding="utf-8").splitlines())
                            if r["id"] == "drop")
            self.assertTrue(restored["is_deleted"])
            self.assertEqual(restored["merged_into"], "old-keeper")

    def test_apply_resolves_chained_merge_to_live_keeper(self):
        """同一批里 keeper 自己也被并掉时，merged_into 不能指向已删除的记录。

        a←b←c 这种链：判决文件说「b 并入 a」「c 并入 b」。若照字面写 merged_into=b，
        c 的指针就落在一条被软删的条目上，按 merged_into 追正文的人走两步就断。
        正确结果是 c 直接指向真正承接正文的 a（2026-12-01 补）。
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "a", "text": "项目周报必须在每周五下午五点之前提交给直属主管审阅"},
                {"id": "b", "text": "项目周报必须在每周五下午五点之前提交给直属主管"},
                {"id": "c", "text": "项目周报必须在每周五下午五点之前提交"},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(
                json.dumps({"group": "G01", "keeper": "a", "drop": "b",
                            "score": 0.9, "verdict": "并"}, ensure_ascii=False) + "\n" +
                json.dumps({"group": "G02", "keeper": "b", "drop": "c",
                            "score": 0.9, "verdict": "并"}, ensure_ascii=False) + "\n",
                encoding="utf-8")
            db = root / "audit.db"
            self.assertEqual(cli.cmd_apply(Namespace(
                records=str(records), decisions=str(decisions),
                db=str(db), batch="chain")), 0)

            by_id = {r["id"]: r for r in
                     (json.loads(x) for x in records.read_text(encoding="utf-8").splitlines())}
            self.assertEqual(by_id["b"]["merged_into"], "a")
            self.assertEqual(by_id["c"]["merged_into"], "a")
            # 每条 merged_into 都必须落在仍然活着的条目上
            for rid, rec in by_id.items():
                target = rec.get("merged_into")
                if target is None:
                    continue
                self.assertIn(target, by_id)
                self.assertFalse(by_id[target].get("is_deleted"),
                                 f"{rid} 的 merged_into 指向已删除的 {target}")

    def test_apply_skips_self_referential_merge(self):
        """keeper 经链追回 drop 自己（判决文件自相矛盾）时跳过，不写自指指针。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "x", "text": "一条已经并进 y 的记录", "is_deleted": True,
                 "merged_into": "y"},
                {"id": "y", "text": "承接正文的那一条"},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "x", "drop": "y",
                "score": 0.9, "verdict": "并",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            db = root / "audit.db"
            rc = cli.cmd_apply(Namespace(
                records=str(records), decisions=str(decisions),
                db=str(db), batch="self"))
            self.assertEqual(rc, 0)
            by_id = {r["id"]: r for r in
                     (json.loads(x) for x in records.read_text(encoding="utf-8").splitlines())}
            # y 不能被软删，也不能出现 y -> y 的自指
            self.assertFalse(by_id["y"].get("is_deleted"))
            self.assertNotEqual(by_id["y"].get("merged_into"), "y")

    def test_apply_refuses_when_records_change_after_read(self):
        """读入之后、覆盖之前，别的进程往 records 里追加了条目 ⇒ 拒绝覆盖（退出 2）。

        暂存件是用旧快照重建的，rename 一盖上去那段新写入就静默消失，而退出码仍是 0。
        基线必须算在「实际被解析的那些字节」上；若拿备份时的 digest 当基线，
        备份是读完才取的，那次写入已被包含进去，两边永远相等（2026-12-01 踩过）。
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "a", "text": "项目周报必须在每周五下午五点之前提交给直属主管审阅"},
                {"id": "b", "text": "项目周报必须在每周五下午五点之前提交给直属主管"},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "a", "drop": "b",
                "score": 0.9, "verdict": "并",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            db = root / "audit.db"

            real_load = cli._load_jsonl
            calls = {"n": 0}

            def load_then_append(path, required=(), with_sha=False):
                out = real_load(path, required, with_sha=with_sha)
                calls["n"] += 1
                if calls["n"] == 1:      # 第一次读的是 records
                    with open(path, "a", encoding="utf-8") as f:
                        f.write(json.dumps({"id": "z", "text": "另一个进程刚写进来的新条目"},
                                           ensure_ascii=False) + "\n")
                return out

            with patch.object(cli, "_load_jsonl", load_then_append):
                rc = cli.cmd_apply(Namespace(records=str(records), decisions=str(decisions),
                                             db=str(db), batch="race"))
            self.assertEqual(rc, 2)

            ids = [json.loads(x)["id"] for x in records.read_text(encoding="utf-8").splitlines()]
            self.assertIn("z", ids, "并发写入被吞掉了")
            # 原文件未被覆盖：b 仍是活的
            by_id = {r["id"]: r for r in (json.loads(x) for x in records.read_text(encoding="utf-8").splitlines())}
            self.assertFalse(by_id["b"].get("is_deleted"))
            # 没留下暂存件，也没留下日志
            self.assertEqual([p.name for p in root.iterdir()
                              if "staged" in p.name or ".journal-" in p.name], [])

    def test_apply_success_output_survives_cp1252_stdout(self):
        """Windows cp1252 控制台：apply 成功路径的 ✓/⚠ 不能把编码炸成 UnicodeEncodeError。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper record here", "is_deleted": False},
                {"id": "drop", "text": "Drop record here", "is_deleted": False},
            ])
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "keeper", "drop": "drop",
                "score": 0.9, "verdict": "并",
            }) + "\n", encoding="utf-8")
            cp1252 = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
            old_stdout = sys.stdout
            sys.stdout = cp1252
            try:
                rc = cli.cmd_apply(Namespace(
                    records=str(records), decisions=str(decisions),
                    db=str(root / "audit.db"), batch="cp1252",
                ))
            finally:
                sys.stdout = old_stdout
            self.assertEqual(rc, 0)

    def write_records(self, path, records):
        path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
            encoding="utf-8",
        )

    def write_journal(self, records, batch, pre_sha, post_sha):
        journal = Path(str(records) + f".journal-{batch}")
        journal.write_text(json.dumps({
            "batch": batch,
            "pre_sha": pre_sha,
            "post_sha": post_sha,
            "merges": [{"old": "drop", "keeper": "keeper", "score": 0.9,
                        "undo": {"id": "drop", "text": "A record to fold in", "is_deleted": False}}],
        }, ensure_ascii=False), encoding="utf-8")
        return journal

    def run_recover(self, records, db, batch):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return cli.cmd_recover(Namespace(
                records=str(records), db=str(db), batch=batch, journal=None,
            ))

    def soft_delete_rows(self, db, batch):
        con = cli._db(str(db))
        rows = (
            con.execute("SELECT COUNT(*) FROM audit_change WHERE op='soft_delete' AND batch=?",
                        (batch,)).fetchone()[0],
            con.execute("SELECT COUNT(*) FROM audit_merge WHERE batch=?", (batch,)).fetchone()[0],
        )
        con.close()
        return rows

    def test_recover_discards_when_file_still_matches_pre_fingerprint(self):
        """删标记在操作前就是 true 的老记录：按标记判会读成「已生效」，按指纹判才对。"""
        with tempfile.TemporaryDirectory() as directory:
            records = Path(directory) / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "A record to fold in", "is_deleted": True},
            ])
            db = Path(directory) / "audit.db"
            pre = cli._sha256_bytes(records.read_bytes())
            journal = self.write_journal(records, "b1", pre, "0" * 64)
            Path(str(records) + ".tmp-b1").write_bytes(b"stale staging")

            self.assertEqual(self.run_recover(records, db, "b1"), 0)
            self.assertFalse(journal.exists())
            self.assertFalse(Path(str(records) + ".tmp-b1").exists())
            self.assertEqual(self.soft_delete_rows(db, "b1"), (0, 0))

    def test_recover_backfills_when_file_matches_post_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            records = Path(directory) / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "A record to fold in", "is_deleted": True,
                 "merged_into": "keeper"},
            ])
            db = Path(directory) / "audit.db"
            journal = self.write_journal(records, "b1", "0" * 64,
                                         cli._sha256_bytes(records.read_bytes()))
            Path(str(records) + ".tmp-b1").write_bytes(b"stale staging")

            self.assertEqual(self.run_recover(records, db, "b1"), 0)
            self.assertFalse(journal.exists())
            self.assertFalse(Path(str(records) + ".tmp-b1").exists())
            self.assertEqual(self.soft_delete_rows(db, "b1"), (1, 1))

    def test_recover_is_idempotent_when_audit_already_committed(self):
        with tempfile.TemporaryDirectory() as directory:
            records = Path(directory) / "records.jsonl"
            self.write_records(records, [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "A record to fold in", "is_deleted": True,
                 "merged_into": "keeper"},
            ])
            db = Path(directory) / "audit.db"
            con = cli._db(str(db))
            con.execute("INSERT INTO audit_merge VALUES(?,?,?,?,?,?)",
                        ("drop", "keeper", "b1", 0.9, "batch", "now"))
            con.execute("INSERT INTO audit_change(entry_id,op,batch,undo_json,created_at) "
                        "VALUES(?,?,?,?,?)",
                        ("drop", "soft_delete", "b1",
                         json.dumps({"id": "drop", "text": "A record to fold in",
                                     "is_deleted": False}), "now"))
            con.commit()
            con.close()
            journal = self.write_journal(records, "b1", "0" * 64,
                                         cli._sha256_bytes(records.read_bytes()))
            Path(str(records) + ".tmp-b1").write_bytes(b"stale staging")

            self.assertEqual(self.run_recover(records, db, "b1"), 0)
            self.assertFalse(journal.exists())
            self.assertFalse(Path(str(records) + ".tmp-b1").exists())
            self.assertEqual(self.soft_delete_rows(db, "b1"), (1, 1))

    def test_recover_refuses_to_guess_when_file_matches_neither(self):
        with tempfile.TemporaryDirectory() as directory:
            records = Path(directory) / "records.jsonl"
            self.write_records(records, [{"id": "keeper", "text": "Keeper"}])
            db = Path(directory) / "audit.db"
            journal = self.write_journal(records, "b1", "1" * 64, "2" * 64)

            self.assertEqual(self.run_recover(records, db, "b1"), 5)
            self.assertTrue(journal.exists())
            self.assertEqual(self.soft_delete_rows(db, "b1"), (0, 0))

    def test_recover_discards_crlf_input_using_original_byte_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            original_records = [
                {"id": "keeper", "text": "Keeper", "is_deleted": False},
                {"id": "drop", "text": "A record to fold in", "is_deleted": False},
            ]
            original = "\r\n".join(
                json.dumps(record, ensure_ascii=False) for record in original_records
            ).encode("utf-8") + b"\r\n"
            records.write_bytes(original)
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "keeper", "drop": "drop",
                "score": 0.9, "verdict": "并",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            db = root / "audit.db"

            with patch.dict(os.environ, {"SOMNIANS_FAULT": "after_journal"}):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    result = cli.cmd_apply(Namespace(
                        records=str(records), decisions=str(decisions), db=str(db),
                        batch="crlf-before",
                    ))

            journal = Path(cli._journal_path(str(records), "crlf-before"))
            self.assertEqual(result, 4)
            self.assertEqual(self.run_recover(records, db, "crlf-before"), 0)
            self.assertFalse(journal.exists())
            self.assertEqual(records.read_bytes(), original)
            self.assertEqual(self.soft_delete_rows(db, "crlf-before"), (0, 0))

    def test_recover_backfills_crlf_input_using_written_byte_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / "records.jsonl"
            records.write_bytes(
                ("\r\n".join(json.dumps(record, ensure_ascii=False) for record in [
                    {"id": "keeper", "text": "Keeper", "is_deleted": False},
                    {"id": "drop", "text": "A record to fold in", "is_deleted": False},
                ]) + "\r\n").encode("utf-8")
            )
            decisions = root / "decisions.jsonl"
            decisions.write_text(json.dumps({
                "group": "G01", "keeper": "keeper", "drop": "drop",
                "score": 0.9, "verdict": "并",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            db = root / "audit.db"

            with patch.dict(os.environ, {"SOMNIANS_FAULT": "after_replace"}):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    result = cli.cmd_apply(Namespace(
                        records=str(records), decisions=str(decisions), db=str(db),
                        batch="crlf-after",
                    ))

            journal = Path(cli._journal_path(str(records), "crlf-after"))
            self.assertEqual(result, 4)
            self.assertEqual(
                json.loads(journal.read_text(encoding="utf-8"))["post_sha"],
                cli._sha256_bytes(records.read_bytes()),
            )
            self.assertEqual(self.run_recover(records, db, "crlf-after"), 0)
            self.assertFalse(journal.exists())
            self.assertEqual(self.soft_delete_rows(db, "crlf-after"), (1, 1))


if __name__ == "__main__":
    unittest.main()
