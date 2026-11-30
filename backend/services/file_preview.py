"""源文件预览：PDF 直接返回，Word 转 PDF 后返回。

浏览器无法直接预览 .doc/.docx，因此在服务端按需转换并缓存为 PDF。
转换产物放在 backend/knowledge/previews/（可重建，已加入 .gitignore）。
"""
import hashlib
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Optional

from backend.config import ROOT_DIR

ZSK_DIR = ROOT_DIR / "zsk"
PREVIEW_DIR = ROOT_DIR / "backend" / "knowledge" / "previews"
PREVIEW_DIR.mkdir(parents=True, exist_ok=True)

_CONVERT_LOCKS = {}


def find_source_file(source: str) -> Optional[Path]:
    """按文件名定位源文件，拒绝路径穿越。"""
    name = Path(source).name
    if name != source or ".." in source or not name.strip():
        return None
    for sub in ("student", "teacher"):
        path = ZSK_DIR / sub / name
        if path.is_file():
            return path
    return None


def _convert_with_libreoffice(src: Path, out: Path, soffice: str) -> bool:
    import subprocess
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tmp_src = tmp / ("source" + src.suffix)
        shutil.copy(src, tmp_src)
        result = subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(tmp), str(tmp_src)],
            capture_output=True, text=True, timeout=180,
        )
        if result.returncode != 0:
            return False
        produced = tmp / "source.pdf"
        if produced.exists() and produced.stat().st_size > 0:
            shutil.copy(produced, out)
            return True
    return False


def _convert_with_word_com(src: Path, out: Path) -> bool:
    """Windows 下用本机 Word 转换，必须先复制到无中文的临时路径。"""
    import win32com.client
    import pythoncom

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tmp_src = tmp / ("source" + src.suffix)
        tmp_out = tmp / "preview.pdf"
        shutil.copy(src, tmp_src)

        pythoncom.CoInitialize()
        try:
            word = win32com.client.Dispatch("Word.Application")
            word.Visible = False
            word.DisplayAlerts = 0
            try:
                doc = word.Documents.Open(str(tmp_src), ReadOnly=True)
                try:
                    doc.ExportAsFixedFormat(OutputFileName=str(tmp_out), ExportFormat=17)
                finally:
                    doc.Close(False)
            finally:
                word.Quit()
        finally:
            pythoncom.CoUninitialize()

        if tmp_out.exists() and tmp_out.stat().st_size > 0:
            shutil.copy(tmp_out, out)
            return True
    return False


def ensure_pdf(path: Path) -> Optional[Path]:
    """返回可直接预览的 PDF；Word 文档转换后缓存，失败返回 None。"""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return path
    if suffix not in (".doc", ".docx"):
        return None

    key = hashlib.md5(str(path.resolve()).encode("utf-8")).hexdigest()
    cached = PREVIEW_DIR / (key + ".pdf")
    if cached.exists() and cached.stat().st_size > 0:
        return cached

    lock = _CONVERT_LOCKS.setdefault(key, threading.Lock())
    with lock:
        if cached.exists() and cached.stat().st_size > 0:
            return cached

        import sys
        errors = []
        soffice = None
        for cmd in ("soffice", "libreoffice"):
            found = shutil.which(cmd)
            if found:
                soffice = found
                break
        if sys.platform == "win32" and not soffice:
            for candidate in (
                r"C:\Program Files\LibreOffice\program\soffice.exe",
                r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            ):
                if Path(candidate).exists():
                    soffice = candidate
                    break

        if soffice:
            try:
                if _convert_with_libreoffice(path, cached, soffice):
                    return cached
            except Exception as exc:
                errors.append(f"LibreOffice: {exc}")

        if sys.platform == "win32":
            try:
                if _convert_with_word_com(path, cached):
                    return cached
            except Exception as exc:
                errors.append(f"Word COM: {exc}")

        if errors:
            import logging
            logging.getLogger(__name__).warning("源文件转 PDF 失败 %s: %s", path.name, "; ".join(errors))
        return None
