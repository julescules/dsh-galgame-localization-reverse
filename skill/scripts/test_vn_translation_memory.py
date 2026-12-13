import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from vn_translation_memory import merge_records


def _decisions(report):
    return {row['segment_id']: row['decision'] for row in report['details']}


class MergeTests(unittest.TestCase):
    def test_exact_reuse_by_id_then_by_source(self):
        current = [
            {'segment_id': 'a', 'source': 'こんにちは', 'target': ''},
            {'segment_id': 'moved', 'source': 'さようなら', 'target': ''},
        ]
        previous = [
            {'segment_id': 'a', 'source': 'こんにちは', 'target': '你好'},
            {'segment_id': 'old', 'source': 'さようなら', 'target': '再见'},
        ]
        merged, report = merge_records(current, previous)
        self.assertEqual([record['target'] for record in merged], ['你好', '再见'])
        self.assertEqual(_decisions(report), {'a': 'reused-exact-id', 'moved': 'reused-exact-source'})
        self.assertEqual(report['status'], 'PASS')

    def test_changed_source_with_same_id_is_not_reused(self):
        merged, report = merge_records(
            [{'segment_id': 'a', 'source': '全然違う新しい文', 'target': ''}],
            [{'segment_id': 'a', 'source': 'こんにちは', 'target': '你好'}],
        )
        self.assertEqual(merged[0]['target'], '')
        self.assertEqual(_decisions(report)['a'], 'pending')

    def test_conflicts_and_placeholder_damage_stay_pending(self):
        current = [
            {'segment_id': 'c', 'source': '競合', 'target': ''},
            {'segment_id': 'p', 'source': '破損 {name}', 'target': ''},
        ]
        previous = [
            {'segment_id': 'c1', 'source': '競合', 'target': '甲'},
            {'segment_id': 'c2', 'source': '競合', 'target': '乙'},
            {'segment_id': 'p', 'source': '破損 {name}', 'target': '损坏'},
        ]
        merged, report = merge_records(current, previous)
        self.assertEqual([record['target'] for record in merged], ['', ''])
        self.assertEqual(report['conflicts'], 2)
        self.assertEqual(report['status'], 'REVIEW')

    def test_fuzzy_match_is_only_a_suggestion(self):
        merged, report = merge_records(
            [{'segment_id': 'a', 'source': '少し変わった', 'target': ''}],
            [{'segment_id': 'b', 'source': '少し変わる', 'target': '略有变化'}],
            fuzzy_threshold=0.7,
        )
        self.assertEqual(merged[0]['target'], '')
        detail = report['details'][0]
        self.assertEqual(detail['decision'], 'review-suggestion')
        self.assertEqual(detail['suggested_target'], '略有变化')

    def test_existing_current_translation_wins(self):
        merged, report = merge_records(
            [{'segment_id': 'a', 'source': 'はい', 'target': '是的'}],
            [{'segment_id': 'a', 'source': 'はい', 'target': '是'}],
        )
        self.assertEqual(merged[0]['target'], '是的')
        self.assertEqual(report['kept_current'], 1)

    def test_input_validation(self):
        with self.assertRaisesRegex(ValueError, 'duplicate current segment id'):
            merge_records([{'segment_id': 'a', 'source': 'x'}, {'segment_id': 'a', 'source': 'y'}], [])
        with self.assertRaisesRegex(ValueError, 'has no source text'):
            merge_records([{'segment_id': 'a', 'source': ''}], [])
        with self.assertRaisesRegex(ValueError, 'fuzzy threshold'):
            merge_records([], [], fuzzy_threshold=1.5)


class CliTests(unittest.TestCase):
    def test_migrate_writes_outputs_and_review_queue_without_touching_inputs(self):
        with tempfile.TemporaryDirectory(prefix='vn-tm-') as folder:
            root = Path(folder)
            current, previous = root / 'current.jsonl', root / 'previous.jsonl'
            current.write_text(
                json.dumps({'segment_id': 'a', 'source': 'こんにちは', 'target': ''}, ensure_ascii=False) + '\n'
                + json.dumps({'segment_id': 'b', 'source': '新しい', 'target': ''}, ensure_ascii=False) + '\n', encoding='utf-8')
            previous.write_text(json.dumps({'segment_id': 'a', 'source': 'こんにちは', 'target': '你好'}, ensure_ascii=False) + '\n', encoding='utf-8')
            originals = (current.read_bytes(), previous.read_bytes())
            output, report_path, review = root / 'merged.jsonl', root / 'report.json', root / 'review.csv'
            command = [sys.executable, '-B', '-X', 'utf8', str(Path(__file__).with_name('vn_translation_memory.py')), 'migrate',
                       '--current', str(current), '--previous', str(previous), '--output', str(output),
                       '--report', str(report_path), '--review-csv', str(review)]
            result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((current.read_bytes(), previous.read_bytes()), originals)
            merged = [json.loads(line) for line in output.read_text(encoding='utf-8').splitlines()]
            self.assertEqual([record['target'] for record in merged], ['你好', ''])
            with review.open(encoding='utf-8-sig', newline='') as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual([row['segment_id'] for row in rows], ['b'])
            again = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(again.returncode, 0, 'existing outputs must not be overwritten without --force')


if __name__ == '__main__':
    unittest.main()
