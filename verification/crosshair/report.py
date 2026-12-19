"""Require one explicit result per PPC postcondition from the pinned CrossHair CLI."""
import ast
from pathlib import Path
import re
import sys


def postconditions(source: str) -> dict[int, str]:
    """Map each prop_ function's PEP 316 postconditions to their source lines."""
    expected = {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("prop_"):
            continue
        doc = node.body[0]
        contract = ast.get_docstring(node, clean=False)
        if not contract:
            raise ValueError(f"{node.name} has no contract")
        locations = [n for n, line in enumerate(contract.splitlines(), start=doc.lineno)
                     if line.lstrip().startswith("post:")]
        if not locations:
            raise ValueError(f"{node.name} has no postcondition")
        for n in locations:
            expected[n] = node.name
    return expected


def summarize(output: str, expected: dict[int, str]) -> tuple[int, list[str]]:
    if not expected:
        raise ValueError("No PPC postconditions found")
    results = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"(?:.*[/\\])?check_contracts\.py:(\d+): info: (Confirmed over all paths\.|Not confirmed\.)", line)
        if not match or int(match[1]) in results:
            raise ValueError(f"Unexpected or duplicate CrossHair output: {line}")
        results[int(match[1])] = match[2]
    if results.keys() != expected.keys():
        raise ValueError(f"CrossHair result lines differ: {sorted(results.keys() ^ expected.keys())}")
    unresolved = [expected[n] for n, status in results.items() if status == "Not confirmed."]
    for name in unresolved:
        if name.endswith("_boundary"):
            raise ValueError(f"Finite boundary check did not confirm: {name}")
    return len(results) - len(unresolved), unresolved


if __name__ == "__main__":
    source = Path(__file__).with_name("check_contracts.py").read_text(encoding="utf-8")
    output = sys.stdin.read()
    print(output, end="", flush=True)
    confirmed, unresolved = summarize(output, postconditions(source))
    print(f"CrossHair: {confirmed} confirmed, {len(unresolved)} inconclusive")
    for name in unresolved:
        print(f"  Inconclusive: {name}")
