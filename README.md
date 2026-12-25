# 问津 wenjin

> 问津探渡——先行预检，再过河。AI 技能依赖预检 MCP：执行前对照环境声明，缺什么在开头就说清。

复刻自 [hnaymyh123-henry/skills-compat-manager](https://github.com/hnaymyh123-henry/skills-compat-manager)（MIT）的核心支柱：技能执行前预检环境，给出 **OK / DEGRADED / BLOCKED** 三态判定与硬兼容协议块（BLOCKED 时禁执行、逐字报缺失、询问用户）。

上游用 pydantic＋完整 YAML 栈做四维检测；本工程改走纯标准库路线：内置简版 YAML 子集解析，四维逐项探测，零依赖、零外联、单文件。

## 三步上手

```bash
python wenjin.py serve            # stdio MCP 服务
python wenjin.py scan 技能目录/   # 扫描技能声明并预检环境
python wenjin.py demo             # 内置样例演示扫→判→出协议
```

## MCP 工具（4 件）

| 工具 | 作用 |
| --- | --- |
| `wenjin_scan` | 扫描技能目录或声明文件（compat.yaml / wenjin.yaml），四维预检当前环境 |
| `wenjin_check` | 直接传入 requires 声明对象，四维预检当前环境 |
| `wenjin_protocol` | 把 scan/check 的结果渲染成注入技能顶部的硬兼容协议块 |
| `wenjin_platforms` | 列出内置平台能力档案 |

## 四维声明示例（compat.yaml）

```yaml
requires:
  code_deps:            # Python 包（发行版元数据，标准库模块亦可）
    - name: pandas
      install_hint: pip install pandas
  system_tools:         # 可执行文件（PATH 探测）
    - name: pdftotext
  external_services:    # 环境变量（密钥、端点）
    - name: OPENAI_API_KEY
  runtime_capabilities: # 平台能力档案
    - name: claude_code
```

每项可加 `required: false`（缺失降级为 DEGRADED）与 `install_hint`（缺失时写入协议块）。

## 上游取舍

| 上游 | 本工程 |
| --- | --- |
| pydantic 模型 + PyYAML 完整栈 | 简版 YAML 子集解析（两空格缩进嵌套、列表、内联键值） |
| 五家平台档案外置 data/platform_profiles.yaml | 内置 claude_code / cursor / codex_cli / opencode / any 五家 |
| 环境对照后人工处理 | OK / DEGRADED / BLOCKED 三态 + 硬兼容协议块自动渲染 |

## 边界

- YAML 支持简版子集（两空格缩进、嵌套映射、列表、内联键值、注释），不支持锚点、多文档、流式集合等完整语法。
- 平台档案内置五家，检测的是能力档案对照而非真实工具沙箱；本工程是 advisory 预检层，不是安全沙箱。
- 零外联：全部探测在本地完成，不访问网络。

## License

MIT

---

mcp-name: io.github.tanbopiao/wenjin
