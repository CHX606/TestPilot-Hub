"""只读代码：看得到业务代码，看不到配置、测试和目录外面，密码要遮住。"""

from __future__ import annotations

from pathlib import Path

import pytest

from back.execution.code_tree import CodeError, CodeTree

FILES = {
    "app/orders.py": 'DB = "postgres://root:s3cretpw@db/shop"\nAPI_TOKEN = "abcd-1234-efgh"\n\ndef refund(order, amount):\n    order.refunded += amount\n    return order\n',
    "app/test_orders.py": "def test_refund(): ...\n",
    "app/settings.py": "PASSWORD = 'x'\n",
    "tests/a.py": "x = 1\n",
    "node_modules/lib/a.js": "x\n",
    ".env": "KEY=1\n",
    "app/application.yml": "password: 1\n",
    "src/OrderMapper.xml": "<mapper><update id='refund'/></mapper>\n",
    ".gitignore": "# 产物\n/runtime/\n*.log\n",
    "runtime/copy.py": "x = 1\n",
    "src/pom.xml": "<project/>\n",
}


@pytest.fixture()
def tree(tmp_path: Path) -> CodeTree:
    root = tmp_path / "shop"
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (tmp_path / "outside.py").write_text("SECRET_PLAN = 1\n", encoding="utf-8")
    return CodeTree(str(root))


def test_only_business_code_is_visible(tree: CodeTree) -> None:
    assert tree.files == ["app/orders.py", "src/OrderMapper.xml"]
    for bad in ("../outside.py", ".env", "app/settings.py", "app/../../outside.py", str(tree.root.parent / "outside.py")):
        with pytest.raises(CodeError):
            tree.read(bad)


def test_secrets_never_leave(tree: CodeTree) -> None:
    text = tree.read("app/orders.py")
    assert "s3cretpw" not in text and "abcd-1234" not in text and 'API_TOKEN = "***"' in text
    assert tree.search("abcd-1234") == [] and tree.search("API_TOKEN")[0].startswith("app/orders.py:2|")


def test_reads_with_line_numbers_and_finds_the_real_line(tree: CodeTree) -> None:
    assert "4| def refund(order, amount):" in tree.read("app/orders.py", 4, 5) and "6|" not in tree.read("app/orders.py", 4, 5)
    assert tree.search("REFUNDED +=") == ["app/orders.py:5| order.refunded += amount"]
    assert tree.find("app/orders.py", "order.refunded  +=  amount", near=40) == 5
    assert tree.find("app/orders.py", "order.refunded -= amount") is None and tree.find("nope.py", "order.refunded") is None


@pytest.mark.parametrize("root", ["relative/dir", "Z:/no/such/dir", str(Path.home()), Path.cwd().anchor])
def test_refuses_bad_or_huge_folders(root: str) -> None:
    with pytest.raises(CodeError):
        CodeTree(root)
