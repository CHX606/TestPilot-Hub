"""被测系统的代码，只读。

只给看业务代码：配置文件里常有密码，测试代码里写着“现在是怎样”，都不看。
代码会发给模型，所以写死在代码里的密码、令牌在拿出来之前先遮住。
"""

from __future__ import annotations

from functools import cached_property
import os
from pathlib import Path
import re

SOURCE = {".py", ".java", ".kt", ".go", ".rs", ".cs", ".php", ".rb", ".scala", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".vue", ".svelte", ".sql"}
SKIP_DIRS = {"node_modules", "vendor", "dist", "build", "out", "target", "bin", "obj", "coverage", "venv", "env", "__pycache__", "site-packages",
             "test", "tests", "__tests__", "e2e", "cypress", "migrations"}
SKIP_FILES = re.compile(r"(^test_|_test\.|\.test\.|\.spec\.|Tests?\.(java|kt|cs)$|\.min\.|\.d\.ts$|^(settings|config|secrets?|credentials?)\.\w+$)", re.I)
MAPPER = re.compile(r"(Mapper|Dao)\.xml$")  # MyBatis 的 SQL 写在 xml 里
MAX_FILES, MAX_BYTES = 4000, 400_000
# 名字像密码的变量后面跟着一段字符串，或者网址里带着账号密码
SECRET = re.compile(r"""(?i)(\b\w*(?:passwd|password|secret|token|api_?key|access_?key|private_?key)\w*["']?\s*[:=]\s*)(["'])(?!\s*\2)[^"'\n]{4,}\2""")
URL_LOGIN = re.compile(r"(\w+://[^\s:/@\"']+:)[^\s@\"']+(@)")


class CodeError(ValueError):
    pass


def hide(text: str) -> str:
    return URL_LOGIN.sub(r"\1***\2", SECRET.sub(r"\1\2***\2", text))


class CodeTree:
    def __init__(self, root: str) -> None:
        path = Path(root).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise CodeError("代码目录要写完整路径，并且这台机器上真的有")
        self.root = path.resolve()
        if self.root in {Path(self.root.anchor), Path.home().resolve()}:
            raise CodeError("范围太大了，请直接指到这个项目的代码目录")
        self._texts: dict[str, str] = {}

    @cached_property
    def _ignored(self) -> set[str]:
        """项目自己在 .gitignore 里排除的文件夹（构建产物、运行时的副本）也不看。只认写明名字的，通配符不管。"""
        path = self.root / ".gitignore"
        rows = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
        return {r.strip().strip("/").lower() for r in rows if re.fullmatch(r"/?[\w.-]+/?", r.strip())}

    @cached_property
    def files(self) -> list[str]:
        found: list[str] = []
        for folder, dirs, names in os.walk(self.root):  # 不跟随链接，走不到目录外面去
            dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS | self._ignored and not d.startswith("."))
            for name in sorted(names):
                path = Path(folder, name)
                if self._wanted(path):
                    found.append(path.relative_to(self.root).as_posix())
                if len(found) >= MAX_FILES:
                    return found
        return found

    @staticmethod
    def _wanted(path: Path) -> bool:
        name = path.name
        if name.startswith(".") or SKIP_FILES.search(name) or not (path.suffix.lower() in SOURCE or MAPPER.search(name)):
            return False
        return not path.is_symlink() and path.stat().st_size <= MAX_BYTES

    def _raw(self, file: str) -> str:
        """只认清单里有的文件：模型写别的路径（比如 ../.env）一律拿不到。"""
        if file not in self._known:
            raise CodeError(f"没有 {file} 这个文件")
        if file not in self._texts:
            self._texts[file] = (self.root / file).read_text(encoding="utf-8", errors="replace")
        return self._texts[file]

    @cached_property
    def _known(self) -> set[str]:
        return set(self.files)

    def lines(self, file: str) -> list[str]:
        return hide(self._raw(file)).splitlines()

    def read(self, file: str, start: int = 1, end: int = 0, *, most: int = 260) -> str:
        """带行号的一段，每次最多 most 行。"""
        rows = self.lines(file)
        first = max(1, start)
        last = min(len(rows), end if end >= first else first + most - 1, first + most - 1)
        body = "\n".join(f"{n}| {rows[n - 1][:300]}" for n in range(first, last + 1))
        return f"{file}（第 {first}～{last} 行，共 {len(rows)} 行）\n{body}"

    def search(self, text: str, *, most: int = 25) -> list[str]:
        """在所有文件里找一段文字，不分大小写。不收正则：模型写错一个就会卡死。"""
        want, out = text.strip().lower(), []
        if len(want) < 3:
            return out
        for file in self.files:
            if want not in self._raw(file).lower():  # 先粗筛，遮密码比较慢
                continue
            for n, row in enumerate(self.lines(file), 1):
                if want in row.lower():
                    out.append(f"{file}:{n}| {row.strip()[:200]}")
                    if len(out) >= most:
                        return out
        return out

    def find(self, file: str, quote: str, near: int = 0) -> int | None:
        """这段代码在第几行（忽略空白）。模型说的行号常差几行，以原文为准；原文都对不上就是编的。"""
        want = re.sub(r"\s+", "", quote.strip().splitlines()[0]) if quote.strip() else ""
        if len(want) < 6 or file not in self._known:
            return None
        hits = [n for n, row in enumerate(self.lines(file), 1) if want in re.sub(r"\s+", "", row)]
        return min(hits, key=lambda n: abs(n - near)) if hits else None
