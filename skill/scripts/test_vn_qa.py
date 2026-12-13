import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from vn_qa import check_records, verify_placeholders


def _codes(report, bucket='failures'):
    return sorted({issue['code'] for row in report[bucket] for issue in row['issues']})


class PlaceholderTests(unittest.TestCase):
    def test_kag_tags_braces_and_escapes_are_control_tokens(self):
        result = verify_placeholders('こんにちは[r]{name}\\n', '你好{name}\\n')
        self.assertFalse(result['ok'])
        self.assertEqual(result['missing'], ['[r]'])

    def test_reordering_is_rejected_unless_allowed(self):
        self.assertTrue(verify_placeholders('{0}と{1}', '{1}和{0}')['reordered'])
        self.assertFalse(verify_placeholders('{0}と{1}', '{1}和{0}')['ok'])
        self.assertTrue(verify_placeholders('{0}と{1}', '{1}和{0}', allow_reordered=True)['ok'])


class CheckRecordTests(unittest.TestCase):
    def test_clean_record_passes(self):
        report = check_records([{'segment_id': 'a', 'source': 'はい[p]', 'target': '是[p]'}], encoding='gbk')
        self.assertEqual(report['gate'], 'PASS')
        self.assertEqual((report['total_records'], report['completed'], report['pending']), (1, 1, 0))

    def test_strict_flags_turn_advisories_into_failures(self):
        records = [
            {'segment_id': 'empty', 'source': 'まだ', 'target': ''},
            {'segment_id': 'same', 'source': 'OK', 'target': 'OK'},
            {'segment_id': 'kana', 'source': '猫', 'target': '猫ちゃん'},
        ]
        lenient = check_records(records)
        self.assertEqual(lenient['gate'], 'PASS')
        self.assertEqual(_codes(lenient, 'warnings'), ['empty-translation', 'residual-japanese', 'unchanged-source'])
        strict = check_records(records, require_complete=True, require_translated=True, reject_japanese=True)
        self.assertEqual(strict['gate'], 'FAIL')
        self.assertEqual(_codes(strict), ['empty-translation', 'residual-japanese', 'unchanged-source'])

    def test_encoding_zero_width_and_budgets(self):
        records = [
            {'segment_id': 'enc', 'source': 'あ', 'target': '😀'},
            {'segment_id': 'zw', 'source': 'い', 'target': '好​'},
            {'segment_id': 'long', 'source': 'う', 'target': '一二三四五六'},
            {'segment_id': 'lines', 'source': 'え', 'target': '一\n二\n三'},
        ]
        report = check_records(records, encoding='gbk', max_chars=5, max_lines=2)
        by_id = {row['segment_id']: {issue['code'] for issue in row['issues']} for row in report['failures']}
        self.assertIn('encoding', by_id['enc'])
        self.assertIn('zero-width-character', by_id['zw'])
        self.assertIn('character-budget', by_id['long'])
        self.assertIn('line-budget', by_id['lines'])

    def test_placeholders_in_budget_are_not_counted(self):
        report = check_records([{'segment_id': 'a', 'source': '[r]あ', 'target': '[r]一二三'}], max_chars=3)
        self.assertEqual(report['gate'], 'PASS')

    def test_glossary_forbidden_and_consistency(self):
        glossary = {'terms': [{'source': '魔法', 'targets': ['魔法']}], 'forbidden': ['魔术']}
        records = [
            {'segment_id': 'a', 'source': '魔法だ', 'target': '是魔术'},
            {'segment_id': 'b', 'source': 'はい', 'target': '是'},
            {'segment_id': 'c', 'source': 'はい', 'target': '好的'},
        ]
        report = check_records(records, glossary=glossary)
        self.assertEqual(_codes(report), ['forbidden-term', 'terminology-mismatch'])
        self.assertEqual(_codes(report, 'warnings'), ['inconsistent-translation'])
        strict = check_records(records, glossary=glossary, require_consistent=True)
        self.assertIn('inconsistent-translation', _codes(strict))

    def test_invalid_budget_is_rejected(self):
        with self.assertRaises(ValueError):
            check_records([], max_chars=0)

    def test_cli_exit_code_and_report(self):
        with tempfile.TemporaryDirectory(prefix='vn-qa-') as folder:
            root = Path(folder)
            data, report_path = root / 'tl.jsonl', root / 'report.json'
            data.write_text(json.dumps({'segment_id': 'a', 'source': 'あ[p]', 'target': '啊'}, ensure_ascii=False) + '\n', encoding='utf-8')
            command = [sys.executable, '-B', '-X', 'utf8', str(Path(__file__).with_name('vn_qa.py')), 'check', str(data), '--report', str(report_path)]
            result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(result.returncode, 0)
            report = json.loads(report_path.read_text(encoding='utf-8'))
            self.assertEqual(report['gate'], 'FAIL')
            self.assertEqual(_codes(report), ['control-token-missing'])


if __name__ == '__main__':
    unittest.main()
