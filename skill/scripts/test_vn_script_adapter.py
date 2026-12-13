import codecs
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import vn_script_adapter
from vn_script_adapter import _segment, apply_records, extract_records, verify_roundtrip

EXAMPLES = Path(__file__).resolve().parents[2] / 'examples' / 'script-adapters'


def _sources(records):
    return [record['source'] for record in records]


class RenpySegmentTests(unittest.TestCase):
    def assertSegment(self, line, expected):
        span = _segment('renpy', line)
        self.assertEqual(line[span[0]:span[1]] if span else None, expected, line)

    def test_dialogue_variants(self):
        self.assertSegment('    e "Hello {name}\\n"', 'Hello {name}\\n')
        self.assertSegment('    "ナレーション"', 'ナレーション')
        self.assertSegment('    e happy "嬉しい"', '嬉しい')
        self.assertSegment('    e happy @ sad "複雑"', '複雑')
        self.assertSegment('    "アイリーン" "こんにちは"', 'こんにちは')
        self.assertSegment('    e "待って" with vpunch  # shake', '待って')
        self.assertSegment('    extend "続き"', '続き')
        self.assertSegment('    e "He said \\"hi\\""', 'He said \\"hi\\"')

    def test_menu_choices_and_string_translations(self):
        self.assertSegment('        "選ぶ":', '選ぶ')
        self.assertSegment('        "選択肢" if seen_a:', '選択肢')
        self.assertSegment('    new "开始"', '开始')
        self.assertSegment('    textbutton _("スタート") action Start()', 'スタート')
        self.assertSegment('    $ title = _("第一章")', '第一章')

    def test_non_dialogue_strings_are_left_alone(self):
        for line in (
            '    voice "v001.ogg"',
            '    play music "bgm.ogg"',
            '    old "Start"',
            '    # e "comment"',
            '    $ renpy.notify("x")',
            '    define e = Character("Eileen")',
            '    show eileen happy',
            '    jump "x"',
        ):
            self.assertSegment(line, None)


class KagBlockTests(unittest.TestCase):
    def test_kirikiri_skips_iscript_blocks(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            (root / 'a.ks').write_text('[iscript]\nf.x = "テスト";\n[endscript]\n本文です。[p]\n', encoding='utf-8')
            self.assertEqual(_sources(extract_records(root, 'kirikiri')), ['本文です。[p]'])

    def test_tyrano_example_skips_tags_speakers_comments_and_scripts(self):
        records = extract_records(EXAMPLES / 'tyrano' / 'data' / 'scenario', 'tyrano')
        self.assertEqual(_sources(records), [
            'こんにちは、[emb exp="f.name"]さん。[p]',
            '今日はいい天気だね。[l][r]',
            '散歩に行こう。[p]',
        ])

    def test_tyrano_single_line_block_comment(self):
        self.assertIsNone(_segment('tyrano', '/* メモ */'))


class ArtemisTests(unittest.TestCase):
    def test_example_extracts_names_and_text_only(self):
        records = extract_records(EXAMPLES / 'artemis', 'artemis')
        self.assertEqual(_sources(records), ['アイ', 'おはよう。', '今日も一日がんばろう。'])

    def test_tags_and_keyed_values_are_not_text(self):
        for line in ('{"rt2"},', 'linknext = "block_00001",', 'astver = 2.0', '-- "comment"'):
            self.assertIsNone(_segment('artemis', line), line)


class RoundTripTests(unittest.TestCase):
    def _roundtrip(self, engine, source_root):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            output = Path(folder) / 'out'
            records = extract_records(source_root, engine)
            self.assertTrue(records)
            for record in records:
                record['target'] = record['source']
            result = apply_records(source_root, records, output)
            self.assertEqual(result['source_files_changed'], 0)
            for relative in result['files']:
                self.assertEqual((output / relative).read_bytes(), (source_root / relative).read_bytes(), relative)

    def test_identity_apply_is_byte_exact_for_every_example(self):
        for engine, folder in (
            ('renpy', EXAMPLES / 'renpy'),
            ('nscripter', EXAMPLES / 'nscripter'),
            ('tyrano', EXAMPLES / 'tyrano' / 'data' / 'scenario'),
            ('artemis', EXAMPLES / 'artemis'),
        ):
            with self.subTest(engine=engine):
                self._roundtrip(engine, folder)

    def test_translation_keeps_bom_crlf_and_cp932(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            source, output = root / 'src', root / 'out'
            source.mkdir()
            (source / 'bom.ks').write_bytes(codecs.BOM_UTF8 + 'こんにちは[p]\r\n'.encode('utf-8'))
            (source / 'sjis.ks').write_bytes('さようなら[p]\r\n'.encode('cp932'))
            records = {record['path']: record for record in extract_records(source, 'kirikiri')}
            self.assertEqual(records['sjis.ks']['encoding'], 'cp932')
            records['bom.ks']['target'] = '你好[p]'
            records['sjis.ks']['target'] = 'さよなら[p]'
            apply_records(source, records.values(), output)
            self.assertEqual((output / 'bom.ks').read_bytes(), codecs.BOM_UTF8 + '你好[p]\r\n'.encode('utf-8'))
            self.assertEqual((output / 'sjis.ks').read_bytes(), 'さよなら[p]\r\n'.encode('cp932'))

    def test_apply_rejects_drift_quotes_multiline_and_unsafe_paths(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            source, output = root / 'src', root / 'out'
            source.mkdir()
            script = source / 'script.rpy'
            script.write_text('    e "こんにちは"\n', encoding='utf-8')
            record = extract_records(source, 'renpy')[0]
            cases = {
                'unescaped quote': dict(record, target='say "hi"'),
                'multiline': dict(record, target='a\nb'),
                'unsafe translation path': dict(record, path='../escape.rpy', target='x'),
                'translation is empty': dict(record, target=''),
            }
            for message, bad in cases.items():
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    apply_records(source, [bad], output)
            with self.assertRaisesRegex(ValueError, 'output root must be outside'):
                apply_records(source, [dict(record, target='x')], source / 'nested')
            script.write_text('    e "変更済み"\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'source drift'):
                apply_records(source, [dict(record, target='你好')], output)

    def test_cli_refuses_output_inside_source(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            (root / 'a.ks').write_text('本文\n', encoding='utf-8')
            command = [sys.executable, '-B', '-X', 'utf8', str(Path(__file__).with_name('vn_script_adapter.py')),
                       'extract', str(root), '--engine', 'kirikiri', '--output', str(root / 'out.jsonl')]
            result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / 'out.jsonl').exists())


# cp932 "≒" encoded through the NEC row-13 duplicate; plain re-encoding turns 87 90 into 81 E0.
NEC_NEARLY_EQUAL = b'\x87\x90'


class LegacyBytePreservationTests(unittest.TestCase):
    def test_untouched_cp932_lines_keep_nec_duplicate_bytes(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            source, output = root / 'src', root / 'out'
            source.mkdir()
            original = b'*start\r\n;' + NEC_NEARLY_EQUAL + b' memo\r\n' + 'こんにちは[p]'.encode('cp932') + b'\r\n'
            (source / 'scene.ks').write_bytes(original)
            record = extract_records(source, 'kirikiri')[0]
            apply_records(source, [dict(record, target='さようなら[p]')], output)
            expected = original.replace('こんにちは'.encode('cp932'), 'さようなら'.encode('cp932'))
            self.assertEqual((output / 'scene.ks').read_bytes(), expected)


class VerifyTests(unittest.TestCase):
    def test_every_example_passes_identity_and_probe(self):
        for engine, folder in (
            ('renpy', EXAMPLES / 'renpy'),
            ('nscripter', EXAMPLES / 'nscripter'),
            ('tyrano', EXAMPLES / 'tyrano' / 'data' / 'scenario'),
            ('artemis', EXAMPLES / 'artemis'),
        ):
            with self.subTest(engine=engine):
                report = verify_roundtrip(folder, engine)
                self.assertEqual(report['status'], 'PASS', report['failures'])
                self.assertTrue(report['probe'])
                self.assertTrue(all(item['identity'] == 'IDENTICAL' for item in report['files'] if item['segments']))

    def test_cp932_with_nec_symbols_passes(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            (root / 'scene.ks').write_bytes(b';' + NEC_NEARLY_EQUAL + b'\r\n' + 'こんにちは[p]'.encode('cp932') + b'\r\n')
            report = verify_roundtrip(root, 'kirikiri')
            self.assertEqual(report['status'], 'PASS', report['failures'])
            self.assertEqual(report['files'][0]['encoding'], 'cp932')

    def test_identity_mismatch_is_reported_with_offset(self):
        real_apply = vn_script_adapter.apply_records

        def corrupting_apply(source_root, records, output_root, **kwargs):
            result = real_apply(source_root, records, output_root, **kwargs)
            target = Path(output_root) / result['files'][0]
            target.write_bytes(target.read_bytes().replace(b'\r\n', b'\n'))
            return result

        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            (root / 'a.ks').write_bytes('本文です。[p]\r\n'.encode('utf-8'))
            with mock.patch.object(vn_script_adapter, 'apply_records', corrupting_apply):
                report = verify_roundtrip(root, 'kirikiri', probe=False)
            self.assertEqual(report['status'], 'FAIL')
            self.assertEqual(report['files'][0]['identity'], 'MISMATCH')
            self.assertEqual(report['failures'][0]['offset'], len('本文です。[p]'.encode('utf-8')))

    def test_probe_flags_segments_lost_after_apply(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            (root / 'a.ks').write_text('本文です。[p]\n', encoding='utf-8')
            # A target that the KiriKiri adapter treats as a tag line disappears on re-extraction.
            with mock.patch.object(vn_script_adapter, '_probe_target', lambda index: '[p]'):
                report = verify_roundtrip(root, 'kirikiri')
            self.assertEqual(report['status'], 'FAIL')
            self.assertEqual(report['failures'], [{'check': 'probe', 'segment_id': 'a.ks:1', 'reason': 'segment no longer extracted after apply'}])
            self.assertEqual(report['files'][0]['status'], 'FAIL')

    def test_files_without_segments_are_listed(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            (root / 'tags.ks').write_text('*start\n[cm]\n', encoding='utf-8')
            report = verify_roundtrip(root, 'kirikiri')
            self.assertEqual(report['status'], 'NO_SEGMENTS')
            self.assertEqual(report['files'][0]['identity'], 'NO_SEGMENTS')

    def test_cli_writes_report_and_leaves_source_untouched(self):
        with tempfile.TemporaryDirectory(prefix='vn-adapter-') as folder:
            root = Path(folder)
            source = root / 'src'
            source.mkdir()
            (source / 'a.ks').write_text('本文です。[p]\n', encoding='utf-8')
            before = sorted(path.name for path in source.iterdir())
            script = str(Path(__file__).with_name('vn_script_adapter.py'))
            base = [sys.executable, '-B', '-X', 'utf8', script, 'verify', str(source), '--engine', 'kirikiri']
            inside = subprocess.run(base + ['--report', str(source / 'r.json')], capture_output=True, text=True, encoding='utf-8')
            self.assertNotEqual(inside.returncode, 0)
            result = subprocess.run(base + ['--report', str(root / 'r.json')], capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('status=PASS', result.stdout)
            self.assertEqual(json.loads((root / 'r.json').read_text(encoding='utf-8'))['status'], 'PASS')
            self.assertEqual(sorted(path.name for path in source.iterdir()), before)


if __name__ == '__main__':
    unittest.main()
