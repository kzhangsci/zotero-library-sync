"""Offline tests for beta.24. No real documents, providers, or bridge services."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import glm_concurrency as cache_api
import library_paper_review as review
import library_progress as progress
import library_qc as ctrl
import library_remedy as remedy
import model_api
import qc_glm as q
from test_qc_protocol import PROSE, CORRECTED


class ProtectionTests(unittest.TestCase):
    def test_question_and_denial_do_not_authorize_actions(self):
        for instruction in ("为什么修改了还不能登记？","不用修改也不要索引","先只看看如何修正","我记得已经登记过了吧"):
            self.assertEqual(review.permissions(instruction)[:2], (False,False))
        self.assertEqual(review.permissions("直接修改，不用登记")[:2],(True,False))
        self.assertEqual(review.permissions("不改正文，仅重试登记")[:2],(False,True))
        self.assertTrue(review.needs_pdf_evidence("以 PDF 为准修改译文"))

    def test_annotation_and_quote_cannot_be_erased(self):
        for protected in ("**粗体**","==高亮==","![[截图.png]]","<!-- 注解 -->","$x^2$","[[图解]]","> source"):
            before=(protected+"\n译文").encode()
            self.assertTrue(review.protected_edit(before,b"other"))
            self.assertFalse(review.protected_edit(before,(protected+"\n修订").encode()))

    def test_rollback_never_overwrites_an_editor_after_publish(self):
        with tempfile.TemporaryDirectory() as td:
            backup, path = Path(td)/"backup", Path(td)/"result"
            backup.write_bytes(b"original")
            path.write_bytes(b"new manual edit")
            receipt = dict(backup_pairs=[(str(backup),str(path))],
                           written={str(path):hashlib.sha256(b"published").hexdigest()})
            self.assertFalse(remedy._rollback(receipt))
            self.assertEqual(path.read_bytes(),b"new manual edit")
            self.assertIn(str(path),receipt["conflicts"])
            receipt.update(backup_pairs=[],created=[str(path)])
            self.assertFalse(remedy._rollback(receipt))
            self.assertTrue(path.exists())

    def test_second_closeout_requires_original_hash_and_latest_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)/"20261001_000000_abcdef"
            root.mkdir()
            state = dict(status="blocked", monitor_done=True, resume_of=root.name,
                         id="20261001_010000_abcdef", finalize_phase="snapshot")
            src = root/"state.json"
            src.write_bytes(b"{}")
            prev = dict(finalize_only=True, run_id=state["id"], source=root.name,
                        source_sha256=hashlib.sha256(src.read_bytes()).hexdigest())
            cache_api.atomic_json(root/"resume_dispatch.json",prev)
            self.assertEqual(progress.retry_origin(td,state),root.name)
            self.assertIsNone(progress.retry_origin(td,{**state,"index_backup":"published"}))
            self.assertIsNone(progress.retry_origin(td,{**state,"id":"20261001_010010_abcdef"}))
            src.write_bytes(b"changed")
            self.assertIsNone(progress.retry_origin(td,state))


class ChunkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / ("a"*64)
        self.pause = self.root / "pause_request.json"
        self.key = "TEST0001"
        self.be = Mock(cache_identity={"provider":"glm","model":"offline"},
                       last_response_model="glm/offline", log=None)
        self.be.ask.return_value = "无"
        env = patch.dict(os.environ, {"LIBRARY_SYNC_PAUSE_FILE": str(self.pause)})
        env.start()
        self.addCleanup(env.stop)
        self.body = "\n\n".join(PROSE + str(i) for i in range(6))

    def run_qc(self, width=1):
        with patch.object(q,"QC_PARALLEL",width), patch.object(q,"CHUNK_CHARS",len(PROSE)+4), \
             ctrl.tracking(self.key, self.root/"test_EN.md", "meta\n"+self.body, self.body, None):
            return q.qc_body(self.body, self.be, "", self.cache)

    def test_pause_after_three_and_continue_only_missing(self):
        def answer(_):
            if self.be.ask.call_count == 3:
                self.pause.touch()
            return "无"
        self.be.ask.side_effect = answer
        with self.assertRaises(ctrl.Paused):
            self.run_qc()
        status = ctrl.progress(self.root, self.key)
        self.assertEqual((status["state"],status["completed"],status["total"]),("paused",3,6))
        self.pause.unlink()
        self.be.ask.side_effect = None
        self.run_qc()
        self.assertEqual(self.be.ask.call_count,6)
        self.assertEqual(ctrl.progress(self.root,self.key)["cached"],3)

    def test_parallel_pause_only_drains_two_requests(self):
        gate = threading.Barrier(2,action=self.pause.touch,timeout=5)
        self.be.ask.side_effect = lambda prompt: (gate.wait(),"无")[1]
        with self.assertRaises(ctrl.Paused):
            self.run_qc(2)
        self.assertEqual(self.be.ask.call_count,2)
        self.assertEqual(ctrl.progress(self.root,self.key)["completed"],2)

    def test_legacy_cache_and_changed_input(self):
        old = q.PROMPT+"[1]\n"+PROSE+"0"
        key = cache_api._digest(["qc-reply-v1",self.cache.name,self.be.cache_identity,old])
        model = "glm/offline"
        cache_api.atomic_json(self.cache/(key+".json"),dict(key=key,reply="无",model=model,
                              sha256=cache_api._digest([key,model,"无"])))
        self.run_qc()
        self.assertEqual(self.be.ask.call_count,5)
        self.body=self.body.replace(PROSE+"0",PROSE+"7")
        self.run_qc()
        self.assertEqual(self.be.ask.call_count,6)
        self.assertEqual(ctrl.progress(self.root,self.key)["cached"],5)

    def test_length_then_partial_split_resume(self):
        self.body=PROSE+"\n\n"+PROSE+"X"
        self.be.ask.side_effect=[model_api.ModelAPIError("incomplete_completion",finish_reason="length"),
                                 "无",model_api.ModelAPIError("rate_limit")]
        def process():
            with patch.object(q,"QC_PARALLEL",1),patch.object(q,"CHUNK_CHARS",5000), \
                    ctrl.tracking(self.key, "test_EN.md", self.body, self.body, ""):
                q.qc_body(self.body,self.be,"",self.cache)
        with self.assertRaises(model_api.ModelAPIError):
            process()
        self.assertEqual(ctrl.progress(self.root,self.key)["failed"],1)
        self.be.ask.side_effect=None
        process()
        self.assertEqual(self.be.ask.call_count,4)
        self.assertEqual(ctrl.progress(self.root,self.key)["requests"],1)

    def test_pause_before_provider_retries_or_new_slot(self):
        transport=Mock()
        transport.request.return_value=model_api.TransportResult(429,{})
        with ctrl.tracking(self.key, "test",self.body,self.body,None) as session:
            session.plan([[PROSE]],[[1]])
            event=lambda kind:session.event(0,kind)
            with patch.object(model_api,"_get_key",return_value="synthetic-api-value"):
                with self.assertRaises(ctrl.Paused):
                    model_api._request("glm","POST",{},key_store={},transport=transport,
                        slot_root=self.root/"slots",timeout=10,sleep=lambda delay:self.pause.touch(),qc_event=event)
        self.assertEqual(transport.request.call_count,1)
        self.assertEqual(session.data["requests"],1)

    def test_empty_content_retry_and_fail_closed(self):
        self.be.ask.side_effect=model_api.ModelAPIError("empty_content")
        with self.assertRaises(model_api.ModelAPIError):
            self.run_qc()
        detail=ctrl.progress(self.root,self.key)
        self.assertEqual((detail["completed"],detail["requests"],detail["start_line"]),(0,2,2))
        self.assertIn("empty_content",ctrl.failure(detail))

    def test_only_second_duplicate_changes_and_spacing_survives(self):
        self.body="  "+PROSE+"\n\n\n  "+PROSE+"  \n"
        self.be.ask.return_value='[2]\n@@ [["prole","profile"]]'
        with ctrl.tracking(self.key,"source",self.body,self.body,""),patch.object(q,"CHUNK_CHARS",5000):
            out, ok, notes=q.qc_body(self.body,self.be,"",self.cache)
        self.assertEqual(out,"  "+PROSE+"\n\n\n  "+CORRECTED+"  \n")
        self.assertEqual((len(ok),len(notes)),(1,0))
        self.assertEqual(ctrl.progress(self.root,self.key,details=True)["changes"][0]["line"],4)

    def test_nonunique_or_overlapping_patch_is_not_cached(self):
        for patches in ([["e","E"]],[["prole","profile"],["prole is","test"]]):
            self.be.ask.return_value="[1]\n@@ "+json.dumps(patches)
            with self.assertRaises(q.QCProtocolError):
                self.run_qc()
        self.assertEqual(list(self.cache.glob("*.json")),[])

    def test_mixed_patch_keeps_only_independent_safe_text_change(self):
        self.body=PROSE+" $N^2$ at 17 m"
        self.be.ask.return_value='[1]\n@@ [["prole","profile"], ["17","47"],["N^2","N^3"]]'
        out, ok, notes = self.run_qc()
        self.assertEqual(out,CORRECTED+" $N^2$ at 17 m")
        detail=ctrl.progress(self.root,self.key,details=True)
        self.assertEqual([x["decision"] for x in detail["changes"]],["rejected","candidate"])

    def test_guard_and_scoped_ligature(self):
        old=PROSE+" $N^2$ at 17 m"
        self.assertFalse(q.evaluate([old],{1:old.replace("17","47")})[0])
        self.assertFalse(q.evaluate([old],{1:old.replace("$N^2$","$K^2$")})[0])
        bad=PROSE+" an observed minimum fre"+"fi"*34+" quency of motion"
        proof=PROSE+" an observed minimum frequency of motion"
        self.assertFalse(q.evaluate([bad],{1:proof})[0])
        self.assertEqual(q.evaluate([bad],{1:proof.replace("motion","energy")},pdf=q.norm(proof))[0][1],proof)

    def test_single_pause_lives_only_for_matching_operation(self):
        with ctrl.single(self.root,{"key":self.key,"citekey":"Study"},"recover_paper"):
            with self.assertRaises(RuntimeError):
                ctrl.pause_single("wrong-job",False)
            ctrl.pause_single(self.root.name,True)
            self.assertTrue(ctrl.single_status()["pause_requested"])
            self.assertEqual(json.loads(self.pause.read_text())["intent"],"stop_keep_progress")
        self.assertIsNone(ctrl.single_status())
