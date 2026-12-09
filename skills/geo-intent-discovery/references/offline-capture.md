# 无网络沙箱离线采集指南

当 `--check-env --check-network` 返回 `networkOk: false`（例如运行在禁止联网的沙箱中，但宿主具备浏览器或网页抓取工具）时，按以下四步通过缓存文件完成采集与回放：

```bash
# 1. 生成待抓取清单（首轮为 probe 阶段：品牌真实性探测查询）
python3 <SKILL_DIR>/scripts/run_pipeline.py --brand "<品牌>" --products "<品类>" [--region "<地域>"] --plan-only --output-dir "<OUT>"
```

2. 用浏览器或网页工具逐个打开 `<OUT>/suggest_plan.json` 里 `pending[].url`（若失败可尝试 `altUrl`），把原始响应文本写入清单中 `cacheFile` 指定的文件（默认 `<OUT>/suggest_cache.json`）：

```json
{
  "baidu": { "<query>": "<响应原文>" },
  "360": { "<query>": "<响应原文>" },
  "toutiao": { "<query>": "<响应原文>" }
}
```

也接受已解析的字符串列表格式：`{"baidu": {"<query>": ["联想词1", "联想词2"]}}`；空结果写 `[]`。

- 缓存里只能放真实抓到的响应，严禁编造。
- 验证码页或空白页照原样写入即可，程序会自动标为 `parse_error` 并在下一轮清单里重新列出。
- 清单规模：1 个全国品类约 35 个查询，2 个本地品类约 80 个查询，再乘以引擎数（默认 3 个）。逐个用浏览器抓取较慢时，可以加 `--engines baidu` 只抓一个引擎，或用 `--max-seeds 40` 限制查询数；每次 `--plan-only` 和正式运行要用同一组参数。

```bash
# 3. 带缓存重复执行 --plan-only，直到输出中的 phase 变为 done
# （probe 阶段必须先完成，它决定后续是否展开品牌复合种子词）
python3 <SKILL_DIR>/scripts/run_pipeline.py --brand "<品牌>" --products "<品类>" [--region "<地域>"] \
  --plan-only --suggest-cache "<OUT>/suggest_cache.json" --output-dir "<OUT>"

# 4. 后续采集命令加上 --suggest-cache 与 --cache-only（全程不再联网）
# --cache-only 下不会抓取 --website（会给出告警）。需要官网信息时，用浏览器打开官网首页和关于/产品/报价页，
# 把正文文字原样存为本地 .md（不要改写或补充），再用 --brand-doc 传入
python3 <SKILL_DIR>/scripts/run_pipeline.py --brand "<品牌>" --products "<品类>" [--region "<地域>"] \
  [--brand-doc "<本地品牌简介.md>"] \
  --suggest-cache "<OUT>/suggest_cache.json" --cache-only --collect-only --output-dir "<OUT>"
```
