import os
import re
from tree_sitter_languages import get_parser

# --- Language support -------------------------------------------------
#
# Every language has a different grammar, and different grammars name
# their "this is a function" / "this is a class" nodes differently, and
# expose the name differently too. So instead of one hardcoded set of
# node types (which only worked for JS), each language gets its own
# small config: which node types count as one whole chunk, and (for the
# odd ones out) how to dig out the name.
#
# This is the single source of truth for "which languages does DisCode
# understand" — walker.py imports EXTENSION_TO_LANGUAGE from here so the
# two can never drift apart the way JS/TS support did before.

EXTENSION_TO_LANGUAGE = {
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".py": "python",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
}

DOC_EXTENSIONS = {".md", ".mdx", ".markdown"}
DOC_MAX_CHARS = 2000
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

# Node types that should become one whole chunk in each language, i.e.
# "don't look inside this, treat it as one unit". Verified against real
# tree-sitter parses for each language, not guessed.
LANGUAGE_CONTAINER_TYPES = {
    "javascript": {"function_declaration", "class_declaration"},
    "typescript": {"function_declaration", "class_declaration"},
    "tsx": {"function_declaration", "class_declaration"},
    "python": {"function_definition", "class_definition"},
    "go": {"function_declaration", "method_declaration", "type_declaration"},
    "rust": {"function_item", "struct_item", "enum_item", "trait_item"},
    "java": {"class_declaration", "interface_declaration"},
    "ruby": {"method", "class", "module"},
    "c": {"function_definition", "struct_specifier"},
    "cpp": {"function_definition", "class_specifier", "struct_specifier"},
}

# Only JS/TS/TSX get the special "const foo = () => {}" handling, since
# arrow functions assigned to a variable are a JS/TS-specific pattern.
LANGUAGES_WITH_ARROW_FUNCTIONS = {"javascript", "typescript", "tsx"}

# Human-readable labels for chunk["type"], keyed by node type. Falls
# back to the raw node type if not listed here.
NODE_TYPE_LABELS = {
    "function_declaration": "function",
    "function_definition": "function",
    "function_item": "function",
    "method_declaration": "method",
    "method": "method",
    "class_declaration": "class",
    "class_definition": "class",
    "class_specifier": "class",
    "class": "class",
    "module": "module",
    "struct_specifier": "struct",
    "struct_item": "struct",
    "type_declaration": "type",
    "interface_declaration": "interface",
    "trait_item": "trait",
    "enum_item": "enum",
}

# tree-sitter needs a "parser" set up before it can read any code.
# We build one parser per language and reuse it, instead of rebuilding
# for every file.
_parsers = {}


def _get_parser_for(language):
    if language not in _parsers:
        _parsers[language] = get_parser(language)
    return _parsers[language]


def _find_first_identifier(node):
    """
    Fallback name-finder for languages where the name isn't exposed via
    a clean "name" field on the container node itself — e.g. in C/C++,
    `function_definition` wraps its name inside a `function_declarator`
    (or several nested declarators for pointer returns), so we walk
    down looking for the first identifier token instead of guessing a
    fixed field path.
    """
    if node.type in ("identifier", "field_identifier"):
        return node.text.decode("utf-8")
    for child in node.children:
        found = _find_first_identifier(child)
        if found:
            return found
    return None


def _extract_name(node):
    """
    Pulls a human-readable name off a declaration node. Tries the
    straightforward case first (a "name" field, which covers most
    languages), then falls back to language-specific quirks.
    """
    name_node = node.child_by_field_name("name")
    if name_node:
        return name_node.text.decode("utf-8")

    # C/C++ function_definition: the name is nested inside the
    # "declarator" field (function_declarator -> identifier), not
    # exposed directly on the function_definition node.
    declarator = node.child_by_field_name("declarator")
    if declarator:
        found = _find_first_identifier(declarator)
        if found:
            return found

    # Go type_declaration (e.g. `type Vector struct {...}`): the name
    # lives on the child type_spec node, not on type_declaration itself.
    for child in node.children:
        if child.type == "type_spec":
            inner_name = child.child_by_field_name("name")
            if inner_name:
                return inner_name.text.decode("utf-8")

    return "anonymous"


def _make_chunk(node, chunk_type, name, file_path):
    return {
        "type": chunk_type,
        "name": name,
        "code": node.text.decode("utf-8"),
        "start_line": node.start_point[0] + 1,  # tree-sitter counts lines from 0
        "end_line": node.end_point[0] + 1,
        "file_path": file_path,
    }


def _chunk_markdown(source_code, file_path):
    lines = source_code.splitlines()
    if not lines:
        return []

    idx = 0
    # Skip YAML front matter at top of file.
    if lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() in ("---", "..."):
                idx = i + 1
                break

    sections = []
    heading_stack = []
    current_heading_path = os.path.basename(file_path)
    current_body_lines = []  # list of (1-based line_no, text)
    fence_char = None
    fence_len = 0

    def flush_section():
        # Skip sections with no non-whitespace body.
        if not any(text.strip() for _, text in current_body_lines):
            return
        sections.append((current_heading_path, list(current_body_lines)))

    while idx < len(lines):
        line = lines[idx]
        line_no = idx + 1
        stripped = line.strip()

        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and stripped == marker:
                fence_char = None
                fence_len = 0
            current_body_lines.append((line_no, line))
            idx += 1
            continue

        if fence_char is None:
            heading_match = _HEADING_RE.match(line)
            if heading_match:
                flush_section()
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title))
                current_heading_path = " > ".join(t for _, t in heading_stack)
                current_body_lines = []
                idx += 1
                continue

        current_body_lines.append((line_no, line))
        idx += 1

    flush_section()

    chunks = []
    for heading_path, body_lines in sections:
        # Group body into blocks separated by blank lines outside fences.
        blocks = []
        block = []
        in_fence_char = None
        in_fence_len = 0

        for line_no, text in body_lines:
            fm = _FENCE_RE.match(text)
            if fm:
                marker = fm.group(1)
                if in_fence_char is None:
                    in_fence_char = marker[0]
                    in_fence_len = len(marker)
                elif marker[0] == in_fence_char and len(marker) >= in_fence_len and text.strip() == marker:
                    in_fence_char = None
                    in_fence_len = 0

            if in_fence_char is None and not text.strip():
                if block:
                    blocks.append(block)
                    block = []
            else:
                block.append((line_no, text))

        if block:
            blocks.append(block)

        if not blocks:
            continue

        # Pack blocks into chunks <= DOC_MAX_CHARS, never splitting a block/fence.
        prefix = f"{heading_path}\n\n" if " > " in heading_path else f"# {heading_path}\n\n"
        part_blocks = []
        part_len = len(prefix)

        def emit_part(pb):
            start_l = pb[0][0][0]
            end_l = pb[-1][-1][0]
            body_text = "\n\n".join("\n".join(t for _, t in b) for b in pb)
            chunks.append({
                "type": "doc",
                "name": heading_path,
                "code": f"{prefix}{body_text}",
                "start_line": start_l,
                "end_line": end_l,
                "file_path": file_path,
            })

        for b in blocks:
            b_text_len = sum(len(t) + 1 for _, t in b) + 2
            if part_blocks and part_len + b_text_len > DOC_MAX_CHARS:
                emit_part(part_blocks)
                part_blocks = [b]
                part_len = len(prefix) + b_text_len
            else:
                part_blocks.append(b)
                part_len += b_text_len

        if part_blocks:
            emit_part(part_blocks)

    return chunks


def chunk_file(file_path):
    """
    Parses one file's code and pulls out each function/class (or the
    closest equivalent in that language) as a separate chunk, instead
    of just splitting the text every N characters (which would cut
    functions in half). Returns a list of dicts, one per chunk.

    Supports JS, TS, TSX, Python, Go, Rust, Java, Ruby, C, and C++.
    Unrecognized extensions fall back to the JavaScript grammar, which
    will produce poor (likely empty) results — callers should check
    EXTENSION_TO_LANGUAGE before indexing a file if they need to know
    ahead of time whether it's actually supported.
    """
    ext = os.path.splitext(file_path)[1].lower()
    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
        source_code = f.read()

    if ext in DOC_EXTENSIONS:
        return _chunk_markdown(source_code, file_path)

    language = EXTENSION_TO_LANGUAGE.get(ext, "javascript")
    container_types = LANGUAGE_CONTAINER_TYPES.get(language, set())
    supports_arrow_functions = language in LANGUAGES_WITH_ARROW_FUNCTIONS

    parser = _get_parser_for(language)

    # tree-sitter works on raw bytes, not Python strings, so we encode it first.
    source_bytes = source_code.encode("utf-8")
    tree = parser.parse(source_bytes)

    chunks = []

    # "node" here means one piece of the parsed code structure (e.g. one function),
    # not Node.js the runtime.
    def visit(node):
        if node.type in container_types:
            label = NODE_TYPE_LABELS.get(node.type, node.type)
            chunks.append(_make_chunk(node, label, _extract_name(node), file_path))
            return  # don't look inside — already captured as one whole unit

        # Arrow functions assigned to a variable, e.g.
        #   const increaseSpeed = (ball) => { ... }
        #   export const Button = () => { ... }
        # JS/TS-only: extremely common (especially React) and not a
        # named declaration type the way function_declaration is.
        if supports_arrow_functions and node.type == "variable_declarator":
            value_node = node.child_by_field_name("value")
            if value_node is not None and value_node.type in ("arrow_function", "function"):
                name_node = node.child_by_field_name("name")
                name = name_node.text.decode("utf-8") if name_node else "anonymous"
                # Use the enclosing declaration's span (not just the arrow
                # function's) so the chunk includes "const foo = " for
                # readability, and "export" if present.
                # Tree shape: [export_statement ->] (lexical_declaration | variable_declaration)
                #   -> variable_declarator (this node)
                target = node
                declaration = node.parent
                if declaration is not None and declaration.type in (
                    "lexical_declaration", "variable_declaration"
                ):
                    target = declaration
                    if declaration.parent is not None and declaration.parent.type == "export_statement":
                        target = declaration.parent
                chunks.append(_make_chunk(target, "function", name, file_path))
            return  # don't recurse into the arrow function body looking for nested chunks

        # keep looking through children for more functions/classes
        for child in node.children:
            visit(child)

    visit(tree.root_node)
    return chunks