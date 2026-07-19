# 比特币定投指标看板 (BTC DCA Indicator)

一个**零依赖**、可本地运行的网页看板，实时计算 **Ahr999 囤币指标** 与 **MVRV Z-Score** 两大经典估值指标，帮助用户在执行比特币定投（DCA）或进行止盈决策时快速定位当前所处的估值区间。

后端仅使用 Python 标准库，前端为单文件原生 HTML/JS，无需安装任何第三方包，无需构建步骤。

> ⚠️ 本工具仅提供数据参考与决策辅助，**不构成任何投资建议**。

---

## 功能说明

- **Ahr999 囤币指标**：自动从 Binance / OKX 公共行情接口获取 BTC 现价与近 200 天日线收盘价，计算币价相对「200 日定投成本（几何均值）」与「长期指数增长估值（幂律拟合）」的综合偏离度。
- **MVRV Z-Score**：采用标准全历史口径 `Z = (市值 − 已实现市值) / 市值标准差(全历史)`。市值为免费免密钥来源（blockchain.info）；已实现市值支持通过免费 API Key 获取，或直接在页面手动录入（最准确、零配置）。
- **5 档决策建议**：依据 Ahr999 与 MVRV Z-Score 联合给出「加倍定投 / 适度加投 / 正常定投 / 暂停持有 / 分批止盈」建议，并附带颜色分级与文字说明。
- **决策平面可视化**：以 Ahr999 为横轴、MVRV Z-Score 为纵轴绘制二维决策图，用深色圆点标出当前所处区间。
- **手动录入 MVRV Z-Score**：无需任何 API Key，从 coinglass 等公开图表读取当日值后直接在页面填入并保存（写入 `config.json`）。
- **自动 / 手动刷新**：默认每 60 秒自动刷新（可关闭），也可手动点击「刷新数据」。
- **Windows 一键启动**：提供 `Start.bat`，自动查找 Python、启动后端、等待就绪并打开浏览器。

---

## 项目结构

```
btc-dca-indicator/
├── server.py          # 后端 HTTP 服务（仅 Python 标准库，无第三方依赖）
├── index.html         # 前端看板（原生 HTML/CSS/JS，SVG 图表，无构建步骤）
├── config.json        # MVRV 数据源配置（API Key / 手动录入值），首次运行自动生成模板
├── Start.bat          # Windows 一键启动脚本
├── .cache/            # 运行时缓存（市值标准差 / MVRV，已被 .gitignore 忽略）
└── .gitignore         # 忽略 config.json、.cache、日志、PID 等运行时文件
```

> 注：`config.json` 包含密钥类信息，已被 `.gitignore` 忽略，不会进入版本库。若仓库中不存在该文件，服务启动时会自动生成一份含说明的模板。

---

## 技术栈

| 层级 | 技术 | 说明 |
| --- | --- | --- |
| 后端 | Python 3.8+（标准库） | `http.server`、`urllib`、`json`、`statistics`、`math`、`datetime` |
| 前端 | 原生 HTML / CSS / JavaScript | 无框架、无打包工具，图表用内联 SVG 绘制 |
| 数据源 | Binance / OKX / blockchain.info | 行情与市值均免密钥；已实现市值可选 Key 或手动录入 |

**不依赖任何第三方 Python 包或前端构建工具**，克隆即可运行。

---

## 安装与运行

### 前置要求

- Python 3.8 及以上（已加入 PATH）。

### 方式一：Windows 一键启动（推荐）

直接双击项目根目录下的 `Start.bat`：

1. 脚本自动检测 Python 并启动 `server.py`（最小化运行，输出至 `server_console.log`）。
2. 通过 TCP 探针等待服务就绪（最多约 30 秒）。
3. 自动打开浏览器访问 `http://127.0.0.1:8000`。
4. 关闭该窗口即停止后端。

### 方式二：手动运行

```bash
cd btc-dca-indicator
python server.py
# 然后浏览器打开 http://127.0.0.1:8000
```

服务默认监听 `127.0.0.1:8000`。可按 `Ctrl+C` 停止。

> ⚠️ 不要直接用浏览器双击打开 `index.html`（`file://` 协议无法连接后端）。必须通过 `http://127.0.0.1:8000` 访问。

---

## 使用说明

1. 打开看板后，顶部展示更新时间，主卡片显示 **Ahr999** 与 **MVRV Z-Score** 两项指标及刻度条。
2. 下方统计区显示 BTC 现价、200 日定投成本、指数增长估值与 MVRV 数据日期。
3. 决策卡片根据当前指标给出具体动作建议（如「加倍定投」「分批卖出止盈」）。
4. **决策平面**图直观显示当前坐标落在哪个估值区间。
5. 点击「刷新数据」手动更新；勾选框控制是否每 60 秒自动刷新。

### MVRV Z-Score 配置（关键）

由于商业数据源（Glassnode / CryptoQuant / Santiment 等）的「已实现市值」多已设付费墙，项目采用「自己计算」方案。按优先级从高到低：

1. **手动录入（最准确、零配置零 Key，推荐）**
   从 [coinglass MVRV Z-Score 图表](https://www.coinglass.com/pro/i/bitcoin-mvrv-zscore) 等公开页面读取当日值，在页面「手动录入 MVRV Z」框中填入并点击「保存」。值会写入 `config.json` 的 `manual_mvrv` 字段。
2. **自动计算（需免费 Key）**
   - 市值（最新 + 全历史标准差）：免费，来自 blockchain.info，无需配置。
   - 已实现市值：推荐申请 **CryptoQuant 免费 Basic Key**（注册即得，含 API 50 次/天），填入 `config.json` 的 `cryptoquant_api_key`。
   - 备选：`glassnode_api_key`（Glassnode 免费档无 API）、`santiment_api_key`（付费）。
3. **Coinglass 直出（若有 Pro Key）**：填入 `config.json` 的 `coinglass_api_key`。

> 未配置任何 MVRV 来源时，Ahr999 建议照常给出，并标注「待 MVRV 确认」；看板会提示如何配置。

也可通过设置环境变量 `CRYPTOQUANT_API_KEY` / `GLASSNODE_API_KEY` / `SANTIMENT_API_KEY` / `COINGLASS_API_KEY` 注入密钥（优先级高于 `config.json`）。

---

## 指标与决策规则

| 条件 | 建议 | 含义 |
| --- | --- | --- |
| Ahr999 < 0.45 且 MVRV < 0 | **加倍定投** | 价值被严重低估 |
| Ahr999 < 0.45 且 MVRV ≥ 0 | **适度加投 / 正常投** | 已低估但未极端 |
| 0.45 ≤ Ahr999 ≤ 1.2 | **正常定投** | 处于定投区间 |
| Ahr999 > 1.2 且 MVRV < 7 | **暂停定投 · 持有** | 偏高但未极端高估 |
| Ahr999 > 1.2 且 MVRV ≥ 7 | **分批卖出止盈** | 价格严重高估 |

指标公式：

- **Ahr999** = (现价 / 200日定投成本[几何均值]) × (现价 / 指数增长估值[幂律拟合])
- **指数增长估值** = `10^(A·log10(币龄天数) − B)`，币龄自 2009-01-03 起算。当前使用 2026-04-24 拟合参数 `A=5.6789, B=16.4732`（建议每约 90 天重新拟合）。九神原始 2019 参数 `A=5.84, B=17.01` 可作为对照。
- **MVRV Z-Score** = (市值 − 已实现市值) / 市值标准差(全历史)

---

## 免责声明

本项目仅供个人学习与估值研究使用。所有指标与建议均基于公开历史数据的数学推算，**不构成任何投资建议**。比特币价格波动剧烈，请自行承担投资决策风险。
