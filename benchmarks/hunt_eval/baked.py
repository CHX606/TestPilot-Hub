"""把考题的 bug 开关“烤”进代码：得到一份看不出哪里动过手脚的普通代码，用来考看代码的能力。

原来的考题代码里写着 bug("capacity_plus_one")，直接给它看等于泄题。这里把开关换成常量再化简掉，
去掉注释和说明，剩下的就和真实项目里写错了一样。标准答案靠对比得出：修好这一个 bug 后，哪些行会变。
"""

from __future__ import annotations

import ast
import difflib
from pathlib import Path

HERE = Path(__file__).parent
DYNAMIC = [(" and not (open_bug and bug(open_bug))", ""), (', *, open_bug: str = ""', ""), (', open_bug="ledger_cross_dept"', "")]


class _Bake(ast.NodeTransformer):
    def __init__(self, on: set[str]) -> None:
        self.on = on

    def visit_Call(self, node: ast.Call) -> ast.AST:
        if isinstance(node.func, ast.Name) and node.func.id == "bug" and isinstance(node.args[0], ast.Constant):
            return ast.Constant(node.args[0].value in self.on)
        return self.generic_visit(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> ast.AST:
        self.generic_visit(node)
        known = isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, bool)
        return ast.Constant(not node.operand.value) if known else node  # type: ignore[attr-defined]

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        self.generic_visit(node)
        stop = isinstance(node.op, ast.Or)  # or 遇到 True、and 遇到 False 就定了
        left = [v for v in node.values if not (isinstance(v, ast.Constant) and v.value is (not stop))]
        if any(isinstance(v, ast.Constant) and v.value is stop for v in left):
            return ast.Constant(stop)
        return ast.Constant(not stop) if not left else left[0] if len(left) == 1 else ast.BoolOp(node.op, left)

    def visit_IfExp(self, node: ast.IfExp) -> ast.AST:
        self.generic_visit(node)
        return (node.body if node.test.value else node.orelse) if isinstance(node.test, ast.Constant) else node

    def visit_If(self, node: ast.If) -> ast.AST | list[ast.stmt]:
        self.generic_visit(node)
        if not isinstance(node.test, ast.Constant):
            return node
        return (node.body if node.test.value else node.orelse) or ast.Pass()


class _Plain(ast.NodeTransformer):
    """去掉说明文字和开关本身，免得名字泄题。"""

    def _drop_doc(self, node: ast.AST) -> ast.AST:
        self.generic_visit(node)
        body = node.body  # type: ignore[attr-defined]
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            node.body = body[1:] or [ast.Pass()]  # type: ignore[attr-defined]
        return node

    visit_Module = visit_ClassDef = visit_AsyncFunctionDef = _drop_doc

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST | None:
        return None if node.name in {"bug", "set_bugs"} else self._drop_doc(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | None:
        name = node.target.id if isinstance(node.target, ast.Name) else node.target.attr if isinstance(node.target, ast.Attribute) else ""
        return None if name in {"BUGS", "bugs"} else node


def _tidy(tree: ast.AST) -> ast.AST:
    """化简后剩下的空语句会露馅：别处有内容的就去掉。"""
    for node in ast.walk(tree):
        for part in ("body", "orelse"):
            rows = getattr(node, part, None)
            if isinstance(rows, list) and len(rows) > 1:
                setattr(node, part, [r for r in rows if not isinstance(r, ast.Pass)] or [ast.Pass()])
    return tree


def bake(source: str, on: set[str]) -> str:
    tree = _Plain().visit(_Bake(on).visit(ast.parse(source)))
    return ast.unparse(ast.fix_missing_locations(_tidy(tree))) + "\n"


def answer(source: str, on: set[str], name: str) -> set[int]:
    """name 这个 bug 在烤好的代码里是哪几行：和只修好它一个的版本对比。少写了检查的，算在该插入的那一行。"""
    bad, good = bake(source, on).splitlines(), bake(source, on - {name}).splitlines()
    out: set[int] = set()
    for tag, a1, a2, _, _ in difflib.SequenceMatcher(None, bad, good, autojunk=False).get_opcodes():
        if tag != "equal":
            out |= set(range(a1 + 1, max(a2, a1 + 1) + 1))
    return out


def booking(folder: Path, on: set[str]) -> dict[str, set[int]]:
    """在 folder 里写一份烤好的预订系统，返回每个 bug 的标准答案。"""
    source = (HERE / "booking_app.py").read_text(encoding="utf-8")
    for old, new in DYNAMIC:  # 唯一一处按变量名开关的写法，化简不了，直接换成正常的写法
        assert old in source
        source = source.replace(old, new)
    (folder / "booking").mkdir(parents=True, exist_ok=True)
    (folder / "booking" / "service.py").write_text(bake(source, on), encoding="utf-8")
    return {name: answer(source, on, name) for name in on}
