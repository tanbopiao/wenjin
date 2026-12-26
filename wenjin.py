#!/usr/bin/env python3
"""问津 wenjin：AI 技能依赖预检 MCP——环境对照声明，先探渡口再过河。

复刻自 hnaymyh123-henry/skills-compat-manager（MIT）的核心支柱：技能执行前
预检环境，缺什么在开头就说清（OK / DEGRADED / BLOCKED ＋ 硬兼容协议）。
上游用 pydantic＋完整 YAML 栈做四维检测；本工程改走纯标准库路线：内置
简版 YAML 子集解析，四维（Python 包/CLI 工具/环境变量/平台能力）逐项
探测，零依赖、零外联。

三步上手：
  python wenjin.py serve            # stdio MCP 服务
  python wenjin.py scan 技能目录/   # 扫描技能声明并预检环境
  python wenjin.py demo             # 内置样例演示扫→判→出协议
"""

import argparse
import importlib.metadata
import importlib.util
import json
import os
import shutil
import sys

VERSION = "0.1.0"

DIMENSIONS = ("code_deps", "system_tools", "external_services", "runtime_capabilities")
DIM_LABELS = {"code_deps": "代码依赖", "system_tools": "系统工具",
              "external_services": "外部服务", "runtime_capabilities": "平台能力"}

# 内置平台能力档案（简化自上游 data/platform_profiles.yaml）
PLATFORM_PROFILES = {
    "claude_code": {"bash", "file_read", "file_write", "web_search", "code_execution"},
    "cursor": {"bash", "file_read", "file_write", "web_search"},
    "codex_cli": {"bash", "file_read", "file_write", "code_execution"},
    "opencode": {"bash", "file_read", "file_write", "web_search"},
    "any": {"bash", "file_read", "file_write", "web_search", "code_execution"},
}

_ALL_PROFILES = dict(PLATFORM_PROFILES)  # 全量已知平台（平台过滤前）


# ---------------------------------------------------------------- 简版 YAML 子集

def _scalar(text):
    text = text.strip()
    if not text:
        return None
    if text.startswith(("\"", "'")) and text.endswith(("\"", "'")) and len(text) >= 2:
        return text[1:-1]
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    try:
        return int(text)
    except ValueError:
        return text


def _mini_yaml_loads(text):
    """解析简版 YAML：两空格缩进嵌套、key: value、- 列表项（含内联键值）。

    空值键先落 dict 占位；若下一段是 ``- `` 列表项，再把占位转成列表，
    保证 ``key:`` 下的列表与列表项续行键（同条目多字段）都能正确归位。
    """
    root = {}
    stack = [(-1, root, None, None)]  # (indent, container, 父容器, 在父容器中的键)
    for raw in text.splitlines():
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent, gp, gk = stack[-1][1], stack[-1][2], stack[-1][3]
        if line.startswith("- "):
            item = line[2:].strip()
            if isinstance(parent, dict) and not parent and gk is not None:
                newlist = []  # 空占位字典转列表，父容器引用同步替换
                gp[gk] = newlist
                stack[-1] = (stack[-1][0], newlist, gp, gk)
                parent = newlist
            if isinstance(parent, list):
                if ":" in item and not item.startswith(("\"", "'")):
                    key, _, value = item.partition(":")
                    entry = {key.strip(): _scalar(value)}
                    parent.append(entry)
                    stack.append((indent, entry, parent, len(parent) - 1))
                else:
                    parent.append(_scalar(item))
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not isinstance(parent, dict):
            continue
        if value:
            parent[key] = _scalar(value)
        else:
            child = {}
            parent[key] = child
            stack.append((indent, child, parent, key))
    return root


def load_declaration(path):
    """读入技能声明文件（compat.yaml / wenjin.yaml），返回规范化的 requires。"""
    if not isinstance(path, str) or not path:
        raise ValueError("path 必须是非空字符串")
    if not os.path.exists(path):
        raise ValueError("文件不存在：{}".format(path))
    if os.path.isdir(path):
        for name in ("compat.yaml", "wenjin.yaml", "compat.yml"):
            candidate = os.path.join(path, name)
            if os.path.exists(candidate):
                path = candidate
                break
        else:
            raise ValueError("目录中未找到声明文件（compat.yaml / wenjin.yaml）")
    with open(path, encoding="utf-8", errors="replace") as f:
        data = _mini_yaml_loads(f.read())
    requires = data.get("requires")
    if not isinstance(requires, dict):
        raise ValueError("声明缺少 requires 段")
    normalized = {}
    for dim in DIMENSIONS:
        items = requires.get(dim) or []
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            raise ValueError("requires.{} 须为列表".format(dim))
        normalized[dim] = [_norm_item(it, dim) for it in items]
    return {"source": path, "requires": normalized}


def _norm_item(item, dim):
    if isinstance(item, str):
        return {"name": item, "required": True}
    if not isinstance(item, dict) or not item.get("name"):
        raise ValueError("{}.{} 项须含 name".format(dim, item))
    return {"name": str(item["name"]),
            "required": item.get("required", True) is not False,
            "install_hint": item.get("install_hint"),
            "description": item.get("description")}


# ---------------------------------------------------------------- 四维探测

def _detect_item(dim, item):
    """探测单项，返回 {status, detail}；status: available|missing|unknown。"""
    name = item["name"]
    if dim == "code_deps":
        try:
            return {"status": "available", "detail": importlib.metadata.version(name)}
        except importlib.metadata.PackageNotFoundError:
            if importlib.util.find_spec(name) is not None:  # 标准库模块无发行版元数据
                return {"status": "available", "detail": "标准库模块"}
            return {"status": "missing", "detail": None}
    if dim == "system_tools":
        found = shutil.which(name)
        return {"status": "available" if found else "missing", "detail": found}
    if dim == "external_services":
        return {"status": "available" if os.environ.get(name) else "missing", "detail": None}
    if dim == "runtime_capabilities":
        if name not in _ALL_PROFILES:
            return {"status": "unknown", "detail": "未知平台档案"}
        caps = PLATFORM_PROFILES.get(name)
        if caps is None:  # 已知平台但被检测过滤剔除：目标平台不具备
            return {"status": "missing", "detail": "目标平台非 {}".format(name)}
        return {"status": "available", "detail": "档案含 {} 项能力".format(len(caps))}
    raise ValueError("未知维度：{}".format(dim))


def check_declaration(declaration, platform=None):
    """四维逐项探测，返回结构化 Delta 与总评（OK/DEGRADED/BLOCKED）。"""
    if not isinstance(declaration, dict) or "requires" not in declaration:
        raise ValueError("declaration 须来自 load_declaration 或含 requires 段")
    requires = declaration["requires"]
    if platform:
        caps = PLATFORM_PROFILES.get(platform)
        if caps is None:
            raise ValueError("未知平台：{}（可选 {}）".format(platform, ", ".join(sorted(PLATFORM_PROFILES))))
        saved = dict(PLATFORM_PROFILES)
        PLATFORM_PROFILES.clear()
        PLATFORM_PROFILES.update({k: v for k, v in saved.items() if k == platform or k == "any"})
    try:
        delta, missing_required, missing_optional = {}, 0, 0
        for dim in DIMENSIONS:
            rows = []
            for raw in requires.get(dim, []):
                item = _norm_item(raw, dim)  # v0.1.1 修复：MCP check 直传 requires 未经规范化即取 item["required"]，字符串/裸 dict 项直接崩
                hit = _detect_item(dim, item)
                if hit["status"] == "missing":
                    if item["required"]:
                        missing_required += 1
                    else:
                        missing_optional += 1
                rows.append({"name": item["name"], "required": item["required"],
                             "install_hint": item.get("install_hint"),
                             "description": item.get("description"), **hit})
            delta[dim] = rows
        verdict = "OK" if not (missing_required or missing_optional) else (
            "BLOCKED" if missing_required else "DEGRADED")
    finally:
        if platform:
            PLATFORM_PROFILES.clear()
            PLATFORM_PROFILES.update(saved)
    return {"source": declaration.get("source"), "platform": platform,
            "status": verdict, "missing_required": missing_required,
            "missing_optional": missing_optional, "delta": delta}


def build_protocol(result, skill_name="skill"):
    """把 Delta 渲染成注入技能顶部的硬兼容协议块。"""
    if not isinstance(result, dict) or "delta" not in result:
        raise ValueError("result 须来自 check_declaration")
    lines = ["⚠ 兼容性差异 — {} @ {}".format(skill_name, result.get("platform") or "当前环境"),
             "状态：{}".format(result["status"]), ""]
    for dim in DIMENSIONS:
        rows = result["delta"].get(dim) or []
        if not rows:
            continue
        lines.append("{}：".format(DIM_LABELS[dim]))
        for r in rows:
            mark = "✓" if r["status"] == "available" else ("?" if r["status"] == "unknown" else "✗")
            suffix = "" if r["required"] else " [可选]"
            lines.append("  {} {}{}{}".format(mark, r["name"], suffix,
                         "（{}）".format(r["detail"]) if r["detail"] else ""))
            if r["status"] == "missing" and r.get("install_hint"):
                lines.append("    → {}".format(r["install_hint"]))
        lines.append("")
    lines += ["─── 智能体协议 ───"]
    if result["status"] == "BLOCKED":
        lines += ["1. 不要执行下方技能正文。", "2. 向用户逐字报告缺失依赖。", "3. 询问用户如何处理。"]
    elif result["status"] == "DEGRADED":
        lines += ["1. 可执行技能正文，但先告知用户缺失的可选依赖。", "2. 运行中触达缺失项时立即停下询问。"]
    else:
        lines.append("环境齐备，直接执行技能正文。")
    return {"protocol_text": "\n".join(lines), "status": result["status"]}


# ---------------------------------------------------------------- MCP 工具面

def call_tool(name, args):
    """业务入口：成功返回值，失败回 error dict；未知工具返回 None。"""
    if not name.startswith("wenjin_"):
        return None
    op = name[len("wenjin_"):]
    args = args or {}
    try:
        if op == "scan":
            result = check_declaration(load_declaration(args.get("path")), args.get("platform"))
            return result
        if op == "check":
            return check_declaration({"requires": args.get("requires")}, args.get("platform"))
        if op == "protocol":
            return build_protocol(args.get("result"), args.get("skill_name", "skill"))
        if op == "platforms":
            return {"platforms": {k: sorted(v) for k, v in PLATFORM_PROFILES.items()}}
        return None
    except (ValueError, TypeError, KeyError, OSError) as exc:
        return {"error": str(exc)}


def _tool(name, desc, schema):
    return {"name": "wenjin_" + name, "description": desc, "inputSchema": schema}


_TOOLS_SCHEMA_PATH = {"type": "object",
                      "properties": {"path": {"type": "string"},
                                     "platform": {"type": "string", "description": "claude_code|cursor|codex_cli|opencode|any"}},
                      "required": ["path"]}

TOOLS = [
    _tool("scan", "扫描技能目录或声明文件（compat.yaml/wenjin.yaml），四维预检当前环境并给出 OK/DEGRADED/BLOCKED", _TOOLS_SCHEMA_PATH),
    _tool("check", "直接传入 requires 声明对象，四维预检当前环境",
          {"type": "object", "properties": {
              "requires": {"type": "object", "description": "四维依赖声明"},
              "platform": {"type": "string"}},
           "required": ["requires"]}),
    _tool("protocol", "把 scan/check 的结果渲染成注入技能顶部的硬兼容协议块",
          {"type": "object", "properties": {
              "result": {"type": "object", "description": "scan/check 的返回值"},
              "skill_name": {"type": "string"}},
           "required": ["result"]}),
    _tool("platforms", "列出内置平台能力档案", {"type": "object", "properties": {}}),
]


# ---------------------------------------------------------------- MCP stdio

def mcp_result(req_id, value, is_error=False):
    out = {"jsonrpc": "2.0", "id": req_id,
           "result": {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}}
    if is_error:
        out["result"]["isError"] = True
    return out


def mcp_error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def serve():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps(mcp_error(None, -32700, "Parse error")) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(req, dict) or req.get("method") is None:
            continue
        req_id = req.get("id")
        method = req["method"]
        params = req.get("params") or {}
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "wenjin", "version": VERSION},
            }
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}) + "\n")
        elif method == "tools/list":
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}) + "\n")
        elif method == "tools/call":
            name = params.get("name", "")
            value = call_tool(name, params.get("arguments"))
            if value is None:
                sys.stdout.write(json.dumps(mcp_error(req_id, -32603, "Unknown tool: {}".format(name))) + "\n")
            else:
                is_err = isinstance(value, dict) and "error" in value
                sys.stdout.write(json.dumps(mcp_result(req_id, value, is_error=is_err)) + "\n")
        else:
            if req_id is not None:
                sys.stdout.write(json.dumps(mcp_error(req_id, -32601, "Method not found: {}".format(method))) + "\n")
        sys.stdout.flush()
    return 0


# ---------------------------------------------------------------- CLI 与样例

SAMPLE_YAML = """# 样例技能声明：PDF 工具箱
requires:
  code_deps:
    - name: pip
      install_hint: python -m ensurepip
    - name: definitely-not-installed-pkg
      required: false
      install_hint: pip install definitely-not-installed-pkg
  system_tools:
    - name: python3
      install_hint: 安装 Python 3
    - name: no-such-binary-xyz
      required: false
  external_services:
    - name: PATH
  runtime_capabilities:
    - name: claude_code
"""


def cmd_demo(args):
    path = "/tmp/wenjin-sample-compat.yaml"
    with open(path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_YAML)
    result = check_declaration(load_declaration(path))
    protocol = build_protocol(result, "pdf-tools")
    print(json.dumps({"sample_file": path, "status": result["status"],
                      "missing_required": result["missing_required"],
                      "missing_optional": result["missing_optional"],
                      "protocol_text": protocol["protocol_text"]},
                     ensure_ascii=False, indent=1))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="wenjin", description="问津：AI 技能依赖预检，四维探测＋硬兼容协议（skills-compat-manager 轻量化复刻）")
    parser.add_argument("--version", action="version", version="wenjin " + VERSION)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="启动 stdio MCP 服务")
    p_scan = sub.add_parser("scan", help="扫描技能目录或声明文件并预检环境")
    p_scan.add_argument("path")
    p_scan.add_argument("platform", nargs="?", default=None)
    sub.add_parser("platforms", help="列出内置平台能力档案")
    sub.add_parser("demo", help="内置样例演示扫→判→出协议")
    sub.add_parser("list", help="列出全部 MCP 工具")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve()
    if args.command == "demo":
        return cmd_demo([])
    if args.command == "list":
        for t in TOOLS:
            print(t["name"])
        return 0
    if args.command == "scan":
        print(json.dumps(check_declaration(load_declaration(args.path), args.platform),
                         ensure_ascii=False, indent=1))
        return 0
    if args.command == "platforms":
        print(json.dumps({k: sorted(v) for k, v in PLATFORM_PROFILES.items()},
                         ensure_ascii=False, indent=1))
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
