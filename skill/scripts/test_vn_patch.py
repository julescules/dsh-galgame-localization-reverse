import hashlib
from pathlib import Path
import tempfile
import unittest

from vn_patch import apply, build, rollback, verify


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class PatchLifecycleTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix='vn-patch-')
        root = Path(self._temp.name)
        self.game, self.payload, self.pkg = root / 'game', root / 'payload', root / 'pkg'
        (self.game / 'data').mkdir(parents=True)
        (self.payload / 'data').mkdir(parents=True)
        (self.game / 'data' / 'scene.ks').write_bytes(b'original')
        (self.game / 'keep.bin').write_bytes(b'untouched')
        (self.payload / 'data' / 'scene.ks').write_bytes(b'translated')
        (self.payload / 'data' / 'font.ttf').write_bytes(b'new font')
        self.before = {path.relative_to(self.game).as_posix(): _sha(path) for path in self.game.rglob('*') if path.is_file()}

    def tearDown(self):
        self._temp.cleanup()

    def _state(self):
        return {path.relative_to(self.game).as_posix(): _sha(path) for path in self.game.rglob('*') if path.is_file()}

    def test_build_apply_verify_rollback_restores_exact_bytes(self):
        manifest = build(str(self.game), str(self.payload), str(self.pkg))
        self.assertEqual(sorted(entry['action'] for entry in manifest['entries']), ['add', 'replace'])
        self.assertEqual(verify(str(self.pkg), str(self.game))['overall'], 'CLEAN')
        self.assertEqual(apply(str(self.pkg), str(self.game))['status'], 'APPLIED')
        self.assertEqual(verify(str(self.pkg), str(self.game))['overall'], 'APPLIED')
        self.assertEqual((self.game / 'data' / 'scene.ks').read_bytes(), b'translated')
        result = rollback(str(self.pkg), str(self.game))
        self.assertEqual(result['status'], 'ROLLED_BACK')
        self.assertEqual(self._state(), self.before)

    def test_apply_refuses_wrong_baseline_without_touching_files(self):
        build(str(self.game), str(self.payload), str(self.pkg))
        (self.game / 'data' / 'scene.ks').write_bytes(b'other version')
        drifted = self._state()
        result = apply(str(self.pkg), str(self.game))
        self.assertEqual(result['status'], 'ABORTED')
        self.assertTrue(any('baseline mismatch' in problem for problem in result['problems']))
        self.assertEqual(self._state(), drifted)
        self.assertEqual(verify(str(self.pkg), str(self.game))['overall'], 'MIXED/DRIFT')

    def test_existing_add_target_needs_force(self):
        build(str(self.game), str(self.payload), str(self.pkg))
        (self.game / 'data' / 'font.ttf').write_bytes(b'user font')
        self.assertEqual(apply(str(self.pkg), str(self.game))['status'], 'ABORTED')

    def test_rollback_keeps_added_files_the_user_changed(self):
        build(str(self.game), str(self.payload), str(self.pkg))
        apply(str(self.pkg), str(self.game))
        (self.game / 'data' / 'font.ttf').write_bytes(b'edited after apply')
        result = rollback(str(self.pkg), str(self.game))
        self.assertEqual(result['status'], 'PARTIAL')
        self.assertTrue((self.game / 'data' / 'font.ttf').exists())
        self.assertEqual((self.game / 'data' / 'scene.ks').read_bytes(), b'original')

    def test_rollback_before_apply_is_a_no_op(self):
        build(str(self.game), str(self.payload), str(self.pkg))
        self.assertEqual(rollback(str(self.pkg), str(self.game))['status'], 'NO_ROLLBACK')
        self.assertEqual(self._state(), self.before)


if __name__ == '__main__':
    unittest.main()
