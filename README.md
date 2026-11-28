# 三只 ETF 的 QVIX：从期权行情复算，和论坛收盘对账

目标是期权论坛的 [50ETF QVIX](https://1.optbbs.com/s/vix.shtml?50ETF)、[创业板 QVIX](https://1.optbbs.com/s/vix.shtml?CYB)、[科创板 QVIX](https://1.optbbs.com/s/vix.shtml?KCB)。打开 **`three_markets_vix30.html`** 查看六图：先旧版、再新版，每组按上证50ETF、科创50ETF、创业板 ETF 排列。同一 ETF 的两图使用同一组交易日和纵轴刻度。`three_markets_vix30.csv` 中，`*_legacy_vix30_pct` 为旧版结算价固定 30 天类 VIX，`*_qvix_estimate_pct` 为新版期权收盘价 QVIX 估算。两者均为年化百分数，不是论坛发布值。例：`20` 表示 20%，误差 `+1` 是高出 1 个波动率点。HO 保持独立。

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

最后一条才读取参考数据：逐市场、逐日对齐，给出配对数、缺失数、偏差（复算减发布）、MAE、RMSE、最大绝对误差所在日。新生成的 `qvix_vs_optbbs.html` 按相同顺序画六张图，每张保留对应 ETF 的论坛收盘作虚线参考；拖动可独立缩放，悬停看同日数值。本地图与明细写到**新路径**，不随 Pages 发布。只选固定镜像可加 `--reference mirror`；若已有文件，`--offline --raw-file /path/to/k.csv --mirror-dir /path/to/qvix-group` 不访问网络。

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

**新旧版基本持平。** 截至 2026-11-18，只比较两版都能算且论坛有收盘值的日期：上证50ETF 的 MAE 从 `0.787` 到 `0.792`（2659 日），创业板从 `1.077` 到 `1.089`（921 日），科创50ETF 从 `2.010` 到 `1.998`（783 日）。50ETF 和创业板略升，科创板略降，变化都不到 0.02 个波动率点。新版的优点是用各 ETF 的期权收盘价，并按公开规则换月，计算依据更清楚，不代表更接近论坛原值。

论坛页面要求商业使用先取得授权。参考行情仅用于本地研究核验，重新分发前须确认许可。

### 有同步盘口时复算分时和 OHLC

`qvix_snapshots.py` 输入单个 ETF 按时间递增的**完整截面**，每个时间戳每个标准合约一行，不是异步成交事件流。CSV 必需列：

`timestamp,etf,expiry,strike,cp,volume,bid,ask,last,prev_settle`

北京时间不带时区，例 `2024-09-30T14:59:00`；`expiry` 为交易所最后交易日，价格为元/份，`volume` 是当日累计成交量。没有报价留空或填 0。盘口取价按上交所方案：有成交且最新价在价差内用最新价，否则用双边中价；无成交、有双边报价仍用中价；单边报价与最新价（无成交时与昨结）取买侧较大、卖侧较小值；无报价取最新价或昨结。熔断合约另给 `halted=1,virtual_price,pre_halt_price`，优先虚拟成交价，否则用熔断前确定价。普通合约可省略这三列。

```sh
python3 qvix_snapshots.py 510050 quotes.csv > index-points.csv
python3 qvix_snapshots.py 510050 quotes.csv --ohlc > sampled-bars.csv
```

先逐截面算指数，再取所给样本的首、最高、最低、末值。缺首、末截面读数对应开、收留空；高低只取有效截面，输出 `valid_snapshots/total_snapshots` 供核对。没有完整的历史同步盘口，不能把稀疏采样的 OHLC 称为论坛日 K。本仓库不提供或伪造那段逐笔历史。

## 更新

在 Linux 上用 Python 3.10+ 标准库，不需要 API 密钥。命令在仓库目录下运行，输出回到脚本所在目录。

```sh
python3 update_vix30.py                       # 日更：只补各市场各曲线最近有效读数之后的缺口
python3 update_vix30.py --end 2024-09-30      # 重取指定一天，不自动向前扩展
python3 update_vix30.py --start 2024-09-23 --end 2024-09-30  # 手动重取闭区间，不限回溯天数
python3 update_vix30.py --start 2000-01-01    # 从各自上市日开始，直至最新已收盘日
```

无日期参数时，三只 ETF 各看结算价和收盘价两列，HO 独立看两列固定 30 天读数（最近期限不是替代值）。每列从最后一个有限正读数的**次日**起算，按市场合并请求；有日期、合约数或诊断状态不代表有读数。某列后来已有有效值，不为它再向前搜索旧空白。空账本、整列无值或异常滞后时，自动窗口最多 **30 个自然日**（含截止日，不早于上市），日志提示下限；更早请用显式日期。

例如收盘价版最后有值在周三、结算价版在周五：可以一起重抓周四，但只补周四的收盘价版。即使新行情足以算出结算价版，也保留它原来的空白及对应的价格输入，`--from-chains` 不会将它补回；只有越界的那一列可算时，不改那天的账本和行情。

北京时间 15:00 前不取当天，周末最晚到周五。自动请求再用已观测的同日 1M Shibor 收窄范围；**利率不是交易日历**，只接收各 ETF 自己的日线或中金所已发布的结算。休市、盘中、上游尚未发日线都不造行，行情不足不造估值。补部分成功的一天时保留已发读数和其同日利率；ETF 按同一合约保留该版用过的价格列，用新行情重算缺列。如果已有读数不能从合并后的链复现，保留整天原样。显式回填可更正有效数据，但缺报不擦除已有读数。

自动补数时，同一天的「到期日、行权价、购沽方向」和合约编码必须一一对应。新旧链身份冲突时不拼价格：保留该日原账本、期权链和挂牌数，继续发布同市场其他日期。确认是上游更正后，可用 `--end` 单独重取该日。

按品种、交易日合并；同日重算不重复，不用新切片覆盖整段历史。对照表取三个 ETF 各自交易日的并集，没有任何估计值的日期不写入 CSV。分市场 `*_vix30_daily.csv` 保留诊断行、所用期限/执行价数；图表相应断线。创业板的 `missing_in_used_terms` 为所用期限中挂牌数减有收盘价的标准合约数（含实值合约），空白表示未核对，不代表 0。上游晚发可用日期范围重取；成功时同步更新 ETF 原始标准化链、两份图表和本地 `etf_volatility_bundle.zip`。

### GitHub Actions / Pages

`Update data` 每天 00:05 UTC（北京时间 08:05）运行上述无参数日更，也可在 Actions 手动运行。漏跑后下次自动补最近尾段；不刷新已齐的市场。仅将有变动的历史数据和报表提交到默认分支，不提交本地 ZIP。若部分数据源失败，已成功合并的市场仍会提交并发布，更新任务会标记为失败。

首次在仓库的 **Settings → Pages → Build and deployment** 中将 **Source** 设为 **GitHub Actions**，然后在默认分支手动运行 **Deploy GitHub Pages**。此后，定时更新提交数据时会直接调用发布流程；`master` 上的报表变动也会触发发布。若分支保护禁止 Actions 直接推送，更新任务将无法保存历史。

Pages 根路径展示三只 ETF 的新旧六图，不含论坛原始行情；`ho_vix30.html` 是独立 HO 图表，`three_markets_vix30.csv` 是 ETF 新旧估计值的对照数据。

## 能回到哪一天

| 市场 | 期权上市日（不保证当天档位充足） | 期权输入 |
|---|---|---|
| 上证 50ETF `510050` | 2015-02-09 | [上交所标准 ETF 期权](https://www.sse.com.cn/lawandrules/sselawsrules2025/option/c/c_20250611_10781552.shtml) |
| 创业板 ETF `159915` | 2022-09-19 | 深交所标准 ETF 期权 |
| 上证50 `HO` | 2022-12-19 | 中金所上证50股指期权，不是 50ETF 期权或 IH 期货 |
| 科创50 ETF `588000` | 2023-06-05 | 上交所标准 ETF 期权 |

标的分别用 510050、159915、588000 的标准合约，不拼接股票指数、其他 ETF、历史波动率或 HO。通达信 32 字节期权日线的第 16 字节偏移是 OHLC **收盘**，第 28 字节偏移是**结算**；链中两列分别保留。单独的 `ho_vix30.html` 与 `ho_vix30_daily.csv` 仍是结算价版固定 30 天类 VIX／近平值 IV。

510050 的 [基金除息日](https://fundf10.eastmoney.com/fhsp_510050.html) 用于选择上交所的当日及前一交易日快照。标准合约调整后沿用原合约编码，结算数据只使用调整前的标准段和新挂牌的标准合约。
上海期权日线包的日期覆盖多个 ETF，不作为 510050 的交易日证据。只有上交所披露可归属到 510050 的合约编码确有当日日线时才保留该日；调整合约或到期日未核实的合约可证明开市，但其价格不进入标准链。

来源：[中金所历史行情](http://www.cffex.com.cn/cn/lssjxz.html)、[通达信两市期权日线](https://www.tdx.com.cn/article/alldata.html)、[深交所合约变更](https://www.szse.cn/option/quotation/contract/contractchange/index.html)、[上交所期权风险指标](https://www.sse.com.cn/assortment/options/risk/)、[1M Shibor](https://data.eastmoney.com/shibor/shibor/001,CNY,201.html)。
