"""Validation and isolated execution for optional measurement processors."""

from __future__ import annotations

import argparse
import ast
import importlib.util
from pathlib import Path
import sys
from typing import Any, Callable


ENTRY_POINT = "process_measurement"


class ProcessingScriptError(RuntimeError):
    """Raised when an optional processing script cannot be used."""


def validate_processing_script(path: Path) -> Path:
    """Validate the script structure without importing or executing it."""

    script_path = Path(path).expanduser().resolve()
    if not script_path.is_file():
        raise ProcessingScriptError(f"Processing script was not found: {script_path}")
    if script_path.suffix.lower() != ".py":
        raise ProcessingScriptError("The processing script must be a .py file.")
    try:
        source = script_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(script_path))
    except (OSError, SyntaxError, UnicodeError) as exc:
        raise ProcessingScriptError(f"Cannot read processing script: {exc}") from exc
    functions = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    if ENTRY_POINT not in functions:
        raise ProcessingScriptError(
            f"The script must define {ENTRY_POINT}(data_path)."
        )
    return script_path


def execute_processing_script(script_path: Path, data_path: Path) -> Any:
    """Import a validated script and pass it the completed measurement path."""

    script_path = validate_processing_script(script_path)
    measurement_path = Path(data_path).expanduser().resolve()
    if not measurement_path.is_file():
        raise ProcessingScriptError(
            f"Completed measurement file was not found: {measurement_path}"
        )
    module_name = f"moke_user_processing_{abs(hash(script_path))}"
    specification = importlib.util.spec_from_file_location(module_name, script_path)
    if specification is None or specification.loader is None:
        raise ProcessingScriptError(f"Cannot import processing script: {script_path}")
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    processor: Callable[[Path], Any] | None = getattr(module, ENTRY_POINT, None)
    if not callable(processor):
        raise ProcessingScriptError(
            f"{ENTRY_POINT} exists but is not callable in {script_path.name}."
        )
    return processor(measurement_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run an optional MOKE measurement processing script."
    )
    parser.add_argument("script", type=Path)
    parser.add_argument("data", type=Path)
    arguments = parser.parse_args(argv)
    try:
        result = execute_processing_script(arguments.script, arguments.data)
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if result is not None:
        print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
