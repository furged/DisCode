from types import SimpleNamespace
from unittest.mock import MagicMock

import chunker
import embedder


def test_chunker_all_9_languages(tmp_path):
    samples = {
        "a.js": "function jsFn() { return 1; }\n",
        "b.ts": "function tsFn(x: number): number { return x; }\n",
        "c.py": "def py_fn():\n    return 1\n",
        "d.go": "package main\nfunc goFn() int { return 1 }\n",
        "e.rs": "fn rs_fn() -> i32 { 1 }\n",
        "f.java": "class JavaCls { int m() { return 1; } }\n",
        "g.rb": "def rb_fn\n  1\nend\n",
        "h.c": "int c_fn() { return 1; }\n",
        "i.cpp": "int cpp_fn() { return 1; }\n",
    }
    expected_names = {
        "a.js": "jsFn",
        "b.ts": "tsFn",
        "c.py": "py_fn",
        "d.go": "goFn",
        "e.rs": "rs_fn",
        "f.java": "JavaCls",
        "g.rb": "rb_fn",
        "h.c": "c_fn",
        "i.cpp": "cpp_fn",
    }
    for fname, code in samples.items():
        p = tmp_path / fname
        p.write_text(code, encoding="utf-8")
        chunks = chunker.chunk_file(str(p))
        assert expected_names[fname] in [c["name"] for c in chunks], f"Failed for {fname}"


def test_leading_comments_and_wrappers(tmp_path):
    py_file = tmp_path / "dec.py"
    py_file.write_text(
        "# Doc comment for greet\n"
        "@staticmethod\n"
        "def greet():\n"
        "    return 'hi'\n",
        encoding="utf-8",
    )
    py_chunks = chunker.chunk_file(str(py_file))
    greet = next(c for c in py_chunks if c["name"] == "greet")
    assert "# Doc comment for greet" in greet["code"]
    assert "@staticmethod" in greet["code"]
    assert greet["start_line"] == 1

    go_file = tmp_path / "main.go"
    go_file.write_text(
        "package main\n\n"
        "var x = 1 // trailing comment\n"
        "// Standalone Go comment\n"
        "func helper() int {\n"
        "    return 1\n"
        "}\n",
        encoding="utf-8",
    )
    go_chunks = chunker.chunk_file(str(go_file))
    helper = next(c for c in go_chunks if c["name"] == "helper")
    assert "// Standalone Go comment" in helper["code"]
    assert "trailing comment" not in helper["code"]

    js_file = tmp_path / "mod.js"
    js_file.write_text(
        "// Exported fn\n"
        "export function run() { return 1; }\n",
        encoding="utf-8",
    )
    js_chunks = chunker.chunk_file(str(js_file))
    run_c = next(c for c in js_chunks if c["name"] == "run")
    assert "// Exported fn" in run_c["code"]
    assert "export function run()" in run_c["code"]


def test_large_class_splitting(tmp_path):
    body_pad = "        x = 1\n" * 200
    py_file = tmp_path / "big_class.py"
    py_file.write_text(
        "# Big class comment\n"
        "class BigService:\n"
        "    CONST = 42\n\n"
        "    # Method one\n"
        "    def one(self):\n"
        f"{body_pad}"
        "    def two(self):\n"
        f"{body_pad}",
        encoding="utf-8",
    )
    chunks = chunker.chunk_file(str(py_file))
    names = [c["name"] for c in chunks]
    assert "BigService" in names
    assert "BigService.one" in names
    assert "BigService.two" in names
    header = next(c for c in chunks if c["name"] == "BigService")
    assert len(header["code"]) <= 1500
    m1 = next(c for c in chunks if c["name"] == "BigService.one")
    assert m1["type"] == "method"
    assert "# Method one" in m1["code"]


def test_module_chunks_and_embed_clipping(tmp_path, monkeypatch):
    py_file = tmp_path / "mod.py"
    config_block = "\n".join(f"CONFIG_{i} = 'value_{i}_long_enough'" for i in range(10))
    py_file.write_text(
        f"{config_block}\n\n"
        "def f():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    chunks = chunker.chunk_file(str(py_file))
    mod_chunks = [c for c in chunks if c["type"] == "module"]
    assert len(mod_chunks) == 1
    assert "CONFIG_0" in mod_chunks[0]["code"]

    long_code = "x" * 7000
    chunk = {"type": "function", "name": "huge", "code": long_code}
    mock_client = MagicMock()
    mock_client.models.embed_content.return_value = SimpleNamespace(
        embeddings=[SimpleNamespace(values=[0.1, 0.2])]
    )
    monkeypatch.setattr(embedder, "client", mock_client)
    embedder.embed_chunk(chunk)
    sent = mock_client.models.embed_content.call_args.kwargs["contents"]
    sent_text = sent[0] if isinstance(sent, list) else sent
    assert len(sent_text) == 6000
    assert len(chunk["code"]) == 7000
