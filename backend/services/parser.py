import re
import sys
import subprocess
import tempfile
import shutil
from pathlib import Path
from typing import List, Dict, Optional

import docx
import pdfplumber
from langchain_text_splitters import RecursiveCharacterTextSplitter


def _find_libreoffice() -> Optional[str]:
    candidates = ['soffice', 'libreoffice']
    for cmd in candidates:
        found = shutil.which(cmd)
        if found:
            return found

    if sys.platform == 'win32':
        common_paths = [
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ]
        for p in common_paths:
            if Path(p).exists():
                return p

    return None


def _libreoffice_install_hint() -> str:
    if sys.platform == 'win32':
        return "请安装 LibreOffice: winget install LibreOffice.LibreOffice"
    elif sys.platform == 'darwin':
        return "请安装 LibreOffice: brew install --cask libreoffice"
    else:
        return "请安装 LibreOffice: sudo apt install libreoffice -y"


class DocumentParser:
    def __init__(self):
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=512,
            chunk_overlap=128,
            separators=["\n\n", "\n", "。", "；", " ", ""],
            keep_separator=False,
            length_function=len,
        )

    def parse_file(self, path: Path) -> List[Dict]:
        suffix = path.suffix.lower()
        if suffix == '.docx':
            return self._parse_word(path)
        elif suffix == '.doc':
            return self._parse_doc(path)
        elif suffix == '.pdf':
            return self._parse_pdf(path)
        elif suffix in ['.txt', '.md']:
            text = path.read_text(encoding='utf-8')
            return self._chunk_and_meta(text, path.name, "text", path)
        else:
            raise ValueError(f"不支持的格式: {suffix}")

    def batch_parse_folder(self, folder_path: Path) -> List[Dict]:
        folder = Path(folder_path)
        if not folder.exists():
            raise FileNotFoundError(f"知识库文件夹不存在: {folder}")

        supported = {'.pdf', '.docx', '.doc', '.txt', '.md'}
        files = [
            f for f in folder.rglob('*')
            if f.suffix.lower() in supported and not f.name.startswith('~')
        ]

        all_docs = []
        print(f"📁 扫描到 {len(files)} 个待解析文件，开始处理...\n")

        for file in files:
            try:
                docs = self.parse_file(file)
                all_docs.extend(docs)
                perm = docs[0]["metadata"]["permission"] if docs else "student"
                perm_tag = "🔒教师" if perm == "teacher" else "🟢公开"
                print(f"  ✅ {file.name:30s} → {len(docs):3d} 段 [{perm_tag}]")
            except Exception as e:
                print(f"  ❌ {file.name:30s} → 错误: {e}")

        teacher_docs = sum(1 for d in all_docs if d["metadata"].get("permission") == "teacher")
        student_docs = len(all_docs) - teacher_docs
        print(f"\n📊 总计: {len(all_docs)} 段  (公开: {student_docs} | 教师专属: {teacher_docs})")

        return all_docs

    def _parse_word(self, path: Path) -> List[Dict]:
        doc = docx.Document(path)
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        full_text = "\n".join(paragraphs)
        return self._chunk_and_meta(full_text, path.name, "word", path)

    def _parse_doc(self, path: Path) -> List[Dict]:
        text = self._convert_doc_to_text(path)
        return self._chunk_and_meta(text, path.name, "word", path)

    def _convert_doc_to_text(self, path: Path) -> str:
        errors = []

        soffice = _find_libreoffice()
        if soffice:
            try:
                return self._convert_with_libreoffice(path, soffice)
            except Exception as e:
                errors.append(f"LibreOffice: {e}")

        if sys.platform == 'win32':
            try:
                return self._convert_with_word_com(path)
            except Exception as e:
                errors.append(f"Word COM: {e}")

        raise RuntimeError(
            f"无法解析 .doc 文件，所有方案均失败:\n  " + "\n  ".join(errors) +
            f"\n{_libreoffice_install_hint()}"
        )

    def _convert_with_libreoffice(self, path: Path, soffice: str) -> str:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_doc = Path(tmpdir) / path.name
            shutil.copy(path, tmp_doc)

            try:
                result = subprocess.run(
                    [soffice, '--headless', '--convert-to', 'docx', '--outdir', tmpdir, str(tmp_doc)],
                    capture_output=True,
                    text=True,
                    timeout=120
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError("转换超时（120秒）")

            if result.returncode != 0:
                raise RuntimeError(f"转换失败: {result.stderr.strip() or result.stdout.strip()}")

            converted = Path(tmpdir) / (path.stem + '.docx')
            if not converted.exists():
                converted_files = list(Path(tmpdir).glob('*.docx'))
                if converted_files:
                    converted = converted_files[0]
                else:
                    raise FileNotFoundError(f"未生成转换文件")

            doc = docx.Document(converted)
            paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
            return "\n".join(paragraphs)

    def _convert_with_word_com(self, path: Path) -> str:
        import win32com.client
        import pythoncom

        pythoncom.CoInitialize()
        try:
            word = win32com.client.Dispatch("Word.Application")
            word.Visible = False
            try:
                abs_path = str(path.resolve())
                doc = word.Documents.Open(abs_path, ReadOnly=True)
                try:
                    text = doc.Content.Text
                finally:
                    doc.Close(False)
            finally:
                word.Quit()
        finally:
            pythoncom.CoUninitialize()

        paragraphs = [p.strip() for p in text.split('\r\n') if p.strip()]
        return "\n".join(paragraphs)

    def _parse_pdf(self, path: Path) -> List[Dict]:
        text_pages = []
        with pdfplumber.open(path) as pdf:
            for i, page in enumerate(pdf.pages):
                text = page.extract_text()
                if text:
                    text_pages.append(f"[第{i + 1}页]\n{text}")
        full_text = "\n\n".join(text_pages)
        return self._chunk_and_meta(full_text, path.name, "pdf", path)

    def _chunk_and_meta(self, text: str, source: str, doc_type: str, file_path: Path = None) -> List[Dict]:
        chunks = self.splitter.split_text(text)
        results = []

        permission = "student"
        if file_path:
            path_str = str(file_path).lower().replace("\\", "/")
            teacher_keywords = ["/teacher", "/internal", "/教师", "/内部", "/仅限老师", "/老师专属"]
            if any(k in path_str for k in teacher_keywords):
                permission = "teacher"

        for i, chunk in enumerate(chunks):
            chunk = re.sub(r'\s+', ' ', chunk).strip()
            if len(chunk) < 20:
                continue
            results.append({
                "content": chunk,
                "metadata": {
                    "source": source,
                    "type": doc_type,
                    "chunk_id": i,
                    "length": len(chunk),
                    "permission": permission
                }
            })
        return results


parser = DocumentParser()
