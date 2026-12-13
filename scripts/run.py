#!/usr/bin/env python3
"""Runtime adapter for /input, /app/work and /app/output."""
from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from schematic import GENERATOR_VERSION, SpecError, build_document, extract_spec, read_json, sha256, write_json  # noqa: E402


def safe_input_file(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise SpecError(f"source path must be relative to input root: {relative!r}")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise SpecError(f"source path escapes input root: {relative}") from exc
    return candidate


def inventory_and_copy(input_root: Path, output: Path) -> list[dict]:
    records = []
    destination_root = output / "original" / "input"
    for path in sorted(input_root.rglob("*")):
        if path.is_symlink():
            records.append({"path": path.relative_to(input_root).as_posix(), "status": "skipped_symlink"})
            continue
        if not path.is_file():
            continue
        relative = path.relative_to(input_root)
        destination = destination_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        records.append({"path": relative.as_posix(), "bytes": path.stat().st_size, "sha256": sha256(path), "preserved_at": destination.relative_to(output).as_posix(), "status": "copied"})
    return records


def resolve_document(case: dict, args, input_root: Path, work: Path) -> dict:
    document = copy.deepcopy(case)
    spec_path = None
    if args.spec:
        spec_path = Path(args.spec).resolve()
    elif "schematic" in case:
        return document
    elif case.get("schematic_path"):
        spec_path = safe_input_file(input_root, case["schematic_path"])
    elif (work / "schematic.json").exists():
        spec_path = (work / "schematic.json").resolve()
    if spec_path is None:
        raise SpecError("No canonical schematic model. Provide case.schematic, case.schematic_path, --spec, or /app/work/schematic.json.")
    if not spec_path.is_file():
        raise SpecError(f"Canonical schematic model does not exist: {spec_path}")
    loaded = read_json(spec_path)
    document["schematic"] = extract_spec(loaded)
    if not document.get("edits") and loaded.get("edits"):
        document["edits"] = loaded["edits"]
    return document


def base_result(case: dict, inventory: list[dict]) -> dict:
    return {
        "case_id": copy.deepcopy(case.get("case_id")),
        "output_contract": copy.deepcopy(case.get("output_contract", {})),
        "status": "in_progress",
        "skill": {"name": "editable-relationship-schematic", "version": GENERATOR_VERSION},
        "files": [],
        "sources": [],
        "material_inventory": inventory,
        "limitations": [],
        "changes": {},
        "errors": [],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--input-root", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--spec", help="Canonical JSON prepared from the actual materials")
    args = parser.parse_args(argv)
    output, work = Path(args.output), Path(args.work)
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    case = {}
    inventory = []
    try:
        case = read_json(args.case)
        if not isinstance(case, dict):
            raise SpecError("case.json must contain an object")
        task_path = Path(args.task)
        if not task_path.is_file():
            raise SpecError(f"task.md does not exist: {task_path}")
        task_text = task_path.read_text(encoding="utf-8")
        if not task_text.strip():
            raise SpecError("task.md is empty")
        input_root = Path(args.input_root).resolve()
        if not input_root.is_dir():
            raise SpecError(f"input root does not exist: {input_root}")
        inventory = inventory_and_copy(input_root, output)
        write_json(output / "original" / "material_inventory.json", inventory)
        write_json(output / "result.json", base_result(case, inventory))
        document = resolve_document(case, args, input_root, work)
        missing = []
        for source in extract_spec(document).get("sources", []):
            try:
                source_path = safe_input_file(input_root, source.get("path", ""))
                if not source_path.is_file():
                    missing.append(source.get("path"))
            except SpecError:
                missing.append(source.get("path"))
        if missing:
            result = base_result(case, inventory)
            result.update({"status": "needs_input", "errors": [{"code": "missing_source_material", "paths": missing}], "limitations": ["A model was supplied, but one or more cited source files are unavailable; no figure was generated."]})
            write_json(output / "result.json", result)
            print(json.dumps({"status": result["status"], "missing_sources": missing}, ensure_ascii=False))
            return 3
        write_json(work / "resolved.case.json", document)
        result = build_document(document, output, export=True)
        result["material_inventory"] = inventory
        for record in inventory:
            if record.get("status") == "copied":
                result["files"].append({"path": record["preserved_at"], "sha256": record["sha256"]})
        result["files"].append({"path": "original/material_inventory.json", "sha256": sha256(output / "original" / "material_inventory.json")})
        result["task"] = {"path": Path(args.task).name, "sha256": sha256(task_path), "characters_read": len(task_text)}
        write_json(output / "result.json", result)
        print(json.dumps({"status": result["status"], "output": str(output.resolve())}, ensure_ascii=False))
        return 0 if result["status"] in {"completed", "completed_with_warnings"} else 2
    except (OSError, ValueError, SpecError, RuntimeError, ImportError, json.JSONDecodeError) as exc:
        result = base_result(case, inventory)
        missing_model = isinstance(exc, SpecError) and ("No canonical schematic" in str(exc) or "does not exist" in str(exc))
        result.update({"status": "needs_input" if missing_model else "failed", "errors": [{"code": "missing_model" if missing_model else "execution_or_validation_error", "message": str(exc)}], "limitations": ["No completion or scientific correctness is claimed for this run."]})
        write_json(output / "result.json", result)
        print(f"error: {exc}", file=sys.stderr)
        return 3 if missing_model else 2


if __name__ == "__main__":
    raise SystemExit(main())
