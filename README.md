# 三只 ETF 的 QVIX：从期权行情复算，和论坛收盘对账

目标是期权论坛的 [50ETF QVIX](https://1.optbbs.com/s/vix.shtml?50ETF)、[创业板 QVIX](https://1.optbbs.com/s/vix.shtml?CYB)、[科创板 QVIX](https://1.optbbs.com/s/vix.shtml?KCB)。打开 **`three_markets_vix30.html`** 看三条独立复算曲线；`three_markets_vix30.csv` 的 `*_qvix_estimate_pct` 是估计的**日收盘、年化百分数**，不是论坛原值。例：`20` 表示 20%，误差 `+1` 是高出 1 个波动率点。文件名沿用原下载地址，已不是旧的结算价类 VIX／近平值 IV。HO 保持独立。

## 算法证据与实现

论坛页面明确称“采用上交所方差互换算法”。其[画图脚本](https://1.optbbs.com/s/js/vix50.js)按品种读取分时文件和日 K 文件，并不是波指的计算源码。[论坛行情页](https://1.optbbs.com/d/quote.shtml)还提过修改解析解以减少跳空。页面显示“SVI拟合”，但未给出拟合对象、参数、翼部补档、采样时刻及历史版本；[财通证券的公开讨论](https://www.optbbs.com/thread-142887-1-1.html)介绍了波动率微笑，也不是论坛实现说明。**下面是有公开依据的复算假设，不是经论坛确认的配方。**

计算依据：[上交所公告](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20161104_4198915.shtml)和[《上证50ETF波动率指数编制方案》原文](https://www.sse.com.cn/market/sseindex/diclosure/c/10078008/files/ea180245587c4665b70e7fa63db502c1.docx)。方案对应 iVX（000188），这里将其规则分别应用到三个 ETF，而不把 iVX 与 QVIX 当成同一个指数。

1. 同日、同标的、同到期月的标准合约分组。选剩余**超过 7 个自然日**的最近到期月，再取次近月。以北京时间 15:00 为到期时刻，`D` 是到期的实际天数（盘中含小数），`T=D/365`。`G=1+(1M Shibor%/100)×D/360` 代理方案中的 `exp(RT)`，并非论坛已披露的资金曲线。
2. 对每一期限，在购沽都有报价的行权价中找 `|C−P|` 最小的 `S`，令 `F=S+G(C−P)`。`K₀` 是**严格小于** `F` 的最大行权价。`K<K₀` 用沽价，`K>K₀` 用购价，在 `K₀` 取购沽均价。按实际可用档位积分，两端取相邻间距，内部 `ΔKᵢ=(Kᵢ₊₁−Kᵢ₋₁)/2`。单期限**总方差**为：

   `V = 2G × Σ[ΔKᵢ Qᵢ / Kᵢ²] − (F/K₀ − 1)²`

3. 若 `D₁≥30`，按方案注 3 **只用近月**，报 `100√(365 V₁/D₁)`；超过 30 天的值标 `front_gt_30d`，不是固定 30 天插值。否则在两个期限间对**总方差**插值：`V₃₀=[(D₂−30)V₁+(30−D₁)V₂]/(D₂−D₁)`，报 `100√(365 V₃₀/30)`。不对波动率线性插值，不外推期限。
4. 历史日线只有日终各合约的 `close`，**不是结算价或当时的买卖盘口**。只积分有实际价格的档位；不臆造 SVI 曲面或方案注 2 提到的 BS 虚拟行权价。缺同日利率、无合格期限、`K₀` 缺购沽或两翼不足时留空。收盘估计的误差可能很大，尤其不能拿日线期权各自的最高价/最低价计算指数高低点。

## 复算与核验

在仓库目录运行，Python 3.10+ 标准库：

```sh
python3 update_vix30.py --from-chains             # 离线：用三个 *_chain.csv.gz、各自的交易日和利率重建
python3 etf_vix30.py 159915 --chain 159915_chain.csv.gz --end 2024-09-30 --out /tmp/cyb.csv
python3 qvix_compare.py --chart qvix_vs_optbbs.html --details /tmp/qvix-errors.csv
```

最后一条才读取参考数据：逐市场、逐日对齐，给出配对数、缺失数、偏差（复算减发布）、MAE、RMSE、最大绝对误差所在日。打开新生成的 `qvix_vs_optbbs.html`，实线是独立复算，虚线是论坛收盘；拖动缩放，悬停看同日数值。本地图与明细写到**新路径**，不随 Pages 发布。只选固定镜像可加 `--reference mirror`；若已有文件，`--offline --raw-file /path/to/k.csv --mirror-dir /path/to/qvix-group` 不访问网络。

数据对账依据：

- [论坛 `k.csv`](http://1.optbbs.com/d/csv/d/k.csv) 第 0 列是日期；按 **0 起算**，50ETF、CYB、KCB 的 OHLC 分别是 `1..4`、`71..74`、`83..86`。参考**收盘**是 `4/74/86`，不是板块现货收盘。
- [AKShare 源码](https://github.com/akfamily/akshare/blob/master/akshare/index/index_option_qvix.py)也是从该文件取列。[50ETF](https://github.com/Recursive-Self-Improving/AKShare-index_qvix_scope/blob/2edfb348e99ac9f15faa398ea4548a3eeb9faa05/data/current/qvix-group/qvix_50etf/observations.csv)／[CYB](https://github.com/Recursive-Self-Improving/AKShare-index_qvix_scope/blob/2edfb348e99ac9f15faa398ea4548a3eeb9faa05/data/current/qvix-group/qvix_cyb/observations.csv)／[KCB](https://github.com/Recursive-Self-Improving/AKShare-index_qvix_scope/blob/2edfb348e99ac9f15faa398ea4548a3eeb9faa05/data/current/qvix-group/qvix_kcb/observations.csv)固定到快照 `2edfb34`，不是三份独立真值。冲突重复日期不选赢家，空白、非正或无效收盘不参与误差；仅高低开异常不删除有效收盘。
- 该快照最后有效日为 **2026-11-18**。当日 50ETF、CYB、KCB 论坛值为 **14.80 / 49.30 / 75.50**；按上述规则和独立日收盘价约为 **14.67 / 42.04 / 54.66**。同一套公开规则并不能逐点还原三个指数，不能拿一个市场吻合证明另两个也吻合。计算脚本不读上述参考值，也没有用它们标定系数。

**与固定快照实测**（各自上市日至 2026-11-18，只计两边都有有效收盘的日期；误差单位：波动率点）：

| 市场 | 配对 / 有效发布日 | 平均偏差 | MAE | RMSE |
|---|---:|---:|---:|---:|
| 50ETF | 2811 / 2850 | −0.598 | 0.795 | 1.412 |
| CYB | 973 / 998 | −0.463 | 1.080 | 2.317 |
| KCB | 821 / 827 | −0.616 | 1.955 | 3.867 |

三个市场最大偏差都在 **2026-03-23**。当天论坛收盘是 `42.16 / 57.39 / 69.75`，复算是 `23.15 / 33.69 / 41.82`。一个线索：当天若**不展期，只算离到期两天的合约**，得到 `41.72 / 55.16 / 64.94`，明显靠近发布值。但把“不展期只用近月”应用到所有可比日，MAE 反而升至 `1.94 / 2.50 / 4.95`（2810 / 973 / 821 日）。不能据这一个异常日把近月当成 QVIX，或断言论坛在特定行情下换了公式。

与旧结算价版本在相同日期比较，新口径也不是三个市场都更准：50ETF 的 MAE 从 `0.787` 到 `0.792`（2659 日），CYB 从 `1.077` 到 `1.089`（921 日），KCB 从 `2.010` 到 `1.998`（783 日）。改变的是可解释的取价和展期口径；仅把结算换成收盘不能消除论坛差异。

论坛页面要求商业使用先取得授权。参考行情仅用于本地研究核验，重新分发前须确认许可。

### 行权价插值与补翼：留出期实验

**不替换默认指数。** 用相同的期权收盘、真实购沽平价远期、期限和利率比较三种积分。`native` 是现有口径；`grid01` 参考[上财 SVIX 报告 §3.3.3](https://ds.sufe.edu.cn/_upload/article/files/82/f2/c9043f7d4eef8142caca70cfd74b/7bfafc77-b9cd-4a4b-9af9-5b4cc8c22bfe.pdf)，从每个真实执行价向下一档每 0.01 元分别线性插出购价、沽价，在新网格上按同一规则取 `K₀`，不跨缺失报价、不向外推。若原始期限无有效积分，两种实验都不靠造档补出结果。

留出期为 **2025-12-25 至 2026-11-18**；此前为开发期。这是按时间切分的历史对照，部分异常日期此前已看过，不是盲测。取固定镜像有效收盘作对照（校验三个文件 SHA-256），每对方法在相同日期打分。

| 市场 | 配对 / 有效发布日 | MAE 原始 → 0.01 插值 → 补翼 | ±1 点内 原始 → 补翼 | ±2 点内 原始 → 补翼 | 最差 5% 日期平均绝对误差 原始 → 补翼 |
|---|---:|---:|---:|---:|---:|
| 50ETF | 210 / 214 | 0.542 → 0.554 → 0.518 | 88.1% → 88.6% | 98.1% → 97.6% | 4.21 → 4.04 |
| 创业板 | 210 / 214 | 1.966 → 2.214 → 1.703 | 54.8% → 64.3% | 71.0% → 75.2% | 12.41 → 11.36 |
| 科创板 | 209 / 213 | 2.555 → 2.702 → 2.564 | 48.8% → 51.7% | 66.0% → 67.9% | 16.78 → 17.05 |

**为什么另试补翼：** 对非零权重的每个期限，以最外有价虚值沽/购到远期的对数距离，除以同期近似预期波幅 `√(π/2) G (C★+P★)/F`；任一侧不足 1 倍记为窄翼。先在开发期选择基线：区间内插值须在不丢覆盖的前提下降低 MAE 且不升高 P95，三个市场均未通过。窄/宽两组须各有 ≥20 个配对日、跨 ≥2 个日历月，且窄翼组 MAE 更大、偏差为负且更负，才试外推。三个市场开发期原始口径的窄/宽组 MAE 分别为 **1.68/0.48、1.70/0.66、3.90/1.64**。

`black_wing` 仅在窄的一侧，用真实最外档期权价反解 Black 隐波，保持该隐波不变，在执行价对数上补 24 档，到离远期 4 个边界隐含标准差为止；没有有限隐波就留空。不使用论坛值定隐波，也没有拟合 SVI。这是实验假设，不是论坛披露的公式。**创业板最值得并行跟踪**：留出期 104 个窄翼配对日 MAE 从 2.15 降到 1.62，但在到期前一周总体几乎不变（1.880 → 1.878）。科创板在出现新档位的 44 天 MAE 反从 2.78 升到 3.43。2017-11-28 除息日 50ETF 论坛报 15.06，原始 / 插值 / 补翼为 15.066 / 14.287 / 16.764；2026-03-23 科创板论坛报 69.75，三法为 41.82 / 40.91 / 44.16。都不能靠“更平滑”还原。

完整[分组统计](research/qvix_grid_metrics.csv)包含开发和留出期、偏差、MAE、P95（最近秩）、误差最大的 `ceil(5% × 配对数)` 天的平均值及命中率。`published` 为分组内有效发布日、`valid` 为其中该法可算日、`paired` 为两法皆可算日；空指标不是零。事件组可重叠：`expiry_week` 为最近挂牌月距到期 0–7 个自然日；`added_strike` 为有权重的存续期限比前一交易日多观察到执行价，不等同交易所加挂公告；`ordinary` 排除上述事件及除息且期限可对照。[50ETF 除息表](https://fundf10.eastmoney.com/fhsp_510050.html)在开发期有 10 天，留出期无；[创业板](https://fundf10.eastmoney.com/fhsp_159915.html)与[科创板](https://fundf10.eastmoney.com/fhsp_588000.html)在此窗口无除息事件。

```sh
python3 qvix_grid_study.py > /tmp/qvix-grid-metrics.csv
# 已保存固定版 qvix-group 时离线跑；--details 可选，输出新文件，含参考收盘，仅供本地核验
python3 qvix_grid_study.py --mirror-dir /path/to/qvix-group --details /tmp/qvix-grid-days.csv > /tmp/metrics.csv
# 独立生成创业板补翼估计：只读本地期权链、日历和利率，不读论坛或镜像，也不更改默认曲线
python3 qvix_grid_study.py --shadow 159915 > /tmp/cyb-shadow.csv
```

[创业板独立并行序列快照](research/159915_qvix_shadow.csv)不随生产报表自动更新。

### 有同步盘口时复算分时和 OHLC

`qvix_snapshots.py` 输入单个 ETF 按时间递增的**完整截面**，每个时间戳每个标准合约一行，不是异步成交事件流。CSV 必需列：

`timestamp,etf,expiry,strike,cp,volume,bid,ask,last,prev_settle`

北京时间不带时区，例 `2024-09-30T14:59:00`；`expiry` 为交易所最后交易日，价格为元/份，`volume` 是当日累计成交量。没有报价留空或填 0。盘口取价按上交所方案：有成交且最新价在价差内用最新价，否则用双边中价；无成交、有双边报价仍用中价；单边报价与最新价（无成交时与昨结）取买侧较大、卖侧较小值；无报价取最新价或昨结。熔断合约另给 `halted=1,virtual_price,pre_halt_price`，优先虚拟成交价，否则用熔断前确定价。普通合约可省略这三列。

```sh
python3 qvix_snapshots.py 510050 quotes.csv > index-points.csv
python3 qvix_snapshots.py 510050 quotes.csv --ohlc > sampled-bars.csv
```

先逐截面算指数，再取所给样本的首、最高、最低、末值。缺首、末截面读数对应开、收留空；高低只取有效截面，输出 `valid_snapshots/total_snapshots` 供核对。没有完整的历史同步盘口，不能把稀疏采样的 OHLC 称为论坛日 K。本仓库不提供或伪造那段逐笔历史。

**真实盘口试采（2026-11-27，北京时间）：** 新浪收盘后返回 446 个活跃标准合约。同一源时间 15:00:00 且三法均有价的合约为 50ETF `19/92`、创业板 `79/198`、科创板 `50/156`；这 148 个合约上，上交所混合取价均等于最新成交价。只保留三法公用合约（虚值翼不要求实值对手也同秒），三个市场仍无可算的完整指数；抓取时刻、省略的 `00:00:00` 和异秒价格均不替代同步报价。论坛三个滚动分时文件各有 224 个只有钟点的有效值，最后是 15:00:57；HTTP `Last-Modified` 在 11-19，固定日 K 最后有效日为 11-18。没有证据把这两批数据配在一起：**论坛分时末值与日收盘的可核验配对数为 0**。

```sh
# 交易日收盘前后重复抓取，每次保存为私有新文件；不启动定时作业
python3 qvix_intraday_archive.py capture /path/to/private/forum
python3 qvix_quote_capture.py capture YYYY-MM-DD
python3 qvix_quote_capture.py report /path/to/sina.json --time 15:00:00
python3 qvix_intraday_archive.py witness 159915 /path/to/private/forum > /tmp/witnessed.csv
python3 qvix_intraday_reference.py 159915 /tmp/witnessed.csv /path/to/k.csv
```

最好从 14:55 至 15:02 每分钟留一次论坛响应，跨多个到期周期。`witness` 只给**现场见证到的新增点**推定日期：前后抓取须同日且相距不超 6 分钟，HTTP 修改时间与抓取和源钟点相符，旧末点在新文件中还在，新末点出现在前次抓取之后。一个旧文件、重复下载、抓取日期或一条 HTTP 头都不能单独配对。也可直接传带独立交易日期的历史 `timestamp,qvix` 档；截断日和冲突不计分。没有历史授权盘口时，后续真实采样不能回填过去。

## 更新

在 Linux 上用 Python 3.10+ 标准库，不需要 API 密钥。命令在仓库目录下运行，输出回到脚本所在目录。

```sh
python3 update_vix30.py                       # 单日：UTC 昨天，不是上一个交易日
python3 update_vix30.py --end 2024-09-30     # 重取指定一天
python3 update_vix30.py --start 2000-01-01   # 从可用的最早一日回填至 UTC 昨天
# --start 和 --end 可以一起用，两端都包含
```

按品种、交易日合并；同日重算不重复，不用新切片覆盖整段历史。对照表取三个 ETF 各自交易日的并集，没有任何估计值的日期不写入 CSV。分市场 `*_vix30_daily.csv` 保留诊断行、所用期限/执行价数；图表相应断线。创业板的 `missing_in_used_terms` 为所用期限中挂牌数减有收盘价的标准合约数（含实值合约），空白表示未核对，不代表 0。上游晚发可用日期范围重取；成功时同步更新 ETF 原始标准化链、两份图表和本地 `etf_volatility_bundle.zip`。

### GitHub Actions / Pages

`Update data` 每天 00:05 UTC（北京时间 08:05）运行 `python3 update_vix30.py`，也可在 Actions 手动运行。仅将有变动的历史数据和报表提交到默认分支，不提交本地 ZIP。若部分数据源失败，已成功合并的市场仍会提交并发布，更新任务会标记为失败。定时任务可能延迟；漏跑日期可用上面的起止日期补算。

首次在仓库的 **Settings → Pages → Build and deployment** 中将 **Source** 设为 **GitHub Actions**，然后在默认分支手动运行 **Deploy GitHub Pages**。此后，定时更新提交数据时会直接调用发布流程；`master` 上的报表变动也会触发发布。若分支保护禁止 Actions 直接推送，更新任务将无法保存历史。

Pages 根路径展示三只 ETF 图表；`ho_vix30.html` 是 HO 图表，`three_markets_vix30.csv` 是 ETF 对照数据。

## 能回到哪一天

| 市场 | 期权上市日（不保证当天档位充足） | 期权输入 |
|---|---|---|
| 上证 50ETF `510050` | 2015-02-09 | [上交所标准 ETF 期权](https://www.sse.com.cn/lawandrules/sselawsrules2025/option/c/c_20250611_10781552.shtml) |
| 创业板 ETF `159915` | 2022-09-19 | 深交所标准 ETF 期权 |
| 上证50 `HO` | 2022-12-19 | 中金所上证50股指期权，不是 50ETF 期权或 IH 期货 |
| 科创50 ETF `588000` | 2023-06-05 | 上交所标准 ETF 期权 |

标的分别用 510050、159915、588000 的标准合约，不拼接股票指数、其他 ETF、历史波动率或 HO。通达信 32 字节期权日线的第 16 字节偏移是 OHLC **收盘**，第 28 字节偏移是**结算**；链中两列分别保留。单独的 `ho_vix30.html` 与 `ho_vix30_daily.csv` 仍是结算价版固定 30 天类 VIX／近平值 IV。

510050 的 [基金除息日](https://fundf10.eastmoney.com/fhsp_510050.html) 用于选择上交所的当日及前一交易日快照。标准合约调整后沿用原合约编码，结算数据只使用调整前的标准段和新挂牌的标准合约。

来源：[中金所历史行情](http://www.cffex.com.cn/cn/lssjxz.html)、[通达信两市期权日线](https://www.tdx.com.cn/article/alldata.html)、[深交所合约变更](https://www.szse.cn/option/quotation/contract/contractchange/index.html)、[上交所期权风险指标](https://www.sse.com.cn/assortment/options/risk/)、[1M Shibor](https://data.eastmoney.com/shibor/shibor/001,CNY,201.html)。
