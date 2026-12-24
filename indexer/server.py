import sqlite3
from mcp.server.mcpserver import MCPServer
from storage import get_connection
from retriever import retrieve

server = MCPServer("codebase-explainer")


@server.tool()
def search_codebase(question: str) -> str:
    """
    Search the indexed codebase for code relevant to a natural-language
    question. Automatically retries with a refined query if the first
    search comes back weak.
    """
    conn = get_connection()
    try:
        outcome = retrieve(conn, question, top_k=3)
    except sqlite3.OperationalError as e:
        if "no such table" in str(e).lower():
            return "Nothing is indexed yet. Index a repository before searching."
        raise
    finally:
        conn.close()

    if not outcome["results"]:
        return "No matching code found."

    lines = []
    if outcome["was_corrected"]:
        lines.append(f"(Search was refined to: \"{outcome['final_query']}\")")

    for r in outcome["results"]:
        lines.append(
            f"[{r['type']}] {r['name']} "
            f"({r['file_path']}, lines {r['start_line']}-{r['end_line']}, "
            f"distance {r['distance']:.3f})"
        )
        lines.append(r["code"])
        lines.append("")

    return "\n".join(lines)


if __name__ == "__main__":
    server.run(transport="stdio")