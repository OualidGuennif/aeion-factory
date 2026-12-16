"""Fail-closed stdlib loader for aeion-factory declarative formulas and product packs.

Spec: knowledge/components/factory-architecture.md
"""
import hashlib
import os
from pathlib import Path
import re
import stat
import tomllib

FORMULA_SCHEMA = "aeion-formula/v1"
PACK_SCHEMA = "aeion-pack/v1"
MAX_FILE_BYTES = 65_536
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?$")
FACTORY_CONTROL_HANDLERS = {
    "freeze_feature_contract",
    "run_protected_checks",
    "publish_frozen_branch",
}
PROTECTED_PACK_PREFIXES = (
    "demo/factory/packs/",
    "demo/factory/formulas/",
)


class FormulaPackError(ValueError):
    """Fail-closed error raised whenever a factory formula or product pack cannot be trusted."""


def _validate_rel_parts(rel_path, label):
    if not isinstance(rel_path, str) or not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        raise FormulaPackError(f"{label}:invalid_relative_path")
    parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise FormulaPackError(f"{label}:path_traversal")
    return parts


def _read_confined_bytes(base_dir, rel_parts, label):
    """Read a regular UTF-8-bounded file strictly inside base_dir without following symlinks."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_dir = getattr(os, "O_DIRECTORY", 0)
    try:
        cur_fd = os.open(os.fspath(base_dir), os.O_RDONLY | o_dir | nofollow)
    except OSError:
        raise FormulaPackError(f"{label}:base_unreadable") from None

    try:
        for seg in rel_parts[:-1]:
            try:
                nxt_fd = os.open(seg, os.O_RDONLY | o_dir | nofollow, dir_fd=cur_fd)
            except OSError:
                raise FormulaPackError(f"{label}:segment_refused:{seg}") from None
            os.close(cur_fd)
            cur_fd = nxt_fd
        try:
            file_fd = os.open(rel_parts[-1], os.O_RDONLY | nofollow, dir_fd=cur_fd)
        except OSError:
            raise FormulaPackError(f"{label}:file_refused:{rel_parts[-1]}") from None
    finally:
        os.close(cur_fd)

    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise FormulaPackError(f"{label}:not_regular_file")
        if st.st_size > MAX_FILE_BYTES:
            raise FormulaPackError(f"{label}:file_too_large")
        with os.fdopen(file_fd, "rb") as stream:
            file_fd = -1
            data = stream.read(MAX_FILE_BYTES + 1)
    finally:
        if file_fd >= 0:
            os.close(file_fd)

    if len(data) > MAX_FILE_BYTES or b"\0" in data:
        raise FormulaPackError(f"{label}:file_unsafe")
    return data


def compile_formula(factory_root, rel_path="formulas/feature-delivery.toml"):
    """Compile and verify an aeion-formula/v1 TOML file strictly inside factory_root."""
    parts = _validate_rel_parts(rel_path, "formula")
    raw = _read_confined_bytes(Path(factory_root), parts, f"formula:{rel_path}")
    try:
        doc = tomllib.loads(raw.decode("utf-8"))
    # ValueError covers TOMLDecodeError, UnicodeDecodeError and the int_max_str_digits (4300) limit.
    except (ValueError, RecursionError):
        raise FormulaPackError(f"formula:{rel_path}:invalid_toml") from None

    if doc.get("schema") != FORMULA_SCHEMA:
        raise FormulaPackError("formula_schema_invalid")
    fid = doc.get("id")
    version = doc.get("version")
    if not isinstance(fid, str) or not ID_RE.fullmatch(fid):
        raise FormulaPackError("formula_id_invalid")
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        raise FormulaPackError("formula_version_invalid")
    policy = doc.get("policy", {})
    if not isinstance(policy, dict):
        raise FormulaPackError("formula_policy_invalid")

    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        raise FormulaPackError("formula_steps_empty")

    by_id = {}
    for step in steps:
        if not isinstance(step, dict):
            raise FormulaPackError("formula_step_not_table")
        sid = step.get("id")
        if not isinstance(sid, str) or not ID_RE.fullmatch(sid) or sid in by_id:
            raise FormulaPackError(f"formula_step_id_invalid:{sid!r}")
        kind = step.get("kind")
        if kind not in ("control", "work"):
            raise FormulaPackError(f"formula_step_kind_invalid:{sid}")
        if kind == "control":
            handler = step.get("handler")
            if not isinstance(handler, str) or handler not in FACTORY_CONTROL_HANDLERS:
                raise FormulaPackError(f"formula_unknown_handler:{handler!r}")
        else:
            if "handler" in step:
                raise FormulaPackError(f"formula_work_handler_forbidden:{sid}")
            target = step.get("target")
            if not isinstance(target, str) or not target:
                raise FormulaPackError(f"formula_step_field_invalid:{sid}:target")
            if not isinstance(step.get("read_only"), bool):
                raise FormulaPackError(f"formula_step_field_invalid:{sid}:read_only")
        needs = step.get("needs", [])
        if not isinstance(needs, list) or not all(isinstance(n, str) for n in needs):
            raise FormulaPackError(f"formula_step_needs_invalid:{sid}")
        by_id[sid] = step

    indeg = {sid: 0 for sid in by_id}
    edges = {sid: [] for sid in by_id}
    for sid, step in by_id.items():
        for dep in step.get("needs", []):
            if dep not in by_id:
                raise FormulaPackError(f"formula_unknown_dependency:{sid}->{dep}")
            edges[dep].append(sid)
            indeg[sid] += 1

    # Kahn topological sort grouped into parallel execution waves.
    frontier = sorted(sid for sid, d in indeg.items() if d == 0)
    stages = []
    seen = 0
    while frontier:
        stages.append(list(frontier))
        seen += len(frontier)
        next_wave = []
        for cur in frontier:
            for nxt in edges[cur]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    next_wave.append(nxt)
        frontier = sorted(next_wave)
    if seen != len(by_id):
        raise FormulaPackError("formula_dependency_cycle")

    handlers = {s.get("handler") for s in steps if s.get("kind") == "control"}
    if not FACTORY_CONTROL_HANDLERS.issubset(handlers):
        raise FormulaPackError("formula_missing_mandatory_control_gates")
    gate = {}
    for handler in sorted(FACTORY_CONTROL_HANDLERS):
        matches = [sid for sid, s in by_id.items() if s["kind"] == "control" and s.get("handler") == handler]
        if len(matches) != 1:
            raise FormulaPackError(f"formula_control_gate_count:{handler}")
        gate[handler] = matches[0]
    freeze = gate["freeze_feature_contract"]
    checks = gate["run_protected_checks"]
    publish = gate["publish_frozen_branch"]

    # Transitive ancestors, filled wave by wave so every dependency is already resolved.
    ancestors = {}
    for wave in stages:
        for sid in wave:
            ancestors[sid] = set()
            for dep in by_id[sid].get("needs", []):
                ancestors[sid] |= {dep} | ancestors[dep]

    if by_id[freeze].get("needs") or any(freeze not in ancestors[sid] for sid in by_id if sid != freeze):
        raise FormulaPackError("formula_freeze_not_root")
    for sid in sorted(by_id):
        step = by_id[sid]
        if step["kind"] == "work" and step.get("read_only") is not True and sid not in ancestors[checks]:
            raise FormulaPackError(f"formula_write_after_protected_checks:{sid}")

    reviewers = [
        s["id"]
        for s in steps
        if s.get("kind") == "work"
        and str(s.get("target", "")).startswith("reviewer:")
        and s.get("read_only") is True
    ]
    if len(reviewers) < 2:
        raise FormulaPackError("formula_requires_two_read_only_reviewers")
    for sid in reviewers:
        if checks not in ancestors[sid]:
            raise FormulaPackError(f"formula_review_before_protected_checks:{sid}")

    for sid in sorted(by_id):
        if sid != publish and sid not in ancestors[publish]:
            raise FormulaPackError(f"formula_publish_not_final:{sid}")
    if not set(reviewers).issubset(set(by_id[publish].get("needs", []))):
        raise FormulaPackError("formula_publish_must_depend_on_both_reviewers")

    return {
        "schema": FORMULA_SCHEMA,
        "id": fid,
        "version": version,
        "path": rel_path,
        "policy": dict(policy),
        "stages": stages,
        "steps": steps,
        "formula_sha256": hashlib.sha256(raw).hexdigest(),
    }


def load_product_pack(factory_root, pack_id="product-web-postgres"):
    """Load, validate, and fingerprint demo/factory/packs/<pack_id>/pack.toml."""
    if not isinstance(pack_id, str) or not ID_RE.fullmatch(pack_id):
        raise FormulaPackError(f"pack_id_invalid:{pack_id!r}")
    root = Path(factory_root)
    raw = _read_confined_bytes(root, ["packs", pack_id, "pack.toml"], f"pack:{pack_id}")
    try:
        doc = tomllib.loads(raw.decode("utf-8"))
    # ValueError covers TOMLDecodeError, UnicodeDecodeError and the int_max_str_digits (4300) limit.
    except (ValueError, RecursionError):
        raise FormulaPackError(f"pack:{pack_id}:invalid_toml") from None

    if doc.get("schema") != PACK_SCHEMA:
        raise FormulaPackError("pack_schema_invalid")
    if doc.get("id") != pack_id:
        raise FormulaPackError("pack_id_mismatch")
    version = doc.get("version")
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        raise FormulaPackError("pack_version_invalid")

    formulas_cfg = doc.get("formulas")
    if not isinstance(formulas_cfg, dict) or not isinstance(formulas_cfg.get("delivery"), str):
        raise FormulaPackError("pack_missing_delivery_formula")
    compiled_formula = compile_formula(root, formulas_cfg["delivery"])

    roles = doc.get("roles")
    if not isinstance(roles, dict):
        raise FormulaPackError("pack_roles_missing")
    author = roles.get("author")
    reviewer = roles.get("reviewer")
    publisher = roles.get("publisher")
    if not isinstance(author, dict) or author.get("can_push_main") is not False or author.get("can_merge") is not False or author.get("can_modify_packs") is not False:
        raise FormulaPackError("pack_author_boundary_weakened")
    families = reviewer.get("distinct_families") if isinstance(reviewer, dict) else None
    if not isinstance(reviewer, dict) or reviewer.get("read_only") is not True or not (type(families) is int and families >= 2):
        raise FormulaPackError("pack_reviewer_boundary_weakened")
    if not isinstance(publisher, dict) or publisher.get("requires_frozen_digest") is not True or publisher.get("can_merge") is not False:
        raise FormulaPackError("pack_publisher_boundary_weakened")

    product = doc.get("product")
    if not isinstance(product, dict):
        raise FormulaPackError("pack_product_missing")
    transitions = product.get("transitions")
    if not isinstance(transitions, list) or not transitions or not all(isinstance(t, str) and ID_RE.fullmatch(t) for t in transitions):
        raise FormulaPackError("pack_transitions_invalid")

    digest = hashlib.sha256()
    digest.update(b"pack.toml\0" + raw)
    digest.update(b"\0formula\0" + compiled_formula["formula_sha256"].encode("ascii"))
    transition_digests = {}
    for tr in sorted(transitions):
        tbytes = _read_confined_bytes(root, ["transitions", tr, "identity.json"], f"transition:{tr}")
        tdig = hashlib.sha256(tbytes).hexdigest()
        transition_digests[tr] = tdig
        digest.update(b"\0transition\0" + tr.encode("ascii") + b"\0" + tbytes)

    return {
        "schema": PACK_SCHEMA,
        "id": pack_id,
        "version": version,
        "description": str(doc.get("description", "")),
        "formula": compiled_formula,
        "formula_sha256": compiled_formula["formula_sha256"],
        "transitions": transition_digests,
        "roles": roles,
        "pack_sha256": digest.hexdigest(),
    }
