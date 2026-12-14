"""The checker image toolchain and the React transition seed stay one exact, patched lock."""
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'demo'), str(ROOT / 'demo/app'), str(ROOT / 'demo/tests')]
CHECKER = ROOT / 'demo/factory/checker-tools'
REACT = ROOT / 'demo/factory/transitions/react'
DOCKERFILE = CHECKER / 'Dockerfile'
# First patched 8.3.x release for GHSA-p4f5-76q4-ffq7 (CVE-2026-140097).
VITE_FLOOR = (8, 3, 7)
DIGEST_REF_RE = re.compile(r'^(?:sha256:[0-9a-f]{64}|[a-z0-9.-]+/[a-z0-9._/-]+@sha256:[0-9a-f]{64})$')
BASE_FROM_RE = re.compile(r'^FROM mcr\.microsoft\.com/playwright@sha256:[0-9a-f]{64}$')
BASE_TAG_RE = re.compile(r'^# mcr\.microsoft\.com/playwright:v(\d+\.\d+\.\d+)-noble\b')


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

    def test_playwright_base_image_is_digest_pinned_and_matches_the_npm_pin(self):
        lines = DOCKERFILE.read_text().splitlines()
        bases = [index for index, line in enumerate(lines) if line.startswith('FROM mcr.microsoft.com/playwright')]
        self.assertEqual(len(bases), 1)
        self.assertRegex(lines[bases[0]], BASE_FROM_RE)
        tag = BASE_TAG_RE.match(lines[bases[0] - 1])
        self.assertIsNotNone(tag, 'the base image FROM needs its vX.Y.Z-noble tag comment right above it')
        version = tag.group(1)
        release(version)
        for folder in (CHECKER, REACT):
            with self.subTest(folder=folder.name):
                self.assertEqual(load(folder, 'package.json')['dependencies']['playwright'], version)
                packages = load(folder, 'package-lock.json')['packages']
                for name in ('node_modules/playwright', 'node_modules/playwright-core'):
                    self.assertEqual(packages[name]['version'], version, name)


class ChromiumFloorTests(unittest.TestCase):
    def setUp(self):
        import qualify_chromium
        self.at_least = qualify_chromium.chromium_at_least
        self.floor = qualify_chromium.MIN_CHROMIUM

    def test_floor_is_the_first_build_with_the_security_fixes(self):
        self.assertEqual(self.floor, (159, 0, 8154, 58))

    def test_versions_at_or_above_the_floor_pass(self):
        for version in ('159.0.8154.58', '160.0.8195.19', '159.0.8154.100'):
            with self.subTest(version=version):
                self.assertTrue(self.at_least(version))

    def test_versions_below_the_floor_fail(self):
        for version in ('159.0.8154.57', '158.0.8127.107', '99.0.9999.999'):
            with self.subTest(version=version):
                self.assertFalse(self.at_least(version))

    def test_malformed_versions_fail_closed(self):
        for version in ('', None, '159.0.8154', '159.0.8154.58-beta', 'a.b.c.d', ' 159.0.8154.58',
                        '159.0.8154.58\n', '160.0.8195.19.1', '١٦٠.0.8195.19', 160, ['160', '0', '0', '0']):
            with self.subTest(version=version):
                self.assertFalse(self.at_least(version))

    def test_qualification_refuses_a_browser_below_the_floor_and_still_cleans_up(self):
        import qualify_chromium
        for browser in ('158.0.8127.107', None):
            calls = []

            def run(command, **kwargs):
                calls.append(command)
                stdout = json.dumps({'browser': browser}) if command[1] == 'run' else ''
                return subprocess.CompletedProcess(command, 0, stdout, '')

            with self.subTest(browser=browser), mock.patch.object(qualify_chromium.subprocess, 'run', run):
                with self.assertRaisesRegex(RuntimeError, '^browser_below_floor: '):
                    qualify_chromium.main()
                self.assertEqual([command[:3] for command in calls],
                                 [['docker', 'run', '--rm'], ['docker', 'rm', '-f']])


if __name__ == '__main__':
    unittest.main()
