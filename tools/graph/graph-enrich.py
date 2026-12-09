#!/usr/bin/env python3
"""Enrich the operator vault graph with file, import, call, env and test edges.

Reads an existing graph.json (nodes + edges, operator generated) and adds:

  * `file` nodes for every symbol/route path that exists on disk, plus
    import targets and test files discovered while enriching;
  * `contains` edges module -> file and file -> symbol/route;
  * `imports` edges file -> file for resolvable Python imports;
  * `calls` edges caller symbol -> callee symbol (same file, plain Name calls);
  * `handles` edges route -> handler symbol when the decorator line resolves;
  * `uses_env` edges symbol/file -> env for os.getenv / os.environ.get literals;
  * `tests` edges test file -> module file or symbol for imports under tests/.

The source graph is never modified; output is written to
docs/vault/graph.enriched.json (override with --out).  Stdlib only.

Idempotent by construction: every run starts from the original graph, edges
are de-duplicated by (source, target, kind), and output order is sorted.  No
wall-clock timestamp is written, so repeated runs over the same inputs are
byte-identical.

Usage:
    python3 tools/graph/graph-enrich.py [--graph PATH] [--root PATH]
                                      [--out PATH] [--quiet]
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

DEFAULT_ROOT = os.environ.get("operator_ROOT") or str(Path(__file__).resolve().parents[4])
DEFAULT_GRAPH = "docs/vault/graph.json"
DEFAULT_OUT = "docs/vault/graph.enriched.json"

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache"}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def rel_to_root(path: str, root: str) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def repo_split(rel: str) -> tuple[str, str]:
    """Split 'personal/ephemeral-opencode/backup-drive/api.py' -> (repo, rel-in-repo)."""
    parts = rel.split("/")
    if len(parts) >= 3 and parts[0] == "personal":
        return parts[1], "/".join(parts[2:])
    if len(parts) >= 2 and parts[0] in {"personal", "z2"}:
        return parts[1], "/".join(parts[2:])
    return (parts[0] if parts else ""), rel


def module_name(rel_in_repo: str) -> str:
    """Dotted module name for a repo-relative .py path (hyphens kept as-is)."""
    stem = rel_in_repo[:-3] if rel_in_repo.endswith(".py") else rel_in_repo
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    return stem.replace("/", ".")


def env_names(call: ast.Call) -> list[str]:
    """Return literal env names read by os.getenv(...) / os.environ.get(...)."""
    fn = call.func
    if not isinstance(fn, ast.Attribute):
        return []
    if not call.args:
        return []
    arg = call.args[0]
    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
        return []
    if fn.attr == "getenv" and isinstance(fn.value, ast.Name) and fn.value.id == "os":
        return [arg.value]
    if (
        fn.attr == "get"
        and isinstance(fn.value, ast.Attribute)
        and fn.value.attr == "environ"
        and isinstance(fn.value.value, ast.Name)
        and fn.value.value.id == "os"
    ):
        return [arg.value]
    return []


def walk_without_nested(nodes: Iterable[ast.AST]):
    """Walk child nodes but do not descend into nested def/class bodies."""
    stack = list(nodes)
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            stack.append(child)


class FileInfo:
    __slots__ = ("rel", "rel_repo", "full", "tree", "defs", "imports")

    def __init__(self, rel: str, rel_repo: str, full: str):
        self.rel = rel
        self.rel_repo = rel_repo
        self.full = full
        self.tree: ast.Module | None = None
        self.defs: list[dict[str, Any]] = []
        self.imports: list[dict[str, Any]] = []


def collect_defs(tree: ast.Module) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def visit(node: ast.AST, prefix: str, top: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = child.name
                qual = f"{prefix}{name}"
                out.append(
                    {
                        "name": name,
                        "qual": qual,
                        "lineno": child.lineno,
                        "end_lineno": getattr(child, "end_lineno", child.lineno),
                        "node": child,
                        "top": top,
                        "is_class": isinstance(child, ast.ClassDef),
                    }
                )
                visit(child, qual + ".", False)

    visit(tree, "", True)
    return out


def collect_imports(tree: ast.Module) -> list[dict[str, Any]]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append(
                    {
                        "kind": "import",
                        "module": alias.name,
                        "names": [alias.asname or alias.name.split(".")[-1]],
                        "level": 0,
                        "lineno": node.lineno,
                    }
                )
        elif isinstance(node, ast.ImportFrom):
            out.append(
                {
                    "kind": "from",
                    "module": node.module or "",
                    "names": [a.name for a in node.names if a.name != "*"],
                    "level": node.level or 0,
                    "lineno": node.lineno,
                }
            )
    return out


# --------------------------------------------------------------------------- #
# main enrichment
# --------------------------------------------------------------------------- #
def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--graph", default=None)
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--out", default=None)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root)
    graph_path = args.graph or os.path.join(root, DEFAULT_GRAPH)
    out_path = args.out or os.path.join(root, DEFAULT_OUT)

    with open(graph_path, encoding="utf-8") as fh:
        graph = json.load(fh)

    nodes: list[dict[str, Any]] = list(graph.get("nodes") or [])
    edges: list[dict[str, Any]] = list(graph.get("edges") or [])
    node_by_id = {n["id"]: n for n in nodes}
    before_kinds = Counter(n["kind"] for n in nodes)
    before_edges = Counter(e["kind"] for e in edges)

    # ---- repo / path bookkeeping ------------------------------------------
    repo_names = sorted(
        {
            n["id"].split(":")[1]
            for n in nodes
            if n["kind"] in {"symbol", "route"} and n["id"].count(":") >= 2
        }
    )
    repo = repo_names[0] if repo_names else "workspace"
    repo_dir = os.path.join(root, "personal", repo)
    if not os.path.isdir(repo_dir):
        repo_dir = root

    # symbol/route lookup by (root-relative path, line)
    code_nodes = [n for n in nodes if n["kind"] in {"symbol", "route"}]
    by_loc: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for n in code_nodes:
        if isinstance(n.get("line"), int):
            by_loc[(n.get("path", ""), n["line"])].append(n)

    # ---- parse every existing python path in the graph ---------------------
    py_paths = sorted(
        {
            n["path"]
            for n in code_nodes
            if n.get("path", "").endswith(".py")
            and os.path.isfile(os.path.join(root, n["path"]))
        }
    )
    file_infos: dict[str, FileInfo] = {}
    parse_errors: list[tuple[str, str]] = []
    for rel in py_paths:
        full = os.path.join(root, rel)
        info = FileInfo(rel, rel_to_root(full, repo_dir), full)
        try:
            with open(full, encoding="utf-8") as fh:
                source = fh.read()
            info.tree = ast.parse(source, filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            parse_errors.append((rel, f"{type(exc).__name__}: {exc}"))
            continue
        info.defs = collect_defs(info.tree)
        info.imports = collect_imports(info.tree)
        file_infos[rel] = info

    # ---- index all repo python files for import resolution -----------------
    all_files: dict[str, str] = {}  # root-relative path -> rel in repo
    basename_index: dict[str, list[str]] = defaultdict(list)
    for dirpath, dirnames, filenames in os.walk(repo_dir):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            full = os.path.join(dirpath, name)
            rel = rel_to_root(full, root)
            all_files[rel] = rel_to_root(full, repo_dir)
            basename_index[name[:-3]].append(rel)

    dotted_index: dict[str, list[str]] = defaultdict(list)
    for rel, rel_repo in all_files.items():
        dotted_index[module_name(rel_repo)].append(rel)

    def create_file_node(rel: str) -> str:
        fid = f"file:{repo}:{rel_to_root(os.path.join(root, rel), repo_dir)}"
        if fid not in node_by_id:
            rel_repo = rel_to_root(os.path.join(root, rel), repo_dir)
            node = {
                "id": fid,
                "kind": "file",
                "layer": "code",
                "label": rel_repo,
                "path": rel,
                "line": 1,
                "repo": repo,
            }
            nodes.append(node)
            node_by_id[fid] = node
        return fid

    added_edges: list[dict[str, Any]] = []
    edge_keys: set[tuple[str, str, str]] = set()

    def add_edge(src: str, dst: str, kind: str, line: int | None = None) -> bool:
        if src not in node_by_id or dst not in node_by_id:
            return False
        key = (src, dst, kind)
        if key in edge_keys:
            return False
        edge_keys.add(key)
        edge = {"s": src, "t": dst, "kind": kind}
        if line is not None:
            edge["line"] = line
        added_edges.append(edge)
        return True

    # ---- file nodes + contains --------------------------------------------
    for rel in sorted({n["path"] for n in code_nodes if os.path.isfile(os.path.join(root, n["path"]))}):
        create_file_node(rel)

    for n in code_nodes:
        path = n.get("path")
        if not path:
            continue
        full = os.path.join(root, path)
        if not os.path.isfile(full):
            continue
        fid = create_file_node(path)
        add_edge(fid, n["id"], "contains", n.get("line"))
        rel_repo = rel_to_root(full, repo_dir)
        seg = rel_repo.split("/")[0]
        mod = f"mod:{repo}:{seg}"
        if mod in node_by_id:
            add_edge(mod, fid, "contains")

    # ---- imports -----------------------------------------------------------
    unresolved: Counter[str] = Counter()
    unresolved_examples: list[str] = []

    def resolve_module(info: FileInfo, module: str, level: int) -> str | None:
        here = os.path.dirname(info.full)
        mod_path = module.replace(".", "/") if module else ""
        candidates: list[str] = []

        if level:
            base = here
            for _ in range(level - 1):
                base = os.path.dirname(base)
            if mod_path:
                candidates.append(os.path.join(base, mod_path + ".py"))
                candidates.append(os.path.join(base, mod_path, "__init__.py"))
            else:
                candidates.append(os.path.join(base, "__init__.py"))
        else:
            if mod_path:
                candidates.append(os.path.join(here, mod_path + ".py"))
                candidates.append(os.path.join(here, mod_path, "__init__.py"))
                # tests/ often run with the package dir on sys.path
                parent = os.path.dirname(here)
                candidates.append(os.path.join(parent, mod_path + ".py"))
                candidates.append(os.path.join(parent, mod_path, "__init__.py"))
                candidates.append(os.path.join(repo_dir, mod_path + ".py"))
                candidates.append(os.path.join(repo_dir, mod_path, "__init__.py"))
                dotted = dotted_index.get(module)
                if dotted:
                    candidates.extend(os.path.join(root, r) for r in dotted)

        seen: set[str] = set()
        for cand in candidates:
            cand = os.path.abspath(cand)
            if cand in seen or not os.path.isfile(cand):
                continue
            seen.add(cand)
            rel = rel_to_root(cand, root)
            if rel in all_files:
                return rel

        # last resort: unique basename (flat sys.path layouts)
        base = module.split(".")[-1] if module else ""
        matches = basename_index.get(base, [])
        if len(matches) == 1:
            return matches[0]
        return None

    repo_topdirs = {
        p for p in os.listdir(repo_dir) if os.path.isdir(os.path.join(repo_dir, p))
    }

    def looks_local(module: str) -> bool:
        if not module:
            return False
        first = module.split(".")[0]
        base = module.split(".")[-1]
        return first in repo_topdirs or base in basename_index

    for rel, info in file_infos.items():
        src = f"file:{repo}:{info.rel_repo}"
        for imp in info.imports:
            target = resolve_module(info, imp["module"], imp["level"])
            if not target:
                if looks_local(imp["module"]):
                    unresolved[imp["module"]] += 1
                    if len(unresolved_examples) < 8:
                        unresolved_examples.append(f"{info.rel_repo}: {imp['module']}")
                continue
            tid = create_file_node(target)
            add_edge(src, tid, "imports", imp["lineno"])

    # ---- calls (same file, plain Name calls) --------------------------------
    ambiguous_calls: Counter[str] = Counter()
    for rel, info in file_infos.items():
        if not info.tree:
            continue
        top_defs = [d for d in info.defs if d["top"] and not d["is_class"]]
        by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for d in top_defs:
            by_name[d["name"]].append(d)

        for caller in info.defs:
            if caller["is_class"]:
                continue
            caller_node = by_loc.get((rel, caller["lineno"]), [])
            caller_sym = next((n for n in caller_node if n["kind"] == "symbol"), None)
            if not caller_sym:
                continue
            for node in walk_without_nested(caller["node"].body):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                name = node.func.id
                targets = by_name.get(name, [])
                if not targets:
                    continue
                if len(targets) > 1:
                    ambiguous_calls[name] += 1
                    continue
                callee = targets[0]
                if callee["lineno"] == caller["lineno"]:
                    continue
                callee_node = by_loc.get((rel, callee["lineno"]), [])
                callee_sym = next((n for n in callee_node if n["kind"] == "symbol"), None)
                if callee_sym:
                    add_edge(caller_sym["id"], callee_sym["id"], "calls", node.lineno)

    # ---- route handlers ----------------------------------------------------
    for route in [n for n in nodes if n["kind"] == "route"]:
        rel = route.get("path", "")
        info = file_infos.get(rel)
        if not info or not info.tree:
            continue
        line = route.get("line")
        handler = None
        for d in info.defs:
            if d["is_class"]:
                continue
            for deco in d["node"].decorator_list:
                if deco.lineno == line:
                    handler = d
                    break
            if handler:
                break
        if not handler:
            continue
        syms = by_loc.get((rel, handler["lineno"]), [])
        sym = next((n for n in syms if n["kind"] == "symbol"), None)
        if sym:
            add_edge(route["id"], sym["id"], "handles", route.get("line"))

    # ---- env usage ---------------------------------------------------------
    env_nodes: set[str] = set()

    def env_id(name: str) -> str:
        eid = f"env:{name}"
        if eid not in env_nodes:
            env_nodes.add(eid)
            if eid not in node_by_id:
                node = {"id": eid, "kind": "env", "layer": "config", "label": name}
                nodes.append(node)
                node_by_id[eid] = node
        return eid

    for rel, info in file_infos.items():
        if not info.tree:
            continue
        file_node = f"file:{repo}:{info.rel_repo}"
        for d in info.defs:
            syms = by_loc.get((rel, d["lineno"]), [])
            sym = next((n for n in syms if n["kind"] == "symbol"), None)
            owner = sym["id"] if sym else file_node
            body = d["node"].body
            for node in walk_without_nested(body):
                if isinstance(node, ast.Call):
                    for name in env_names(node):
                        add_edge(owner, env_id(name), "uses_env", node.lineno)

        # module-level reads
        for stmt in info.tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            for node in ast.walk(stmt):
                if isinstance(node, ast.Call):
                    for name in env_names(node):
                        add_edge(file_node, env_id(name), "uses_env", node.lineno)

    # ---- tests -------------------------------------------------------------
    def load_info(rel: str) -> FileInfo | None:
        if rel in file_infos:
            return file_infos[rel]
        full = os.path.join(root, rel)
        info = FileInfo(rel, rel_to_root(full, repo_dir), full)
        try:
            with open(full, encoding="utf-8") as fh:
                info.tree = ast.parse(fh.read(), filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError):
            return None
        info.defs = collect_defs(info.tree)
        info.imports = collect_imports(info.tree)
        return info

    test_rels = sorted(
        rel
        for rel in all_files
        if "/tests/" in f"/{rel}" or os.path.basename(rel).startswith("test_")
    )

    for rel in test_rels:
        info = load_info(rel)
        if not info or not info.tree:
            continue
        test_node = create_file_node(rel)
        for imp in info.imports:
            target = resolve_module(info, imp["module"], imp["level"])
            if not target or target == rel:
                continue
            tinfo = load_info(target)
            if not tinfo or not tinfo.tree:
                continue
            target_file = create_file_node(target)
            symbol_edges = 0
            for name in imp["names"]:
                for d in tinfo.defs:
                    if not d["top"] or d["name"] != name:
                        continue
                    loc = by_loc.get((target, d["lineno"]), [])
                    sym = next((n for n in loc if n["kind"] == "symbol"), None)
                    if sym and add_edge(test_node, sym["id"], "tests", imp["lineno"]):
                        symbol_edges += 1
            if symbol_edges == 0:
                add_edge(test_node, target_file, "tests", imp["lineno"])

    # module -> file containment for every file node (test helpers included)
    for node in list(nodes):
        if node["kind"] != "file":
            continue
        seg = node["label"].split("/")[0]
        mod = f"mod:{repo}:{seg}"
        if mod in node_by_id:
            add_edge(mod, node["id"], "contains")

    # ---- assemble ----------------------------------------------------------
    original_edge_keys = {(e["s"], e["t"], e["kind"]) for e in edges}
    fresh = [e for e in added_edges if (e["s"], e["t"], e["kind"]) not in original_edge_keys]
    out_edges = edges + fresh
    out_edges.sort(key=lambda e: (e["kind"], e["s"], e["t"]))

    # nodes: keep original order first, then additions sorted by id
    additions = [n for n in nodes if n not in graph["nodes"]]
    additions.sort(key=lambda n: n["id"])
    out_nodes = list(graph["nodes"]) + additions

    result = {
        "generated": graph.get("generated"),
        "workspace": graph.get("workspace"),
        "refs": graph.get("refs"),
        "enrichment": {
            "version": 1,
            "source": rel_to_root(graph_path, root),
            "repo": repo,
            "repo_dir": rel_to_root(repo_dir, root),
            "files_parsed": len(file_infos),
            "test_files_scanned": len(test_rels),
            "files_skipped": len(parse_errors),
        },
        "nodes": out_nodes,
        "edges": out_edges,
    }

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1, ensure_ascii=False, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, out_path)

    # ---- stats -------------------------------------------------------------
    after_nodes = Counter(n["kind"] for n in out_nodes)
    after_edges = Counter(e["kind"] for e in out_edges)
    if not args.quiet:
        print(f"graph in : {len(graph.get('nodes', []))} nodes / {len(graph.get('edges', []))} edges")
        print(f"graph out: {len(out_nodes)} nodes / {len(out_edges)} edges -> {out_path}")
        print("nodes by kind:")
        for kind in sorted(after_nodes):
            delta = after_nodes[kind] - before_kinds.get(kind, 0)
            sign = f"+{delta}" if delta else "="
            print(f"  {kind:10s} {after_nodes[kind]:5d}  ({sign})")
        print("edges by kind:")
        for kind in sorted(after_edges):
            delta = after_edges[kind] - before_edges.get(kind, 0)
            sign = f"+{delta}" if delta else "="
            print(f"  {kind:10s} {after_edges[kind]:5d}  ({sign})")
        print(f"python files parsed: {len(file_infos)} (test files scanned: {len(test_rels)}, skipped {len(parse_errors)})")
        if parse_errors:
            for rel, err in parse_errors[:5]:
                print(f"  ! {rel}: {err}")
        if unresolved:
            print(f"unresolved import modules: {sum(unresolved.values())} occurrences / {len(unresolved)} names")
            for ex in unresolved_examples:
                print(f"  - {ex}")
        else:
            print("unresolved import modules: 0")
        if ambiguous_calls:
            print(f"ambiguous same-file calls skipped: {sum(ambiguous_calls.values())} occurrences")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
