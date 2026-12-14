"""The checker image toolchain and the React transition seed stay one exact, patched lock."""
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'demo'), str(ROOT / 'demo/app'), str(ROOT / 'demo/tests')]
CHECKER = ROOT / 'demo/factory/checker-tools'
REACT = ROOT / 'demo/factory/transitions/react'
# First patched 8.3.x release for GHSA-p4f5-76q4-ffq7 (CVE-2026-140097).
VITE_FLOOR = (8, 3, 7)
DIGEST_REF_RE = re.compile(r'^(?:sha256:[0-9a-f]{64}|[a-z0-9.-]+/[a-z0-9._/-]+@sha256:[0-9a-f]{64})$')


def load(folder, name):
    return json.loads((folder / name).read_text())


def release(version):
    """An exact x.y.z release as integers; anything else (ranges, prereleases) fails the test."""
    parts = version.split('.')
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise AssertionError('not an exact release: ' + version)
    return tuple(int(part) for part in parts)


class WebToolchainLockTests(unittest.TestCase):
    def test_transition_seed_declares_the_checker_dependencies(self):
        self.assertEqual(load(CHECKER, 'package.json')['dependencies'],
                         load(REACT, 'package.json')['dependencies'])

    def test_locks_are_identical_apart_from_the_root_package_name(self):
        checker, react = load(CHECKER, 'package-lock.json'), load(REACT, 'package-lock.json')
        for lock in (checker, react):
            lock.pop('name')
            lock['packages'][''].pop('name')
        self.assertEqual(checker, react)

    def test_vite_is_pinned_exactly_to_a_patched_release(self):
        for folder in (CHECKER, REACT):
            with self.subTest(folder=folder.name):
                declared = load(folder, 'package.json')['dependencies']['vite']
                locked = load(folder, 'package-lock.json')['packages']['node_modules/vite']['version']
                self.assertEqual(declared, locked)
                self.assertGreaterEqual(release(locked), VITE_FLOOR)

    def test_checker_image_is_single_source_of_truth_and_digest_pinned(self):
        from factory.product_checks import CHECKER_IMAGE
        import qualify_chromium
        self.assertRegex(CHECKER_IMAGE, DIGEST_REF_RE)
        self.assertEqual(qualify_chromium.IMAGE, CHECKER_IMAGE)


if __name__ == '__main__':
    unittest.main()
