"""Offline adapter regression tests: py -3 tools/test_library_intake.py.

Only temporary synthetic PDFs and a mock API are used. No Zotero/Library,
network, LLM, database, worker or Git operation is invoked.
"""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz

import library_intake as intake

CK = "Smith2026JPO-OceanMixing"
NEW_CK = "Smith2026JGRO-OceanMixing"
PARENT = "PARENT01"
PRIMARY = "PDF00001"
ANNOTATED = "PDF00002"


def pdf(path, annotated=False, flattened=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((60, 100), "Ocean mixing and water mass structures have important observable changes.")
        if annotated:
            mark = page.add_highlight_annot(page.search_for("Ocean mixing"))
            mark.set_info(content="preserve this reader comment", title="Fixture reader")
            mark.update()
        if flattened:
            page.draw_rect(fitz.Rect(60, 87, 285, 104), color=None, fill=(1, 1, 0), fill_opacity=.3)
        doc.save(path)


class MockClient:
    supports_annotation_reparent = True

    def __init__(self, root):
        self.root = root
        self.items = {}
        self.reads = []
        self.writes = []
        self.generated_key = NEW_CK
        self.return_kind = "item"
        self.patch_fail = None
        self.import_fail = None
        self.before_import = None
        self.partial_children = None
        self.after_clear = None
        self.tokens = []
        self.raw_annotation_children_empty = False
        self.child_snapshots = []
        self.add(PARENT, itemType="journalArticle", citationKey=CK, title="Ocean mixing",
                 creators=[{"creatorType": "author", "lastName": "Smith"}],
                 publicationTitle="Journal of Physical Oceanography", journalAbbreviation="JPO",
                 date="2026", language="en", tags=[], extra="")

    def add(self, key, **data):
        self.items[key] = {"key": key, "version": 1, "data": {"key": key, "version": 1, **data}, "meta": {}}
        return self.items[key]

    def attachment(self, key=PRIMARY, filename=None, annotated=False, flattened=False, title="PDF"):
        filename = filename or CK + ".pdf"
        self.add(key, itemType="attachment", parentItem=PARENT, filename=filename,
                 title=title, linkMode="imported_file", contentType="application/pdf")
        pdf(self.root / "storage" / key / filename, annotated, flattened)

    def reader(self, parent=PRIMARY, key="ANNOT001"):
        self.add(key, itemType="annotation", parentItem=parent, annotationType="highlight",
                 annotationText="Exact reader content", annotationComment="My own comment",
                 annotationPosition='{"pageIndex":0,"rects":[[60,90,100,100]]}',
                 annotationColor="#ffd400", tags=[{"tag": "reading"}])

    def _full(self, key):
        result = copy.deepcopy(self.items[key])
        result["meta"]["numChildren"] = (0 if result['data'].get('itemType') in {'attachment', 'annotation', 'note'}
                                         else len([x for x in self.items.values() if x["data"].get("parentItem") == key]))
        return result

    def parent_children(self, key, *, include_trashed=False):
        self.child_snapshots.append(key)
        parent = self.get('items/' + key)
        # Model the corrected client's complete enumeration, independent of
        # the raw attachment endpoint and its misleading numChildren=0.
        if parent['data']['itemType'] == 'attachment':
            rows = [self._full(k) for k, x in self.items.items() if x['data'].get('parentItem') == key]
        else:
            rows = self.get('items/' + key + '/children')
        if self.partial_children == key:
            raise RuntimeError('incomplete children in client snapshot')
        return {'parent': parent, 'children': rows,
                'library_version': max(x['version'] for x in self.items.values())}

    def get(self, path):
        self.reads.append(path)
        parts = path.split("/")
        if len(parts) not in {2, 3} or parts[0] != "items":
            raise AssertionError(f"non-targeted endpoint: {path}")
        key = parts[1]
        if len(parts) == 2 and key == PARENT and self.before_import and self.writes and self.writes[-1][0] == "rename":
            callback, self.before_import = self.before_import, None
            callback()
        if len(parts) == 3:
            assert parts[2] == "children"
            if self.raw_annotation_children_empty and self.items[key]['data']['itemType'] == 'attachment':
                return []
            rows = [self._full(k) for k, x in self.items.items() if x["data"].get("parentItem") == key]
            return rows[:-1] if self.partial_children == key else rows
        return self._full(key)

    def bump(self, key):
        self.items[key]["version"] += 1
        self.items[key]["data"]["version"] = self.items[key]["version"]

    def _response(self, key):
        return self._full(key) if self.return_kind == "item" else key if self.return_kind == "key" else None

    def patch_item(self, key, changes, version):
        self.writes.append(("patch", key, copy.deepcopy(changes), version))
        if self.patch_fail:
            raise self.patch_fail
        if self.items[key]["version"] != version:
            raise RuntimeError("412 version conflict")
        self.items[key]["data"].update(copy.deepcopy(changes))
        self.bump(key)
        if changes.get("citationKey") == "":
            self.items[key]["data"]["citationKey"] = self.generated_key
            if self.after_clear:
                self.after_clear()
        return self._response(key)

    def rename_attachment(self, key, filename):
        self.writes.append(("rename", key, filename))
        before = self.items[key]["data"]["filename"]
        directory = self.root / "storage" / key
        (directory / before).rename(directory / filename)
        self.items[key]["data"]["filename"] = filename
        self.bump(key)
        return self._response(key)

    def import_attachment(self, parent, source, filename, title, idempotency_key):
        self.writes.append(("import", parent, filename))
        self.tokens.append(idempotency_key)
        if self.import_fail:
            raise self.import_fail
        key = f"NEW{len(self.tokens):05d}"
        self.add(key, itemType="attachment", parentItem=parent, filename=filename,
                 title=title, contentType="application/pdf", linkMode="imported_file")
        target = self.root / "storage" / key / filename
        target.parent.mkdir(parents=True)
        shutil.copyfile(source, target)
        return self._response(key)


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="library-intake-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = MockClient(self.root)
        for target, value in (("zotero_data_dir", lambda: self.root), ("LIB", self.root / "unwritten-library"),
                              ("REPORTS", self.root / "reports"), ("BBT_WAIT_SECONDS", 0.01),
                              ("BBT_POLL_SECONDS", 0.001),
                              ("acronym_table", lambda: {"journal of physical oceanography": "JPO", "new journal": "JGRO"})):
            p = patch.object(intake, target, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.assert_no_library)

    def assert_no_library(self):
        self.assertFalse((self.root / "unwritten-library").exists())

    def plan(self, **kwargs):
        return intake.plan_item(self.client, PARENT, **kwargs)

    def run_plan(self, **kwargs):
        plan = self.plan(**kwargs)
        self.assertEqual(plan["blocked"], [], plan)
        result = intake.apply_item(self.client, plan, **kwargs)
        self.assertEqual(result["status"], "applied", result)
        return result

    def metadata_change(self):
        self.client.items[PARENT]["data"]["publicationTitle"] = "New journal"

    def test_gmd_exact_mapping_and_unknown_journal_still_blocks(self):
        # Verify the shipped base table and any local test tables against the official
        # title Geoscientific Model Development -> GMD; unknown journals keep
        # blocking with the title spelled out instead of being silently skipped.
        import csv
        import intake_new
        repo = Path(intake_new.__file__).resolve().parents[1]
        tables = ["release/journal_acronyms.base.csv"]
        tables.extend(n for n in ("reports/journal_acronyms.csv", "release/journal_acronyms.example.csv")
                      if (repo / n).is_file())
        for name in tables:
            with (repo / name).open(encoding="utf-8-sig", newline="") as stream:
                rows = {intake.norm(row["title"]): row["proposed"].strip()
                        for row in csv.DictReader(stream)}
            self.assertEqual(rows.get("geoscientific model development"), "GMD", name)
        reports = self.root / "reports"
        reports.mkdir()
        with (reports / "journal_acronyms.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            stream.write("title,n_items,item_type,existing_abbrevs,proposed,source,sample_citekey\r\n")
            stream.write("Geoscientific Model Development,1,journal,,GMD,curated,"
                         "Smith2023GMD-SyntheticTest\r\n")
        with (patch.object(intake_new, "REPORTS", reports),
              patch.object(intake, "acronym_table", intake_new.acronym_table)):
            parent = self.client.items[PARENT]
            parent["data"].update(publicationTitle="Geoscientific Model Development",
                                  journalAbbreviation="GMD", date="2023",
                                  citationKey="Smith2023GMD-SyntheticTest")
            metadata = intake._metadata(self.client._full(PARENT))
            self.assertEqual(metadata["acronym"], "GMD")
            self.assertEqual(metadata["changes"], {})
            self.assertFalse(metadata["refresh"])
            parent["data"]["publicationTitle"] = "Unmapped Synthetic Journal"
            with self.assertRaises(intake.IntakeBlocked) as caught:
                intake._metadata(self.client._full(PARENT))
            self.assertIn("Unmapped Synthetic Journal", str(caught.exception))

    def test_plan_pure_serializable_targeted(self):
        self.client.attachment(filename="publisher.pdf")
        self.client.reader()
        files = sorted(str(p) for p in self.root.rglob("*"))
        plan = self.plan()
        self.assertEqual(plan["blocked"], [])
        self.assertEqual(files, sorted(str(p) for p in self.root.rglob("*")))
        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.client.child_snapshots, [PARENT, PRIMARY])
        self.assertNotIn(f'items/{PRIMARY}/children', self.client.reads)
        self.assertTrue(all(p in {f'items/{PARENT}', f'items/{PARENT}/children', f'items/{PRIMARY}'}
                            for p in self.client.reads))
        self.assertEqual({a["action"] for a in plan["actions"]}, {"rename", "copy_as_annotated", "move_annotations", "set_attachment_title"})
        json.dumps(plan)

    def test_canonical_primary_updates_visible_title_and_rerun_is_idle(self):
        self.client.attachment(title="Full Text PDF")
        original = intake.sha256(self.root / "storage" / PRIMARY / (CK + ".pdf"))
        result = self.run_plan()
        self.assertEqual(self.client.items[PRIMARY]["data"]["title"], CK)
        self.assertEqual(intake.sha256(Path(result["primary_pdf"])), original)
        writes = len(self.client.writes)
        self.run_plan()
        self.assertEqual(len(self.client.writes), writes)

    def test_primary_and_supporting_information_files_are_renamed(self):
        self.client.attachment(filename="publisher.pdf", title="Full Text PDF")
        self.client.attachment("SUPP0001", "download.pdf", title="Supporting Information")
        self.client.attachment("SUPP0002", "SupplementaryInformation.pdf", title="SupplementaryInformation")
        self.client.attachment("SUPP0003", "Supporting_Information.zip", title="Supporting Information")
        original = {key: intake.sha256(self.root / "storage" / key / x["data"]["filename"])
                    for key, x in self.client.items.items() if x["data"].get("filename")}
        self.run_plan()
        for key, suffix in ((PRIMARY, ".pdf"), ("SUPP0001", "_supplement.pdf"),
                            ("SUPP0002", "_supplement2.pdf"), ("SUPP0003", "_supplement.zip")):
            data = self.client.items[key]["data"]
            self.assertEqual(data["filename"], CK + suffix)
            self.assertEqual(data["title"], Path(CK + suffix).stem)
            self.assertEqual(intake.sha256(self.root / "storage" / key / data["filename"]), original[key])
        self.assertFalse(self.plan()["actions"])

    def test_existing_numbered_supplement_reserves_its_name(self):
        self.client.attachment()
        self.client.attachment("SUPP0001", CK + "_supplement2.pdf")
        self.client.attachment("SUPP0002", "supporting information.pdf")
        self.client.attachment("SUPP0003", "supplemental material.pdf")
        self.run_plan()
        self.assertEqual(self.client.items["SUPP0001"]["data"]["filename"], CK + "_supplement2.pdf")
        self.assertEqual(self.client.items["SUPP0002"]["data"]["filename"], CK + "_supplement.pdf")
        self.assertEqual(self.client.items["SUPP0003"]["data"]["filename"], CK + "_supplement3.pdf")

    def test_legacy_annoted_name_is_normalized(self):
        self.client.attachment()
        self.client.attachment(ANNOTATED, CK + "_annoted.pdf")
        self.run_plan()
        self.assertEqual(self.client.items[ANNOTATED]["data"]["filename"], CK + "_annotated.pdf")
        self.assertEqual(self.client.items[ANNOTATED]["data"]["title"], CK + "_annotated")

    def test_rename_copy_idempotent_and_full_item_response(self):
        self.client.attachment(filename="publisher.pdf")
        result = self.run_plan()
        self.assertEqual(result["primary_key"], PRIMARY)
        self.assertEqual(result["source_sha256"], intake.sha256(Path(result["primary_pdf"])))
        self.assertTrue(result["require_translation"])
        self.assertEqual(len(self.client.tokens), 1)
        self.run_plan()
        self.assertEqual(len(self.client.tokens), 1)
        self.assertFalse(self.plan()["actions"])

    def test_write_response_may_be_key_or_acknowledgement(self):
        for response in ("key", "none"):
            with self.subTest(response=response):
                self.client = MockClient(self.root / response)
                intake.zotero_data_dir = lambda: self.client.root
                self.client.attachment(filename="publisher.pdf")
                self.client.return_kind = response
                self.metadata_change()
                self.assertEqual(self.run_plan()["citekey"], NEW_CK)

    def test_existing_one_annotated_is_preserved(self):
        self.client.attachment()
        self.client.attachment(ANNOTATED, CK + "_annotated.pdf", annotated=True)
        self.run_plan()
        self.assertTrue(all(w[0] == "patch" and set(w[2]) == {"title"} for w in self.client.writes))
        self.assertEqual(self.client.items[PRIMARY]["data"]["title"], CK)
        self.assertEqual(self.client.items[ANNOTATED]["data"]["title"], CK + "_annotated")

    def test_duplicate_annotated_is_blocked_without_delete(self):
        self.client.attachment()
        self.client.attachment(ANNOTATED, CK + "_annotated.pdf")
        self.client.attachment("PDF00003", CK + "_annotated2.pdf")
        self.assertIn("duplicate", " ".join(self.plan()["blocked"]))
        self.assertEqual(self.client.writes, [])

    def test_duplicate_primary_explicit_is_blocked(self):
        self.client.attachment()
        self.client.attachment(ANNOTATED, "second.pdf")
        with patch.dict(intake.EXPLICIT_RENAMES, {PARENT: {ANNOTATED: ("primary", "{ck}.pdf")}}):
            self.assertIn("duplicate", " ".join(self.plan()["blocked"]))

    def test_single_secondary_pdf_never_becomes_primary(self):
        for filename in ("supplement.pdf", "arxiv-preprint.pdf", "draft-manuscript.pdf", "translated.pdf"):
            with self.subTest(filename=filename):
                self.client = MockClient(self.root)
                self.client.attachment(filename=filename)
                self.assertIn("missing primary", " ".join(self.plan()["blocked"]))

    def test_secondary_title_prevents_singleton_promotion(self):
        self.client.attachment(filename="download.pdf", title="Supplementary material")
        self.assertIn("missing primary", " ".join(self.plan()["blocked"]))

    def test_multiple_unknown_pdfs_block(self):
        self.client.attachment(filename="one.pdf")
        self.client.attachment(ANNOTATED, "two.pdf")
        self.assertIn("ambiguous", " ".join(self.plan()["blocked"]))

    def test_missing_pdf_file_and_no_pdf_block(self):
        self.assertIn("no PDF", " ".join(self.plan()["blocked"]))
        self.client.add(PRIMARY, itemType="attachment", parentItem=PARENT, filename="missing.pdf", linkMode="imported_file")
        self.assertIn("missing attachment", " ".join(self.plan()["blocked"]))

    def test_children_and_annotation_count_mismatch_block(self):
        self.client.attachment()
        self.client.reader()
        for key in (PARENT, PRIMARY):
            self.client.partial_children = key
            self.assertIn("incomplete children", " ".join(self.plan()["blocked"]))

    def test_changed_versions_hashes_and_annotation_content_block_apply(self):
        for change in ("parent", "attachment", "hash", "annotation"):
            with self.subTest(change=change):
                self.client = MockClient(self.root)
                self.client.attachment()
                self.client.reader()
                plan = self.plan()
                if change == "parent":
                    self.client.bump(PARENT)
                elif change == "attachment":
                    self.client.bump(PRIMARY)
                elif change == "hash":
                    with (self.root / "storage" / PRIMARY / (CK + ".pdf")).open("ab") as f:
                        f.write(b"\n% changed source")
                else:
                    self.client.items["ANNOT001"]["data"]["annotationComment"] = "edited without sync version"
                result = intake.apply_item(self.client, plan)
                self.assertEqual(result["status"], "blocked", result)
                self.assertEqual(self.client.writes, [])

    def test_metadata_clears_key_and_rebuilds_all_roles_from_old_key(self):
        self.client.attachment()
        self.client.attachment(ANNOTATED, CK + "_annotated.pdf", annotated=True)
        self.client.attachment("PDF00003", CK + "_supplement.pdf")
        self.metadata_change()
        result = self.run_plan()
        self.assertEqual(result["citekey"], NEW_CK)
        self.assertEqual(self.client.writes[0][2], {"journalAbbreviation": "JGRO", "citationKey": ""})
        self.assertEqual(len(self.client.tokens), 0)
        for key, suffix in ((PRIMARY, ".pdf"), (ANNOTATED, "_annotated.pdf"), ("PDF00003", "_supplement.pdf")):
            self.assertEqual(self.client.items[key]["data"]["filename"], NEW_CK + suffix)
        events = [json.loads(x) for x in Path(result["journal"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[1]["event"], "metadata_intent")
        self.assertEqual(events[1]["previous"]["citationKey"], CK)

    def test_empty_citation_key_uses_bbt_not_local_generation(self):
        self.client.items[PARENT]["data"]["citationKey"] = ""
        self.client.generated_key = CK
        self.client.attachment(filename="publisher.pdf")
        plan = self.plan()
        self.assertEqual(plan["citekey"], "")
        self.assertEqual(plan["actions"], [])
        self.assertEqual(self.run_plan()["citekey"], CK)

    def test_unsafe_unabbreviated_key_defers_names_until_bbt_refresh(self):
        old = "Smith2026JournalofGeophysicalResearch:Oceans-OceanMixing"
        self.client.items[PARENT]["data"]["citationKey"] = old
        self.metadata_change()
        self.client.attachment(filename="publisher.pdf")
        before = intake.sha256(self.root / "storage" / PRIMARY / "publisher.pdf")
        plan = self.plan()
        self.assertEqual(plan["blocked"], [])
        self.assertTrue(plan["actions_deferred"])
        self.assertEqual(plan["actions"], [])
        self.assertEqual(plan["citekey"], old)
        self.assertEqual(plan["hashes"][PRIMARY], before)
        self.assertEqual(self.client.writes, [])
        result = intake.apply_item(self.client, plan)
        self.assertEqual(result["status"], "applied", result)
        self.assertEqual(result["citekey"], NEW_CK)
        self.assertEqual(self.client.items[PRIMARY]["data"]["filename"], NEW_CK + ".pdf")
        self.assertEqual(len(self.client.tokens), 1)
        self.assertEqual(intake.sha256(Path(result["primary_pdf"])), before)

    def test_refresh_does_not_permit_unsafe_attachment_filename(self):
        self.client.attachment(filename="publisher.pdf")
        self.client.items[PARENT]["data"]["citationKey"] = "Bad:OldKey"
        self.client.items[PRIMARY]["data"]["filename"] = "../outside.pdf"
        self.assertIn("unsafe", " ".join(self.plan()["blocked"]))
        self.assertEqual(self.client.writes, [])

    def test_bbt_unsafe_replacement_never_reaches_attachment_writes(self):
        self.client.attachment(filename="publisher.pdf")
        self.client.items[PARENT]["data"]["citationKey"] = "Bad:OldKey"
        self.client.generated_key = "Bad:NewKey"
        result = intake.apply_item(self.client, self.plan())
        self.assertNotEqual(result["status"], "applied")
        self.assertFalse(any(w[0] in {"rename", "import"} for w in self.client.writes))

    def test_bbt_native_primary_rename_is_verified_not_false_conflict(self):
        self.client.attachment()
        self.metadata_change()
        original = intake.sha256(self.root / "storage" / PRIMARY / (CK + ".pdf"))
        def native_rename():
            old = self.root / "storage" / PRIMARY / (CK + ".pdf")
            old.rename(old.with_name(NEW_CK + ".pdf"))
            self.client.items[PRIMARY]["data"]["filename"] = NEW_CK + ".pdf"
            self.client.bump(PRIMARY)
        self.client.after_clear = native_rename
        result = self.run_plan()
        self.assertEqual(intake.sha256(Path(result["primary_pdf"])), original)
        self.assertEqual(len(self.client.tokens), 1)
        events = [json.loads(x) for x in Path(result["journal"]).read_text(encoding="utf-8").splitlines()]
        verified = next(e for e in events if e["event"] == "bbt_auto_rename_verified")
        self.assertEqual(verified["changes"][0]["new_name"], NEW_CK + ".pdf")
        self.assertFalse(any(w[0] == "rename" and w[1] == PRIMARY for w in self.client.writes))

    def test_bbt_guard_accepts_version_only_save_with_identical_fields(self):
        self.client.attachment()
        old = self.plan()
        new = copy.deepcopy(old)
        new["children"][0]["version"] += 1
        new["children"][0]["data"]["version"] += 1
        self.assertEqual(len(intake._assert_bbt_children(old, new)), 1)

    def test_native_pdf_title_reset_or_concurrent_custom_title(self):
        self.client.attachment(title=CK)
        self.metadata_change()

        def reset_title():
            data = self.client.items[PRIMARY]["data"]
            data.update(title="PDF", dateModified="2026-11-29T08:54:18Z")
            self.client.bump(PRIMARY)

        self.client.after_clear = reset_title
        self.assertEqual(self.run_plan()["status"], "applied")
        self.assertEqual(self.client.items[PRIMARY]["data"]["title"], NEW_CK)

    def test_bbt_custom_title_conflict_isolated_only_after_confirmed_restore(self):
        self.client.attachment(title=CK)
        self.metadata_change()
        def edit_title():
            self.client.items[PRIMARY]["data"]["title"] = "My annotated copy"
            self.client.bump(PRIMARY)
        self.client.after_clear = edit_title
        result = intake.apply_item(self.client, self.plan())
        self.assertTrue(result["intake_recheck"])
        self.assertEqual(result["metadata_restore"], "restored")
        self.assertIn("title", result["error"])
        self.assertEqual(self.client.items[PRIMARY]["data"]["title"], "My annotated copy")

    def test_bbt_guard_rejects_every_non_filename_change(self):
        self.client.attachment()
        old = self.plan()
        for field, value in (("title", "User new title"), ("tags", [{"tag": "private"}]),
                             ("parentItem", "OTHER001"), ("md5", "changed"), ("dateModified", "new")):
            with self.subTest(field=field):
                new = copy.deepcopy(old)
                new["citekey"] = NEW_CK
                new["children"][0]["data"]["filename"] = NEW_CK + ".pdf"
                new["children"][0]["data"][field] = value
                with self.assertRaisesRegex(intake.IntakeBlocked, "children changed"):
                    intake._assert_bbt_children(old, new)

    def test_bbt_guard_rejects_arbitrary_or_collapsed_secondary_names(self):
        self.client.attachment()
        self.client.attachment(ANNOTATED, CK + "_annotated.pdf")
        old = self.plan()
        for key, filename in ((PRIMARY, "unapproved.pdf"), (ANNOTATED, NEW_CK + ".pdf")):
            with self.subTest(key=key):
                new = copy.deepcopy(old)
                new["citekey"] = NEW_CK
                next(c for c in new["children"] if c["key"] == key)["data"]["filename"] = filename
                with self.assertRaisesRegex(intake.IntakeBlocked, "unexpected filename"):
                    intake._assert_bbt_children(old, new)

    def test_bbt_guard_rejects_content_annotations_membership_and_roles(self):
        self.client.attachment()
        old = self.plan()
        for change in ("content", "annotations", "membership", "roles"):
            with self.subTest(change=change):
                new = copy.deepcopy(old)
                if change == "content": new["hashes"][PRIMARY] = "different bytes"
                if change == "annotations": new["annotations"][PRIMARY] = [{"key": "NEWANN01"}]
                if change == "membership": new["children"] = []
                if change == "roles": new["roles"][PRIMARY]["role"] = "supplement"
                with self.assertRaisesRegex(intake.IntakeBlocked, "children changed"):
                    intake._assert_bbt_children(old, new)

    def test_existing_folder_blocks_rekey_without_writes(self):
        self.client.attachment()
        self.metadata_change()
        actual_exists = Path.exists
        with patch.object(Path, "exists", lambda p: True if p == intake.LIB / "papers" / CK else actual_exists(p)):
            plan = self.plan()
        self.assertIn("existing Library", " ".join(plan["blocked"]))
        self.assertEqual(self.client.writes, [])

    def test_pins_preserved_and_missing_pin_never_filled(self):
        self.client.attachment()
        self.metadata_change()
        self.client.items[PARENT]["data"]["extra"] = "Citation Key: " + CK
        result = self.run_plan()
        self.assertEqual(result["citekey"], CK)
        self.assertNotIn("citationKey", self.client.writes[0][2])
        self.client.items[PARENT]["data"]["citationKey"] = ""
        self.assertIn("pinned", " ".join(self.plan()["blocked"]))

    def test_known_non_v2_pin_accepted_and_unrelated_pin_not_requested(self):
        pin = "Synthetic-Presentation"
        self.client.items[PARENT]["data"].update(citationKey=pin, itemType="presentation")
        self.client.attachment(filename=pin + ".pdf")
        with patch.dict(intake.PINS, {PARENT: pin, "OTHER001": "Other-Pin", "OTHER002": "Another-Pin"}):
            self.assertEqual(self.run_plan()["citekey"], pin)
        self.assertTrue(all("OTHER001" not in p and "OTHER002" not in p for p in self.client.reads))

    def test_bbt_timeout_restores_old_metadata_and_no_attachments_written(self):
        self.client.attachment()
        self.metadata_change()
        self.client.generated_key = "wrong-key"
        result = intake.apply_item(self.client, self.plan())
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["metadata_restore"], "restored", result)
        self.assertEqual(self.client.items[PARENT]["data"]["journalAbbreviation"], "JPO")
        self.assertEqual(self.client.items[PARENT]["data"]["citationKey"], CK)
        self.assertEqual([w[0] for w in self.client.writes], ["patch", "patch"])

    def test_bbt_poll_temporarily_bounds_client_timeout(self):
        self.client.timeout = (5, 45)
        self.client.items[PARENT]["data"]["citationKey"] = NEW_CK
        self.metadata_change()
        self.client.items[PARENT]["data"]["journalAbbreviation"] = "JGRO"
        metadata = intake._metadata(self.client._full(PARENT))
        original_get = self.client.get
        observed = []
        def timed_get(path):
            observed.append(self.client.timeout)
            return original_get(path)
        self.client.get = timed_get
        intake._wait_key(self.client, PARENT, metadata)
        self.assertLessEqual(sum(observed[0]), intake.BBT_WAIT_SECONDS + 1e-8)
        self.assertEqual(self.client.timeout, (5, 45))

    def test_bbt_read_failure_retries_only_get(self):
        from zotero_local import TransportError
        parent = self.client._full(PARENT)
        metadata = intake._metadata(parent)
        with patch.object(intake, "_get", side_effect=[TransportError("GET", timed_out=True), parent]) as read:
            self.assertEqual(intake._wait_key(self.client, PARENT, metadata), parent)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(self.client.writes, [])

    def test_metadata_conflict_not_retried(self):
        self.client.attachment()
        self.metadata_change()
        self.client.patch_fail = RuntimeError("412 conflict")
        result = intake.apply_item(self.client, self.plan())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(self.client.writes), 1)
        self.assertEqual(result["metadata_restore"], "unchanged")

    def test_embedded_annotations_block_unless_swap(self):
        self.client.attachment(annotated=True)
        self.client.reader()
        source_hash = intake.sha256(self.root / "storage" / PRIMARY / (CK + ".pdf"))
        self.assertIn("swap=True", " ".join(self.plan()["blocked"]))
        self.assertEqual(intake.apply_item(self.client, self.plan(swap=True))["status"], "blocked")
        result = self.run_plan(swap=True)
        self.assertNotEqual(result["primary_key"], PRIMARY)
        self.assertEqual(self.client.items[PRIMARY]["data"]["filename"], CK + "_annotated.pdf")
        self.assertEqual(self.client.items["ANNOT001"]["data"]["parentItem"], PRIMARY)
        self.assertEqual(source_hash, intake.sha256(self.root / "storage" / PRIMARY / (CK + "_annotated.pdf")))
        self.assertEqual(intake.scan_pdf(result["primary_pdf"])["embed_markup"], 0)
        self.assertIn({"tag": "primary-cleaned"}, self.client.items[PARENT]["data"]["tags"])

    def test_swap_with_existing_annotated_copy_blocks_duplicate(self):
        self.client.attachment(annotated=True)
        self.client.attachment(ANNOTATED, CK + "_annotated.pdf")
        self.assertIn("duplicate", " ".join(self.plan(swap=True)["blocked"]))

    def test_annotated_only_needs_swap_then_preserves_source(self):
        self.client.attachment(filename=CK + "_annotated.pdf", annotated=True)
        self.assertIn("missing primary", " ".join(self.plan()["blocked"]))
        self.assertNotEqual(self.run_plan(swap=True)["primary_key"], PRIMARY)

    def test_flattened_marks_block_even_with_swap(self):
        self.client.attachment(flattened=True)
        for swap in (False, True):
            plan = self.plan(swap=swap)
            self.assertIn("flattened", " ".join(plan["blocked"]))
            self.assertTrue(plan["warnings"])

    def test_embedded_and_real_flattened_marks_fail_before_attachment_mutation(self):
        self.client.attachment(annotated=True, flattened=True)
        source = self.root / "storage" / PRIMARY / (CK + ".pdf")
        before = intake.sha256(source)
        plan = self.plan(swap=True)
        self.assertFalse(plan["blocked"], plan)
        result = intake.apply_item(self.client, plan, swap=True)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("still has marks", result["error"])
        self.assertEqual(self.client.writes, [])
        self.assertEqual(before, intake.sha256(source))

    def test_annotation_move_preserves_key_and_content(self):
        self.client.attachment()
        self.client.reader()
        before = copy.deepcopy(self.client.items["ANNOT001"]["data"])
        self.run_plan()
        after = self.client.items["ANNOT001"]["data"]
        self.assertNotEqual(after["parentItem"], PRIMARY)
        for k, value in before.items():
            if k not in {"version", "parentItem"}:
                self.assertEqual(after[k], value)

    def test_pubmed_bookmark_survives_intake_and_annotation_copy(self):
        self.client.attachment()
        self.client.reader()
        bookmark = self.client.add("PUBMED01", itemType="attachment", parentItem=PARENT, title="PubMed entry",
                                   linkMode="linked_url", contentType="text/html", url="https://example.test/article")
        before = copy.deepcopy(bookmark)
        plan = self.plan()
        self.assertEqual(plan["blocked"], [])
        self.assertEqual(plan["primary_key"], PRIMARY)
        self.assertIn("PUBMED01", plan["versions"])
        self.assertNotIn("PUBMED01", plan["roles"])
        self.assertNotIn("PUBMED01", plan["hashes"])
        result = intake.apply_item(self.client, plan)
        self.assertEqual(result["status"], "applied", result)
        self.assertEqual(self.client.items["PUBMED01"], before)
        self.assertNotEqual(self.client.items["ANNOT001"]["data"]["parentItem"], PRIMARY)

    def test_url_only_requires_stored_pdf_and_external_file_still_blocks(self):
        self.client.add("WEB00001", itemType="attachment", parentItem=PARENT,
                        title="PDF", linkMode="linked_url", contentType="application/pdf", url="https://example.test/a.pdf")
        self.assertIn("no PDF", " ".join(self.plan()["blocked"]))
        self.client.attachment()
        self.client.items[PRIMARY]["data"]["linkMode"] = "linked_file"
        self.assertIn("unsupported linked attachment", " ".join(self.plan()["blocked"]))
        self.assertEqual(self.client.writes, [])

    def test_unknown_annotation_move_support_blocks(self):
        self.client.attachment()
        self.client.reader()
        self.client.supports_annotation_reparent = False
        self.assertIn("capability", " ".join(self.plan()["blocked"]))

    def test_unique_reader_annotation_not_hidden_by_raw_empty_children(self):
        self.client.attachment()
        self.client.reader()
        self.client.raw_annotation_children_empty = True
        self.client.supports_annotation_reparent = False
        self.assertEqual(self.client.get(f'items/{PRIMARY}/children'), [])
        self.assertEqual(self.client._full(PRIMARY)['meta']['numChildren'], 0)
        plan = self.plan()
        self.assertEqual([x['key'] for x in plan['annotations'][PRIMARY]], ['ANNOT001'])
        self.assertIn('capability', ' '.join(plan['blocked']))
        self.assertEqual(intake.apply_item(self.client, plan)['status'], 'blocked')
        self.assertEqual(self.client.writes, [])

    def test_unique_reader_annotation_is_moved_with_corrected_snapshot(self):
        self.client.attachment()
        self.client.reader()
        self.client.raw_annotation_children_empty = True
        self.run_plan()
        self.assertNotEqual(self.client.items['ANNOT001']['data']['parentItem'], PRIMARY)
        self.assertEqual(self.client.items['ANNOT001']['data']['annotationComment'], 'My own comment')

    def test_missing_safe_children_method_never_falls_back_to_raw_endpoint(self):
        self.client.attachment()
        self.client.parent_children = None
        plan = self.plan()
        self.assertIn('not callable', ' '.join(plan['blocked']))
        self.assertEqual(self.client.writes, [])

    def test_explicit_role_mapping_is_honored(self):
        self.client.attachment(filename="publisher.pdf")
        self.client.attachment(ANNOTATED, "in-press.pdf")
        with patch.dict(intake.EXPLICIT_RENAMES, {PARENT: {PRIMARY: ("primary", "{ck}.pdf"),
                                                               ANNOTATED: ("manuscript", "{ck}_manuscript.pdf")}}):
            result = self.run_plan()
        self.assertEqual(result["primary_key"], PRIMARY)
        self.assertEqual(self.client.items[ANNOTATED]["data"]["filename"], CK + "_manuscript.pdf")

    def test_concurrent_annotated_added_before_import_never_duplicates(self):
        self.client.attachment(filename="publisher.pdf")
        self.client.before_import = lambda: self.client.attachment(ANNOTATED, CK + "_annotated.pdf", annotated=True)
        self.run_plan()
        self.assertEqual(self.client.tokens, [])

    def test_concurrent_add_between_parent_and_children_reads_fails_closed(self):
        self.client.attachment(filename="publisher.pdf")
        plan = self.plan()
        original_get = self.client.get
        inserted = False
        def racing_get(path):
            nonlocal inserted
            if path == f"items/{PARENT}/children" and self.client.writes and not inserted:
                inserted = True
                self.client.attachment(ANNOTATED, CK + "_annotated.pdf")
            return original_get(path)
        self.client.get = racing_get
        result = intake.apply_item(self.client, plan)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("incomplete children", result["error"])
        self.assertEqual(self.client.tokens, [])

    def test_version_changes_during_apply_stop_rename(self):
        self.client.attachment(filename="publisher.pdf")
        plan = self.plan()
        original_get = self.client.get
        attachment_reads = 0
        def racing_get(path):
            nonlocal attachment_reads
            if path == f"items/{PRIMARY}":
                attachment_reads += 1
            if path == f"items/{PRIMARY}" and attachment_reads > 1:
                self.client.bump(PRIMARY)
            return original_get(path)
        self.client.get = racing_get
        result = intake.apply_item(self.client, plan)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("before rename", result["error"])
        self.assertEqual(self.client.writes, [])

    def test_rollback_refuses_concurrent_parent_edit(self):
        self.client.attachment()
        self.metadata_change()
        self.client.generated_key = "not-a-v2-key"
        plan = self.plan()
        original_get = self.client.get
        changed = False
        def racing_get(path):
            nonlocal changed
            if path == f"items/{PARENT}" and self.client.writes and not changed:
                changed = True
                self.client.items[PARENT]["data"]["title"] = "User edit during BBT wait"
                self.client.bump(PARENT)
            return original_get(path)
        self.client.get = racing_get
        with patch.object(intake, "BBT_WAIT_SECONDS", 0):
            result = intake.apply_item(self.client, plan)
        self.assertIn("concurrent parent edit", result["metadata_restore"], result)
        self.assertEqual(len(self.client.writes), 1)
        self.assertEqual(self.client.items[PARENT]["data"]["title"], "User edit during BBT wait")

    def test_partial_failure_restores_confirmed_metadata_and_rename(self):
        self.client.attachment(filename="publisher.pdf")
        self.metadata_change()
        self.client.import_fail = TimeoutError("upload outcome unknown")
        result = intake.apply_item(self.client, self.plan())
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["metadata_restore"], "restored")
        self.assertEqual(self.client.items[PARENT]["data"]["citationKey"], CK)
        self.assertEqual(self.client.items[PRIMARY]["data"]["filename"], "publisher.pdf")
        self.assertEqual(len(self.client.tokens), 1)

    def test_unknown_import_outcome_never_retries(self):
        self.client.attachment()
        self.client.import_fail = TimeoutError("upload outcome unknown")
        result = intake.apply_item(self.client, self.plan())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(self.client.tokens), 1)

    def test_replaced_pdf_requires_explicit_redo_and_no_library_write(self):
        self.client.attachment()
        with patch.object(intake, "_redo", return_value=True):
            plan = self.plan()
        self.assertTrue(plan["redo_required"])
        self.assertIn("redo_required", " ".join(plan["blocked"]))
        result = intake.apply_item(self.client, plan)
        self.assertTrue(result["redo_required"])
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(self.client.writes, [])

    def test_redo_mtime_comparison_uses_en_or_md(self):
        self.client.attachment()
        source = self.root / "storage" / PRIMARY / (CK + ".pdf")
        actual_file, actual_stat = Path.is_file, Path.stat
        class OldStat:
            st_mtime_ns = 1
        for suffix in ("_EN.md", "_MD.md"):
            target = intake.LIB / "papers" / CK / (CK + suffix)
            with patch.object(Path, "is_file", lambda p: p == target or actual_file(p)), \
                    patch.object(Path, "stat", lambda p, **kw: OldStat() if p == target else actual_stat(p, **kw)):
                self.assertTrue(intake._redo(CK, source))

    def test_chinese_skips_translation(self):
        self.client.items[PARENT]["data"]["language"] = "zh-CN"
        self.client.attachment()
        self.assertFalse(self.run_plan()["require_translation"])

    def test_unsafe_attachment_path_blocked(self):
        self.client.add(PRIMARY, itemType="attachment", parentItem=PARENT, filename="../escape.pdf", linkMode="imported_file")
        self.assertIn("unsafe", " ".join(self.plan()["blocked"]))

    def test_acronym_override_and_conference_preserve_extra(self):
        self.client.attachment()
        d = self.client.items[PARENT]["data"]
        d["extra"] = "EndNote Record: 123\ntex.jabbr: OLD\nOther: retained"
        plan = self.plan()
        self.assertEqual(plan["metadata"]["changes"]["extra"], "EndNote Record: 123\ntex.jabbr: JPO\nOther: retained")
        d["itemType"] = "conferencePaper"
        plan = self.plan()
        self.assertEqual(plan["metadata"]["changes"]["extra"], "EndNote Record: 123\ntex.jabbr: MEETING\nOther: retained")


if __name__ == "__main__":
    unittest.main()
