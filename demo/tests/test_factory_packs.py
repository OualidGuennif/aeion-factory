"""Unit and fail-closed security tests for aeion-factory declarative formulas and product packs."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

FACTORY_ROOT = Path(__file__).resolve().parents[1] / "factory"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from factory.agent_files import BuilderError, parse_files
from factory.artifact import validate_artifact
from factory.formula import FormulaPackError, compile_formula, load_product_pack
from factory.manifest import Catalog, ManifestError


class FactoryPacksTests(unittest.TestCase):
    def test_canonical_formula_and_product_pack_compile_with_parallel_reviewers(self):
        formula = compile_formula(FACTORY_ROOT)
        self.assertEqual(formula["id"], "feature-delivery")
        self.assertRegex(formula["formula_sha256"], r"^[0-9a-f]{64}$")
        self.assertIn(["reviewer_a", "reviewer_b"], formula["stages"])

        pack = load_product_pack(FACTORY_ROOT, "product-web-postgres")
        self.assertEqual(pack["id"], "product-web-postgres")
        self.assertEqual(pack["formula_sha256"], formula["formula_sha256"])
        self.assertEqual(sorted(pack["transitions"]), ["foundation", "harness", "postgres", "react"])
        self.assertRegex(pack["pack_sha256"], r"^[0-9a-f]{64}$")
        # Deterministic across repeated loads.
        self.assertEqual(pack["pack_sha256"], load_product_pack(FACTORY_ROOT, "product-web-postgres")["pack_sha256"])

    def _copy_factory_subset(self, dst):
        shutil.copytree(FACTORY_ROOT / "formulas", dst / "formulas")
        shutil.copytree(FACTORY_ROOT / "packs", dst / "packs")
        shutil.copytree(FACTORY_ROOT / "transitions", dst / "transitions")

    def test_pack_loader_rejects_symlinks_traversal_cycles_and_weakened_roles(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._copy_factory_subset(root)

            # 1. Symlink pack.toml refused via O_NOFOLLOW.
            pfile = root / "packs/product-web-postgres/pack.toml"
            ext = root / "outside-pack.toml"
            ext.write_bytes(pfile.read_bytes())
            pfile.unlink()
            pfile.symlink_to(ext)
            with self.assertRaises(FormulaPackError):
                load_product_pack(root, "product-web-postgres")

            # 2. Traversal '..' in delivery formula refused.
            pfile.unlink()
            pfile.write_text(ext.read_text().replace("formulas/feature-delivery.toml", "../outside.toml"), encoding="utf-8")
            with self.assertRaisesRegex(FormulaPackError, "path_traversal"):
                load_product_pack(root, "product-web-postgres")

            # 3. Weakened author boundary refused.
            pfile.write_text(ext.read_text().replace("can_push_main = false", "can_push_main = true"), encoding="utf-8")
            with self.assertRaisesRegex(FormulaPackError, "pack_author_boundary_weakened"):
                load_product_pack(root, "product-web-postgres")

            # 4. Dependency cycle in formula refused.
            pfile.write_bytes(ext.read_bytes())
            ffile = root / "formulas/feature-delivery.toml"
            orig_f = ffile.read_text(encoding="utf-8")
            ffile.write_text(
                orig_f.replace(
                    'id = "admit_freeze"\nkind = "control"',
                    'id = "admit_freeze"\nkind = "control"\nneeds = ["publish_pr"]',
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(FormulaPackError, "formula_dependency_cycle"):
                load_product_pack(root, "product-web-postgres")

            # 5. Dropping second reviewer refused.
            ffile.write_text(orig_f.replace('target = "reviewer:secondary"', 'target = "other"'), encoding="utf-8")
            with self.assertRaisesRegex(FormulaPackError, "formula_requires_two_read_only_reviewers"):
                load_product_pack(root, "product-web-postgres")

    def _mutate(self, text, edits):
        for old, new in edits:
            mutated = text.replace(old, new)
            self.assertNotEqual(mutated, text, old)
            text = mutated
        return text

    def test_formula_gate_order_is_enforced_by_reachability(self):
        before_publish = '[[steps]]\nid = "publish_pr"'
        reviewer_needs = 'needs = ["protected_checks"]\ntarget = "reviewer:'

        def insert(block):
            return (before_publish, block + "\n" + before_publish)

        cases = {
            "checks_after_publish_reviewers_skip_checks": ([
                ('needs = ["author_build"]\nhandler = "run_protected_checks"',
                 'needs = ["publish_pr"]\nhandler = "run_protected_checks"'),
                (reviewer_needs, 'needs = ["author_build"]\ntarget = "reviewer:'),
            ], "formula_review_before_protected_checks:reviewer_a"),
            "extra_publish_without_needs": ([
                insert('[[steps]]\nid = "publish_early"\nkind = "control"\nhandler = "publish_frozen_branch"\n'),
            ], "formula_control_gate_count:publish_frozen_branch"),
            "duplicate_freeze": ([
                insert('[[steps]]\nid = "admit_again"\nkind = "control"\nneeds = ["admit_freeze"]\n'
                       'handler = "freeze_feature_contract"\n'),
            ], "formula_control_gate_count:freeze_feature_contract"),
            "duplicate_protected_checks": ([
                insert('[[steps]]\nid = "checks_again"\nkind = "control"\nneeds = ["protected_checks"]\n'
                       'handler = "run_protected_checks"\n'),
            ], "formula_control_gate_count:run_protected_checks"),
            "writable_step_after_checks": ([
                insert('[[steps]]\nid = "author_fixup"\nkind = "work"\nneeds = ["protected_checks"]\n'
                       'target = "author"\nread_only = false\n'),
                (reviewer_needs, 'needs = ["author_fixup"]\ntarget = "reviewer:'),
            ], "formula_write_after_protected_checks:author_fixup"),
            "reviewer_skips_checks": ([
                ('needs = ["protected_checks"]\ntarget = "reviewer:secondary"',
                 'needs = ["author_build"]\ntarget = "reviewer:secondary"'),
            ], "formula_review_before_protected_checks:reviewer_b"),
            "dangling_read_only_step": ([
                insert('[[steps]]\nid = "lint_probe"\nkind = "work"\nneeds = ["protected_checks"]\n'
                       'target = "observer"\nread_only = true\n'),
            ], "formula_publish_not_final:lint_probe"),
            "second_root_work_step": ([
                insert('[[steps]]\nid = "scout"\nkind = "work"\ntarget = "author"\nread_only = false\n'),
                ('needs = ["prepare_acceptance"]', 'needs = ["prepare_acceptance", "scout"]'),
            ], "formula_freeze_not_root"),
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._copy_factory_subset(root)
            ffile = root / "formulas/feature-delivery.toml"
            orig_f = ffile.read_text(encoding="utf-8")
            for name, (edits, code) in cases.items():
                with self.subTest(name):
                    ffile.write_text(self._mutate(orig_f, edits), encoding="utf-8")
                    with self.assertRaisesRegex(FormulaPackError, f"^{code}$"):
                        compile_formula(root)
                    with self.assertRaisesRegex(FormulaPackError, f"^{code}$"):
                        load_product_pack(root, "product-web-postgres")

    def _contract_catalog(self, root):
        froot = root / "factory"
        froot.mkdir()
        self._copy_factory_subset(froot)
        specs = root / "features"
        specs.mkdir()
        arch = b"Approved architecture\n"
        (root / "ARCHITECTURE.md").write_bytes(arch)
        arch_sha = hashlib.sha256(arch).hexdigest()
        (specs / "001.md").write_text("# 001\nSpec\n", encoding="utf-8")
        raw = {
            "schema_version": 2,
            "count": 1,
            "architecture": "v1",
            "architecture_digest": arch_sha,
            "features": [{
                "id": "001", "file": "001.md", "title": "Init", "area": "foundation",
                "size": "S", "parallel": False, "phase": "P0", "tier": 3,
                "write_paths": ["demo/forum-app/"], "depends_on": [], "architecture_digest": arch_sha,
            }],
        }
        cat = Catalog(raw)
        cat.bind_contracts(specs, root / "ARCHITECTURE.md")
        return cat, froot

    def test_catalog_contract_invalidates_when_pack_or_formula_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cat, froot = self._contract_catalog(root)
            before_pack_contract = cat.contracts["001"]
            cat.bind_pack(froot, "product-web-postgres")
            self.assertNotEqual(cat.contracts["001"], before_pack_contract)
            self.assertTrue(cat.contract_current("001"))

            # Modifying feature-delivery.toml must invalidate the contract immediately.
            ffile = froot / "formulas/feature-delivery.toml"
            ffile.write_text(ffile.read_text(encoding="utf-8") + "\n# mutated\n", encoding="utf-8")
            self.assertFalse(cat.contract_current("001"))

    def test_ill_typed_formula_and_pack_values_fail_closed(self):
        handler = 'handler = "publish_frozen_branch"'
        reviewer_a_read_only = 'read_only = true\nmust_differ_from = ["author", "preparer"]\n'
        deep = "deep = " + "[" * 5000 + "]" * 5000 + "\n"
        huge_int = "big = 1" + "0" * 5000 + "\n"
        formula_cases = {
            "control_handler_list": ([(handler, "handler = []")], "formula_unknown_handler:\\[\\]"),
            "control_handler_table": ([(handler, "handler = {}")], "formula_unknown_handler:\\{\\}"),
            "control_handler_int": ([(handler, "handler = 1")], "formula_unknown_handler:1"),
            "work_step_handler": ([('target = "reviewer:primary"', 'target = "reviewer:primary"\n' + handler)],
                                  "formula_work_handler_forbidden:reviewer_a"),
            "work_target_list": ([('target = "author"', "target = []")],
                                 "formula_step_field_invalid:author_build:target"),
            "read_only_string": ([(reviewer_a_read_only, reviewer_a_read_only.replace("true", '"true"'))],
                                 "formula_step_field_invalid:reviewer_a:read_only"),
            "read_only_int": ([(reviewer_a_read_only, reviewer_a_read_only.replace("true", "1"))],
                              "formula_step_field_invalid:reviewer_a:read_only"),
            "policy_string": ([("[policy]\n", 'policy = "x"\n\n[policy_extra]\n')], "formula_policy_invalid"),
            "policy_int": ([("[policy]\n", "policy = 1\n\n[policy_extra]\n")], "formula_policy_invalid"),
            "deep_array": ([('schema = "aeion-formula/v1"\n', 'schema = "aeion-formula/v1"\n' + deep)],
                           "formula:formulas/feature-delivery.toml:invalid_toml"),
            "huge_int": ([('schema = "aeion-formula/v1"\n', 'schema = "aeion-formula/v1"\n' + huge_int)],
                         "formula:formulas/feature-delivery.toml:invalid_toml"),
        }
        pack_cases = {
            f"distinct_families_{value}": ([("distinct_families = 2", f"distinct_families = {value}")],
                                           "pack_reviewer_boundary_weakened")
            for value in ('"2"', "nan", "inf", "2.5", "true", "1", "-3", "[]")
        }
        pack_cases["deep_array"] = ([('schema = "aeion-pack/v1"\n', 'schema = "aeion-pack/v1"\n' + deep)],
                                    "pack:product-web-postgres:invalid_toml")
        pack_cases["huge_int"] = ([('schema = "aeion-pack/v1"\n', 'schema = "aeion-pack/v1"\n' + huge_int)],
                                  "pack:product-web-postgres:invalid_toml")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._copy_factory_subset(root)
            ffile = root / "formulas/feature-delivery.toml"
            pfile = root / "packs/product-web-postgres/pack.toml"
            orig = {ffile: ffile.read_text(encoding="utf-8"), pfile: pfile.read_text(encoding="utf-8")}
            for target, cases in ((ffile, formula_cases), (pfile, pack_cases)):
                for name, (edits, code) in cases.items():
                    with self.subTest(file=target.name, case=name):
                        for path, text in orig.items():
                            path.write_text(self._mutate(text, edits) if path == target else text, encoding="utf-8")
                        with self.assertRaisesRegex(FormulaPackError, f"^{code}$"):
                            load_product_pack(root, "product-web-postgres")

    def test_catalog_refuses_ill_typed_formula_and_pack_without_raising(self):
        with tempfile.TemporaryDirectory() as td:
            cat, froot = self._contract_catalog(Path(td))
            cat.bind_pack(froot, "product-web-postgres")
            self.assertTrue(cat.contract_current("001"))

            ffile = froot / "formulas/feature-delivery.toml"
            orig_f = ffile.read_text(encoding="utf-8")
            ffile.write_text(self._mutate(orig_f, [('handler = "publish_frozen_branch"', "handler = []")]), encoding="utf-8")
            self.assertFalse(cat.contract_current("001"))

            ffile.write_text(orig_f, encoding="utf-8")
            pfile = froot / "packs/product-web-postgres/pack.toml"
            pfile.write_text(
                self._mutate(pfile.read_text(encoding="utf-8"), [("distinct_families = 2", 'distinct_families = "2"')]),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ManifestError, "^contract_pack_invalid:pack_reviewer_boundary_weakened$"):
                cat.bind_pack(froot, "product-web-postgres")

    def test_candidate_workers_and_manifests_cannot_write_packs_or_formulas(self):
        # 1. Manifest refuses write_paths touching demo/factory/packs/ or demo/factory/formulas/.
        for bad_scope in ("demo/factory/packs/", "demo/factory/formulas/", "demo/factory/"):
            raw = {
                "schema_version": 2, "count": 1,
                "features": [{
                    "id": "001", "file": "001.md", "title": "Bad", "area": "x",
                    "size": "S", "parallel": False, "phase": "P0", "tier": 3,
                    "write_paths": [bad_scope], "depends_on": [],
                }],
            }
            with self.assertRaisesRegex(ManifestError, "invalid_write_paths"):
                Catalog(raw)

        # 2. agent_files.parse_files refuses pack/formula writes even under broad scope.
        with self.assertRaisesRegex(BuilderError, "builder_path_forbidden"):
            parse_files(
                {"files": [{"path": "demo/factory/packs/product-web-postgres/pack.toml", "content": "x"}]},
                ["demo/"],
            )
        with self.assertRaisesRegex(BuilderError, "builder_path_forbidden"):
            parse_files(
                {"files": [{"path": "demo/factory/formulas/feature-delivery.toml", "content": "x"}]},
                ["demo/"],
            )

        # 3. artifact.validate_artifact rejects git diff touching demo/factory/packs/.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)

            target = repo / "demo/factory/packs/product-web-postgres/pack.toml"
            target.parent.mkdir(parents=True)
            target.write_text("tampered\n", encoding="utf-8")
            verdict = validate_artifact(repo, ["demo/"])
            self.assertFalse(verdict["accepted"])
            self.assertEqual(verdict["rejected"][0]["reason"], "protected_factory_pack")


if __name__ == "__main__":
    unittest.main()
