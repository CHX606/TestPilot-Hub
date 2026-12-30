"""测试上传用的文件：模型只说文件名、文字和大小，内容由平台现做，不读取本机的任何文件。接口和网页共用。"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import struct
from typing import Any
import zlib

MAX_KB = 30 * 1024
# 120×80、72 DPI 的真图片：能显示出来，才测得出缩略图坏没坏；太小或者没写分辨率，有的系统处理不了，会被误当成它的 bug
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAHgAAABQCAAAAAD38O5VAAAACXBIWXMAAAsTAAALEwEAmpwYAAAAPElEQVR42u3NMQEAAAwCIPs3sK3vGuyBAqRPIhaLxWKxWCwWi8VisVgsFovFYrFYLBaLxWKxWC"
    "wWi8Xia5ctasvDSeK2AAAAAElFTkSuQmCC"
)
JPG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQ"
    "AAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAAB"
    "UAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWi"
    "AAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAM"
    "ZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDABsSFBcUERsXFhceHBsgKEIrKCUlKFE6PTBCYFVlZF9VXVtqeJmBanGQc1tdhbWGkJ6jq62rZ4C8ybqmx5moq6"
    "T/2wBDARweHigjKE4rK06kbl1upKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKT/wAARCABQAHgDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAP/"
    "xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFgEBAQEAAAAAAAAAAAAAAAAAAAED/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AoA1QAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB//2Q=="
)


def _png(text: str, size: int) -> bytes:
    """文字和补的大小放进一个自定义数据块：直接接在末尾，有的系统会当成坏图。"""
    note = text.encode().ljust(size - len(PNG) - 12, b"a")
    block = b"tpAd" + note
    return PNG[:-12] + struct.pack(">I", len(note)) + block + struct.pack(">I", zlib.crc32(block)) + PNG[-12:]


def _pdf(text: str, size: int) -> bytes:
    """两页、真能打开的 PDF，每页写着同一段文字。大小不够就在注释里补，放在末尾有的软件会打不开。"""
    line = re.sub(r"([\\()])", r"\\\1", " ".join(text.split())).encode("ascii", "replace")
    stream = b"BT /F1 12 Tf 40 780 Td (" + line + b") Tj ET"
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 5 0 R /Resources << /Font << /F1 6 0 R >> >> >>"
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>", page, page,
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream), b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]

    def build(pad: int) -> bytes:
        out, at = b"%PDF-1.4\n%" + b"a" * pad + b"\n", []
        for n, body in enumerate(objects, 1):
            at.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
        rows = b"".join(b"%010d 00000 n \n" % x for x in at)
        return out + b"xref\n0 7\n0000000000 65535 f \n%strailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n%010d\n%%%%EOF\n" % (rows, len(out))

    return build(max(0, size - len(build(0))))


def make_file(spec: dict[str, Any], mark: str = "") -> dict[str, Any]:
    """mark 是这次运行的唯一前缀：没写文字时用它当内容，免得每次传的都一样，被系统当成重复文件。"""
    name = str(spec.get("name") or "")
    if not name:
        raise ValueError("files 里每个文件都要写 name")
    kind, text = name.rsplit(".", 1)[-1].lower(), str(spec.get("text") or "")
    if kind == "pdf" and not text.isascii():
        raise ValueError("pdf 里的文字只能用英文和数字")
    text = text or (f"{mark} {name}" if mark else "")
    size = int(float(spec.get("kb", 0 if text else 1)) * 1024)
    if not 0 <= size <= MAX_KB * 1024:
        raise ValueError(f"文件大小要在 0 到 {MAX_KB} KB 之间")
    if "kb" in spec and not size:
        data = b""
    elif kind in {"pdf", "png"}:
        data = (_pdf if kind == "pdf" else _png)(text, size)
    else:
        data = ((JPG if kind in {"jpg", "jpeg"} else b"") + (f"{text}\n".encode() if text else b"")).ljust(size, b"a")
    return {"name": name, "mimeType": mimetypes.guess_type(name)[0] or "application/octet-stream", "buffer": data}


def _field(value: Any) -> Any:
    """表单里只能放文字：列表拆成几个同名字段，对象转成 JSON。"""
    if isinstance(value, list):
        return [_field(v) for v in value]
    return json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else value


def as_form(files: list[dict[str, Any]], fields: Any, mark: str) -> dict[str, Any]:
    """带文件的请求要按表单发，返回 httpx 的参数。"""
    if not isinstance(files, list) or not all(isinstance(f, dict) and f.get("field") for f in files):
        raise ValueError("files 要写成列表，每个文件都要写 field（接口说明里的文件字段名）")
    if fields is not None and not isinstance(fields, dict):
        raise ValueError("带 files 时，json 里只能是一个对象，写要一起提交的其他字段")
    made = [(str(f["field"]), make_file(f, mark)) for f in files]
    return {"files": [(field, (m["name"], m["buffer"], m["mimeType"])) for field, m in made], "data": {k: _field(v) for k, v in (fields or {}).items() if v is not None}}
