from pathlib import Path

import pytest

from app.parsing import (
    PARSERS,
    Block,
    ParsingError,
    _last_tokens,
    chunk_blocks,
    count_tokens,
    parse_and_chunk,
)

FIXTURES = Path(__file__).parent / "fixtures"


def parse(file_type: str, name: str) -> list[Block]:
    return PARSERS[file_type]((FIXTURES / name).read_bytes())


def test_pdf_headings_come_from_font_size_and_pages_are_kept():
    blocks = parse("pdf", "sample.pdf")
    assert {b.page_number for b in blocks if b.heading_path == ["Introduction"]} == {1}
    assert {b.page_number for b in blocks if b.heading_path == ["Background"]} == {2}


def test_corrupt_pdf_raises_parsing_error():
    with pytest.raises(ParsingError):
        parse("pdf", "corrupt.pdf")


def test_docx_nested_headings():
    paths = {tuple(b.heading_path) for b in parse("docx", "sample.docx")}
    assert ("Project Overview", "Goals") in paths
    assert ("Project Overview", "Non-Goals") in paths


def test_markdown_keeps_heading_path_and_code_blocks():
    blocks = parse("md", "sample.md")
    tips = [b.text for b in blocks if b.heading_path == ["Knowledge Base Guide", "Formatting Tips"]]
    assert 'print("hello world")' in tips
    assert not any(b.text == "Knowledge Base Guide" for b in blocks)  # headings are not content


def test_plain_text_splits_on_blank_lines():
    assert len(parse("txt", "sample.txt")) == 3


def test_unsupported_type_is_rejected():
    with pytest.raises(ParsingError):
        parse_and_chunk("exe", b"MZ")


def test_chunks_stay_under_the_token_limit_and_never_cross_a_heading():
    paragraph = "The pump must be primed before start-up. " * 20
    blocks = [Block(paragraph, ["Pumps"]) for _ in range(6)] + [
        Block("Valves close slowly.", ["Valves"])
    ]
    chunks = chunk_blocks(blocks, max_tokens=200, overlap_tokens=20)
    assert all(count_tokens(c.content) <= 200 for c in chunks)
    assert chunks[-1].section_path == ["Valves"]
    assert "pump" not in chunks[-1].content.lower()
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


def test_next_chunk_starts_with_the_end_of_the_previous_one():
    blocks = [Block(f"Sentence number {i} about seals.", ["Seals"]) for i in range(60)]
    first, second = chunk_blocks(blocks, max_tokens=100, overlap_tokens=10)[:2]
    assert second.content.startswith(_last_tokens(first.content, 10) + "\n\n")


def test_a_block_bigger_than_the_limit_is_split():
    chunks = chunk_blocks([Block("word " * 1000, [])], max_tokens=300, overlap_tokens=50)
    assert len(chunks) >= 4
    assert all(count_tokens(c.content) <= 300 for c in chunks)
