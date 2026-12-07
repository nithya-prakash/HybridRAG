"""Turn an uploaded file into chunks that keep their section headings and page number.

Each parser returns blocks (paragraphs, list items, code) with the heading path above
them. The chunker packs consecutive blocks under the same heading into chunks of at
most `chunk_max_tokens`, carrying a short overlap from the previous chunk.
"""

from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from io import BytesIO

import docx
import pymupdf
import tiktoken
from markdown_it import MarkdownIt

from app.config import get_settings

SUPPORTED_TYPES = ("pdf", "docx", "md", "txt")
CHARS_PER_PAGE = 3000  # DOCX, Markdown and text have no pages, so the page is estimated


class ParsingError(Exception):
    pass


@dataclass
class Block:
    text: str
    heading_path: list[str] = field(default_factory=list)
    page_number: int | None = None


@dataclass
class ParsedChunk:
    content: str
    chunk_index: int
    page_number: int | None
    section_path: list[str]


def _push_heading(stack: list[tuple[int, str]], level: int, title: str) -> None:
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, title))


def _path(stack: list[tuple[int, str]]) -> list[str]:
    return [title for _, title in stack]


def _decode(content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ParsingError(f"Not valid UTF-8 text: {exc}") from exc


def parse_pdf(content: bytes) -> list[Block]:
    """PDFs rarely mark headings, so a short line in a larger font than the body counts
    as one. The body size is the font size that covers the most characters."""
    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise ParsingError(f"Could not open PDF: {exc}") from exc
    with doc:
        pages = []
        size_counts: Counter[float] = Counter()
        for page in doc:
            lines = []
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") != 0:
                    continue
                line_texts = ["".join(s["text"] for s in line["spans"]) for line in block["lines"]]
                text = " ".join(t.strip() for t in line_texts if t.strip())
                sizes = [s["size"] for line in block["lines"] for s in line["spans"]]
                size = max(sizes, default=0.0)
                if text:
                    lines.append((text, size))
                    if size > 0:
                        size_counts[round(size)] += len(text)
            pages.append(lines)

    if not size_counts:
        return []
    body_size = size_counts.most_common(1)[0][0]
    blocks: list[Block] = []
    stack: list[tuple[int, str]] = []
    for page_number, lines in enumerate(pages, start=1):
        for text, size in lines:
            ratio = size / body_size
            level = 1 if ratio >= 1.5 else 2 if ratio >= 1.3 else 3 if ratio >= 1.15 else None
            if level and len(text.split()) <= 20:
                _push_heading(stack, level, text)
            else:
                blocks.append(Block(text, _path(stack), page_number))
    return blocks


def parse_docx(content: bytes) -> list[Block]:
    try:
        paragraphs = docx.Document(BytesIO(content)).paragraphs
    except Exception as exc:
        raise ParsingError(f"Could not parse DOCX: {exc}") from exc
    blocks: list[Block] = []
    stack: list[tuple[int, str]] = []
    offset = 0
    for paragraph in paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        style = paragraph.style.name if paragraph.style else ""
        level = 1 if style == "Title" else None
        if style.startswith("Heading ") and style[8:].isdigit():
            level = int(style[8:])
        if level:
            _push_heading(stack, level, text)
        else:
            blocks.append(Block(text, _path(stack), offset // CHARS_PER_PAGE + 1))
        offset += len(text) + 2
    return blocks


def parse_markdown(content: bytes) -> list[Block]:
    blocks: list[Block] = []
    stack: list[tuple[int, str]] = []
    heading_level = None
    offset = 0
    for token in MarkdownIt("commonmark").parse(_decode(content)):
        if token.type == "heading_open":
            heading_level = int(token.tag[1:])
        elif token.type == "heading_close":
            heading_level = None
        elif token.type in ("inline", "fence", "code_block"):
            text = token.content.strip() if token.type == "inline" else token.content.rstrip("\n")
            if not text.strip():
                continue
            if heading_level is not None:
                _push_heading(stack, heading_level, text)
                continue
            blocks.append(Block(text, _path(stack), offset // CHARS_PER_PAGE + 1))
            offset += len(text) + 2
    return blocks


def parse_text(content: bytes) -> list[Block]:
    blocks = []
    offset = 0
    for paragraph in _decode(content).split("\n\n"):
        if paragraph.strip():
            blocks.append(Block(paragraph.strip(), [], offset // CHARS_PER_PAGE + 1))
        offset += len(paragraph) + 2
    return blocks


PARSERS = {"pdf": parse_pdf, "docx": parse_docx, "md": parse_markdown, "txt": parse_text}


@lru_cache
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    return len(_encoding().encode(text)) if text else 0


def _last_tokens(text: str, n: int) -> str:
    tokens = _encoding().encode(text)
    return text if len(tokens) <= n else _encoding().decode(tokens[-n:])


def _split_tokens(text: str, n: int) -> list[str]:
    tokens = _encoding().encode(text)
    return [_encoding().decode(tokens[i : i + n]) for i in range(0, len(tokens), n)]


def chunk_blocks(blocks: list[Block], max_tokens: int, overlap_tokens: int) -> list[ParsedChunk]:
    chunks: list[ParsedChunk] = []
    section: list[Block] = []
    for block in blocks:
        if section and block.heading_path != section[0].heading_path:
            _chunk_section(section, chunks, max_tokens, overlap_tokens)
            section = []
        section.append(block)
    if section:
        _chunk_section(section, chunks, max_tokens, overlap_tokens)
    return chunks


def _chunk_section(section, chunks, max_tokens, overlap_tokens) -> None:
    """Chunks never cross a heading. A block too big for one chunk is split on token
    boundaries; otherwise blocks are packed until the next one would not fit."""
    path = section[0].heading_path
    pending: list[Block] = []
    pending_tokens = 0
    overlap = ""
    overlap_size = 0

    def flush():
        nonlocal pending, pending_tokens, overlap, overlap_size
        if not pending:
            return
        body = "\n\n".join(b.text for b in pending)
        content = f"{overlap}\n\n{body}" if overlap else body
        chunks.append(ParsedChunk(content, len(chunks), pending[0].page_number, path))
        overlap = _last_tokens(body, overlap_tokens) if overlap_tokens else ""
        overlap_size = count_tokens(overlap)
        if overlap_size >= max_tokens:
            overlap, overlap_size = "", 0
        pending, pending_tokens = [], 0

    for block in section:
        size = count_tokens(block.text)
        if size > max_tokens:
            flush()
            overlap, overlap_size = "", 0
            for piece in _split_tokens(block.text, max_tokens):
                chunks.append(ParsedChunk(piece, len(chunks), block.page_number, path))
            continue
        if pending_tokens + size > max(max_tokens - overlap_size, 1):
            flush()
            if size > max(max_tokens - overlap_size, 1):
                overlap, overlap_size = "", 0
        pending.append(block)
        pending_tokens += size
    flush()


def parse_and_chunk(file_type: str, content: bytes) -> list[ParsedChunk]:
    if file_type not in PARSERS:
        raise ParsingError(f"Unsupported file type: {file_type}")
    settings = get_settings()
    blocks = PARSERS[file_type](content)
    return chunk_blocks(blocks, settings.chunk_max_tokens, settings.chunk_overlap_tokens)
