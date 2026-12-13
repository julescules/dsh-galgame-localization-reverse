import unittest
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from vn_review import apply_review


class ReviewTests(unittest.TestCase):
    def test_error_points_to_physical_csv_line_without_echoing_target(self):
        records = [{'segment_id': 'a', 'source': 'Hi {name}', 'target': ''}]
        row = {'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': 'PRIVATE_TRANSLATION'}
        with self.assertRaisesRegex(ValueError, 'CSV row 7: placeholder mismatch: a') as result:
            apply_review(records, [row], 'hash', row_numbers=[7])
        self.assertNotIn('PRIVATE_TRANSLATION', str(result.exception))
        row['reviewed_target'] = '你好 {name}'
        with self.assertRaisesRegex(ValueError, 'CSV row 7: target cannot be encoded as ascii'):
            apply_review(records, [row], 'hash', 'ascii', [7])

    def test_cli_preflight_and_import_preserve_sources(self):
        with tempfile.TemporaryDirectory(prefix='vn-review-') as folder:
            root = Path(folder)
            current, review, output = root / 'current.jsonl', root / 'review.csv', root / 'out.jsonl'
            current.write_text(json.dumps({'segment_id': 'a', 'source': 'Hi {name}', 'target': ''}) + '\n', encoding='utf-8')
            digest = hashlib.sha256(current.read_bytes()).hexdigest()
            with review.open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.writer(handle)
                writer.writerow(['current_sha256', 'segment_id', 'reviewed_target'])
                writer.writerow([digest, 'a', '你好 {name}'])
            originals = (current.read_bytes(), review.read_bytes())
            command = [sys.executable, '-B', '-X', 'utf8', str(Path(__file__).with_name('vn_review.py')), '--current', str(current), '--review-csv', str(review)]
            dry = subprocess.run(command + ['--dry-run', '--encoding', 'gbk'], capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(dry.returncode, 0, dry.stderr)
            report = json.loads(dry.stdout)
            self.assertTrue(report['dry_run'])
            self.assertEqual((report['applied'], report['ready'], report['pending']), (0, 1, 0))
            self.assertEqual(set(root.iterdir()), {current, review})
            imported = subprocess.run(command + ['--output', str(output)], capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(imported.returncode, 0, imported.stderr)
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['target'], '你好 {name}')
            self.assertEqual((current.read_bytes(), review.read_bytes()), originals)
            collision = subprocess.run(command + ['--output', str(output)], capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(collision.returncode, 0)
            bad_encoding = subprocess.run(command + ['--dry-run', '--encoding', 'ascii'], capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(bad_encoding.returncode, 0)
            review.write_text('current_sha256,segment_id,reviewed_target\n"unterminated', encoding='utf-8')
            malformed = subprocess.run(command + ['--dry-run'], capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(malformed.returncode, 0)
            self.assertNotIn('Traceback', malformed.stderr)
            # A blank row followed by a quoted multiline field starts at line 3.
            with review.open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.writer(handle)
                writer.writerow(['current_sha256', 'segment_id', 'reviewed_target'])
                writer.writerow([])
                writer.writerow([digest, 'a', 'PRIVATE\nTRANSLATION'])
            multiline = subprocess.run(command + ['--dry-run'], capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(multiline.returncode, 0)
            self.assertIn('CSV row 3: placeholder mismatch', multiline.stderr)
            self.assertNotIn('PRIVATE', multiline.stderr)

    def test_malformed_rows_are_rejected(self):
        records = [{'segment_id': 'a', 'source': 'Hi', 'target': ''}]
        for row in [{'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': None}, {'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': '你好', None: ['extra']}]:
            with self.assertRaisesRegex(ValueError, 'malformed CSV'):
                apply_review(records, [row], 'hash')

    def test_review_is_explicit_and_preserves_inputs(self):
        records = [{'segment_id': 'a', 'source': 'Hi {name}', 'target': ''}]
        rows = [{'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': '你好 {name}'}]
        output, count = apply_review(records, rows, 'hash', 'gbk')
        self.assertEqual(count, 1)
        self.assertEqual(records[0]['target'], '')
        self.assertEqual(output[0]['target'], '你好 {name}')
        rows[0]['reviewed_target'] = ''
        self.assertEqual(apply_review(records, rows, 'hash')[1], 0)

    def test_reject_stale_duplicate_unknown_and_broken_tokens(self):
        records = [{'segment_id': 'a', 'source': 'Hi {name}', 'target': ''}]
        row = {'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': '你好 {name}'}
        for rows in [[dict(row, current_sha256='old')], [row, row], [dict(row, segment_id='b')], [dict(row, reviewed_target='你好')]]:
            with self.assertRaises(ValueError):
                apply_review(records, rows, 'hash')


SCRIPT = Path(__file__).with_name('vn_review.py')
HEADER = ['current_sha256', 'segment_id', 'reviewed_target']


class ReviewCliCase(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory(prefix='vn-review-')
        self.root = Path(self._folder.name)
        self.current, self.review = self.root / 'current.jsonl', self.root / 'review.csv'

    def tearDown(self):
        self._folder.cleanup()

    def write_catalog(self, records):
        self.current.write_text(''.join(json.dumps(record, ensure_ascii=False) + '\n' for record in records), encoding='utf-8')
        return hashlib.sha256(self.current.read_bytes()).hexdigest()

    def write_review(self, rows, header=HEADER):
        with self.review.open('w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)

    def run_cli(self, *extra):
        command = [sys.executable, '-B', '-X', 'utf8', str(SCRIPT), '--current', str(self.current), '--review-csv', str(self.review), *extra]
        return subprocess.run(command, capture_output=True, text=True, encoding='utf-8')

    def assertCleanFailure(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ERROR: ' + message, result.stderr)
        self.assertNotIn('Traceback', result.stderr)


class MultilineRecordTests(ReviewCliCase):
    def test_multiline_target_is_applied_verbatim(self):
        records = [{'segment_id': 'a', 'source': 'Hi {name}\nBye', 'target': ''}]
        rows = [{'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': '你好 {name}\n再见'}]
        output, count = apply_review(records, rows, 'hash', 'gbk')
        self.assertEqual(count, 1)
        self.assertEqual(output[0]['target'], '你好 {name}\n再见')

    def test_cli_imports_quoted_multiline_field_and_keeps_line_breaks(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'Hi {name}\nBye', 'target': ''}])
        self.write_review([[digest, 'a', '你好 {name}\n再见']])
        output = self.root / 'out.jsonl'
        result = self.run_cli('--output', str(output))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['applied'], 1)
        self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['target'], '你好 {name}\n再见')

    def test_cli_crlf_inside_quoted_field_survives(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'A\r\nB', 'target': ''}])
        self.write_review([[digest, 'a', '甲\r\n乙']])
        output = self.root / 'out.jsonl'
        result = self.run_cli('--output', str(output))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['target'], '甲\r\n乙')

    def test_row_after_multiline_record_reports_its_physical_line(self):
        digest = self.write_catalog([
            {'segment_id': 'a', 'source': 'one\ntwo\nthree', 'target': ''},
            {'segment_id': 'b', 'source': 'Hi {name}', 'target': ''},
        ])
        # Row 'a' occupies physical lines 2-4, so row 'b' starts on line 5.
        self.write_review([[digest, 'a', '一\n二\n三'], [digest, 'b', 'PRIVATE']])
        result = self.run_cli('--dry-run')
        self.assertCleanFailure(result, 'CSV row 5: placeholder mismatch: b')
        self.assertNotIn('PRIVATE', result.stderr)

    def test_unterminated_multiline_quote_is_a_clean_error(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'Hi', 'target': ''}])
        self.review.write_text(f'current_sha256,segment_id,reviewed_target\n{digest},a,"line one\nline two\n', encoding='utf-8')
        result = self.run_cli('--dry-run')
        self.assertCleanFailure(result, 'CSV row 2:')

    def test_multiline_row_with_missing_cell_is_rejected(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'Hi', 'target': ''}])
        self.review.write_text(f'current_sha256,segment_id,reviewed_target\n{digest},"a\nb"\n', encoding='utf-8')
        result = self.run_cli('--dry-run')
        self.assertCleanFailure(result, 'CSV row 2: malformed CSV row: missing or extra cells')


class GbkEncodingTests(ReviewCliCase):
    def test_unencodable_target_is_rejected_without_echoing_it(self):
        records = [{'segment_id': 'a', 'source': 'Hi {name}', 'target': ''}]
        for target in ['PRIVATE \U0001F600 {name}', 'PRIVATE \u20a9 {name}', 'PRIVATE \uac00 {name}']:
            row = {'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': target}
            with self.subTest(target=ascii(target)):
                with self.assertRaisesRegex(ValueError, 'CSV row 2: target cannot be encoded as gbk') as result:
                    apply_review(records, [row], 'hash', 'gbk')
                self.assertNotIn('PRIVATE', str(result.exception))
                self.assertIsInstance(result.exception.__cause__, UnicodeEncodeError)

    def test_gbk_accepts_text_cp932_would_reject_and_vice_versa(self):
        records = [{'segment_id': 'a', 'source': 'Hi', 'target': ''}]
        simplified = [{'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': '这个'}]
        self.assertEqual(apply_review(records, simplified, 'hash', 'gbk')[1], 1)
        with self.assertRaisesRegex(ValueError, 'cannot be encoded as cp932'):
            apply_review(records, simplified, 'hash', 'cp932')

    def test_blank_target_skips_encoding_check(self):
        records = [{'segment_id': 'a', 'source': 'Hi', 'target': ''}]
        rows = [{'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': '   '}]
        output, count = apply_review(records, rows, 'hash', 'gbk')
        self.assertEqual((count, output[0]['target']), (0, ''))

    def test_late_gbk_failure_rejects_whole_import_and_writes_nothing(self):
        digest = self.write_catalog([
            {'segment_id': 'a', 'source': 'Hi', 'target': ''},
            {'segment_id': 'b', 'source': 'Bye', 'target': ''},
        ])
        self.write_review([[digest, 'a', '你好'], [digest, 'b', 'PRIVATE \U0001F600']])
        output = self.root / 'out.jsonl'
        for extra in [('--dry-run',), ('--output', str(output))]:
            with self.subTest(mode=extra[0]):
                result = self.run_cli('--encoding', 'gbk', *extra)
                self.assertCleanFailure(result, 'CSV row 3: target cannot be encoded as gbk')
                self.assertNotIn('PRIVATE', result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertFalse(output.exists())

    def test_unknown_encoding_name_is_a_clean_error(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'Hi', 'target': ''}])
        self.write_review([[digest, 'a', '你好']])
        result = self.run_cli('--dry-run', '--encoding', 'no-such-codec')
        self.assertCleanFailure(result, 'unknown encoding: no-such-codec')

    def test_gbk_review_csv_bytes_are_rejected_before_import(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'Hi', 'target': ''}])
        # Review CSVs must be UTF-8; a reviewer saving as GBK must not be silently misread.
        self.review.write_bytes(f'current_sha256,segment_id,reviewed_target\r\n{digest},a,'.encode('ascii') + '你好'.encode('gbk') + b'\r\n')
        result = self.run_cli('--dry-run', '--encoding', 'gbk')
        self.assertCleanFailure(result, "'utf-8' codec can't decode")


class DuplicateIdTests(ReviewCliCase):
    ROW = {'current_sha256': 'hash', 'segment_id': 'a', 'reviewed_target': '你好'}

    def test_duplicate_catalog_ids_are_rejected(self):
        for records in [
            [{'segment_id': 'a', 'source': 'Hi'}, {'segment_id': 'a', 'source': 'Bye'}],
            [{'segment_id': 1, 'source': 'Hi'}, {'segment_id': '1', 'source': 'Bye'}],
        ]:
            with self.subTest(ids=[record['segment_id'] for record in records]):
                with self.assertRaisesRegex(ValueError, 'duplicate segment ID in catalog'):
                    apply_review(records, [], 'hash')

    def test_missing_catalog_ids_fall_back_to_unique_index_keys(self):
        records = [{'source': 'Hi'}, {'segment_id': '', 'source': 'Bye'}, {'segment_id': None, 'source': 'Yo'}]
        output, count = apply_review(records, [], 'hash')
        self.assertEqual((len(output), count), (3, 0))

    def test_duplicate_review_rows_report_second_row(self):
        records = [{'segment_id': 'a', 'source': 'Hi', 'target': ''}]
        for second_target in ['你好', '', '再见']:
            rows = [dict(self.ROW), dict(self.ROW, reviewed_target=second_target)]
            with self.subTest(second=second_target):
                with self.assertRaisesRegex(ValueError, 'CSV row 3: unknown or duplicate review segment ID'):
                    apply_review(records, rows, 'hash')

    def test_pending_row_still_claims_its_id(self):
        records = [{'segment_id': 'a', 'source': 'Hi', 'target': ''}]
        rows = [dict(self.ROW, reviewed_target=''), dict(self.ROW)]
        with self.assertRaisesRegex(ValueError, 'CSV row 3: unknown or duplicate'):
            apply_review(records, rows, 'hash')

    def test_ids_are_compared_exactly(self):
        records = [{'segment_id': 'a', 'source': 'Hi', 'target': ''}, {'segment_id': 'A', 'source': 'Yo', 'target': ''}]
        rows = [dict(self.ROW), dict(self.ROW, segment_id='A', reviewed_target='哟')]
        output, count = apply_review(records, rows, 'hash')
        self.assertEqual(count, 2)
        with self.assertRaisesRegex(ValueError, 'CSV row 2: unknown or duplicate'):
            apply_review(records, [dict(self.ROW, segment_id='a ')], 'hash')

    def test_cli_duplicate_catalog_ids(self):
        self.write_catalog([{'segment_id': 'a', 'source': 'Hi'}, {'segment_id': 'a', 'source': 'Bye'}])
        self.write_review([])
        self.assertCleanFailure(self.run_cli('--dry-run'), 'duplicate segment ID in catalog')

    def test_cli_duplicate_review_rows_write_nothing(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'Hi', 'target': ''}])
        self.write_review([[digest, 'a', '你好'], [], [digest, 'a', '你好']])
        output = self.root / 'out.jsonl'
        result = self.run_cli('--output', str(output))
        self.assertCleanFailure(result, 'CSV row 4: unknown or duplicate review segment ID')
        self.assertFalse(output.exists())

    def test_cli_duplicate_column_names(self):
        digest = self.write_catalog([{'segment_id': 'a', 'source': 'Hi', 'target': ''}])
        self.write_review([[digest, 'a', '你好', '再见']], header=HEADER + ['reviewed_target'])
        self.assertCleanFailure(self.run_cli('--dry-run'), 'duplicate CSV column names')


if __name__ == '__main__':
    unittest.main()
