import chunker


def test_markdown_chunking_sections_fences_frontmatter_and_splitting(tmp_path):
    md_file = tmp_path / "README.md"
    long_para_a = "A" * 1200
    long_para_b = "B" * 1200
    content = (
        "---\n"
        "title: DisCode\n"
        "author: test\n"
        "---\n\n"
        "# Setup\n\n"
        "## Empty Section\n\n"
        "## Windows\n\n"
        "Install Python 3.12.\n\n"
        "```bash\n"
        "# This is a bash comment, not a heading\n"
        "echo hello\n"
        "```\n\n"
        "## Long Section\n\n"
        f"{long_para_a}\n\n"
        f"{long_para_b}\n"
    )
    md_file.write_text(content, encoding="utf-8")

    chunks = chunker.chunk_file(str(md_file))
    names = [c["name"] for c in chunks]
    types = {c["type"] for c in chunks}

    assert types == {"doc"}
    assert "Setup" not in names  # empty body
    assert "Setup > Empty Section" not in names
    assert "Setup > Windows" in names

    win_chunk = next(c for c in chunks if c["name"] == "Setup > Windows")
    assert win_chunk["code"].startswith("Setup > Windows")
    assert "# This is a bash comment, not a heading" in win_chunk["code"]
    assert "title: DisCode" not in win_chunk["code"]

    long_chunks = [c for c in chunks if c["name"] == "Setup > Long Section"]
    assert len(long_chunks) == 2
    assert all(c["code"].startswith("Setup > Long Section") for c in long_chunks)
