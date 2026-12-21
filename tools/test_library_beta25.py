"""Offline PDF, confirmation, status and bounded recovery regression tests."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import fitz
import library_pdf as pdf
import library_control
import library_qc
import model_api
import qc_glm
import sync
from test_model_api import FakeTransport, profile, FAKE_KEYS

LINE = "Warm ocean currents across the continental slope and adjacent shelf."
ANSWER = json.dumps({"markdown": LINE, "uncertain":False})

class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.file = self.cache / "article.pdf"
        with fitz.open() as doc:
            first = doc.new_page()
            first.insert_text((32,152), LINE)
            first.add_text_annot((99,202), "Private markup")
            scan = doc.new_page()
            pix = doc[0].get_pixmap(annots=False)
            scan.insert_image(scan.rect, pixmap=pix)
            doc.save(self.file)
        self.be = Mock(cache_identity={"provider":"glm","model":"mock"})
        self.be.read_page.return_value = ANSWER

    def parse(self, mode="local", **kw):
        return pdf.parse(self.file,mode=mode,backend=self.be,cache=self.cache,log=lambda *_:None,**kw)

    def test_local_fail_closed_and_hybrid(self):
        before = self.file.read_bytes()
        with self.assertRaisesRegex(pdf.PageError, "第 2 页"):
            self.parse()
        self.be.read_page.assert_not_called()
        text, pages = self.parse("hybrid")
        self.assertEqual([p["source"] for p in pages],["text","vision"])
        self.assertNotIn("Private",text)
        self.assertEqual(self.file.read_bytes(),before)
        self.assertEqual(self.be.read_page.call_count,1)
        self.assertTrue(self.be.read_page.call_args.args[1].startswith(b"\x89PNG"))
        self.assertEqual(self.parse("hybrid")[1][-1]["source"],"vision-cache")
        self.be.cache_identity["model"]="changed"
        self.parse("vision")
        self.assertEqual(self.be.read_page.call_count,3)

    def test_pause_reuses_accepted_page(self):
        with self.assertRaises(pdf.PausePDF):
            self.parse("vision",pause=Mock(side_effect=[False,False,False,True]))
        self.assertEqual(self.parse("vision")[1][0]["source"],"vision-cache")
        self.assertEqual(self.be.read_page.call_count,2)

    def test_bad_response_never_reused(self):
        for bad in ["", "{}", "not JSON", '{"markdown":"text","uncertain":true}']:
            self.be.read_page.return_value=bad
            with self.assertRaisesRegex(pdf.PageError,"第 2 页"):
                self.parse("hybrid")
        self.assertEqual(self.be.read_page.call_count,4)

    def test_formula_coverage_and_embeds(self):
        for text,ref in [(LINE+"$$x$", ""), (LINE+"![[a.pdf]]",""),
                         (LINE+"<img src='x'>",""),(LINE,"missing "*38),
                         (LINE,"117 118 119 120 121")]:
            with self.assertRaises(pdf.PageError):
                pdf._validated(dict(markdown=text,uncertain=False),ref)

    def test_numeric_encoding_is_flagged_not_rewritten(self):
        for suspect in ["slopes are ;21", "slopes of 23", "21.8 6 0.6", "difference ;908"]:
            self.assertTrue(pdf._numeric_risk(suspect))
            with self.assertRaises(pdf.PageError):
                pdf._validated({"uncertain":False,"markdown":LINE+" "+suspect}, "")
        self.assertFalse(pdf._numeric_risk("DOI 10.1234/2.CO;2. Slopes of −3."))
        self.assertFalse(pdf._numeric_risk("Slopes of 2.5 and 3.5."))

    def test_read_order(self):
        def block(x,y):
            return x,y,x+210,y+41,[]
        seq = [block(20,30),block(20,90),block(320,30),block(320,90)]
        self.assertEqual(pdf._ordered(seq[::-1],580),seq)

    def test_png_only_for_qc(self):
        net=FakeTransport()
        for role in ("zh","qc"):
            be=model_api.APIBackend(profile(),role,transport=net,key_store=FAKE_KEYS,slot_root=self.cache)
            if role=="zh":
                with self.assertRaises(model_api.ConfigError):
                    be.read_page("transcribe",b"\x89PNG\r\n\x1a\n")
            else:
                be.read_page("transcribe",b"\x89PNG\r\n\x1a\n")
        self.assertEqual(len(net.calls),1)
        message=net.calls[0][2]["json"]["messages"][0]["content"]
        self.assertTrue(message[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("image_url",json.dumps(be.usage_history))

    def test_preserves_concurrent_manual_edits(self):
        target=self.cache/"draft.md"
        sync.write_new_fulltext(target,"user edit")
        with self.assertRaises(FileExistsError):
            sync.write_new_fulltext(target,"new content")
        self.assertEqual(target.read_text(encoding="utf8"),"user edit")
        self.assertEqual(list(self.cache.glob("*.tmp")),[])

    def test_missing_english_still_offers_reparse(self):
        import library_remedy as rm
        paper={"primary_pdf":str(self.file),"primary_key":"ABCDEF12"}
        options=rm._worker_remedies(paper,[],{"files":["Note"]})
        self.assertTrue(next(x for x in options if x["id"]=="reparse_source")["available"])
        self.assertFalse(next(x for x in options if x["id"]=="recover_paper")["available"])

    def test_pdf_diagnostic(self):
        err = library_control.paper_failure_reasons(dict(qc_log=["!! PDF failed sample: 第 4 页（复杂公式）"],
            exit_code=0,qa={"ok":False,"errors":[{"code":"fulltext_count"}]}))
        self.assertIn("第 4 页",err[0])

class RecoveryTests(unittest.TestCase):
    def test_malformed_patch_retries_only_this_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            be=Mock(cache_identity={"provider":"glm","model":"fake"},last_response_model="glm/test")
            be.ask.side_effect=['[1]\n@@[["the","bad"]]','无']
            session=Mock()
            session.additional.return_value=True
            cache=Path(tmp)
            group=["the slope and the channel"]
            self.assertEqual(library_qc.recover(group,be,cache,session,0),{})
            self.assertEqual(be.ask.call_count,2)
            self.assertTrue(be.ask.call_args.args[0].startswith(qc_glm.PROMPT))
            self.assertEqual(library_qc.recover(group,be,cache,session,0),{})
            self.assertEqual(be.ask.call_count,2)

    def test_translation_split_keeps_units_and_order(self):
        for code in ("empty_content","unauthorized","bad-paragraphs","incomplete_completion"):
            be=Mock()
            def batch(paras, *args, **kw):
                if len(paras)>1:
                    if code=="bad-paragraphs":
                        raise RuntimeError("translation missing paragraphs or unparseable envelopes")
                    raise model_api.ModelAPIError(code,finish_reason="length")
                return ["译文一" if paras[0]==LINE else "译文二"]
            with patch("glm_concurrency.translate_cached", side_effect=batch) as fn:
                args=(LINE+"\n\n"+LINE+" Again.",{},"Paper","AAAAAAAA",be,[])
                if code=="unauthorized":
                    with self.assertRaises(model_api.ModelAPIError):
                        sync.build_zh(*args,chunk_cache=False)
                    self.assertEqual(fn.call_count,1)
                    continue
                out=sync.build_zh(*args,chunk_cache=False)
                self.assertLess(out.index("译文一"),out.index("译文二"))
                self.assertEqual(fn.call_count,3)
