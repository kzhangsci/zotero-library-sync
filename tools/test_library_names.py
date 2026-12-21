"""Offline end-to-end naming tests using the same mock API as intake."""
import json
from pathlib import Path
import tempfile
import unittest

import library_intake as intake
import test_library_intake as fixtures
from library_names import full_name_key, renamed_paper


class Names(unittest.TestCase):
    def test_creators(self):
        for last, given, prefix, target in [
            ("Zhang", "Kun", "Zhang", "Zhangkun"),
            ("Zhang", "Zhi-Wei", "Zhang", "Zhangzhiwei"),
            ("Song", "Hai Bin", "Song", "Songhaibin"),
            ("Zhang", "Kun", "Zhangkun", "Zhangkun"),
            ("Zhang", "K.", "Zhang", "Zhang"),
            ("Song", "Hajoon", "Song", "Song"),
            ("Smith", "John", "Smith", "Smith"),
            ("Rau", "Ruey-Juin", "Rau", "Raurueyjuin"),
            ("Shaw", "Ping-Tung", "Shaw", "Shawpingtung"),
            ("Shaw", "Alan", "Shaw", "Shaw"),
            ("Lenn", "Yueng-Djern", "Lenn", "Lennyuengdjern"),
            ("Tian", "Zhuangcai (田壮才)", "Tian", "Tianzhuangcai"),
            ("", "Zhang Kun", "Zhang", "Zhangkun"),
            ("", "Haibin Song", "Song", "Songhaibin"),
            ("", "Ocean Institute", "Ocean", "Ocean"),
            ("Zhang", "Kun", "Custom", "Custom")]:
            c = dict(lastName=last, firstName=given) if last else dict(name=given)
            parent = {"data": {"creators": [dict(c, creatorType="author")]}}
            suffix = "2022JGRO-InvestigatingEddiesa"
            with self.subTest(name=given):
                self.assertEqual(full_name_key(parent, prefix+suffix), target+suffix)

    def test_native_name(self):
        for author in [dict(name="张志伟"), dict(lastName="张",firstName="志伟")]:
            item = {"data":{"creators":[dict(author,creatorType="author")]}}
            self.assertEqual(full_name_key(item, "Zhang2026NREE-Ocean"), "Zhangzhiwei2026NREE-Ocean")
            self.assertEqual(full_name_key(item, "Zhangzhiwei2026NREE-Ocean"), "Zhangzhiwei2026NREE-Ocean")

    def test_same_batch(self):
        from library_names import check_planned_names
        target = "Zhangkun2026JPO-Sea"
        rows = [dict(key="ONE", metadata={"changes":{"citationKey":target}}),
                dict(key="TWO", citekey=target.lower()),
                dict(key="OK", citekey="Zhang2026JPO-Wave"),
                dict(key="SKIP", citekey=target, blocked=["other"])]
        check_planned_names(rows)
        self.assertEqual([p.get("blocker_code") for p in rows], ["name_collision", "name_collision", None, None])
        self.assertEqual(rows[-1]["blocked"], ["other"])

    def test_receipt_no_false_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paper = dict(key="ABC12345", citekey="Li2022JPO-Ocean", primary_key="ABC34567",
                         primary_pdf=str(root/"ABC34567"/"Li2022JPO-Ocean.pdf"), source_sha256="1"*64)
            ck, new = paper["citekey"], "Liming2022JPO-Ocean"
            rec = {paper["key"]: dict(old=ck, new=new, attachments={"ABC34567": [ck+".pdf",new+".pdf","1"*64]},
                                   files={ck+"_EN.md":[new+"_EN.md", "2"*64, "3"*64]})}
            (root/"citekey_renames.json").write_text(json.dumps(rec))
            paper["qa"] = {"ok":False,"metrics":{"input_sha256":{ck+"_EN.md":"2"*64}}}
            p = renamed_paper(root, paper)
            self.assertEqual(Path(p["primary_pdf"]).name, new+".pdf")
            self.assertEqual(p["qa"]["metrics"]["input_sha256"], {new+"_EN.md":"3"*64})
            self.assertFalse(p["qa"]["ok"])
            self.assertEqual(renamed_paper(root,p),p)
            self.assertEqual(paper["citekey"],ck)
            paper["qa"]["metrics"]["input_sha256"][ck+"_EN.md"]="4"*64
            self.assertNotIn(new+"_EN.md",renamed_paper(root,paper)["qa"]["metrics"]["input_sha256"])
            paper["source_sha256"]="5"*64
            self.assertIs(renamed_paper(root,paper),paper)

    def mock_intake(self):
        case = fixtures.IntakeTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        d = case.client.items[fixtures.PARENT]["data"]
        d["creators"] = [{"creatorType":"author", "lastName":"Zhang", "firstName":"Kun"}]
        d["citationKey"]="Zhang2026JPO-OceanMixing"
        case.client.attachment(filename=d["citationKey"]+".pdf")
        return case, d

    def test_preview_and_apply(self):
        case, d = self.mock_intake()
        plan = case.plan()
        self.assertFalse(case.client.writes)
        self.assertEqual(plan["metadata"]["changes"], {"citationKey":"Zhangkun2026JPO-OceanMixing"})
        result = case.run_plan()
        self.assertEqual(result["citekey"],"Zhangkun2026JPO-OceanMixing")
        self.assertEqual(case.client.items[fixtures.PRIMARY]["data"]["filename"],result["citekey"]+".pdf")
        self.assertEqual(case.plan()["metadata"]["changes"],{})
        self.assertEqual(d["creators"][0]["lastName"], "Zhang")

    def test_after_bbt(self):
        case, d = self.mock_intake()
        case.metadata_change()
        case.client.generated_key = "Zhang2026JGRO-OceanMixing"
        self.assertEqual(case.run_plan()["citekey"], "Zhangkun2026JGRO-OceanMixing")

    def test_existing_target_blocked(self):
        case, d = self.mock_intake()
        (intake.LIB / "papers" / "Zhangkun2026JPO-OceanMixing").mkdir(parents=True)
        self.assertTrue(case.plan()["blocked"])
        self.assertFalse(case.client.writes)

    def test_pins(self):
        case, d = self.mock_intake()
        d["extra"]="Citation Key: "+d["citationKey"]
        self.assertEqual(case.plan()["metadata"]["changes"], {})
