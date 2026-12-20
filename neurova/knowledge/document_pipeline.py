"""文档标准化流水线：格式分流 → 文字层/OCR → 清洗 → 页码/标题 → 分块。

知识导入、企微入站、网页导入共用这一条入口；聊天附件仍走
`attachment_parser.extract_attachment_text`（不强制 OCR，行为不变）。

设计边界：
- OCR 引擎按 `NEUROVA_KB_OCR_ENGINE` 选择（rapidocr|paddle|tesseract|auto，
  契约在 `ocr_engines` 单源）；不可用时如实返回 `ocr_unavailable`，不生成空知识；
- LibreOffice 只用于旧版 .doc/.ppt/.xls 转换；不可用时返回
  `legacy_office_unavailable`，不伪造文本；
- 页码/标题是结构信息，不凭正文猜测；无法确定时保留空值。
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from neurova.attachment_parser import (
    MAX_EXTRACT_CHARS,
    extract_docx_blocks,
    extract_pdf_pages,
    extract_pptx_slides,
    extract_xls_sheets,
    extract_xlsx_sheets,
    extract_attachment_text,
)
from neurova.core.logger import get_logger
from neurova.knowledge import parser_shadow
from neurova.knowledge.ocr_engines import selectOcrEngine
from neurova.knowledge.splitter import build_entry_chunks
from neurova.security.skill_scanner import DOC_ASSET_SUFFIXES
from neurova.core.time_utils import nowIso as _now

logger = get_logger(__name__)

OCR_MODES = ("auto", "on", "off")

# ── HS-25 scan 任务感知切块（默认 off；仅对话文本启用）──────────
SCAN_CHUNKING_ENV = "NEUROVA_KB_SCAN_CHUNKING"
SCAN_CHUNK_MIN_TURNS = 3
SCAN_CHUNK_MAX_CHARS = 40000
SCAN_OUTLINE_TURN_PREVIEW_CHARS = 300
SCAN_OUTLINE_MAX_CHARS = 12000
_SCAN_TRUTHY = ("1", "true", "on", "yes", "scan")
_TURN_PREFIX_RE = re.compile(
    r"^(?:\*\*)?(用户|助手|系统|客服|user|assistant|system|human|ai)(?:\*\*)?\s*[:：]\s*",
    re.IGNORECASE | re.MULTILINE,
)


def scanChunkingEnabled() -> bool:
    """scan 任务感知切块开关：默认 off，仅显式真值启用（实验模式）。"""
    raw = str(os.environ.get(SCAN_CHUNKING_ENV, "") or "").strip().lower()
    return raw in _SCAN_TRUTHY


def _normalizeSpeaker(raw: str) -> str:
    speaker = str(raw or "").strip()
    return speaker.lower() if speaker.isascii() else speaker


def splitConversationTurns(text: str) -> List[Dict[str, Any]]:
    """把对话文本切成连续轮次（char 范围覆盖全文、无缺口/无重叠）。

    非对话文本（不足 2 个说话人标记或不足 2 个不同说话人）返回 []，调用方回退固定切块。
    """
    raw = str(text or "")
    matches = list(_TURN_PREFIX_RE.finditer(raw))
    if len(matches) < 2:
        return []
    speakers = {_normalizeSpeaker(m.group(1)) for m in matches}
    if len(speakers) < 2:
        return []
    turns: List[Dict[str, Any]] = []
    if matches[0].start() > 0:
        preamble = raw[:matches[0].start()]
        if preamble:
            turns.append({
                "index": 0, "speaker": "system", "text": preamble,
                "char_start": 0, "char_end": len(preamble), "prefixed": False,
            })
    for pos, match in enumerate(matches):
        start = match.start()
        end = matches[pos + 1].start() if pos + 1 < len(matches) else len(raw)
        if end <= start:
            continue
        turns.append({
            "index": len(turns),
            "speaker": _normalizeSpeaker(match.group(1)),
            "text": raw[start:end],
            "char_start": start,
            "char_end": end,
            "prefixed": True,
        })
    return turns


def isConversationText(text: str) -> bool:
    """是否具备可任务切分的对话形态（至少两轮、两个说话人）。"""
    return len(splitConversationTurns(text)) >= 2


def _oneLine(text: str, limit: int) -> str:
    line = " ".join(str(text or "").split())
    return line[:limit]


def defaultScanOutline(turns: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """无 LLM 时的确定性 outline：每轮首行摘要 + 每 minTurns 轮一个切分边界。"""
    out = []
    for pos, turn in enumerate(turns):
        summary = _oneLine(turn.get("text") or "", 120) or f"第{pos + 1}轮"
        boundary = ((pos + 1) % SCAN_CHUNK_MIN_TURNS == 0) or pos == len(turns) - 1
        out.append({"turn": turn.get("index", pos), "summary": summary, "boundary": boundary})
    return out


def buildScanOutlinePrompt(
    turns: List[Dict[str, Any]],
    *,
    previewChars: int = SCAN_OUTLINE_TURN_PREVIEW_CHARS,
    maxChars: int = SCAN_OUTLINE_MAX_CHARS,
) -> str:
    """构造 outline 提示词：逐轮 1 行摘要 + 是否任务边界的 JSON 数组。"""
    header = (
        "你是长会话任务扫描器。逐轮阅读下面的对话轮次，为每一轮写一行摘要，"
        "并判断该轮是否结束一个独立任务。\n"
        '只输出 JSON 数组，每项形如 {"turn": 0, "summary": "一句话摘要", "boundary": false}；'
        "boundary=true 表示这一轮结束一个可切分的独立任务。\n"
        "禁止引入对话之外的信息或使用外部知识；只依据下列对话轮次判断；不得遗漏任何轮次。\n\n"
    )
    lines: List[str] = []
    used = 0
    truncated = False
    limit = max(200, int(maxChars))
    for pos, turn in enumerate(turns or []):
        preview = _oneLine(turn.get("text") or "", max(20, int(previewChars)))
        line = f"[第{pos + 1}轮 turn={turn.get('index', pos)}] {turn.get('speaker', '')}: {preview}\n"
        if used + len(line) > limit:
            truncated = True
            break
        lines.append(line)
        used += len(line)
    if truncated:
        lines.append("[其余轮次省略]\n")
    return header + "".join(lines)


def _outlineBoundary(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    raw = str(value or "").strip().lower()
    return raw in ("1", "true", "yes", "on", "boundary")


def _normalizeOutline(
    outline: Any, turns: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """把已解析 outline 补齐到每轮一条；非法条目回落确定性 outline。"""
    defaults = defaultScanOutline(turns)
    if outline is None:
        return defaults
    rows = outline
    if isinstance(rows, str):
        rows = parseScanOutlineResponse(rows, turns)
    if isinstance(rows, dict):
        rows = rows.get("turns")
    if not isinstance(rows, list):
        return defaults
    out = [dict(item) for item in defaults]
    for pos, item in enumerate(rows):
        if not isinstance(item, dict):
            continue
        rawIndex = item.get("turn", pos)
        try:
            index = int(rawIndex)
        except (TypeError, ValueError):
            continue
        if index < 0 or index >= len(turns):
            continue
        summary = _oneLine(item.get("summary") or "", 160) or out[index]["summary"]
        out[index] = {
            "turn": index,
            "summary": summary,
            "boundary": _outlineBoundary(item.get("boundary")),
        }
    return out


def parseScanOutlineResponse(raw: Any, turns: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """解析 outline JSON（容忍围栏文本）；畸形输入显式抛 ValueError。"""
    if not turns:
        raise ValueError("scan_outline_no_turns")
    text = str(raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        payloadText = text[start:end + 1]
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            payloadText = text[start:end + 1]
        else:
            raise ValueError("scan_outline_invalid_json")
    try:
        payload = json.loads(payloadText)
    except (TypeError, ValueError) as exc:
        raise ValueError("scan_outline_invalid_json") from exc
    rows = payload.get("turns") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("scan_outline_not_array")
    valid = [item for item in rows if isinstance(item, dict)]
    if not valid:
        raise ValueError("scan_outline_no_items")
    return _normalizeOutline(valid, turns)


def _pieceRecord(
    content: str, turns: List[Dict[str, Any]], outline: List[Dict[str, Any]],
    *,
    firstPos: int, lastPos: int, charStart: int, charEnd: int,
    turnCount: int, oversized: bool = False,
) -> Dict[str, Any]:
    summaries = [
        outline[turns[pos]["index"]].get("summary") or ""
        for pos in range(firstPos, min(lastPos + 1, len(turns)))
    ]
    summary = _oneLine("；".join(s for s in summaries if s), 240)
    return {
        "content": content[charStart:charEnd],
        "char_start": charStart,
        "char_end": charEnd,
        "turn_start": turns[firstPos]["index"],
        "turn_end": turns[lastPos]["index"],
        "turn_count": turnCount,
        "summary": summary,
        "speaker_start": turns[firstPos].get("speaker", ""),
        "speaker_end": turns[lastPos].get("speaker", ""),
        "oversized": bool(oversized),
    }


def buildScanPieces(
    content: str,
    outline: Any = None,
    *,
    turns: Optional[List[Dict[str, Any]]] = None,
    maxChars: int = SCAN_CHUNK_MAX_CHARS,
    minTurns: int = SCAN_CHUNK_MIN_TURNS,
) -> List[Dict[str, Any]]:
    """按 outline 边界把对话轮次装成连续 piece：≥minTurns 轮、≤maxChars 字符、无重叠/无缺口。"""
    raw = str(content or "")
    turnList = turns if turns is not None else splitConversationTurns(raw)
    if not turnList:
        return []
    if (
        turnList[0].get("char_start") != 0
        or turnList[-1].get("char_end") != len(raw)
        or any(
            turnList[i].get("char_end") != turnList[i + 1].get("char_start")
            for i in range(len(turnList) - 1)
        )
    ):
        return []
    normalized = _normalizeOutline(outline, turnList)
    cap = max(1, int(maxChars))
    floorTurns = max(1, int(minTurns))

    pieces: List[Dict[str, Any]] = []
    current: List[int] = []
    currentLen = 0

    def _flush() -> None:
        nonlocal currentLen
        if not current:
            return
        first = turnList[current[0]]
        last = turnList[current[-1]]
        piece = _pieceRecord(
            raw, turnList, normalized,
            firstPos=current[0], lastPos=current[-1],
            charStart=first["char_start"], charEnd=last["char_end"],
            turnCount=len(current),
        )
        pieces.append(piece)
        current.clear()
        currentLen = 0

    for pos, turn in enumerate(turnList):
        turnText = str(turn.get("text") or "")
        if len(turnText) > cap:
            _flush()
            offset = turn["char_start"]
            while offset < turn["char_end"]:
                segEnd = min(turn["char_end"], offset + cap)
                piece = _pieceRecord(
                    raw, turnList, normalized,
                    firstPos=pos, lastPos=pos,
                    charStart=offset, charEnd=segEnd,
                    turnCount=1, oversized=True,
                )
                pieces.append(piece)
                offset = segEnd
            continue
        if current and currentLen + len(turnText) > cap:
            _flush()
        current.append(pos)
        currentLen += len(turnText)
        remaining = len(turnList) - pos - 1
        if (
            remaining >= floorTurns
            and len(current) >= floorTurns
            and normalized[turn.get("index", pos)].get("boundary")
        ):
            _flush()
    _flush()

    # 短尾合并：非超长切片的 <minTurns 尾片尽量并回前片（不超 maxChars，不产生缺口）
    merged: List[Dict[str, Any]] = []
    for piece in pieces:
        if (
            merged
            and not piece.get("oversized")
            and not merged[-1].get("oversized")
            and piece.get("turn_count", 0) < floorTurns
            and merged[-1]["char_end"] == piece["char_start"]
            and piece["char_end"] - merged[-1]["char_start"] <= cap
        ):
            prev = merged.pop()
            firstPos = next(
                (i for i, t in enumerate(turnList) if t["index"] == prev["turn_start"]), 0,
            )
            lastPos = next(
                (i for i, t in enumerate(turnList) if t["index"] == piece["turn_end"]),
                len(turnList) - 1,
            )
            merged.append(_pieceRecord(
                raw, turnList, normalized,
                firstPos=firstPos, lastPos=lastPos,
                charStart=prev["char_start"], charEnd=piece["char_end"],
                turnCount=lastPos - firstPos + 1,
            ))
        else:
            merged.append(piece)

    for index, piece in enumerate(merged):
        piece["index"] = index
    # 最终完整性校验：首尾覆盖全文且相邻零缺口/零重叠
    if not merged:
        return []
    if merged[0]["char_start"] != 0 or merged[-1]["char_end"] != len(raw):
        return []
    for index, piece in enumerate(merged):
        if piece["content"] != raw[piece["char_start"]:piece["char_end"]]:
            return []
        if index and merged[index - 1]["char_end"] != piece["char_start"]:
            return []
    return merged


def _scanChunksFromPieces(pieces: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    children: List[Dict[str, Any]] = []
    for index, piece in enumerate(pieces):
        children.append({
            "content": piece["content"],
            "index": index,
            "char_start": piece["char_start"],
            "char_end": piece["char_end"],
            "context_header": "",
            "page": 1,
            "heading_path": [],
            "scan_mode": "scan",
            "turn_start": piece["turn_start"],
            "turn_end": piece["turn_end"],
            "turn_count": piece["turn_count"],
            "task_summary": piece["summary"],
        })
    return children
LEGACY_EXTENSIONS = {".doc": "docx", ".ppt": "pptx", ".xls": "xlsx"}
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_PAGE_NO_RE = re.compile(r"^\s*(?:第\s*)?\d+\s*(?:页|/\s*\d+)?\s*$")


def resolveSourceDates(metadata: Dict[str, Any], *, ingest_time: str) -> tuple:
    """源文档自身时间（批 TA，P1-5 起为全仓唯一事实源）。

    管线元数据优先（created_at/modified_at）；缺失回退抓取（入库）时刻——
    诚实记"我知道的最早时间"，不编造更早的历史；两者皆缺留空。

    消费方：knowledge_ingestion._import_file_data（文件/网页导入）与
    knowledge.ingest_bridge._ingestPayload（企微入站）。两边界消费同一
    parse_document 产物，口径必须同源——第二份定义即漂移温床。
    """
    created = str(metadata.get("created_at") or "")
    modified = str(metadata.get("modified_at") or "")
    if not created:
        created = ingest_time
    if not modified:
        modified = ingest_time or created
    return created, modified


class DocumentParseError(RuntimeError):
    """带可读原因的解析失败；调用方把 reason 原样报给用户。"""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


@dataclass
class ParsedDocument:
    doc_id: str
    source_type: str
    source_path: str
    ingest_time: str
    content: str
    metadata: Dict[str, Any]
    pages: List[Dict[str, Any]] = field(default_factory=list)
    chunks: List[Dict[str, Any]] = field(default_factory=list)
    parents: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "source_type": self.source_type,
            "source_path": self.source_path,
            "ingest_time": self.ingest_time,
            "content": self.content,
            "metadata": dict(self.metadata),
            "pages": [dict(page) for page in self.pages],
            "chunks": [dict(chunk) for chunk in self.chunks],
            "warnings": list(self.warnings),
        }


def _ext(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower()


def _source_type(filename: str) -> str:
    ext = _ext(filename).lstrip(".")
    if ext in ("md", "markdown"):
        return "md"
    if ext in ("json", "yaml", "yml", "toml"):
        return "json"
    if ext in ("png", "jpg", "jpeg", "bmp", "tif", "tiff", "webp"):
        return "image"
    return ext or "unknown"


def _documentMetadata(data: bytes, ext: str) -> Dict[str, str]:
    """抽取文档核心属性（标题/作者/创建/修改）；失败一律空值，不猜。"""
    try:
        if ext == ".docx":
            from docx import Document

            props = Document(io.BytesIO(data)).core_properties
            def _iso(value):
                return value.isoformat() if hasattr(value, "isoformat") else str(value or "")
            return {
                "title": str(props.title or ""),
                "author": str(props.author or ""),
                "created_at": _iso(props.created),
                "modified_at": _iso(props.modified),
            }
        if ext == ".pdf":
            import pypdfium2 as pdfium

            doc = pdfium.PdfDocument(data)
            try:
                meta = doc.get_metadata_dict() or {}
            finally:
                doc.close()
            return {
                "title": str(meta.get("Title") or ""),
                "author": str(meta.get("Author") or ""),
                "created_at": str(meta.get("CreationDate") or ""),
                "modified_at": str(meta.get("ModDate") or ""),
            }
    except Exception:  # noqa: BLE001 - 元数据缺失不影响正文解析
        return {}
    return {}


# ── OCR ──────────────────────────────────────────────────────
# 引擎契约与选择器在 `ocr_engines` 单源（升级计划 A2）：RapidOCR/PaddleOCR/
# Tesseract 同一契约，NEUROVA_KB_OCR_ENGINE 选择，缺省 rapidocr 行为不变。


def _render_pdf_page(data: bytes, page_index: int) -> bytes:
    try:
        import pypdfium2 as pdfium
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError("ocr_render_unavailable", "pypdfium2 未安装") from exc
    doc = pdfium.PdfDocument(data)
    try:
        # v5 默认 fill_color 白底不透明、自动选 BGR，与旧 fitz get_pixmap(alpha=False) 等价
        bitmap = doc[page_index].render(scale=2)
        buf = io.BytesIO()
        bitmap.to_pil().save(buf, format="PNG")
        return buf.getvalue()
    finally:
        doc.close()


# ── 清洗 ─────────────────────────────────────────────────────


def _clean_line(line: str) -> str:
    line = unicodedata.normalize("NFKC", line or "")
    line = "".join(
        ch for ch in line
        if ch in ("\n", "\t") or (ord(ch) >= 32 and ord(ch) != 127)
    )
    return line.rstrip()


def _clean_pages(pages: List[str]) -> List[str]:
    """清洗并去掉重复页眉/页脚；只动页首/页尾重复行，不改正文中段。"""
    cleaned = [[_clean_line(line) for line in (page or "").splitlines()] for page in pages]
    if len(cleaned) < 2:
        return ["\n".join(lines).strip() for lines in cleaned]
    threshold = max(2, int(len(cleaned) * 0.7))
    edge_counts: Dict[str, int] = {}
    for lines in cleaned:
        nonempty = [line for line in lines if line.strip()]
        for line in set(nonempty[:2] + nonempty[-2:]):
            if len(line) <= 200:
                edge_counts[line] = edge_counts.get(line, 0) + 1
    repeated = {line for line, count in edge_counts.items() if count >= threshold}
    out: List[str] = []
    for lines in cleaned:
        kept = []
        for index, line in enumerate(lines):
            edge = index < 2 or index >= len(lines) - 2
            if edge and line in repeated:
                continue
            if _PAGE_NO_RE.match(line):
                continue
            kept.append(line)
        out.append("\n".join(kept).strip())
    return out


def _clean_content(text: str) -> str:
    text = "\n".join(_clean_line(line) for line in (text or "").splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:MAX_EXTRACT_CHARS]


# ── 旧版 Office ──────────────────────────────────────────────


def legacyOfficeAvailable() -> bool:
    return bool(_officeBinary())


def _officeBinary() -> str:
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _convertLegacyOffice(data: bytes, ext: str) -> Tuple[bytes, str]:
    target = LEGACY_EXTENSIONS.get(ext)
    binary = _officeBinary()
    if target is None:
        raise DocumentParseError("unsupported_format", ext)
    if not binary:
        raise DocumentParseError(
            "legacy_office_unavailable",
            "LibreOffice 未安装，无法转换 %s" % ext,
        )
    with tempfile.TemporaryDirectory(prefix="neurova-legacy-") as work:
        src = Path(work) / ("source" + ext)
        src.write_bytes(data)
        try:
            subprocess.run(
                [binary, "--headless", "--convert-to", target, "--outdir", work, str(src)],
                check=True, capture_output=True, timeout=60,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise DocumentParseError("legacy_convert_failed", str(exc)) from exc
        converted = Path(work) / ("source." + target)
        if not converted.exists():
            raise DocumentParseError("legacy_convert_failed", "converted file missing")
        return converted.read_bytes(), "." + target


# ── 结构/分块 ────────────────────────────────────────────────


def _headingStack(spans: List[Tuple[int, int, str]], position: int) -> List[str]:
    stack: List[Tuple[int, str]] = []
    for start, level, text in spans:
        if start > position:
            break
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, text))
    return [text for _level, text in stack]


def _pageFor(position: int, spans: List[Tuple[int, int]]) -> int:
    page = 1
    for index, (start, end) in enumerate(spans, start=1):
        if start <= position < end:
            return index
        if position >= end:
            page = index
    return page


def _markdownHeadingSpans(content: str) -> List[Tuple[int, int, str]]:
    spans: List[Tuple[int, int, str]] = []
    position = 0
    for line in (content or "").splitlines(True):
        match = _HEADING_RE.match(line.rstrip("\n"))
        if match:
            spans.append((position, len(match.group(1)), match.group(2).strip()))
        position += len(line)
    return spans


def addChunkContext(parsed: ParsedDocument, contextChars: int = 300) -> ParsedDocument:
    """给同文档相邻块附有界只读上下文；正文块保持不变，避免检索重复计权。"""
    budget = max(0, int(contextChars))
    previous = None
    for chunk in parsed.chunks:
        docId = str(chunk.get("doc_id") or parsed.doc_id)
        chunk["doc_id"] = docId
        sameDocument = previous is not None and str(previous.get("doc_id")) == docId
        chunk["context_before"] = (
            str(previous.get("content") or "")[-budget:] if sameDocument and budget else ""
        )
        chunk["context_after"] = ""
        previous = chunk
    for index, chunk in enumerate(parsed.chunks):
        following = parsed.chunks[index + 1] if index + 1 < len(parsed.chunks) else None
        if following is not None and str(following.get("doc_id")) == str(chunk.get("doc_id")):
            chunk["context_after"] = str(following.get("content") or "")[:budget] if budget else ""
        parts = []
        if chunk["context_before"]:
            parts.append("前文：\n" + chunk["context_before"])
        parts.append("本块：\n" + str(chunk.get("content") or ""))
        if chunk["context_after"]:
            parts.append("后文：\n" + chunk["context_after"])
        chunk["extraction_text"] = "\n".join(parts)
    return parsed


def _chunkDocument(
    pages: List[Dict[str, Any]],
    headingSpans: List[Tuple[int, int, str]],
    pageHeading: Dict[int, List[str]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按页分块：块不跨页，页码/标题路径可直接回指。"""
    allChildren: List[Dict[str, Any]] = []
    allParents: List[Dict[str, Any]] = []
    pageStart = 0
    for page in pages:
        pageNo = int(page.get("page") or 1)
        body = str(page.get("text") or "")
        children, parents = build_entry_chunks(body)
        for child in children:
            localStart = int(child.get("char_start") or 0)
            globalStart = pageStart + localStart
            globalEnd = pageStart + int(child.get("char_end") or localStart)
            heading = _headingStack(headingSpans, globalStart)
            if not heading:
                heading = list(pageHeading.get(pageNo) or [])
            child["page"] = pageNo
            child["heading_path"] = heading
            child["char_start"] = globalStart
            child["char_end"] = globalEnd
            allChildren.append(child)
        for parent in parents:
            localStart = int(parent.get("char_start") or 0)
            localEnd = int(parent.get("char_end") or localStart)
            parent["page"] = pageNo
            parent["heading_path"] = list(pageHeading.get(pageNo) or [])
            parent["char_start"] = pageStart + localStart
            parent["char_end"] = pageStart + localEnd
            allParents.append(parent)
        pageStart += len(body) + 1  # content 用 "\n" 连接页
    return allChildren, allParents


#: 抽取器只认两档：`text` 走纯文本抽取，`document` 走文档抽取。
#: 这张表是**抽取契约**，与"哪些后缀算文档类、可降为报告项"那份安全裁决不是同一件事——
#: 后者只在 `security/skill_scanner.py` 的 `DOC_ASSET_SUFFIXES` 一处定义（§6-189 裁定甲），
#: 本表以它为基础，不再另抄一份文档后缀。
#: 两处形状**刻意不同**：本表以字符串（`os.path.splitext` 的产物）为语义，故从裁决表派生
#: 再 `split`；裁决表那处是容器字面量。同形会被
#: `tests/unit/security/test_installGateDocFilesAreReportOnly.py` 判成"豁免口径第二份"
#: ——它按"文档后缀凑在一个容器字面量里"找副本，这判据是对的：两份同形的表迟早各自漂移。
#:
#: `.rst`/`.log` 两种不在裁决表里：没人当资产，却照样该按文本读，故在此追加。
_TEXT_EXTRACT_SUFFIXES = frozenset(
    " ".join(sorted(DOC_ASSET_SUFFIXES)).split() + [".rst", ".log"]
)


def _fileTypeFor(ext: str) -> str:
    """`extract_attachment_text` 的 `file_type` 入参：`text` 走解码抽取，其余走格式分支。

    后缀表是**本模块上方那一张**（从安全裁决表 `DOC_ASSET_SUFFIXES` 派生、再追加
    `.rst`/`.log`）。`security.skill_scanner.TEXT_DOCUMENT_SUFFIXES` 是同一件事的第二份
    口径（9 个后缀），两张表迟早各自漂移——抽取契约只认一处。
    """
    return "text" if ext in _TEXT_EXTRACT_SUFFIXES else "document"


def parse_document(
    data: bytes,
    filename: str,
    *,
    source_path: str = "",
    source_type: str = "",
    ocr_mode: str = "auto",
    ocr_engine: Any = None,
    engine_mode: str = "structured",
    chunk_mode: str = "",
    scan_outline: Any = None,
) -> ParsedDocument:
    """结构化解析单个文档；失败抛 DocumentParseError(reason)。

    `engine_mode="legacy"` 走旧的 `attachment_parser` 抽取（无页码/OCR 编排），
    作为迁移期的运行时回退开关；默认 structured。
    """
    if not data:
        raise DocumentParseError("empty_file")
    # 资源治理 P1-3：输入体积预算——在任何格式分支（含旧管线）之前快速失败。
    from neurova.knowledge.parse_budget import (
        FileParseBudgetError,
        assertParseInputBudget,
    )

    assertParseInputBudget(data, filename)
    if str(engine_mode or "").strip().lower() == "legacy":
        return _parseLegacy(data, filename, source_path=source_path,
                            source_type=source_type)
    requestedChunkMode = str(chunk_mode or "").strip().lower()
    if requestedChunkMode and requestedChunkMode not in ("fixed", "scan"):
        raise DocumentParseError("invalid_chunk_mode", requestedChunkMode)
    useScanChunking = requestedChunkMode == "scan" or (
        not requestedChunkMode and scanChunkingEnabled()
    )
    mode = str(ocr_mode or "auto").lower()
    if mode not in OCR_MODES:
        mode = "auto"
    ext = _ext(filename)
    sourceType = source_type or _source_type(filename)
    warnings: List[str] = []
    pagesRaw: List[str] = []
    pageHeading: Dict[int, List[str]] = {}
    headingSpans: List[Tuple[int, int, str]] = []
    engine = ocr_engine
    ocrMeta: Dict[str, Any] = {}
    # 影子对比要打回**原始**输入：旧格式转换会重绑 data，先留底。
    rawInput = data
    originalExt = ext
    # 主路标注按实际分支：图片等格式在 kreuzberg 模式下仍走本管线编排。
    pipelineName = "structured"

    try:
        # .xls 直读（A7）：xlrd 可用就走直读（产出与 xlsx 同形），缺席回落 LibreOffice。
        xlsSheets = extract_xls_sheets(data) if ext == ".xls" else None
        # 资源治理 P1-3：表格预算（行数/单元格面积）在进入后续编排前快速失败。
        if xlsSheets is not None:
            from neurova.knowledge.parse_budget import assertSheetsBudget

            assertSheetsBudget(xlsSheets, filename)
        if xlsSheets is None and ext in LEGACY_EXTENSIONS:
            # source_type 保留原始旧格式，解析按转换后的新格式走。
            data, ext = _convertLegacyOffice(data, ext)
        if parser_shadow.kreuzbergMainEnabled(ext):
            # Kreuzberg 统一抽取（拍板迁移）：内容层归 kreuzberg，本管线保留
            # 清洗/分块/标题编排；OCR 仍走引擎层（图片分支不经过这里），
            # 抽取失败诚实报错，不静默回落双主路。
            pagesRaw = [parser_shadow.kreuzbergExtract(rawInput, originalExt)]
            pipelineName = "kreuzberg"
        elif ext == ".pdf":
            pagesRaw = extract_pdf_pages(data)
            # 资源治理 P1-3：页数预算（巨型 PDF 拖垮解析线程前快速失败）。
            from neurova.knowledge.parse_budget import assertPagesBudget

            assertPagesBudget(len(pagesRaw), filename)
            if engine is None:
                engine = selectOcrEngine()
            # 逐页：有文字层用文字层；空页/on 模式渲染 OCR
            prepared: List[str] = []
            for index in range(len(pagesRaw)):
                text = pagesRaw[index] or ""
                needOcr = mode == "on" or (mode == "auto" and not text.strip())
                if needOcr:
                    if engine is None or not engine.available():
                        if not text.strip():
                            warnings.append("page_%d:ocr_unavailable" % (index + 1))
                    else:
                        try:
                            image = _render_pdf_page(data, index)
                            ocrText, confidence, name = engine.recognize(image)
                            if ocrText:
                                text = ocrText
                                ocrMeta.setdefault("ocr_used", True)
                                ocrMeta.setdefault("ocr_engine", name)
                                ocrMeta.setdefault("_scores", []).append(confidence)
                        except DocumentParseError as exc:
                            warnings.append("page_%d:%s" % (index + 1, exc.reason))
                prepared.append(text)
            pagesRaw = prepared
        elif ext == ".docx":
            blocks = extract_docx_blocks(data)
            parts: List[str] = []
            cursor = 0
            for block in blocks:
                text = str(block.get("text") or "").strip()
                if not text:
                    continue
                if parts:
                    cursor += 1
                start = cursor
                parts.append(text)
                cursor += len(text)
                if block.get("kind") == "heading":
                    headingSpans.append((start, int(block.get("level") or 1), text))
            pagesRaw = ["\n".join(parts)]
        elif ext == ".xlsx":
            sheets = extract_xlsx_sheets(data)
            pagesRaw = [
                ("[工作表: %s]\n%s" % (sheet.get("title") or "", sheet.get("text") or "")).strip()
                for sheet in sheets
            ]
            pageHeading = {
                index: [str(sheet.get("title") or "")]
                for index, sheet in enumerate(sheets, start=1)
            }
        elif xlsSheets is not None:
            # .xls 直读：与 xlsx 分支同形消费（同一份"表格→文本"口径）。
            pagesRaw = [
                ("[工作表: %s]\n%s" % (sheet.get("title") or "", sheet.get("text") or "")).strip()
                for sheet in xlsSheets
            ]
            pageHeading = {
                index: [str(sheet.get("title") or "")]
                for index, sheet in enumerate(xlsSheets, start=1)
            }
        elif ext == ".pptx":
            slides = extract_pptx_slides(data)
            pagesRaw = [
                ("[幻灯片 %d]\n%s" % (index, text or "")).strip()
                for index, text in enumerate(slides, start=1)
            ]
            pageHeading = {index: ["幻灯片 %d" % index] for index in range(1, len(pagesRaw) + 1)}
        elif ext in _IMAGE_EXTENSIONS:
            if mode == "off":
                raise DocumentParseError("ocr_disabled_for_image")
            engine = engine or selectOcrEngine()
            if not engine.available():
                raise DocumentParseError(
                    "ocr_unavailable", "%s 未安装或不可用" % engine.name)
            text, confidence, name = engine.recognize(data)
            pagesRaw = [text]
            ocrMeta = {
                "ocr_used": True,
                "ocr_engine": name,
                "_scores": [confidence] if text else [],
            }
        else:
            text, status = extract_attachment_text(
                data, filename, _fileTypeFor(ext)
            )
            if text is None:
                raise DocumentParseError(status or "unsupported_format")
            pagesRaw = [text]
    except FileParseBudgetError:
        # 资源治理 P1-3：预算异常保持原样穿透（调用方按 budget 语义处置），
        # 不得被下方宽 except 重包成 parse_failed 丢掉判定语义。
        raise
    except DocumentParseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError("parse_failed:%s" % type(exc).__name__, str(exc)) from exc

    pagesClean = _clean_pages(pagesRaw)
    content = _clean_content("\n".join(pagesClean))
    if not content:
        raise DocumentParseError("no_extractable_text")
    pages = [{"page": index, "text": text, "ocr_used": bool(ocrMeta.get("ocr_used"))}
             for index, text in enumerate(pagesClean, start=1)]
    if not headingSpans:
        headingSpans = _markdownHeadingSpans(content)
    scanUsed = False
    children: List[Dict[str, Any]] = []
    parents: List[Dict[str, Any]] = []
    if useScanChunking and isConversationText(content):
        outlineData = scan_outline
        if outlineData is None:
            outlineData = defaultScanOutline(splitConversationTurns(content))
        scanTurns = splitConversationTurns(content)
        pieces = buildScanPieces(content, outlineData, turns=scanTurns)
        if pieces:
            children = _scanChunksFromPieces(pieces)
            parents = []
            scanUsed = True
    if not scanUsed:
        children, parents = _chunkDocument(pages, headingSpans, pageHeading)
    scores = ocrMeta.pop("_scores", [])
    core = _documentMetadata(data, ext)
    metadata = {
        "title": core.get("title") or Path(filename).stem or filename,
        "author": core.get("author", ""),
        "created_at": core.get("created_at", ""),
        "modified_at": core.get("modified_at", ""),
        "pipeline": pipelineName,
        "ocr_used": bool(ocrMeta.get("ocr_used")),
        "ocr_engine": str(ocrMeta.get("ocr_engine") or ""),
        "ocr_confidence_avg": (
            round(sum(scores) / len(scores), 4) if scores else None
        ),
        "page_count": len(pages),
        "source_filename": filename,
        "warnings": list(warnings),
    }
    if scanUsed:
        metadata["chunk_mode"] = "scan"
        metadata["scan_piece_count"] = len(children)
        metadata["scan_turn_count"] = len(scanTurns)
    # Kreuzberg 影子对比（A7）：只挂读数，不改主路任何产出；影子失败不波及解析。
    if parser_shadow.shadowEnabled():
        try:
            metadata["parser_shadow"] = parser_shadow.kreuzbergShadowCompare(
                rawInput, filename, originalExt,
                str(metadata["title"]), content)
        except Exception as exc:  # noqa: BLE001 - 影子只读数，不挡主路
            logger.debug("Kreuzberg 影子对比跳过: %s", exc)
    parsed = ParsedDocument(
        doc_id=str(uuid.uuid4()),
        source_type=sourceType,
        source_path=source_path or filename,
        ingest_time=_now(),
        content=content,
        metadata=metadata,
        pages=pages,
        chunks=children,
        parents=parents,
        warnings=warnings,
    )
    return addChunkContext(parsed)


def _parseLegacy(
    data: bytes, filename: str, *, source_path: str = "", source_type: str = ""
) -> ParsedDocument:
    """迁移期回退：沿用旧的单段文本抽取，不生成页码/标题层级/OCR 编排。"""
    ext = _ext(filename)
    text, status = extract_attachment_text(data, filename, _fileTypeFor(ext))
    if text is None:
        raise DocumentParseError(status or "unsupported_format")
    pagesClean = _clean_pages([text])
    content = _clean_content("\n".join(pagesClean))
    if not content:
        raise DocumentParseError("no_extractable_text")
    pages = [{"page": 1, "text": pagesClean[0], "ocr_used": False}]
    headingSpans = _markdownHeadingSpans(content)
    children, parents = _chunkDocument(pages, headingSpans, {})
    core = _documentMetadata(data, ext)
    metadata = {
        "title": core.get("title") or Path(filename).stem or filename,
        "author": core.get("author", ""),
        "created_at": core.get("created_at", ""),
        "modified_at": core.get("modified_at", ""),
        "pipeline": "legacy",
        "ocr_used": False,
        "ocr_engine": "",
        "ocr_confidence_avg": None,
        "page_count": 1,
        "source_filename": filename,
        "warnings": ["legacy_pipeline"],
    }
    parsed = ParsedDocument(
        doc_id=str(uuid.uuid4()),
        source_type=source_type or _source_type(filename),
        source_path=source_path or filename,
        ingest_time=_now(),
        content=content,
        metadata=metadata,
        pages=pages,
        chunks=children,
        parents=parents,
        warnings=["legacy_pipeline"],
    )
    return addChunkContext(parsed)
