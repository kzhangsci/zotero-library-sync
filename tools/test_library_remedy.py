"""Remedy-engine tests: staged candidates, tokens, evidence-gated actions.

No real API/model/Git: workers are patched at s.run_sync and MUST write into
the staged Library passed via library_root (the harness enforces that a mock
which writes into the live folder fails loudly), credentials are synthetic,
and every file lives in a temporary Library/run cache.
"""
import shutil
import contextlib
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import library_remedy as remedy
import library_sync as s

KEY = "ABCD2345"
CK = "Example2026JPO-Mixing"
TITLE = "Ocean mixing"
SOURCE = "Observed mixing changes the stratification in the water column."
CONFIG = {"schema": 1, "qc": {"provider": "glm", "model": "glm-5.3", "reasoning_effort": "high",
                              "timeout": 1500, "max_tokens": 32768},
          "zh": {"provider": "glm", "model": "glm-5.3-flash", "reasoning_effort": "high",
                 "timeout": 1500, "max_tokens": 32768}}


def front_matter(values):
    return "---\n" + "\n".join(f"{k}: {v}" for k, v in values.items()) + "\n---\n"


class RemedyFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo, self.lib = self.root / "tools_repo", self.root / "Library"
        self.reports = self.repo / "reports"
        self.runs = self.reports / "_cache" / "library_sync"
        self.reports.mkdir(parents=True)
        (self.lib / "papers").mkdir(parents=True)
        (self.lib / "indexes").mkdir()
        self.primary = self.root / (CK + ".pdf")
        self.primary.write_bytes(b"%PDF-1.4\n% synthetic fixture, never parsed\n")
        self.family_parent = {"key": KEY, "version": 7, "data": {
            "key": KEY, "version": 7, "citationKey": CK, "itemType": "journalArticle",
            "title": TITLE, "DOI": "10.1234/example", "dateAdded": "2026-10-14T01:00:00Z"}}
        self.attachment = {"key": "DEFG5678", "version": 3, "data": {
            "key": "DEFG5678", "version": 3, "itemType": "attachment", "parentItem": KEY,
            "contentType": "application/pdf", "filename": CK + ".pdf"}}
        self.client = Mock()
        self.client.parent_children.return_value = {"parent": copy.deepcopy(self.family_parent),
                                                    "children": [copy.deepcopy(self.attachment)],
                                                    "library_version": 7}
        self.client.file_path.return_value = str(self.primary)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.multiple(s, REPO=self.repo, REPORTS=self.reports,
                                                CACHE=self.reports / "_cache", RUNS=self.runs,
                                                LIBRARY=self.lib))
        self.stack.enter_context(patch.object(s, "active_controller", return_value=None))
        self.stack.enter_context(patch.object(s, "assert_idle"))
        self.stack.enter_context(patch.object(s, "workflow_lock",
                                              side_effect=lambda: contextlib.nullcontext()))
        self.worker = self.stack.enter_context(patch.object(s, "run_sync"))
        import model_api
        self.stack.enter_context(patch.object(model_api, "load_config", return_value=copy.deepcopy(CONFIG)))
        self.stack.enter_context(patch.object(model_api, "validate_config",
                                              side_effect=lambda value, **kwargs: copy.deepcopy(value)))
        self.run_id = "20261118_090000_aabbcc"
        self.run_dir = self.runs / self.run_id
        self.run_dir.mkdir(parents=True)
        self.paper = {"key": KEY, "citekey": CK, "title": TITLE, "status": "applied",
                      "primary_pdf": str(self.primary), "primary_key": "DEFG5678",
                      "source_sha256": s.sha256(self.primary), "exit_code": 0,
                      "require_translation": True, "translate": True,
                      "log": str(self.run_dir / (KEY + ".log")),
                      "qa": None, "progress_phase": "failed"}
        (self.run_dir / (KEY + ".log")).write_text(
            "qc done\n!! qc failed " + CK + ": incomplete_completion (finish_reason=length)\n",
            encoding="utf-8")
        self.seed()

    def staged(self, kwargs):
        """The staged Library a mocked worker must write into."""
        root = kwargs.get("library_root")
        assert root is not None, "worker actions must run against a staged Library copy"
        return Path(root) / "papers" / CK

    def zh_body(self):
        return ("# " + TITLE + "\n\n> [!info] 论文信息\n> Zotero: zotero://select/library/items/" + KEY +
                "\n\n## 混合\n\n> [!quote]- en\n> " + SOURCE + "\n\n观测到的混合改变了水柱中的层结。\n")

    def write_zh(self, folder, body=None):
        (folder / f"{CK}_ZH.md").write_text(
            front_matter({"citekey": CK, "zotero_key": KEY, "doi": "10.1234/example",
                          "title": TITLE, "source": "translated by fixture"})
            + (body if body is not None else self.zh_body()), encoding="utf-8")

    def seed(self, *, zh_extra_front=None, zh_body_text=None, en_front=None):
        folder = self.lib / "papers" / CK
        folder.mkdir(parents=True, exist_ok=True)
        meta = {"citekey": CK, "zotero_key": KEY, "doi": "10.1234/example", "title": TITLE}
        en = front_matter({**meta, "source_pdf": CK + ".pdf", "source": "mineru",
                           "qc": "synthetic qc marker", **(en_front or {})}) + "# Mixing\n\n" + SOURCE + "\n"
        (folder / f"{CK}_EN.md").write_text(en, encoding="utf-8")
        zh_meta = {**meta, "source": "translated by fixture", **(zh_extra_front or {})}
        body = zh_body_text if zh_body_text is not None else self.zh_body()
        (folder / f"{CK}_ZH.md").write_text(front_matter(zh_meta) + body, encoding="utf-8")
        (folder / f"{CK}_Note.md").write_text(
            front_matter({**meta, "created": "2026-11-18", "tags": "[paper]"}) +
            f"# {CK}\n\n> [!info] 论文信息\n> Zotero: zotero://select/library/items/{KEY}\n\n"
            "## 要点\n\n\n## 问题与想法\n\n\n## 关联文献\n\n\n", encoding="utf-8")
        return folder

    def freeze_state(self, **paper_overrides):
        paper = copy.deepcopy(self.paper)
        paper.update(paper_overrides)
        paper.pop("qa", None)
        s.validate_completed_paper(paper)
        state = {"id": self.run_id, "status": "blocked", "requested": [KEY], "papers": [paper],
                 "planned_papers": [{"key": KEY, "citekey": CK, "title": TITLE}],
                 "report": str(self.reports / f"library_sync_{self.run_id}.md"), "monitor_done": True}
        s.save_json(self.run_dir / "state.json", state)
        return state, paper

    def live_hashes(self):
        folder = self.lib / "papers" / CK
        return {p.name: s.sha256(p) for p in sorted(folder.glob("*.md"))}


class InteractiveReviewTests(RemedyFixture):
    def setUp(self):
        super().setUp()
        import library_plugin_bridge as bridge
        self.service = bridge.Service()
        self.addCleanup(self.service.pool.shutdown)
        self.addCleanup(self.service.catalog_pool.shutdown)
        self.freeze_state()
        self.model = Mock(last_response_model="glm/fixture-model")
        self.stack.enter_context(patch("library_paper_review.create_backend", return_value=self.model))

    def request(self, kind, **options):
        return self.service.dispatch("POST", "/v1/paper-review",
                                     {"kind": kind, "run_id": self.run_id, "key": KEY, **options})

    def turn(self, current, instruction):
        oid = self.request("turn", revision=current["latest"], sha256=current["sha256"], start=1, count=120,
                           role="zh", instruction=instruction, from_live=not current["revision"])["operation"]
        return self.service.operations[oid].result(timeout=5)

    def test_review_rounds_reopen_and_publish_only_reviewed_zh(self):
        from library_paper_review import view
        self.model.ask.side_effect = [json.dumps({"reply": "已修改", "edits": [
            {"old": "观测到的混合", "new": "观测到的湍流混合"}]}),
            json.dumps({"reply": "保留当前用词", "edits": []})]
        before = self.live_hashes()
        initial = self.request("view")
        self.assertEqual(self.turn(initial, "修改术语"), {"revision": 1})
        first = self.request("view")
        self.assertIn("湍流混合", first["full_text"])
        self.assertIn("湍流混合", first["diff"])
        self.assertEqual(self.turn(first, "请解释这个修改"), {"revision": 2})
        second = view(self.runs, self.run_id, KEY)
        self.assertIn("修改术语", self.model.ask.call_args.args[0])
        self.assertIn("湍流混合", self.model.ask.call_args.args[0])
        self.assertEqual(len(second["turns"]), 2)
        self.assertTrue(second["qa"]["ok"])
        self.assertEqual(before, self.live_hashes())
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "publish_review",
                               {"revision": 2, "sha256": second["sha256"]}, confirm=True)
        self.assertTrue(result["ok"])
        self.assertEqual(Path(result["backup"], CK + "_ZH.md").read_bytes(),
                         initial["full_text"].encode("utf-8"))
        self.assertEqual([k for k in before if self.live_hashes()[k] != before[k]], [CK + "_ZH.md"])
        self.assertTrue(remedy.diagnose(self.runs, self.run_id, KEY)["accepted"])
        self.worker.assert_not_called()

    def test_blocked_candidate_visible_feedback_and_live_edit_protected(self):
        self.model.ask.return_value = json.dumps({"reply": "测试", "edits": [
            {"old": "观测到的混合改变了水柱中的层结。", "new": "TODO"}]})
        self.turn(self.request("view"), "测试占位验收")
        candidate = self.request("view")
        self.assertFalse(candidate["qa"]["ok"])
        self.assertTrue(Path(candidate["path"]).is_file())
        with self.assertRaisesRegex(RuntimeError, "验收"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "publish_review", confirm=False)
        target = self.lib / "papers" / CK / (CK + "_ZH.md")
        with target.open("a", encoding="utf-8") as f:
            f.write("人工修订")
        self.assertTrue(self.request("view")["drift"])
        with self.assertRaisesRegex(RuntimeError, "已变化"):
            self.turn(candidate, "继续")
        self.assertEqual(self.model.ask.call_count, 1)

    def test_freeform_response_and_failed_edits_remain_available_for_feedback(self):
        self.model.ask.side_effect = ["我需要看到下一段英文才能判断。", json.dumps({"reply": "继续讨论", "edits": []})]
        initial = self.request("view")
        self.turn(initial, "定位问题")
        first = self.request("view")
        self.assertTrue(first["edit_error"])
        self.assertIn("下一段英文", first["turns"][0]["reply"])
        self.assertEqual(first["sha256"], initial["sha256"])
        with self.assertRaisesRegex(RuntimeError, "修改清单"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "publish_review", confirm=False)
        self.turn(first, "这就是下一段")
        self.assertIn("下一段英文", self.model.ask.call_args.args[0])
        self.assertEqual(self.request("view")["revision"], 2)

    def assistant(self, instruction, *responses, mode="task"):
        current = self.request("view")
        self.model.ask.side_effect = [json.dumps(r, ensure_ascii=False) for r in responses]
        with patch("zotero_local.Client", return_value=self.client):
            op = self.request(mode, revision=current["latest"], sha256=current["sha256"], start=1, count=1,
                              instruction=instruction, role="qc")["operation"]
            self.service.operations[op].result(timeout=10)
        return self.request("view")

    def test_later_registration_resolves_a_mixed_batch_and_status_chat(self):
        import library_progress as progress
        state, failed = self.freeze_state()
        failed["qa"] = {"ok": False, "errors": [{"code": "translation_empty", "unit": 2, "message": "旧记录"}]}
        sibling = {"key": "ZZZZ2345", "citekey": "Passed2026", "qa": {"ok": True}, "exit_code": 0}
        state.update(status="partial", workflow_complete=True, finalize_phase="finalized",
                     requested=[KEY, sibling["key"]], papers=[sibling],
                     planned_papers=[{"key": KEY, "citekey": "OldTemporaryKey"}, sibling],
                     needs_action=[{"key": KEY, "paper": failed, "reasons": ["translation_empty"]}])
        s.save_json(self.run_dir / "state.json", state)
        status = lambda: progress.snapshot(self.runs, self.run_id, self.lib)
        self.assertEqual(status()["accepted"], 1)
        ReadingMaintenanceTests.setup_index_worker(self)
        before = self.live_hashes()
        indexed = remedy.remedy(self.client, self.runs, self.run_id, KEY, "finalize_paper", confirm=True)
        view = status()
        self.assertTrue(view["reconciled"], view)
        self.assertEqual((view["historical_accepted"], view["accepted"], view["total"]), (1, 2, 2))
        self.assertEqual(view["needs_action"], [])
        current = next(p for p in view["papers"] if p["key"] == KEY)
        self.assertEqual(current["citekey"], CK)
        self.assertIn(indexed["index_run"], current["note"])
        self.worker.reset_mock()
        chat = self.assistant("未验收 · 任务已结束或中断，本篇尚未验收。已转入待处理：产物验收未通过：translation_empty。 看看是怎么回事，没问题就给过了吧，我记得已经验收过了吧。")
        self.assertEqual(chat["index_run"], indexed["index_run"])
        self.assertIn(indexed["index_run"], chat["turns"][-1]["reply"])
        self.model.ask.assert_not_called()
        self.worker.assert_not_called()
        self.assertEqual(before, self.live_hashes())
        self.assertEqual(json.loads((self.run_dir / "state.json").read_text(encoding="utf-8")), state)
        note = self.lib / "papers" / CK / (CK + "_Note.md")
        note.write_bytes(note.read_bytes() + "\n新增笔记。\n".encode())
        self.assertFalse(status()["reconciled"])
        self.assertIsNone(self.request("view")["index_run"])
        # A later registration can cover manual edits while the earlier publication baseline stays intact.
        self.assertTrue(remedy.remedy(self.client, self.runs, self.run_id, KEY, "finalize_paper", confirm=True)["ok"])
        self.assertTrue(status()["reconciled"])
        self.assertTrue(self.request("view")["index_run"])
        self.primary.write_bytes(b"another PDF")
        self.assertFalse(status()["reconciled"])
        self.assertIsNone(self.request("view")["index_run"])

    def test_repeated_model_reads_require_a_final_answer(self):
        reads = {"tools": [{"tool": "read", "doc": "ZH", "line": 1, "count": 5}]}
        final = {"action": "answer", "reply": "已核对当前译文。", "edits": []}
        before = self.live_hashes()
        result = self.assistant("核对译文", reads, reads, final)
        self.assertIn("本次必须给出最终 action", self.model.ask.call_args.args[0])
        self.assertEqual(self.model.ask.call_count, 3)
        self.assertEqual(result["turns"][-1]["reply"], final["reply"])
        failed = self.assistant("请说明用词", reads, reads, reads)
        self.assertIn("没有给出结论或修改清单", failed["edit_error"])
        self.assertNotIn('"request"', failed["edit_error"])
        self.assertEqual(before, self.live_hashes())
        self.worker.assert_not_called()

    def test_assistant_reads_beyond_excerpt_publishes_indexes_and_continues(self):
        ReadingMaintenanceTests.setup_index_worker(self)
        before = self.live_hashes()
        reads = {"tools": [{"tool": "unit", "unit": 2}, {"tool": "search", "doc": "EN", "query": SOURCE}]}
        plan = {"action": "save_index", "reply": "与混合项对应。", "evidence_units": [2],
                "edits": [{"old": "观测到的混合", "new": "观测到的湍流混合"}]}
        updated = self.assistant("直接修改译文并登记建索引", reads, plan)
        self.assertIn(SOURCE, self.model.ask.call_args.args[0])
        self.assertFalse(updated["drift"])
        result = updated["turns"][-1]
        self.assertEqual(result["receipt"]["status"], "completed", result)
        self.assertTrue(result["receipt"]["index_run"])
        self.assertEqual(result["task"]["evidence"][0]["en"], SOURCE)
        self.assertGreater(result["task"]["evidence"][0]["zh_line"], 1)
        self.assertEqual([k for k in before if before[k] != self.live_hashes()[k]], [CK + "_ZH.md"])
        before = self.live_hashes()
        again = self.assistant("解释上次的用词", {"action": "answer", "reply": "文中的英文为 mixing。", "edits": []})
        self.assertEqual(len(again["turns"]), 2)
        self.assertEqual(before, self.live_hashes())

    def test_assistant_honors_review_first_then_indexes_unmodified_paper(self):
        ReadingMaintenanceTests.setup_index_worker(self)
        before = self.live_hashes()
        plan = {"action": "index", "reply": "原译准确。", "edits": [], "evidence_units": [2]}
        draft = self.assistant("先交给我核验，然后登记建索引", plan)
        self.assertEqual(draft["turns"][-1]["receipt"]["status"], "reviewed")
        self.worker.assert_not_called()
        done = self.assistant(draft["turns"][-1]["task"]["options"][0], plan)
        self.assertTrue(done["turns"][-1]["receipt"]["index_run"])
        self.assertEqual(self.live_hashes(), before)

    def test_assistant_partial_closeout_can_resume_without_republishing(self):
        ReadingMaintenanceTests.setup_index_worker(self)
        edit = {"action": "save_index", "reply": "已给出修订", "edits": [{"old": "观测到的混合", "new": "观测所得的混合"}]}
        with patch.object(s, "assert_unstaged", side_effect=RuntimeError("待检查的索引改动")):
            first = self.assistant("修改并登记", edit)
        self.assertEqual(first["turns"][-1]["receipt"]["status"], "partial")
        self.assertFalse(first["drift"])
        again = self.assistant("仅重试登记", {"action": "index", "reply": "使用当前版本", "edits": []})
        self.assertTrue(again["turns"][-1]["receipt"]["index_run"])
        self.assertNotIn("published", again["turns"][-1]["receipt"])

    def test_discussion_mode_and_unrequested_index_do_not_write(self):
        before = self.live_hashes()
        data = {"action": "save_index", "reply": "候选", "edits": [{"old": "观测到的混合", "new": "观测所得的混合"}]}
        stage = self.assistant("试试另一种译法并建索引", data, mode="discuss")
        self.assertTrue(stage["pending_changes"])
        self.assertEqual(stage["turns"][-1]["receipt"]["status"], "reviewed")
        self.assertEqual(before, self.live_hashes())
        check = self.assistant("为什么这样译？", {"action": "index", "reply": "原文如此", "edits": []})
        self.assertNotIn("index_run", check["turns"][-1]["receipt"])
        self.worker.assert_not_called()

    def test_open_old_false_positive_shows_actual_bilingual_lines_without_model(self):
        state, _ = self.freeze_state()
        state["papers"][0]["qa"] = {"ok": False, "errors": [{"code": "translation_placeholder", "unit": 2}]}
        s.save_json(self.run_dir / "state.json", state)
        result = self.request("view")
        self.assertTrue(result["qa"]["ok"])
        self.assertEqual(result["evidence"][0]["en"], SOURCE)
        self.assertIn("混合", result["evidence"][0]["zh"])
        self.assertEqual(result["evidence"][0]["origin"], "历史记录")
        self.model.ask.assert_not_called()

    def test_whole_file_replace_preserves_unrelated_mixed_line_endings(self):
        from library_paper_review import apply_reply
        raw = "---\r\ntitle: T\n---\r\n甲段。\n乙段。\r\n末段。\n"
        _, result = apply_reply(json.dumps({"reply": "修订", "edits": [{"old": "乙段。", "new": "乙段修订。"}]}),
                                raw.splitlines(keepends=True), 1, 6)
        self.assertEqual(result, raw.replace("乙段。", "乙段修订。").encode())

    def test_empty_response_retries_same_role_once_without_replacing_live_files(self):
        from model_api import ModelAPIError
        from library_paper_review import create_backend
        initial = self.request("view")
        before = self.live_hashes()
        ok = json.dumps({"reply": "保留原句", "edits": []})
        self.model.ask.side_effect = [ModelAPIError("empty_content"), ok]
        self.turn(initial, "解释本段")
        self.assertEqual(self.model.ask.call_args_list[0], self.model.ask.call_args_list[1])
        self.assertEqual(create_backend.call_args_list[0], create_backend.call_args_list[1])
        latest = self.request("view")
        self.model.ask.reset_mock()
        self.model.ask.side_effect = [ModelAPIError("empty_content"), ModelAPIError("empty_content")]
        with self.assertRaisesRegex(RuntimeError, "两次返回空正文"):
            self.turn(latest, "再核对")
        self.assertEqual(self.model.ask.call_count, 2)
        self.assertEqual(self.request("view")["latest"], latest["latest"])
        self.model.ask.reset_mock()
        self.model.ask.side_effect = ModelAPIError("invalid_credentials", 401)
        with self.assertRaises(ModelAPIError):
            self.turn(latest, "核对")
        self.assertEqual(self.model.ask.call_count, 1)
        self.assertEqual(self.live_hashes(), before)

    def test_pdf_required_for_save_checks_page_and_exact_excerpt(self):
        import fitz
        with fitz.open() as doc:
            doc.new_page()
            doc.new_page().insert_text((72, 72), SOURCE)
            self.primary.write_bytes(doc.tobytes())
        self.paper["source_sha256"] = s.sha256(self.primary)
        self.freeze_state()
        before = self.live_hashes()
        edit = {"action": "save", "reply": "已核对原句", "edits": [{"old": "观测到的混合", "new": "观测到的湍流混合"}]}
        read = {"tools": [{"tool": "pdf", "page": 1}, {"tool": "pdf", "query": "changes the stratification"}]}
        wrong = {**edit, "pdf_quote": {"page": 1, "text": SOURCE}}
        right = {**edit, "pdf_quote": {"page": 2, "text": SOURCE}}
        result = self.assistant("核对 PDF 后修改", edit, read, wrong, right)["turns"][-1]
        self.assertEqual(self.model.ask.call_count, 4)
        self.assertEqual(result["receipt"]["status"], "completed", result)
        self.assertEqual(result["task"]["pdf_quote"], right["pdf_quote"])
        self.assertEqual([k for k, v in before.items() if self.live_hashes()[k] != v], [CK + "_ZH.md"])
        from library_paper_assistant import Manuscript
        manuscript = Manuscript(b"", b"", self.primary, "0"*64)
        self.assertIn("指纹", manuscript.read({"tool": "pdf", "page": 1})["error"])

    def test_missing_pdf_evidence_leaves_formal_text_and_index_alone(self):
        before = self.live_hashes()
        result = self.assistant("核对 PDF 并登记",
            {"tools": [{"tool": "pdf", "query": "mixed layer"}]},
            {"action": "index", "pdf_quote": {"page": 9, "text": "fabricated text"}, "reply": "已核对", "edits": []},
            {"action": "answer", "reply": "需要手动查看原页。", "edits": []})["turns"][-1]
        self.assertIn("没有可核对", result["reply"])
        self.assertNotIn("index_run", result["receipt"])
        self.assertEqual(before, self.live_hashes())
        self.worker.assert_not_called()


class ReadingMaintenanceTests(RemedyFixture):
    def index_cache_fixture(self):
        import sync
        self.setup_index_worker()
        self.freeze_state()
        self.attachment["data"]["linkMode"] = "imported_file"
        pdf = self.root / "storage" / self.attachment["key"] / self.primary.name
        pdf.parent.mkdir(parents=True)
        shutil.copyfile(self.primary, pdf)
        other = {"key": "OTHER001", "data": {"citationKey": "Other2020", "itemType": "book", "title": "Other"}}
        self.client.stable_snapshot.return_value = {"items": [self.family_parent, self.attachment, other], "collections": [],
                                                   "server_id": "synthetic", "version": 7}
        self.client.library_revision.return_value = ("synthetic", 7)
        self.stack.enter_context(patch.object(sync, "zotero_data_dir", return_value=self.root))
        self.stack.enter_context(patch.object(sync, "scan_library", side_effect=AssertionError("index read paper contents")))
        def render(args, log, env, *, index_output):
            with patch.object(sync, "front_matter", side_effect=AssertionError("index renderer read paper contents")):
                return s.index_child(self.lib, index_output, args)
        self.worker.side_effect = render

    def closeout_mode(self):
        return remedy.remedy(self.client, self.runs, self.run_id, KEY, "finalize_paper", confirm=True)["index_mode"]

    def test_index_reuse_checks_every_row_and_keeps_changed_notes(self):
        self.index_cache_fixture()
        before = self.live_hashes()
        self.assertEqual(self.closeout_mode(), "rebuilt")
        indexed = s.index_fingerprint()
        self.assertEqual(self.closeout_mode(), "reused")
        self.assertEqual(self.worker.call_count, 2)
        self.assertEqual(self.client.stable_snapshot.call_count, 1)
        self.assertEqual(s.index_fingerprint(), indexed)
        other = self.lib / "papers" / "Other2020"
        other.mkdir()
        note = other / "Other2020_Note.md"
        note.write_bytes(b"my margin notes")
        self.assertEqual(self.closeout_mode(), "cached_snapshot")
        self.assertNotEqual(s.index_fingerprint(), indexed)
        self.assertEqual(self.worker.call_count, 4)
        self.assertEqual(self.client.stable_snapshot.call_count, 1)
        self.assertEqual(self.closeout_mode(), "reused")
        self.client.stable_snapshot.return_value.update(version=8)
        self.client.library_revision.return_value = ("synthetic", 8)
        self.assertEqual(self.closeout_mode(), "rebuilt")
        self.assertEqual(self.client.stable_snapshot.call_count, 2)
        self.assertEqual(note.read_bytes(), b"my margin notes")
        self.assertEqual(self.live_hashes(), before)

    def test_damaged_cache_and_concurrent_zotero_changes(self):
        import library_index_cache
        self.index_cache_fixture()
        self.assertEqual(self.closeout_mode(), "rebuilt")
        receipt = json.loads((self.runs / library_index_cache.CACHE_NAME).read_bytes())
        (self.runs / receipt["run"] / "snapshot.json").write_bytes(b"{}")
        self.assertEqual(self.closeout_mode(), "rebuilt")
        self.client.library_revision.side_effect = [("synthetic", 7), ("synthetic", 8)]
        with self.assertRaisesRegex(RuntimeError, "Zotero 库版本已变化"):
            self.closeout_mode()
        self.assertEqual(self.worker.call_count, 4)
        self.assertEqual(self.client.stable_snapshot.call_count, 2)

    def maintain(self):
        return remedy.remedy(self.client, self.runs, self.run_id, KEY, "manual_maintain",
                             {"accept_manual": True}, confirm=True)

    def test_manual_preserves_edits_blocks_workers_and_undo_restores_state(self):
        import library_issues as issues
        self.freeze_state()
        folder = self.lib / "papers" / CK
        with (folder / f"{CK}_ZH.md").open("a", encoding="utf-8") as f:
            f.write("\n我的正文修订和批注\n![[my-shot.png]]\n")
        (folder / "my-shot.png").write_bytes(b"my screenshot")
        before = s.paper_fingerprint(self.paper)
        with patch.object(s, "validate_completed_paper", side_effect=AssertionError("manual must not QA")):
            preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, "manual_maintain")
            self.assertTrue(preview["preview"])
            with self.assertRaisesRegex(RuntimeError, "明确确认"):
                remedy.remedy(self.client, self.runs, self.run_id, KEY, "manual_maintain", confirm=True)
            self.assertTrue(self.maintain()["ok"])
        self.assertEqual(before, s.paper_fingerprint(self.paper))
        self.worker.assert_not_called()
        for action in ("repair_zh", "retranslate_zh", "reparse_source", "recheck", "adopt_existing"):
            with self.assertRaisesRegex(RuntimeError, "人工维护"):
                remedy.remedy(self.client, self.runs, self.run_id, KEY, action)
        value = remedy.diagnose(self.runs, self.run_id, KEY)
        self.assertFalse(value["accepted"])
        self.assertIsNone(value["qa"])
        self.assertIn("人工维护", value["content_status"])
        with self.assertRaisesRegex(RuntimeError, "人工维护"):
            issues.assert_automatic_allowed(self.runs, [self.paper])
        ledger = issues.load(self.runs)
        issues.record_result(ledger, {"id": "old", "status": "blocked", "requested": [KEY], "papers": [self.paper]})
        self.assertEqual(ledger["items"][KEY]["status"], "manual")
        remedy.remedy(self.client, self.runs, self.run_id, KEY, "undo", confirm=True)
        self.assertEqual(issues.load(self.runs)["items"][KEY]["status"], "incomplete")
        self.assertEqual(before, s.paper_fingerprint(self.paper))

    def test_manual_cannot_bypass_source_identity(self):
        self.freeze_state()
        self.primary.write_bytes(b"changed source")
        with self.assertRaises(RuntimeError):
            self.maintain()
        self.worker.assert_not_called()

    def setup_index_worker(self):
        self.client.stable_snapshot.return_value = {"items": [self.family_parent, self.attachment], "collections": []}
        self.stack.enter_context(patch.object(s, "assert_unstaged"))
        self.stack.enter_context(patch.object(s, "dirty_paths", return_value=set()))
        def indexes(args, log, env, **kwargs):
            self.assertEqual(args[:2], ["--steps", "indexes"])
            self.assertNotIn("library_root", kwargs)
            target = kwargs["index_output"]
            (target / "status.csv").write_text("citekey,pdf,full,note,zh\n" + CK + ",True,True,True,True\n", encoding="utf-8")
            return 0
        self.worker.side_effect = indexes

    def test_individual_closeout_uses_real_finalizer_only_indexes(self):
        import library_issues as issues
        state, _ = self.freeze_state()
        state["papers"].append({"key": "ZZZZ2345", "qa": {"ok": False}, "exit_code": 1})
        s.save_json(self.run_dir / "state.json", state)
        before = s.paper_fingerprint(self.paper)
        self.setup_index_worker()
        with patch.object(s, "scoped_commit", side_effect=AssertionError("no commit")):
            result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "finalize_paper", confirm=True)
        self.assertTrue(result["ok"])
        self.assertEqual(self.worker.call_count, 2)
        self.assertEqual(before, s.paper_fingerprint(self.paper))
        ledger = issues.load(self.runs)
        self.assertEqual(ledger["items"][KEY]["status"], "complete")
        self.assertEqual(ledger["items"][KEY]["evidence"]["sync_status"], "indexed")
        self.assertNotIn("ZZZZ2345", ledger["items"])
        self.assertEqual(json.loads((self.run_dir / "state.json").read_text(encoding="utf-8")), state)

    def test_manual_closeout_never_claims_machine_qa_and_failure_is_not_complete(self):
        import library_issues as issues
        self.freeze_state()
        self.maintain()
        self.setup_index_worker()
        with patch.object(s, "validate_completed_paper", side_effect=AssertionError("no QA")):
            result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "finalize_paper", confirm=True)
        saved = json.loads((self.runs / result["index_run"] / "closeout_state.json").read_text(encoding="utf-8"))
        self.assertIsNone(saved["papers"][0]["qa"])
        self.assertEqual(issues.load(self.runs)["items"][KEY]["status"], "manual")
        self.worker.side_effect = lambda *a, **kw: 1
        with self.assertRaisesRegex(RuntimeError, "索引步骤失败"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "finalize_paper", confirm=True)
        self.assertEqual(issues.load(self.runs)["items"][KEY]["status"], "manual")


class DiagnoseTests(RemedyFixture):
    def test_failed_paper_opens_with_real_bilingual_lines_and_respects_later_edits(self):
        text = self.zh_body().replace("观测到的混合改变了水柱中的层结。", "TODO")
        folder = self.seed(zh_body_text=text)
        self.freeze_state(exit_code=0)
        before = self.live_hashes()
        diagnosis = remedy.diagnose(self.runs, self.run_id, KEY)
        self.assertEqual(diagnosis["next_action"], "review")
        self.assertTrue(diagnosis["can_review"])
        self.assertFalse(next(r["available"] for r in diagnosis["remedies"] if r["id"] == "finalize_paper"))
        issue = next(i for i in diagnosis["evidence"] if i["code"] == "translation_placeholder")
        self.assertEqual(issue["path"], str(folder / f"{CK}_ZH.md"))
        self.assertTrue(any(s["text"] == SOURCE and s["path"].endswith("_EN.md") for s in issue["snippets"]))
        self.assertTrue(any(s["text"] == "TODO" and s["path"].endswith("_ZH.md") for s in issue["snippets"]))
        for sn in issue["snippets"]:
            actual = Path(sn["path"]).read_text(encoding="utf-8").splitlines()[sn["line"]-1]
            self.assertIn(sn["text"].splitlines()[0], actual)
        self.assertEqual(self.live_hashes(), before)
        self.write_zh(folder)
        old = remedy.diagnose(self.runs, self.run_id, KEY)
        stale = next(i for i in old["evidence"] if i["code"] == "translation_placeholder")
        self.assertEqual(stale["snippets"], [])
        self.assertIn("改动", stale["location_note"])
        with patch("library_intake.plan_item", return_value={"citekey": CK, "blocked": []}):
            check = remedy.remedy(self.client, self.runs, self.run_id, KEY, "recheck", confirm=True)
        self.assertTrue(check["qa_ok"])
        fresh = remedy.diagnose(self.runs, self.run_id, KEY)
        self.assertTrue(fresh["accepted"])
        self.assertEqual(fresh["next_action"], "finalize_paper")
        self.assertEqual(fresh["evidence"], [])
        self.assertFalse(json.loads((self.run_dir / "state.json").read_text(encoding="utf-8"))["papers"][0]["qa"]["ok"])

    def test_incomplete_model_request_reports_input_without_saving_it_to_the_log(self):
        import sync
        folder = self.seed()
        path = folder / f"{CK}_EN.md"
        err = RuntimeError("synthetic timeout")
        err.request_anchor = SOURCE
        marker = sync.failed_request_location(err, path.read_text(encoding="utf-8"), path, "qc")
        self.assertNotIn(SOURCE, marker)
        state, _ = self.freeze_state()
        state["papers"][0].update(qa=None, exit_code=1, qc_log=["!! qc failed fixture: timeout", marker])
        s.save_json(self.run_dir / "state.json", state)
        result = remedy.diagnose(self.runs, self.run_id, KEY)
        self.assertEqual(result["next_action"], "settings")
        snippet = result["request_evidence"][0]["snippets"][0]
        self.assertEqual((snippet["path"], snippet["text"]), (str(path), SOURCE))
        path.write_text(path.read_text(encoding="utf-8").replace(SOURCE, "Manually edited."), encoding="utf-8")
        self.assertEqual(remedy.diagnose(self.runs, self.run_id, KEY)["request_evidence"][0]["snippets"], [])

    def test_failed_candidate_reports_its_own_evidence(self):
        self.seed()
        self.freeze_state(exit_code=0)
        source = self.live_hashes()
        def bad_candidate(*args, **kwargs):
            stage = self.root / "staged" / CK
            shutil.copytree(self.lib / "papers" / CK, stage)
            self.write_zh(stage, self.zh_body().replace("观测到的混合改变了水柱中的层结。", "TODO"))
            return 0, self.run_dir / "synthetic.log", self.run_dir, stage
        with patch.object(remedy, "_dispatch_staged", side_effect=bad_candidate):
            result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh", confirm=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["published"], [])
        self.assertTrue(any("staged" in i["path"] and i["snippets"] for i in result["candidate_evidence"]))
        self.assertEqual(self.live_hashes(), source)

    def test_diagnosis_is_bounded_and_translates_codes(self):
        _, paper = self.freeze_state()
        paper["qa"] = {"ok": False, "errors": [
            {"code": "quote_source", "message": "英文对照与原文不一致。", "file": CK + "_ZH.md", "unit": 2},
            {"code": "source_pdf", "message": "source_pdf 与指定正本不一致。", "file": CK + "_EN.md"}]}
        paper["qc_log"] = ["!! qc failed x: incomplete_completion (finish_reason=length)"]
        state = {"id": self.run_id, "papers": [paper], "planned_papers": [], "needs_action":
                 [{"key": KEY, "citekey": CK, "reasons": ["产物验收未通过：quote_source"]}],
                 "report": "r", "finished": "2026-11-18T09:30:00"}
        s.save_json(self.run_dir / "state.json", state)
        value = remedy.diagnose(self.runs, self.run_id, KEY)
        self.assertEqual(value["key"], KEY)
        names = {row["category"] for row in value["classification"]}
        self.assertIn("translation", names)
        self.assertIn("legacy_format", names)  # source_pdf = metadata mismatch
        self.assertNotIn("missing_pdf", names)
        self.assertIn("api", names)
        kinds = {r["kind"] for r in value["remedies"]}
        self.assertIn("worker", kinds)
        self.assertIn("ledger", kinds)
        self.assertLessEqual(len(json.dumps(value)), 40000)
        with self.assertRaisesRegex(RuntimeError, "不包含此文献"):
            remedy.diagnose(self.runs, self.run_id, "ZZZZZZZZ")

    def test_unknown_english_quote_difference_is_translation_not_missing_pdf(self):
        _, paper = self.freeze_state()
        paper["qa"] = {"ok": False, "errors": [{"code": "quote_source",
                                                "message": "quote 无法唯一定位到 EN 的剩余应译段落。"}]}
        state = {"id": self.run_id, "papers": [paper], "planned_papers": [], "report": "r"}
        s.save_json(self.run_dir / "state.json", state)
        value = remedy.diagnose(self.runs, self.run_id, KEY)
        names = {row["category"] for row in value["classification"]}
        self.assertEqual(names, {"translation"})
        repair = next(r for r in value["remedies"] if r["id"] == "repair_zh")
        self.assertTrue(repair["available"])
        retranslate = next(r for r in value["remedies"] if r["id"] == "retranslate_zh")
        self.assertTrue(retranslate["available"])

    def test_malformed_legacy_metadata_gets_migration_not_blind_retry(self):
        self.seed(zh_extra_front={"source": "", "doi": "10.9999/wrong"},
                  zh_body_text="# 破损\n\n没有对照结构的旧译文。\n")
        _, paper = self.freeze_state()
        state = {"id": self.run_id, "papers": [paper], "planned_papers": [], "report": "r"}
        s.save_json(self.run_dir / "state.json", state)
        value = remedy.diagnose(self.runs, self.run_id, KEY)
        names = {row["category"] for row in value["classification"]}
        self.assertIn("legacy_format", names)
        migrate = next(r for r in value["remedies"] if r["id"] == "migrate_metadata")
        self.assertTrue(migrate["available"])

    def test_chinese_md_paper_needs_no_zh_and_is_adoptable(self):
        folder = self.seed()
        (folder / f"{CK}_EN.md").unlink()
        (folder / f"{CK}_MD.md").write_text(
            front_matter({"citekey": CK, "zotero_key": KEY, "doi": "10.1234/example", "title": TITLE,
                          "source_pdf": CK + ".pdf", "source": "mineru", "qc": "synthetic qc marker"})
            + "# 混合\n\n这是中文原文，无需 ZH。\n", encoding="utf-8")
        (folder / f"{CK}_ZH.md").unlink()
        _, paper = self.freeze_state(require_translation=False)
        paper.pop("qa", None)
        paper["require_translation"] = False
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "adopt_existing", confirm=True)
        self.assertTrue(result["ok"], result)
        import library_issues
        self.assertEqual(library_issues.load(self.runs)["items"][KEY]["status"], "incomplete")


class WorkerActionTests(RemedyFixture):
    def test_preview_discloses_staging_and_backups_without_dispatch(self):
        _, paper = self.freeze_state()
        preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh")
        self.assertEqual(preview["steps"], ["zh"])
        self.assertIn("隔离候选目录", preview["will_run_in"])
        self.assertIn(f"{CK}_ZH.md", preview["will_backup"])
        self.assertIn("glm-5.3-flash", preview["model_settings"])
        self.worker.assert_not_called()

    def test_crashed_worker_writes_bad_candidate_live_bytes_proven_unchanged(self):
        """Root counterexample: a worker that writes a bad ZH and exits 1."""
        _, paper = self.freeze_state()
        before = self.live_hashes()

        def hostile(args, logfile, env, **kwargs):
            staged = self.staged(kwargs)
            self.write_zh(staged, body="# 完全损坏的候选\n\n没有对照。\n")
            Path(logfile).write_text("!! zh failed: boom\n", encoding="utf-8")
            return 1
        self.worker.side_effect = hostile
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh", confirm=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["published"], [])
        self.assertIn("未变", result["message"])
        # The hostile write only reached the staged copy.
        self.assertEqual(self.live_hashes(), before)
        self.assertIn("观测到的混合", (self.lib / "papers" / CK / f"{CK}_ZH.md").read_text(encoding="utf-8"))
        import library_issues
        self.assertEqual(library_issues.load(self.runs)["items"][KEY]["status"], "needs_repair")

    def test_failing_candidate_qa_never_publishes(self):
        _, paper = self.freeze_state()
        before = self.live_hashes()

        def bad_candidate(args, logfile, env, **kwargs):
            staged = self.staged(kwargs)
            self.write_zh(staged, body="# 又一个损坏候选\n\n孤儿段落。\n")
            Path(logfile).write_text("zh done\n", encoding="utf-8")
            return 0
        self.worker.side_effect = bad_candidate
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh", confirm=True)
        self.assertFalse(result["ok"])
        self.assertIn("未发布任何字节", result["message"])
        self.assertEqual(self.live_hashes(), before)

    def test_repair_zh_publishes_only_zh_after_staged_qa(self):
        _, paper = self.freeze_state()
        en_before = (self.lib / "papers" / CK / f"{CK}_EN.md").read_bytes()
        note_before = (self.lib / "papers" / CK / f"{CK}_Note.md").read_bytes()

        def repaired(args, logfile, env, **kwargs):
            staged = self.staged(kwargs)
            self.write_zh(staged, body=self.zh_body().replace("观测到的混合", "观测到的混合（修订）"))
            # The worker also touches the staged EN front matter (an extra
            # harmless field). Staging QA still passes, but the publish scope
            # of repair_zh must drop this: only ZH reaches the live folder.
            en = staged / f"{CK}_EN.md"
            en.write_text(en.read_text(encoding="utf-8").replace(
                "---\n", "---\ngenerated: fixture-worker\n", 1), encoding="utf-8")
            Path(logfile).write_text("zh repair: done\n", encoding="utf-8")
            return 0
        self.worker.side_effect = repaired
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh", confirm=True)
        self.assertTrue(result["ok"], result)
        live = self.lib / "papers" / CK
        self.assertIn("（修订）", (live / f"{CK}_ZH.md").read_text(encoding="utf-8"))
        self.assertEqual((live / f"{CK}_EN.md").read_bytes(), en_before)  # scope: ZH only
        self.assertEqual((live / f"{CK}_Note.md").read_bytes(), note_before)
        self.assertTrue(Path(result["backup"]).is_dir())
        import library_issues
        self.assertEqual(library_issues.load(self.runs)["items"][KEY]["status"], "incomplete")

    def test_retranslate_zh_generates_fresh_candidate_from_current_en(self):
        _, paper = self.freeze_state()
        en_before = (self.lib / "papers" / CK / f"{CK}_EN.md").read_bytes()
        seen_staged_zh = []

        def fresh(args, logfile, env, **kwargs):
            staged = self.staged(kwargs)
            seen_staged_zh.append((staged / f"{CK}_ZH.md").is_file())
            self.write_zh(staged, body=self.zh_body().replace("层结。", "层结。（全新重译）"))
            Path(logfile).write_text("zh done (fresh)\n", encoding="utf-8")
            return 0
        self.worker.side_effect = fresh
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "retranslate_zh", confirm=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen_staged_zh, [False], "staged ZH must be removed before retranslation")
        self.assertIn("全新重译", (self.lib / "papers" / CK / f"{CK}_ZH.md").read_text(encoding="utf-8"))
        self.assertEqual((self.lib / "papers" / CK / f"{CK}_EN.md").read_bytes(), en_before)
        args = self.worker.call_args.args[0]
        self.assertNotIn("--fresh-source", args)

    def test_retry_qc_scope_is_fulltext_only(self):
        folder = self.seed()
        (folder / f"{CK}_EN.md").write_text(
            (folder / f"{CK}_EN.md").read_text(encoding="utf-8").replace("qc: synthetic qc marker\n", ""),
            encoding="utf-8")
        _, paper = self.freeze_state()

        def qc(args, logfile, env, **kwargs):
            staged = self.staged(kwargs)
            text = (staged / f"{CK}_EN.md").read_text(encoding="utf-8")
            lines = text.splitlines(keepends=True)
            lines.insert(lines.index("---\n", 1), "qc: synthetic qc marker\n")
            (staged / f"{CK}_EN.md").write_text("".join(lines), encoding="utf-8")
            Path(logfile).write_text("qc done\n", encoding="utf-8")
            return 0
        self.worker.side_effect = qc
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "retry_qc", confirm=True)
        self.assertTrue(result["ok"], result)
        args = self.worker.call_args.args[0]
        self.assertEqual(args[args.index("--steps") + 1], "qc")

    def test_recover_missing_qc_and_zh_chains_only_one_paper(self):
        folder = self.seed()
        zh = (folder/f'{CK}_ZH.md').read_bytes()
        (folder/f'{CK}_ZH.md').unlink()
        en = folder/f'{CK}_EN.md'
        en.write_text(en.read_text(encoding='utf-8').replace('qc: synthetic qc marker\n',''),encoding='utf-8')
        state, _ = self.freeze_state()
        state['baseline'] = {'schema':1}
        state['qa_frozen'] = s.paper_fingerprint(self.paper)
        s.save_json(self.run_dir/'state.json',state)
        source_bytes = (self.run_dir/'state.json').read_bytes()
        before = self.live_hashes()
        note_before = (folder/f'{CK}_Note.md').read_bytes()
        other = self.lib/'papers'/'AlreadyAccepted';other.mkdir()
        kept = other/'AlreadyAccepted_EN.md';kept.write_bytes(b'accepted user content')
        def recover(args, logfile, env, **kwargs):
            self.assertEqual(args[args.index('--only')+1], CK)
            self.assertEqual(args[args.index('--steps')+1], 'qc,zh')
            self.assertNotIn('--fresh-source',args)
            self.assertEqual(self.live_hashes(), before)
            staged = self.staged(kwargs)
            text = (staged/en.name).read_text(encoding='utf-8')
            (staged/en.name).write_text(text.replace('\n---\n','\nqc: synthetic qc marker\n---\n',1),encoding='utf-8')
            (staged/f'{CK}_ZH.md').write_bytes(zh)
            return 0
        self.worker.side_effect = recover
        result = remedy.remedy(self.client,self.runs,self.run_id,KEY,'recover_paper',confirm=True)
        self.assertTrue(result['ok'],result)
        self.assertEqual(kept.read_bytes(),b'accepted user content')
        self.assertEqual((folder/f'{CK}_Note.md').read_bytes(),note_before)
        self.assertTrue(remedy.diagnose(self.runs,self.run_id,KEY)['accepted'])
        import library_resume
        updated, guards, legacy = library_resume.source_record(self.run_id)
        self.assertFalse(legacy)
        self.assertTrue(updated['papers'][0]['qa']['ok'])
        self.assertIn(str(self.run_dir/f'remedy_baseline_{KEY}.json'),guards)
        self.assertEqual((self.run_dir/'state.json').read_bytes(),source_bytes)
        baseline=json.loads((self.run_dir/f'remedy_baseline_{KEY}.json').read_bytes())
        record_path=self.runs/baseline['attempt']/'remedy_state.json'
        receipt_bytes=record_path.read_bytes()
        tampered=json.loads(receipt_bytes);tampered['result']['published'].append(str(self.primary))
        s.save_json(record_path,tampered)
        with self.assertRaisesRegex(RuntimeError,'超出文献目录'):
            library_resume.source_record(self.run_id)
        record_path.write_bytes(receipt_bytes)
        self.worker.reset_mock()
        with self.assertRaises(RuntimeError):
            remedy.remedy(self.client,self.runs,self.run_id,KEY,'recover_paper',confirm=True)
        self.worker.assert_not_called()
        (folder/f'{CK}_Note.md').write_bytes(note_before+b'\nuser edit')
        with self.assertRaisesRegex(RuntimeError,'验收后变化'):
            library_resume.source_record(self.run_id)

    def test_recovery_failure_preserves_live_bytes_and_existing_qc_skips_qc(self):
        folder = self.seed();(folder/f'{CK}_ZH.md').unlink()
        self.freeze_state();before=self.live_hashes()
        self.worker.return_value=1
        result=remedy.remedy(self.client,self.runs,self.run_id,KEY,'recover_paper',confirm=True)
        self.assertFalse(result['ok'])
        self.assertEqual(self.live_hashes(),before)
        args=self.worker.call_args.args[0]
        self.assertEqual(args[args.index('--steps')+1],'zh')

    def test_reparse_requires_explicit_fresh_selection(self):
        _, paper = self.freeze_state()
        with self.assertRaisesRegex(RuntimeError, "显式"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "reparse_source", confirm=True)
        preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, "reparse_source")
        self.assertEqual(preview["steps"], ["folders", "md", "qc", "zh"])

    def test_reparse_protects_annotations_and_removes_stale_translation_only_in_stage(self):
        _, paper = self.freeze_state()
        folder=self.lib / "papers" / CK
        zh=folder / f"{CK}_ZH.md"
        zh.write_text(zh.read_text(encoding="utf-8")+"\n我的批注",encoding="utf-8")
        before=zh.read_bytes()
        preview=remedy.remedy(self.client,self.runs,self.run_id,KEY,"reparse_source")
        self.assertTrue(preview["user_edit_conflicts"])
        with self.assertRaisesRegex(RuntimeError,"疑似你的修改"):
            remedy.remedy(self.client,self.runs,self.run_id,KEY,"reparse_source",{"explicit_fresh_parse":True},confirm=True)
        _, _, staged=remedy._stage_folder(self.runs,paper,folder,"reparse_source")
        self.assertFalse((staged/f"{CK}_ZH.md").exists())
        self.assertEqual(zh.read_bytes(),before)
        self.worker.assert_not_called()

    def test_user_edited_outputs_require_explicit_overwrite_choice(self):
        _, paper = self.freeze_state()
        zh = self.lib / "papers" / CK / f"{CK}_ZH.md"
        zh.write_text(zh.read_text(encoding="utf-8") + "\n用户补充的一段笔记。\n", encoding="utf-8")
        preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh")
        self.assertTrue(preview["user_edit_conflicts"])
        self.assertIn("默认保留", preview["user_edit_conflicts"][0])
        with self.assertRaisesRegex(RuntimeError, "疑似你的修改"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh", confirm=True)
        # Explicit acknowledgement proceeds; the mocked repair restores the
        # passing bytes (a real repair writes a QA-validated candidate).
        def ok(args, logfile, env, **kwargs):
            self.write_zh(self.staged(kwargs))
            Path(logfile).write_text("zh repair: restored aligned translation\n", encoding="utf-8")
            return 0
        self.worker.side_effect = ok
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh",
                               {"overwrite": "user_edited_confirmed"}, confirm=True)
        self.assertTrue(result["ok"], result)

    def test_worker_actions_refuse_without_primary_record(self):
        state = {"id": self.run_id, "papers": [], "planned_papers": [{"key": KEY, "citekey": CK, "title": TITLE}]}
        s.save_json(self.run_dir / "state.json", state)
        with self.assertRaisesRegex(RuntimeError, "正本附件记录"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "repair_zh", confirm=True)


class LocalActionTests(RemedyFixture):
    def test_legacy_empty_heading_local_preview_backup_and_live_recheck(self):
        folder = self.lib / "papers" / CK
        originals, annotated = {}, {}
        for suffix in ("EN", "ZH"):
            path = folder / f"{CK}_{suffix}.md"
            originals[suffix] = path.read_bytes() + b"\n"
            annotated[suffix] = originals[suffix] + b"## \t\r\n"
            path.write_bytes(annotated[suffix])
        note = folder / f"{CK}_Note.md"
        note.write_bytes(note.read_bytes() + "我的批注\n".encode())
        before = self.live_hashes()
        state, p = self.freeze_state()
        issue, = p["qa"]["errors"]
        self.assertEqual(issue["code"], "paired_empty_heading")
        issue["code"] = "translation_empty"
        s.save_json(self.run_dir / "state.json", state)
        diagnosis = remedy.diagnose(self.runs, self.run_id, KEY)
        action = diagnosis["next_action"]
        self.assertEqual(action, "remove_empty_headings")
        self.assertEqual(len(diagnosis["evidence"][0]["snippets"]), 2)
        preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, action, confirm=False)
        self.assertTrue(preview["preview"])
        self.assertEqual(self.live_hashes(), before)
        outcome = remedy.remedy(self.client, self.runs, self.run_id, KEY, action, confirm=True)
        self.assertTrue(outcome["ok"], outcome)
        for suffix in originals:
            name = f"{CK}_{suffix}.md"
            self.assertEqual((folder / name).read_bytes(), originals[suffix])
            self.assertEqual((Path(outcome["backup"]) / name).read_bytes(), annotated[suffix])
        self.assertEqual(s.sha256(note), before[note.name])
        self.assertEqual(remedy.diagnose(self.runs, self.run_id, KEY)["next_action"], "finalize_paper")
        self.worker.assert_not_called()

    def test_ambiguous_and_one_sided_headings_require_review(self):
        import library_qa
        self.assertIsNone(library_qa.heading_line("---\ntitle: test\n---\n~~~md\n##\n~~~\n", "##"))
        self.assertIsNone(library_qa.heading_line("##\n\nSecond section\n\n##", "##"))
        folder = self.lib / "papers" / CK
        path = folder / f"{CK}_ZH.md"
        path.write_text(path.read_text(encoding="utf8").replace("## 混合", "##"), encoding="utf8")
        self.freeze_state()
        before = self.live_hashes()
        diagnosis = remedy.diagnose(self.runs, self.run_id, KEY)
        self.assertNotEqual(diagnosis["next_action"], "remove_empty_headings")
        with self.assertRaisesRegex(RuntimeError, "无法用确定"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "remove_empty_headings", confirm=True)
        self.assertEqual(self.live_hashes(), before)
        folder = self.seed()
        en = folder / f"{CK}_EN.md"
        en.write_text(en.read_text(encoding="utf8").replace("# Mixing", "##"), encoding="utf8")
        _, paper = self.freeze_state()
        self.assertEqual([e["code"] for e in paper["qa"]["errors"]], ["source_empty_heading"])

    def test_explicit_adoption_of_reading_markup_needs_no_model_and_can_finalize(self):
        folder=self.seed();state,_=self.freeze_state()
        state.update(baseline={'schema':1},qa_frozen=s.paper_fingerprint(self.paper))
        s.save_json(self.run_dir/'state.json',state)
        zh=folder/f'{CK}_ZH.md'
        zh.write_text(zh.read_text(encoding='utf-8').replace('观测到的混合','**观测到的混合**'),encoding='utf-8')
        kept=zh.read_bytes()
        result=remedy.remedy(self.client,self.runs,self.run_id,KEY,'adopt_existing',confirm=True)
        self.assertTrue(result['ok'])
        self.worker.assert_not_called()
        import library_resume
        prepared,_,_=library_resume.source_record(self.run_id)
        self.assertTrue(prepared['papers'][0]['qa']['ok'])
        self.assertEqual(zh.read_bytes(),kept)

    def test_adopt_existing_makes_no_model_call_and_updates_ledgers(self):
        state, paper = self.freeze_state()
        s.save_json(self.runs / "discovery.json", {"schema": 1, "since": "2026-01-01T00:00:00+00:00",
                                                   "entries": {KEY: {"status": "pending", "citekey": CK}}})
        preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, "adopt_existing")
        self.assertTrue(preview["preview"])
        self.assertEqual(preview["model_calls"], 0)
        self.worker.assert_not_called()
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "adopt_existing", confirm=True)
        self.assertTrue(result["ok"])
        self.worker.assert_not_called()  # adoption never starts a model call
        import library_issues
        ledger = library_issues.load(self.runs)
        self.assertEqual(ledger["items"][KEY]["status"], "incomplete")
        self.assertTrue(ledger["items"][KEY]["hold_released"])
        discovery = json.loads((self.runs / "discovery.json").read_text(encoding="utf-8"))
        self.assertEqual(discovery["entries"][KEY]["status"], "pending")

    def test_adopt_refuses_when_identity_or_qa_fails(self):
        self.seed(zh_body_text="# 只有标题\n\n没有译文的破损产物。\n")
        _, paper = self.freeze_state()
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "adopt_existing")
        self.assertFalse(result["qa_ok"])
        self.assertTrue(result["errors"])
        with self.assertRaisesRegex(RuntimeError, "未通过完整验收"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "adopt_existing", confirm=True)
        self.client.file_path.return_value = str(self.root / "moved.pdf")
        with self.assertRaisesRegex(RuntimeError, "正本路径已变化"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "adopt_existing", confirm=True)

    def test_migrate_metadata_preview_diff_and_atomic_apply(self):
        folder = self.seed(zh_extra_front={"source": "", "doi": "10.9999/wrong"})
        en_before = (folder / f"{CK}_EN.md").read_bytes()
        _, paper = self.freeze_state()
        preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, "migrate_metadata")
        self.assertTrue(preview["preview"])
        self.assertEqual([row["file"] for row in preview["changes"]], [f"{CK}_ZH.md"])
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "migrate_metadata", confirm=True)
        self.assertTrue(result["ok"], result)
        zh_after = (folder / f"{CK}_ZH.md").read_text(encoding="utf-8")
        self.assertIn("doi: 10.1234/example", zh_after)
        self.assertIn("source: legacy-migrated", zh_after)
        # The fulltext is deliberately untouched: a correct current PDF name
        # must never be used to "prove" an old fulltext's provenance.
        self.assertEqual((folder / f"{CK}_EN.md").read_bytes(), en_before)
        self.assertIn(SOURCE, (folder / f"{CK}_EN.md").read_text(encoding="utf-8"))
        import library_issues
        self.assertEqual(library_issues.load(self.runs)["items"][KEY]["status"], "incomplete")
        self.assertTrue(Path(result["backup"]).is_dir())

    def test_failed_migration_candidate_never_overwrites_bytes(self):
        # Legacy metadata AND an unfixable body defect: the staged candidate
        # still fails QA, so nothing is written and originals stay identical.
        folder = self.seed(zh_extra_front={"source": ""},
                           zh_body_text="# 破损旧译文\n\n孤儿段落，没有 quote 对照。\n\n参考文献没有。\n")
        _, paper = self.freeze_state()
        en_before = (folder / f"{CK}_EN.md").read_bytes()
        zh_before = (folder / f"{CK}_ZH.md").read_bytes()
        with self.assertRaisesRegex(RuntimeError, "未通过完整验收|人工审阅"):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, "migrate_metadata", confirm=True)
        self.assertEqual((folder / f"{CK}_EN.md").read_bytes(), en_before)
        self.assertEqual((folder / f"{CK}_ZH.md").read_bytes(), zh_before)

    def test_ledger_actions_and_honest_recheck(self):
        _, paper = self.freeze_state()
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, "exclude", confirm=True)
        self.assertEqual(result["status"], "excluded")
        undone = remedy.remedy(self.client, self.runs, self.run_id, KEY, "undo", confirm=True)
        self.assertEqual(undone["status"], "incomplete")
        self.worker.assert_not_called()
        # Intake passes but the artifacts fail content QA: recheck must NOT
        # claim the item is fixed.
        zh = self.lib / "papers" / CK / f"{CK}_ZH.md"
        zh.write_text(zh.read_text(encoding="utf-8").replace("观测到的混合改变了水柱中的层结。", ""),
                      encoding="utf-8")
        with patch("library_intake.plan_item", return_value={
                "key": KEY, "citekey": CK, "blocked": [], "title": TITLE}):
            recheck = remedy.remedy(self.client, self.runs, self.run_id, KEY, "recheck", confirm=True)
        self.assertFalse(recheck["ok"])
        self.assertTrue(recheck["qa_errors"])
        self.assertIn("不能据此宣称已修好", recheck["message"])
        import library_issues
        self.assertEqual(library_issues.load(self.runs)["items"][KEY]["status"], "needs_repair")
        # A genuinely clean item rechecks to "available for preview" only.
        with patch("library_intake.plan_item", return_value={
                "key": KEY, "citekey": CK, "blocked": [], "title": TITLE}), \
             patch("library_qa.validate_paper", return_value={"ok": True, "errors": [], "metrics": {}}):
            clean = remedy.remedy(self.client, self.runs, self.run_id, KEY, "recheck", confirm=True)
        self.assertTrue(clean["ok"])
        self.assertIn("可重新预演", clean["message"])
        self.assertEqual(library_issues.load(self.runs)["items"][KEY]["status"], "new")

    def test_recheck_classifies_missing_pdf(self):
        _, paper = self.freeze_state()
        with patch("library_intake.plan_item", return_value={
                "key": KEY, "citekey": CK, "blocked": ["IntakeBlocked: no PDF; a clean primary is required"],
                "title": TITLE}):
            recheck = remedy.remedy(self.client, self.runs, self.run_id, KEY, "recheck")
            confirmed = remedy.remedy(self.client, self.runs, self.run_id, KEY, "recheck", confirm=True)
        self.assertFalse(recheck["ok"])
        self.assertEqual(recheck["classification"][0]["category"], "missing_pdf")
        import library_issues
        self.assertEqual(library_issues.load(self.runs)["items"][KEY]["status"], "missing_pdf")



class FinalAcceptanceTests(RemedyFixture):
    def test_publish_second_replace_failure_restores_all_bytes(self):
        import os
        staged = self.root / 'candidate'; staged.mkdir()
        live = self.lib / 'papers' / CK
        for suffix in ('EN', 'MD'):
            (live / f'{CK}_{suffix}.md').write_text('old', encoding='utf-8')
            (staged / f'{CK}_{suffix}.md').write_text('new', encoding='utf-8')
        original = os.replace
        failed = False
        def fail_once(src, dst):
            nonlocal failed
            if Path(dst).name == f'{CK}_MD.md' and not failed:
                failed = True
                raise PermissionError('synthetic locked second output')
            return original(src, dst)
        with patch.object(remedy.os, 'replace', side_effect=fail_once):
            with self.assertRaisesRegex(RuntimeError, '已回滚'):
                remedy._publish(staged, live, CK, 'retry_qc')
        for suffix in ('EN', 'MD'):
            self.assertEqual((live / f'{CK}_{suffix}.md').read_text(), 'old')

    def test_rollback_removes_absent_before_output_and_keeps_backup(self):
        staged = self.root / 'candidate'; staged.mkdir()
        live = self.lib / 'papers' / CK
        target = live / f'{CK}_ZH.md'; target.unlink()
        (staged / target.name).write_text('new', encoding='utf-8')
        result = remedy._publish(staged, live, CK, 'repair_zh')
        self.assertTrue(remedy._rollback(result))
        self.assertFalse(target.exists())
        self.assertEqual(json.loads((Path(result['backup']) / 'transaction.json').read_text())['status'], 'rolled_back')

    def test_rollback_failure_is_honest_and_recovery_evidence_survives(self):
        staged = self.root / 'candidate'; staged.mkdir()
        live = self.lib / 'papers' / CK
        target = live / f'{CK}_ZH.md'
        original = target.read_bytes()
        (staged / target.name).write_text('new', encoding='utf-8')
        result = remedy._publish(staged, live, CK, 'repair_zh')
        original_replace = remedy.os.replace
        def locked(src, dst):
            if Path(dst) == target:
                raise PermissionError('locked')
            return original_replace(src, dst)
        with patch.object(remedy.os, 'replace', side_effect=locked):
            self.assertFalse(remedy._rollback(result))
        self.assertEqual(Path(result['backup_pairs'][0][0]).read_bytes(), original)
        self.assertEqual(json.loads((Path(result['backup']) / 'transaction.json').read_text())['status'], 'recovery_required')
        self.assertTrue(remedy._rollback(result))
        self.assertEqual(target.read_bytes(), original)

    def test_success_refreshes_diagnosis_baseline_and_progress_without_history_rewrite(self):
        folder = self.lib / 'papers' / CK
        self.write_zh(folder, body='broken translation')
        self.freeze_state()
        original_state = (self.run_dir / 'state.json').read_bytes()
        def repaired(args, logfile, env, **kwargs):
            self.write_zh(self.staged(kwargs))
            Path(logfile).write_text('done')
            return 0
        self.worker.side_effect = repaired
        outcome = remedy.remedy(self.client, self.runs, self.run_id, KEY, 'repair_zh', confirm=True)
        self.assertTrue(outcome['ok'])
        diagnosis = remedy.diagnose(self.runs, self.run_id, KEY)
        self.assertTrue(diagnosis['accepted'])
        self.assertTrue(diagnosis['qa']['ok'])
        self.assertEqual(diagnosis['classification'], [])
        self.assertNotEqual(diagnosis['latest_attempt']['run_id'], self.run_id)
        preview = remedy.remedy(self.client, self.runs, self.run_id, KEY, 'repair_zh')
        self.assertEqual(preview['user_edit_conflicts'], [])
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), original_state)
        import library_progress
        view = library_progress.snapshot(self.runs, self.run_id, self.lib)
        self.assertTrue(view['papers'][0]['accepted'])
        with (folder / f'{CK}_ZH.md').open('a', encoding='utf-8') as stream:
            stream.write('\nuser edit')
        self.assertFalse(remedy.diagnose(self.runs, self.run_id, KEY)['accepted'])
        self.assertTrue(remedy.remedy(self.client, self.runs, self.run_id, KEY, 'repair_zh')['user_edit_conflicts'])

    def test_migration_preview_drift_rejected_under_lock(self):
        folder = self.seed(zh_extra_front={'source': ''})
        self.freeze_state()
        bound = remedy.binding(self.client, self.runs, self.run_id, KEY, 'migrate_metadata')
        target = folder / f'{CK}_ZH.md'
        target.write_text(target.read_text(encoding='utf-8')+'\nmy edit', encoding='utf-8')
        before = target.read_bytes()
        with self.assertRaisesRegex(RuntimeError, '重新预览'):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, 'migrate_metadata', confirm=True, expected_binding=bound)
        self.assertEqual(target.read_bytes(), before)

    def test_ledger_preview_drift_rejected(self):
        self.freeze_state()
        bound = remedy.binding(self.client, self.runs, self.run_id, KEY, 'exclude')
        remedy.remedy(self.client, self.runs, self.run_id, KEY, 'defer', confirm=True)
        with self.assertRaisesRegex(RuntimeError, '重新预览'):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, 'exclude', confirm=True, expected_binding=bound)

    def test_worker_failure_is_durable(self):
        self.freeze_state()
        self.worker.return_value = 1
        result = remedy.remedy(self.client, self.runs, self.run_id, KEY, 'repair_zh', confirm=True)
        self.assertFalse(result['ok'])
        record = remedy.diagnose(self.runs, self.run_id, KEY)['latest_attempt']
        self.assertEqual(record['status'], 'failed')
        self.assertTrue(record['finished'])

    def test_new_live_file_during_worker_is_preserved(self):
        folder = self.lib / 'papers' / CK
        self.freeze_state()
        def worker(args, logfile, env, **kwargs):
            (folder / 'my_new_note.md').write_text('mine', encoding='utf-8')
            self.write_zh(self.staged(kwargs))
            return 0
        self.worker.side_effect = worker
        with self.assertRaisesRegex(RuntimeError, '外部修改'):
            remedy.remedy(self.client, self.runs, self.run_id, KEY, 'repair_zh', confirm=True)
        self.assertEqual((folder / 'my_new_note.md').read_text(), 'mine')

    def test_postpublish_qa_failure_removes_new_zh(self):
        folder = self.lib / 'papers' / CK
        (folder / f'{CK}_ZH.md').unlink()
        self.freeze_state()
        def worker(args, logfile, env, **kwargs):
            self.write_zh(self.staged(kwargs))
            return 0
        self.worker.side_effect = worker
        def fail_qa(paper):
            paper['qa'] = {'ok': False, 'errors': [{'code': 'synthetic'}]}
        with patch.object(s, 'validate_completed_paper', side_effect=fail_qa):
            outcome = remedy.remedy(self.client, self.runs, self.run_id, KEY, 'repair_zh', confirm=True)
        self.assertFalse(outcome['ok'])
        self.assertFalse((folder / f'{CK}_ZH.md').exists())

    def test_migration_postpublish_qa_failure_restores_original(self):
        folder = self.seed(zh_extra_front={'source': ''})
        self.freeze_state()
        before = self.live_hashes()
        def fail_qa(paper):
            paper['qa'] = {'ok': False, 'errors': [{'code': 'synthetic'}]}
        with patch.object(s, 'validate_completed_paper', side_effect=fail_qa):
            with self.assertRaisesRegex(RuntimeError, '已回滚'):
                remedy.remedy(self.client, self.runs, self.run_id, KEY, 'migrate_metadata', confirm=True)
        self.assertEqual(self.live_hashes(), before)


if __name__ == "__main__":
    unittest.main()
