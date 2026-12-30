"""生成脚本的质量把关：按测试函数粒度检查、删除、替换。

背景（2026-12 变异评测发现）：模型会生成“全部 pytest.skip”的空壳套件或没有断言的测试，
旧流程把它们当成合格（跳过算通过）；所有检查挤在一个函数里时，一处失败会遮住其余检查。
这里提供按函数操作的工具，让生成流程能：拒收空壳、单独修复或隔离健康版本上就失败的测试。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import importlib.util
import re

_FAILED_RE = re.compile(r"^(?:FAILED|ERROR) [^\s:]+::(test_\w+)", re.M)


@dataclass
class ScriptAudit:
    test_names: list[str] = field(default_factory=list)
    empty_tests: dict[str, str] = field(default_factory=dict)  # 名字 -> 原因（只有跳过 / 没有断言）


def _is_skip_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    return (isinstance(f, ast.Attribute) and f.attr in {"skip", "xfail"}) or (isinstance(f, ast.Name) and f.id in {"skip", "xfail"})


def _has_assertion(fn: ast.FunctionDef, asserting_helpers: frozenset[str] = frozenset()) -> bool:
    """直接有 assert / expect，或者调用了带断言的辅助函数（模型常把断言写进 assert_error(...) 这类公共函数）。"""
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if name in {"expect", "raises"} or name.startswith("to_") or name in asserting_helpers:
                return True
    return False


def _asserting_helpers(tree: ast.Module) -> frozenset[str]:
    """模块里带断言的辅助函数（含间接调用：helper_a 调 helper_b、helper_b 里有 assert）。"""
    helpers = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("test_")}
    found: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, fn in helpers.items():
            if name not in found and _has_assertion(fn, frozenset(found)):
                found.add(name)
                changed = True
    return frozenset(found)


def _skips_unconditionally(fn: ast.FunctionDef) -> bool:
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr in {"skip", "xfail"}:
            return True
    return any(isinstance(stmt, ast.Expr) and _is_skip_call(stmt.value) for stmt in fn.body)


def collect_test_functions(code: str) -> dict[str, ast.FunctionDef]:
    tree = ast.parse(code)
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}


def audit_script(code: str) -> ScriptAudit:
    """找出空壳测试：无条件跳过，或者一个断言都没有。"""
    out = ScriptAudit()
    helpers = _asserting_helpers(ast.parse(code))
    for name, fn in collect_test_functions(code).items():
        out.test_names.append(name)
        if _skips_unconditionally(fn):
            out.empty_tests[name] = "只有跳过（pytest.skip），没有真正执行检查"
        elif not _has_assertion(fn, helpers):
            out.empty_tests[name] = "没有任何断言，测不出问题"
    return out


def _span(fn: ast.FunctionDef) -> tuple[int, int]:
    start = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
    return start, fn.end_lineno or fn.lineno


def remove_functions(code: str, names: set[str]) -> str:
    """按名字删掉顶层测试函数（连同装饰器），其余代码原样保留。"""
    if not names:
        return code
    lines = code.splitlines()
    drop: set[int] = set()
    for name, fn in collect_test_functions(code).items():
        if name in names:
            a, b = _span(fn)
            drop.update(range(a - 1, b))
    kept = [ln for i, ln in enumerate(lines) if i not in drop]
    return re.sub(r"\n{3,}", "\n\n\n", "\n".join(kept)).strip() + "\n"


def merge_functions(code: str, new_code: str, *, keep_existing_helpers: bool = False) -> tuple[str, list[str]]:
    """把 new_code 里的顶层函数合进 code：同名的替换，新名字的追加。返回 (合并后代码, 改动的函数名)。
    new_code 里的 import 语句和新的顶层常量如果 code 里没有，也一并加进来。
    keep_existing_helpers=True 时，已存在的非 test_ 辅助函数保持原样（分批生成时别让后一批改掉前一批的公共函数）。"""
    new_tree = ast.parse(new_code)
    new_lines = new_code.splitlines()
    old_tree = ast.parse(code)
    old_fns = {n.name: n for n in old_tree.body if isinstance(n, ast.FunctionDef)}
    old_names = {t.id for n in old_tree.body if isinstance(n, (ast.Assign, ast.AnnAssign))
                 for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) if isinstance(t, ast.Name)}
    lines = code.splitlines()
    replaced: list[tuple[int, int, list[str]]] = []
    appended: list[str] = []
    touched: list[str] = []
    imports: list[str] = []
    constants: list[str] = []
    for node in new_tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            text = "\n".join(new_lines[node.lineno - 1:node.end_lineno])
            if text.strip() not in code:
                imports.append(text)
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if names and not names & old_names:
                constants.append("\n".join(new_lines[node.lineno - 1:node.end_lineno]))
            continue
        if not isinstance(node, ast.FunctionDef):
            continue
        if keep_existing_helpers and node.name in old_fns and not node.name.startswith("test_"):
            continue
        a, b = _span(node)
        body = new_lines[a - 1:b]
        touched.append(node.name)
        if node.name in old_fns:
            oa, ob = _span(old_fns[node.name])
            replaced.append((oa, ob, body))
        else:
            appended.extend(["", "", *body])
    for oa, ob, body in sorted(replaced, reverse=True):
        lines[oa - 1:ob] = body
    merged = "\n".join(imports + lines + ([""] + constants if constants else []) + appended).strip() + "\n"
    ast.parse(merged)
    return merged, touched


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name.split(".")[0]) is not None
    except (ImportError, ValueError):
        return False


def drop_unavailable_imports(code: str) -> tuple[str, list[str]]:
    """删掉运行环境里没有的顶层 import（比如 Windows 上的 fcntl），返回 (新代码, 被删的模块)。

    这类导入会让 pytest 在收集阶段就报错，整份脚本一个测试都跑不起来，也看不出是哪个函数的问题。
    删掉之后，真正用到它的测试会在运行时单独失败，就能按函数修复或隔离，不连累其他测试。"""
    tree = ast.parse(code)
    lines = code.splitlines()
    edits: list[tuple[int, int, list[str]]] = []
    dropped: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            keep = [a for a in node.names if _module_available(a.name)]
            gone = [a.name for a in node.names if not _module_available(a.name)]
            if not gone:
                continue
            dropped += gone
            new = ["import " + ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in keep)] if keep else []
            edits.append((node.lineno, node.end_lineno or node.lineno, new))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and not _module_available(node.module):
            dropped.append(node.module)
            edits.append((node.lineno, node.end_lineno or node.lineno, []))
    for a, b, new in sorted(edits, reverse=True):
        lines[a - 1:b] = new
    return ("\n".join(lines).strip() + "\n" if edits else code), dropped


def failed_tests(pytest_output: str) -> list[str]:
    return sorted(set(_FAILED_RE.findall(pytest_output or "")))


def function_source(code: str, names: set[str]) -> str:
    lines = code.splitlines()
    parts = []
    for name, fn in collect_test_functions(code).items():
        if name in names:
            a, b = _span(fn)
            parts.append("\n".join(lines[a - 1:b]))
    return "\n\n\n".join(parts)
