import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pipeline


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def prepare(self, text, contract=None, glossary=None):
        source = self.root / "source.txt"
        source.write_text(text, encoding="utf-8")
        case = self.root / "case.json"
        case_data = {"case_id": "TEST", "output_contract": contract or {}}
        if glossary is not None:
            case_data["glossary"] = glossary
        pipeline.write_json(case, case_data)
        work = self.root / "work"
        args = argparse.Namespace(case=str(case), work=str(work), pdf=None,
                                  text_file=str(source), max_pages=200, chunk_chars=12000)
        pipeline.run_prepare(args)
        self.work = work
        self.manifest = pipeline.read_json(work / "manifest.json")
        return self.manifest

    def translate(self, mapping=None):
        mapping = mapping or {}
        for chunk in self.manifest["chunks"]:
            rows = []
            for para in self.manifest["paragraphs"]:
                if para["pid"] in chunk["pids"]:
                    rows.append({"pid": para["pid"], "translation": mapping.get(para["pid"], para["source"]),
                                 "translation_notes": "unit test"})
            pipeline.write_json(self.work / chunk["translation_file"], {
                "chunk_id": chunk["chunk_id"], "translations": rows})
        pipeline.write_json(self.work / "extra.json", {"status": "complete"})

    def finalize(self, out="out"):
        return pipeline.run_finalize(argparse.Namespace(work=str(self.work), output=str(self.root / out), draft=None))

    def test_cross_page_join_and_dehyphenation(self):
        manifest = self.prepare("An experi-\n\fmental result was observed.")
        self.assertEqual(len(manifest["paragraphs"]), 1)
        para = manifest["paragraphs"][0]
        self.assertIn("experimental result", para["source"])
        self.assertEqual(para["pages"], [1, 2])

    def test_running_header_removed(self):
        pages = [f"Journal Header\n\nUnique result number {i}.\n\n{i}" for i in range(1, 5)]
        manifest = self.prepare("\f".join(pages))
        source = " ".join(p["source"] for p in manifest["paragraphs"])
        self.assertNotIn("Journal Header", source)
        self.assertEqual(len(manifest["paragraphs"]), 4)

    def test_contract_alias_and_unknown_field(self):
        self.prepare("A value of 5 was measured.", {"required": ["bilingual_paragraphs", "custom_analysis"]})
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "测得数值为 5。"})
        result = self.finalize()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["bilingual_paragraphs"]), 1)
        self.assertIsNone(result["custom_analysis"])
        self.assertEqual(result["verification"]["protected_token_rate"], 1.0)

    def test_extra_fills_analysis_field(self):
        self.prepare("A value of 5 was measured.", {"required": ["custom_analysis"]})
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "测得数值为 5。"})
        pipeline.write_json(self.work / "extra.json", {"status": "complete", "custom_analysis": "示例分析"})
        result = self.finalize()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["custom_analysis"], "示例分析")

    def test_duplicate_pid_detected(self):
        self.prepare("One paragraph.")
        self.translate()
        duplicate = {"translations": [{"pid": "P000001", "translation": "重复"}]}
        pipeline.write_json(self.work / "translations" / "chunk_999.json", duplicate)
        result = self.finalize()
        self.assertIn("P000001", result["verification"]["duplicate_pids"])
        self.assertEqual(result["status"], "partial")

    def test_explicit_page_scope(self):
        self.prepare("First paragraph.\fSecond paragraph.")
        self.manifest = pipeline.read_json(self.work / "manifest.json")
        keep = self.manifest["paragraphs"][0]["pid"]
        drop = self.manifest["paragraphs"][1]["pid"]
        pipeline.write_json(self.work / "scope.json", {"required_ids": [keep], "excluded_ids": [drop], "scope_reason": "test"})
        self.translate({keep: "第一段。"})
        files = sorted((self.work / "translations").glob("chunk_*.json"))
        data = pipeline.read_json(files[0])
        data["translations"] = [row for row in data["translations"] if row["pid"] == keep]
        pipeline.write_json(files[0], data)
        result = self.finalize()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["verification"]["coverage"], 1.0)
        self.assertEqual(len(result["translations"]), 1)

    def test_repeated_number_count_enforced(self):
        self.prepare("At 5 K and again at 5 K, Eq. (2) gives [3].")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "在 5 K 下，Eq. (2) 给出 [3]。"})
        result = self.finalize()
        q = result["translations"][0]["quality"]
        self.assertIn("missing_or_changed_protected_tokens", q["errors"])
        self.assertIn("5", q["missing_protected_tokens"])

    def test_glossary_conflict_detected(self):
        self.prepare("A catalyst was tested.")
        self.translate()
        pipeline.write_json(self.work / "glossary.json", {"terms": [
            {"source": "catalyst", "target": "催化剂"},
            {"source": "catalyst", "target": "触媒"},
        ]})
        result = self.finalize()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["verification"]["glossary_conflicts"])

    def test_missing_glossary_target_detected(self):
        self.prepare("Catalyst X was used.")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "使用了触媒 X。"})
        pipeline.write_json(self.work / "glossary.json", {"terms": [{"source": "Catalyst X", "target": "催化剂 X"}]})
        result = self.finalize()
        self.assertIn("canonical_glossary_not_applied", result["translations"][0]["quality"]["errors"])

    def test_bad_answer_evidence_is_blocking(self):
        self.prepare("One paragraph.")
        self.translate()
        pipeline.write_json(self.work / "extra.json", {"answers": [{"question": "Q?", "answer": "A", "evidence_pids": ["P999999"]}]})
        result = self.finalize()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["verification"]["answer_problems"])

    def test_quote_normalization(self):
        source = "An experi-\nmental value\n12\nwas ５ K."
        match = pipeline.locate_quote(source, "experimental value was 5 K")
        self.assertTrue(match["found"])

    def test_input_glossary_inherited(self):
        self.prepare("Catalyst X was used.", glossary={"Catalyst X": "催化剂 X"})
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "使用了催化剂 X。"})
        result = self.finalize()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["glossary"][0]["target"], "催化剂 X")

    def test_contract_derived_views(self):
        self.prepare("Figure 1 Conversion at 5 K.", {"required": ["captions", "full_translation"]})
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "Figure 1 5 K 下的转化率。"})
        result = self.finalize()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["captions"]), 1)
        self.assertIn("5 K", result["full_translation"])

    def test_numeric_boundaries_sign_and_units(self):
        self.prepare("The value was −5 K at 300 K.")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "在 1300 °C 下，数值为 5 °C。"})
        result = self.finalize()
        quality = result["translations"][0]["quality"]
        self.assertEqual(result["status"], "partial")
        self.assertIn("−5", quality["missing_protected_tokens"])
        self.assertIn("300", quality["missing_protected_tokens"])
        self.assertIn("K", quality["missing_protected_tokens"])

    def test_json_schema_optional_properties_and_types(self):
        contract = {
            "properties": {
                "case_id": {"type": "string"},
                "bilingual_paragraphs": {"type": "array"},
                "custom_optional": {"type": "string"},
            },
            "required": ["case_id"],
        }
        self.prepare("A value of 5 was measured.", contract)
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "测得数值为 5。"})
        pipeline.write_json(self.work / "extra.json", {"custom_optional": 123})
        result = self.finalize()
        self.assertIn("custom_optional", result)
        self.assertIn("custom_optional", result["contract_check"]["invalid_types"])
        self.assertEqual(result["contract_check"]["total"], 3)

    def test_untranslated_placeholder_blocked(self):
        self.prepare("This sentence requires translation.")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "[未译：预算不足]"})
        result = self.finalize()
        self.assertIn("untranslated_or_failed_placeholder", result["translations"][0]["quality"]["errors"])

    def test_task_question_must_be_answered(self):
        (self.root / "task.md").write_text("问题：该结果是否成立？\n", encoding="utf-8")
        self.prepare("This is a result.")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "这是一个结果。"})
        result = self.finalize()
        self.assertTrue(result["verification"]["question_coverage_problems"])
        self.assertEqual(result["status"], "partial")

    def test_capitalized_new_page_paragraph_not_merged(self):
        manifest = self.prepare("An unfinished sentence\fA new paragraph starts here.")
        self.assertEqual(len(manifest["paragraphs"]), 2)
        prepare = pipeline.read_json(self.work / "prepare.json")
        self.assertTrue(any("ambiguous paragraph boundary" in item for item in prepare["warnings"]))

    def test_oversized_paragraph_split_at_sentences(self):
        text = "First sentence has enough words to matter. Second sentence also has enough words. Third sentence concludes the paragraph."
        source = self.root / "source.txt"
        source.write_text(text, encoding="utf-8")
        case = self.root / "case.json"
        pipeline.write_json(case, {"case_id": "SPLIT"})
        args = argparse.Namespace(case=str(case), work=str(self.root / "work"), pdf=None,
                                  text_file=str(source), max_pages=200, chunk_chars=60)
        pipeline.run_prepare(args)
        manifest = pipeline.read_json(self.root / "work" / "manifest.json")
        self.assertGreater(len(manifest["paragraphs"]), 1)
        self.assertTrue(all("parent_source_sha256" in para for para in manifest["paragraphs"]))

    def test_truncated_input_blocks_complete(self):
        source = self.root / "source.txt"
        source.write_text("First paragraph.\fSecond paragraph.", encoding="utf-8")
        case = self.root / "case.json"
        pipeline.write_json(case, {"case_id": "TRUNCATED"})
        args = argparse.Namespace(case=str(case), work=str(self.root / "work"), pdf=None,
                                  text_file=str(source), max_pages=1, chunk_chars=12000)
        pipeline.run_prepare(args)
        self.work = self.root / "work"
        self.manifest = pipeline.read_json(self.work / "manifest.json")
        self.translate({"P000001": "第一段。"})
        result = self.finalize()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["verification"]["input_incomplete_warnings"])

    def test_null_translation_is_not_stringified(self):
        self.prepare("A simple sentence.")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: None})
        result = self.finalize()
        self.assertEqual(result["translations"][0]["translation"], "")
        self.assertIn("invalid_translation_type", result["translations"][0]["quality"]["errors"])

    def test_one_word_heading_copy_blocked(self):
        self.prepare("Introduction")
        self.translate({"P000001": "Introduction。"})
        result = self.finalize()
        self.assertIn("source_copied_without_translation", result["translations"][0]["quality"]["errors"])

    def test_unit_substring_does_not_count(self):
        self.prepare("Duration: 5 s.")
        self.translate({"P000001": "时长为 5 ms。"})
        result = self.finalize()
        self.assertIn("s", result["translations"][0]["quality"]["missing_protected_tokens"])

    def test_comparison_sign_reversal_blocked(self):
        self.prepare("The result was < 0.05.")
        self.translate({"P000001": "结果 > 0.05。"})
        result = self.finalize()
        self.assertIn("<", result["translations"][0]["quality"]["missing_protected_tokens"])

    def test_malformed_answer_evidence_blocked(self):
        self.prepare("A scientific result.")
        self.translate({"P000001": "一个科学结果。"})
        pipeline.write_json(self.work / "extra.json", {"answers": [{
            "question": "是否成立？", "answer": "无法确定。", "evidence_pids": [],
            "evidence": {"pid": "P000001", "quote": "not in source"},
        }]})
        result = self.finalize()
        self.assertTrue(any("evidence must be an array" in item for item in result["verification"]["answer_problems"]))

    def test_union_contract_types(self):
        contract = {"properties": {"custom": {"type": ["string", "null"]}}}
        self.prepare("A value of 5 was measured.", contract)
        self.translate({"P000001": "测得数值为 5。"})
        pipeline.write_json(self.work / "extra.json", {"custom": 123})
        result = self.finalize()
        self.assertIn("custom", result["contract_check"]["invalid_types"])

    def test_contract_check_can_be_requested(self):
        self.prepare("A value of 5 was measured.", {"required": ["contract_check"]})
        self.translate({"P000001": "测得数值为 5。"})
        result = self.finalize()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["contract_check"]["coverage"], 1.0)

    def test_verify_rejects_partial(self):
        self.prepare("First paragraph.\n\nSecond paragraph.")
        self.manifest = pipeline.read_json(self.work / "manifest.json")
        self.translate({"P000001": "第一段。", "P000002": "第二段。"})
        chunk_path = self.work / "translations" / "chunk_001.json"
        draft = pipeline.read_json(chunk_path)
        draft["translations"] = draft["translations"][:1]
        pipeline.write_json(chunk_path, draft)
        result = self.finalize()
        report = pipeline.run_verify(argparse.Namespace(result=str(self.root / "out" / "result.json")))
        self.assertEqual(result["status"], "partial")
        self.assertFalse(report["ok"])

    def test_chunking_never_drops_units(self):
        text = "\n\n".join(f"Paragraph {i} contains a sufficiently distinct sentence." for i in range(40))
        source = self.root / "source.txt"
        source.write_text(text, encoding="utf-8")
        case = self.root / "case.json"
        pipeline.write_json(case, {"case_id": "CHUNKS"})
        args = argparse.Namespace(case=str(case), work=str(self.root / "work"), pdf=None,
                                  text_file=str(source), max_pages=200, chunk_chars=300)
        report = pipeline.run_prepare(args)
        manifest = pipeline.read_json(self.root / "work" / "manifest.json")
        flattened = [pid for chunk in manifest["chunks"] for pid in chunk["pids"]]
        self.assertEqual(flattened, [p["pid"] for p in manifest["paragraphs"]])
        self.assertGreater(report["chunk_count"], 1)

    def test_table_layout_preserved_and_detected(self):
        text = "Col A   Col B   Col C\n1.0   2.0   3.0\n4.0   5.0   6.0"
        manifest = self.prepare(text)
        para = manifest["paragraphs"][0]
        self.assertEqual(para["kind"], "table")
        self.assertIn("\n", para["layout_source"])
        self.assertIn("Col A", para["layout_source"])

    def test_empty_notes_auto_generated(self):
        self.prepare("A simple sentence.")
        pid = self.manifest["paragraphs"][0]["pid"]
        chunk = self.manifest["chunks"][0]
        pipeline.write_json(self.work / chunk["translation_file"], {
            "chunk_id": chunk["chunk_id"],
            "translations": [{"pid": pid, "translation": "一个简单的句子。", "translation_notes": ""}],
        })
        pipeline.write_json(self.work / "extra.json", {"status": "complete"})
        result = self.finalize()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["translations"][0]["translation_notes"], "直译；无可复核特殊记号。")

    def test_candidate_terms_reported(self):
        self.prepare("The transformer model uses a transformer encoder. LSTM and LSTM are compared.")
        prepare = pipeline.read_json(self.work / "prepare.json")
        self.assertGreaterEqual(prepare["candidate_term_count"], 1)
        candidates = pipeline.read_json(self.work / "candidate_terms.json")["candidates"]
        self.assertTrue(any(c["term"] == "transformer" for c in candidates))
        self.assertTrue(any(c["term"] == "LSTM" for c in candidates))

    def test_unaddressed_instruction_blocks_complete(self):
        (self.root / "task.md").write_text("- 翻译摘要并保留全部数字\n", encoding="utf-8")
        self.prepare("The result was 5 K.")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "结果为 5 K。"})
        result = self.finalize()
        self.assertTrue(result["verification"]["requirement_problems"])
        self.assertEqual(result["status"], "partial")

    def test_addressed_instruction_allows_complete(self):
        (self.root / "task.md").write_text("- 翻译摘要并保留全部数字\n", encoding="utf-8")
        self.prepare("The result was 5 K.")
        pid = self.manifest["paragraphs"][0]["pid"]
        self.translate({pid: "结果为 5 K。"})
        pipeline.write_json(self.work / "extra.json", {
            "status": "complete",
            "requirements": [{"id": "R001", "text": "翻译摘要并保留全部数字", "status": "done"}],
        })
        result = self.finalize()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["verification"]["requirement_coverage"], 1.0)


if __name__ == "__main__":
    unittest.main()
