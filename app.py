# -*- coding: utf-8 -*-
# PDF 按页码区间拆分（多文件、支持 end；更稳的 PDF 读取；彻底屏蔽 /info 相关崩溃）

import io, os, re, zipfile, traceback, time, sys
from pathlib import Path
from typing import List, Tuple, Iterable, Union

# ---------- 运行环境修复（必须放最前） ----------
if getattr(sys, "frozen", False):  # exe 情况（--noconsole）
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"

import gradio as gr

# ---- 关键补丁：从源头禁用 API 信息生成/解析，绕过 gradio-client 的 schema 解析 Bug ----
# ---- 关键补丁：让 /info 返回一个最小可用结构，避免前端报错卡住 ----
try:
    import gradio.blocks as _grblocks
    import gradio.routes as _grroutes

    _MIN_API_INFO = {
        "named_endpoints": {},   # 前端可能会读取
        "dependencies": [],      # 也会访问
        "all_endpoints": []      # 有的版本也会遍历
    }

    # 服务端内部获取 API 信息时：
    _grblocks.Blocks.get_api_info = lambda self: dict(_MIN_API_INFO)

    # /info 路由返回：
    _grroutes.api_info = lambda *a, **k: dict(_MIN_API_INFO)

except Exception:
    pass
# -----------------------------------------------------------------------

from pypdf import PdfReader, PdfWriter

WORK_DIR = Path("./_work")
WORK_DIR.mkdir(exist_ok=True)

def log_err(msg: str):
    try:
        (WORK_DIR / "error.log").write_text(msg, encoding="utf-8")
    except Exception:
        pass

# ---------- 区间解析，支持 end ----------
def parse_ranges(s: str, total_pages: int) -> List[Tuple[int, int]]:
    s = (s or "").strip()
    if not s:
        return []
    chunks = re.split(r"[;,，；\s]+", s)
    out: List[Tuple[int,int]] = []
    for c in chunks:
        if not c:
            continue
        c2 = c.lower().replace("end", str(total_pages))
        m = re.fullmatch(r"(\d+)-(\d+)", c2)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            a = max(1, min(a, total_pages))
            b = max(1, min(b, total_pages))
            out.append((a, b))
        elif re.fullmatch(r"\d+", c2):
            n = max(1, min(int(c2), total_pages))
            out.append((n, n))
        else:
            raise ValueError(f"不支持的区间片段：{c}（示例：1-5; 6-8, 10 或 10-end）")
    return out

# ---------- 更稳的 PDF 打开 ----------
def open_pdf_reader(path: Path) -> PdfReader:
    f = open(path, "rb")
    try:
        reader = PdfReader(f, strict=False)
        if getattr(reader, "is_encrypted", False):
            try:
                reader.decrypt("")  # 许多课件是空密码
            except Exception:
                f.close()
                raise ValueError(f"PDF 被加密且无法自动解密：{path.name}。请先解除密码或导出为无密码 PDF。")
        return reader  # 注意：保持句柄由 PdfReader 管理
    except Exception:
        f.close()
        raise

# ---------- 输入统一为本地路径 ----------
def normalize_to_paths(file_input: Union[str, bytes, io.BytesIO, dict, object, List[Union[str, bytes]]]) -> List[Path]:
    paths: List[Path] = []

    def save_bytes_like(b: bytes, name_hint: str = "upload.pdf") -> Path:
        name = Path(name_hint).stem + ".pdf"
        out = WORK_DIR / name
        out.write_bytes(b)
        return out

    items = file_input if isinstance(file_input, list) else [file_input]

    for it in items:
        if isinstance(it, str) and os.path.exists(it):
            paths.append(Path(it)); continue
        if isinstance(it, dict):
            p = it.get("path")
            if p and os.path.exists(p):
                paths.append(Path(p)); continue
            if "data" in it and isinstance(it["data"], (bytes, bytearray)):
                paths.append(save_bytes_like(bytes(it["data"]), it.get("name", "upload.pdf"))); continue
        if hasattr(it, "name") and isinstance(it.name, str) and os.path.exists(it.name):
            paths.append(Path(it.name)); continue
        if isinstance(it, (bytes, bytearray)):
            paths.append(save_bytes_like(bytes(it))); continue
        if isinstance(it, io.BytesIO):
            paths.append(save_bytes_like(it.getvalue())); continue

        raise ValueError(f"无法识别的文件输入类型：{type(it)}，请重新上传 PDF。")
    return paths

# ---------- 拆分 ----------
def split_one_pdf_to_parts_with_reader(reader: PdfReader, pdf_path: Path, ranges: Iterable[Tuple[int,int]]):
    total = len(reader.pages)
    if total == 0:
        raise ValueError(f"{pdf_path.name} 内没有页面。")
    for a, b in ranges:
        writer = PdfWriter()
        for i in range(a - 1, b):
            if 0 <= i < total:
                writer.add_page(reader.pages[i])
        buf = io.BytesIO()
        writer.write(buf)
        buf.seek(0)
        yield a, b, buf

# ---------- 回调 ----------
def process(pdf_inputs, ranges_text):
    try:
        paths = normalize_to_paths(pdf_inputs)
        if not paths:
            return None, "请先上传 PDF 文件。"

        first_total = len(open_pdf_reader(paths[0]).pages)
        if first_total == 0:
            return None, "PDF 内没有页面。"
        _ = parse_ranges(ranges_text, total_pages=first_total)

        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in paths:
                reader = open_pdf_reader(p)
                total = len(reader.pages)
                ranges = parse_ranges(ranges_text, total_pages=total)
                for a, b, part in split_one_pdf_to_parts_with_reader(reader, p, ranges):
                    zf.writestr(f"{p.stem}_{a}-{b}.pdf", part.getvalue())

        zip_buffer.seek(0)
        out_zip = WORK_DIR / f"split_{int(time.time())}.zip"
        out_zip.write_bytes(zip_buffer.getvalue())
        return str(out_zip), f"成功：共处理 {len(paths)} 个 PDF。"

    except Exception as e:
        tb = traceback.format_exc()
        log_err(tb)
        return None, f"失败：{e}\n\n详细日志已写入 _work/error.log"

# ---------- UI ----------
with gr.Blocks(title="PDF 按页码区间拆分") as demo:
    gr.Markdown("## PDF 按页码区间拆分\n上传一个或多个 **PDF**，输入页码区间（例：`1-5; 6-8, 10` 或 `10-end`），生成多个拆分后的 PDF 并打包 ZIP 下载。")
    with gr.Row():
        pdfs = gr.File(label="上传 PDF（可多选，支持拖拽）", type="filepath", file_types=[".pdf"], file_count="multiple")
        ranges = gr.Textbox(label="页码区间", value="1-5; 6-8, 10", placeholder="示例：1-5; 6-8, 10 或 10-end")
    btn = gr.Button("开始拆分")
    out_file = gr.File(label="下载结果（ZIP）")
    msg = gr.Markdown()
    btn.click(process, inputs=[pdfs, ranges], outputs=[out_file, msg])

if __name__ == "__main__":
    demo.launch(
        server_name="127.0.0.1",
        server_port=7860,
        inbrowser=True,
        share=False,
        show_api=False,   # 再保险，不展示 API
    )
