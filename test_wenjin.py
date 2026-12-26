#!/usr/bin/env python3
"""问津 wenjin 红蓝自攻：MCP 子进程往返 + CLI 冒烟 + 业务边界 + 真实演算。"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import wenjin  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print("  {} {}{}".format("✓" if cond else "✗", name, ("  <- " + str(detail)) if detail and not cond else ""))


DECL_OK = """requires:
  code_deps:
    - name: json
  system_tools:
    - name: python3
  external_services:
    - name: PATH
  runtime_capabilities:
    - name: claude_code
"""
DECL_BLOCKED = """requires:
  code_deps:
    - name: no-such-pkg-xyz-123
      install_hint: pip install no-such-pkg-xyz-123
  system_tools:
    - name: no-such-binary-xyz-123
"""
DECL_DEGRADED = """requires:
  code_deps:
    - name: json
    - name: no-such-pkg-opt
      required: false
"""
DECL_BAD_PLATFORM = """requires:
  runtime_capabilities:
    - name: cursor
"""


def write(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


# ---------------------------------------------------------- 1. 业务层

def test_business(tmp):
    print("[1] 业务层")
    ok = wenjin.check_declaration(wenjin.load_declaration(write(tmp, "ok.yaml", DECL_OK)))
    check("全齐判 OK", ok["status"] == "OK", ok)
    check("四维全探测", all(ok["delta"][d] for d in wenjin.DIMENSIONS))

    blocked = wenjin.check_declaration(wenjin.load_declaration(write(tmp, "b.yaml", DECL_BLOCKED)))
    check("缺必需判 BLOCKED", blocked["status"] == "BLOCKED" and blocked["missing_required"] == 2, blocked)
    check("缺失项带安装提示", blocked["delta"]["code_deps"][0]["install_hint"] == "pip install no-such-pkg-xyz-123")

    degraded = wenjin.check_declaration(wenjin.load_declaration(write(tmp, "d.yaml", DECL_DEGRADED)))
    check("缺可选判 DEGRADED", degraded["status"] == "DEGRADED" and degraded["missing_optional"] == 1, degraded)

    # 平台过滤：声明 cursor、检测 claude_code → missing
    mismatch = wenjin.check_declaration(
        wenjin.load_declaration(write(tmp, "p.yaml", DECL_BAD_PLATFORM)), platform="claude_code")
    check("平台不匹配判 missing", mismatch["delta"]["runtime_capabilities"][0]["status"] == "missing", mismatch)
    check("平台不匹配判 BLOCKED", mismatch["status"] == "BLOCKED")
    match = wenjin.check_declaration(
        wenjin.load_declaration(write(tmp, "p2.yaml", DECL_BAD_PLATFORM)), platform="cursor")
    check("平台匹配判 OK", match["status"] == "OK", match)
    try:
        wenjin.check_declaration(wenjin.load_declaration(write(tmp, "p.yaml", DECL_BAD_PLATFORM)), platform="nope")
        check("未知平台拒绝", False)
    except ValueError:
        check("未知平台拒绝", True)

    # 协议块
    proto = wenjin.build_protocol(blocked, "pdf-tools")
    check("协议块含 BLOCKED 状态", "BLOCKED" in proto["protocol_text"])
    check("协议块含禁执行令", "不要执行" in proto["protocol_text"])
    check("协议块含安装提示", "pip install no-such-pkg-xyz-123" in proto["protocol_text"])
    proto_ok = wenjin.build_protocol(ok)
    check("OK 协议放行", "直接执行" in proto_ok["protocol_text"])

    # YAML 子集解析
    data = wenjin._mini_yaml_loads("a: 1\nb:\n  c: hello\n  d:\n    - x\n    - name: y\n      v: 2\nflag: true")
    check("YAML 标量与嵌套", data["a"] == 1 and data["b"]["c"] == "hello" and data["flag"] is True, data)
    check("YAML 列表内联键值", data["b"]["d"][1] == {"name": "y", "v": 2}, data)

    # 边界
    for name, fn in [
        ("不存在文件", lambda: wenjin.load_declaration(os.path.join(tmp, "no.yaml"))),
        ("目录无声明", lambda: wenjin.load_declaration(tmp)),
        ("空 path", lambda: wenjin.load_declaration("")),
        ("path 非字符串", lambda: wenjin.load_declaration(123)),
    ]:
        try:
            fn()
            check(name + " 拒绝", False)
        except (ValueError, TypeError):
            check(name + " 拒绝", True)
    no_req = write(tmp, "noreq.yaml", "name: x\n")
    try:
        wenjin.load_declaration(no_req)
        check("缺 requires 段拒绝", False)
    except ValueError:
        check("缺 requires 段拒绝", True)
    check("未知工具返回 None", wenjin.call_tool("wenjin_nope", {}) is None)
    check("异族工具返回 None", wenjin.call_tool("tingchao_summary", {}) is None)
    err = wenjin.call_tool("wenjin_scan", {"path": os.path.join(tmp, "no.yaml")})
    check("业务错误回 error dict", isinstance(err, dict) and "error" in err)
    check("platforms 列档案", "claude_code" in wenjin.call_tool("wenjin_platforms", {})["platforms"])


# ---------------------------------------------------------- 2. MCP 子进程

def test_mcp(tmp):
    print("[2] MCP 子进程往返")
    decl = write(tmp, "m.yaml", DECL_OK)
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "wenjin.py"), "serve"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def rpc(payload):
        proc.stdin.write(json.dumps(payload) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"}})
    check("initialize 返回问津", init["result"]["serverInfo"]["name"] == "wenjin")
    tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    check("tools/list 4 件", len(tools) == 4, [t["name"] for t in tools])
    call = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "wenjin_scan", "arguments": {"path": decl}}})
    body = json.loads(call["result"]["content"][0]["text"])
    check("tools/call scan 判 OK", body["status"] == "OK", body)
    # v0.1.1 回归：wenjin_check 直传 requires 须规范化字符串/裸 dict 项（修复前 KeyError 'required'）
    chk = wenjin.call_tool("wenjin_check", {"requires": {
        "code_deps": ["requests"],
        "system_tools": [{"name": "curl"}],
        "external_services": [{"name": "DEFINITELY_NO_SUCH_ENV_XYZ_123"}],
        "runtime_capabilities": ["claude_code"]}})
    check("check 字符串项判 BLOCKED", chk.get("status") == "BLOCKED" and chk["missing_required"] == 1, chk)
    chk2 = wenjin.call_tool("wenjin_check", {"requires": {
        "system_tools": [{"name": "no-such-bin-xyz", "required": False}]}})
    check("check 裸 dict 可选项判 DEGRADED", chk2.get("status") == "DEGRADED" and chk2["missing_optional"] == 1, chk2)
    bad = rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
               "params": {"name": "wenjin_scan", "arguments": {"path": os.path.join(tmp, "x.yaml")}}})
    check("业务错误 isError", bad["result"].get("isError") is True)
    unk = rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
               "params": {"name": "wenjin_nope", "arguments": {}}})
    check("未知工具 -32603", unk["error"]["code"] == -32603)
    proc.stdin.write("not-json\n")
    proc.stdin.flush()
    parse = json.loads(proc.stdout.readline())
    check("非法 JSON -32700", parse["error"]["code"] == -32700)
    proc.stdin.close()
    proc.wait(timeout=10)


# ---------------------------------------------------------- 3. CLI 冒烟

def test_cli(tmp):
    print("[3] CLI 冒烟")
    decl = write(tmp, "c.yaml", DECL_BLOCKED)
    v = subprocess.run([sys.executable, os.path.join(HERE, "wenjin.py"), "--version"],
                       capture_output=True, text=True)
    check("--version", "wenjin 0.1.0" in v.stdout)
    sm = subprocess.run([sys.executable, os.path.join(HERE, "wenjin.py"), "scan", decl],
                        capture_output=True, text=True)
    check("CLI scan 判 BLOCKED", '"status": "BLOCKED"' in sm.stdout)
    pf = subprocess.run([sys.executable, os.path.join(HERE, "wenjin.py"), "platforms"],
                        capture_output=True, text=True)
    check("CLI platforms", "claude_code" in pf.stdout)
    dm = subprocess.run([sys.executable, os.path.join(HERE, "wenjin.py"), "demo"],
                        capture_output=True, text=True)
    check("CLI demo 出协议", "智能体协议" in dm.stdout)
    ls = subprocess.run([sys.executable, os.path.join(HERE, "wenjin.py"), "list"],
                        capture_output=True, text=True)
    check("CLI list 4 行", len(ls.stdout.strip().splitlines()) == 4)


# ---------------------------------------------------------- 4. 真实演算

def test_real(tmp):
    print("[4] 真实演算（上游口径：技能执行前预检，缺什么开头说清）")
    # 场景：README 里的 pdf-tools 之痛——pandas 缺失须在执行前拦截
    decl = write(tmp, "pdf.yaml", """requires:
  code_deps:
    - name: json
    - name: pandas-does-not-exist-99
      install_hint: pip install pandas-does-not-exist-99
  external_services:
    - name: OPENAI_API_KEY_DOES_NOT_EXIST
""")
    result = wenjin.check_declaration(wenjin.load_declaration(decl))
    check("缺 pandas 与密钥判 BLOCKED", result["status"] == "BLOCKED" and result["missing_required"] == 2, result)
    proto = wenjin.build_protocol(result, "pdf-tools")["protocol_text"]
    check("协议逐字报缺失", "pandas-does-not-exist-99" in proto and "OPENAI_API_KEY_DOES_NOT_EXIST" in proto)
    check("协议含安装提示行", "→ pip install pandas-does-not-exist-99" in proto)
    # 目录扫描入口
    skill_dir = os.path.join(tmp, "pdf-tools")
    os.mkdir(skill_dir)
    with open(os.path.join(skill_dir, "compat.yaml"), "w", encoding="utf-8") as f:
        f.write(DECL_OK)
    check("目录扫描找到 compat.yaml", wenjin.load_declaration(skill_dir)["source"].endswith("compat.yaml"))
    # 同环境重扫结果稳定
    again = wenjin.check_declaration(wenjin.load_declaration(decl))
    check("重扫结果一致", again["status"] == result["status"] and again["missing_required"] == 2)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        test_business(tmp)
        test_mcp(tmp)
        test_cli(tmp)
        test_real(tmp)
    print("\n{} 通过 / {} 失败".format(len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：", FAIL)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
