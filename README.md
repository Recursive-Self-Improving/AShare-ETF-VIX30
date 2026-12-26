# 三只 ETF 的 QVIX：从期权行情复算，和论坛收盘对账

目标是期权论坛的 [50ETF QVIX](https://1.optbbs.com/s/vix.shtml?50ETF)、[创业板 QVIX](https://1.optbbs.com/s/vix.shtml?CYB)、[科创板 QVIX](https://1.optbbs.com/s/vix.shtml?KCB)。打开 **`three_markets_vix30.html`** 查看三图：按上证50ETF、科创50ETF、创业板 ETF 排列，每图把旧版（橙）与新版（蓝）画在同一组交易日和纵轴上。顶部可切换近 1／3／5 年或全部，纵轴随可见区间重算。`three_markets_vix30.csv` 中，`*_legacy_vix30_pct` 为旧版结算价固定 30 天类 VIX，`*_qvix_estimate_pct` 为新版期权收盘价 QVIX 估算。两者均为年化百分数，不是论坛发布值。例：`20` 表示 20%，误差 `+1` 是高出 1 个波动率点。HO 保持独立。

首次运行可直接看[复算与核验](#复算与核验)。修改代码前可先看[维护指南](#维护指南)，其中列出了各层入口和离线回归命令。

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
python3 update_vix30.py --from-chains             # 用本地期权链、各自的交易日和利率离线重建
python3 etf_vix30.py 159915 --chain 159915_chain.csv.xz --end 2024-09-30 --out /tmp/cyb.csv
python3 qvix_compare.py --chart qvix_vs_optbbs.html --details /tmp/qvix-errors.csv
```

最后一条才读取参考数据：逐市场、逐日对齐，给出配对数、缺失数、偏差（复算减发布）、MAE、RMSE、最大绝对误差所在日。新生成的 `qvix_vs_optbbs.html` 按相同顺序画三张图，每张在新旧两版之外保留对应 ETF 的论坛收盘作虚线参考；拖动可独立缩放，悬停看同日数值。本地图与明细写到**新路径**，不随 Pages 发布。只选固定镜像可加 `--reference mirror`；若已有文件，`--offline --raw-file /path/to/k.csv --mirror-dir /path/to/qvix-group` 不访问网络。

仓库里的三份期权链使用标准 `*_chain.csv.xz`，可用 `xz -dc` 解压。直接下载仓库文件时请用新后缀。离线 ZIP 仍提供同名的 `*_chain.csv.gz`。两种压缩格式解出的 CSV 完全相同，运行脚本时无需手动解压。

`--chain` 支持 CSV、CSV.XZ 和 CSV.GZ，优先使用指定的文件。若指定的 `*_chain.csv.gz` 或 `*_chain.csv.xz` 不存在，脚本会在同目录查找另一种压缩格式。因此旧命令与上面的示例在仓库和解压后的 ZIP 中都能运行。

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
python3 update_vix30.py                       # 单日：UTC 昨天，不是上一个交易日
python3 update_vix30.py --end 2024-09-30     # 重取指定一天
python3 update_vix30.py --start 2000-01-01   # 从可用的最早一日回填至 UTC 昨天
# --start 和 --end 可以一起用，两端都包含
```

更新日志行首的 `[分:秒]` 表示本次运行累计用时。每个市场暂存成功后会汇总交易日数、保留原值的天数和耗时。读取利率、处理各市场或生成报表和下载包时，每隔 30 秒显示一次当前操作和本阶段用时。等待下载期间也会输出。告警和错误立即写入标准错误流。

- 用 `--progress-interval 60` 将间隔改为 60 秒，设为 `0` 只关闭定时提示。
- 用 `-v` 或 `--verbose` 查看各步骤、HO 逐月明细和各市场的 `status` 计数。离线运行 `--from-chains` 时也能调整间隔和查看重算、发布步骤。

按品种、交易日合并；同日重算不重复，不用新切片覆盖整段历史。对照表取三个 ETF 各自交易日的并集，没有任何估计值的日期不写入 CSV。分市场 `*_vix30_daily.csv` 保留诊断行、所用期限/执行价数；图表相应断线。创业板的 `missing_in_used_terms` 为所用期限中挂牌数减有收盘价的标准合约数（含实值合约），空白表示未核对，不代表 0。上游晚发可用日期范围重取；成功时同步更新 ETF 原始标准化链、两份图表和本地 `etf_volatility_bundle.zip`。

若创业板更新报 ZIP 错误，先看日志中的文件名。通达信行情包是 `szqqday.zip`，深交所调整表 `adjustments-日期.xlsx` 和挂牌表 `listings-日期.xlsx` 也采用 ZIP 格式。三者默认缓存在 `~/.cache/szse-option-159915/`，设置了 `XDG_CACHE_HOME` 时以该目录为缓存根目录。下载不完整或校验失败时最多重试两次，失败的临时文件不会替换原缓存。可直接用 `--end` 重取缺失那天，无需清空缓存。

若 510050 日志出现“暂无分红信息”，说明[东方财富的分红拆分页面](https://fundf10.eastmoney.com/fhsp_510050.html)未返回已有的分红历史。程序会重新请求整个页面，最多重试两次。若仍无法核实，保留 510050 原历史并以非零状态退出。页面恢复后重跑原起止日期即可。分红和拆分两张表均有效时，所选区间内可以没有调整日。

### GitHub Actions / Pages

仓库里的更新工作流文件是 `.github/workflows/update-data.yml.disabled`，当前未作为 GitHub Actions 工作流启用。文件中定义的 `Update data` 计划在每天 00:05 UTC（北京时间 08:05）运行 `python3 update_vix30.py`，也支持手动触发。启用后只提交有变动的历史数据和报表，不提交本地 ZIP。若部分数据源失败，已成功合并的市场仍会提交并发布，更新任务会标记为失败。漏跑日期可用上面的起止日期补算。

首次在仓库的 **Settings → Pages → Build and deployment** 中将 **Source** 设为 **GitHub Actions**，然后在默认分支手动运行 **Deploy GitHub Pages**。此后，定时更新提交数据时会直接调用发布流程；`master` 上的报表变动也会触发发布。若分支保护禁止 Actions 直接推送，更新任务将无法保存历史。

Pages 根路径展示三只 ETF 的新旧对照三图，不含论坛原始行情；`ho_vix30.html` 是独立 HO 图表，`three_markets_vix30.csv` 是 ETF 新旧估计值的对照数据。

## 维护指南

根目录的脚本保留原来的命令行参数和 Python 导入路径。例如，`from qvix import estimate` 仍然可用。脚本负责解析参数、选择数据源和安排执行顺序。包内模块不依赖根目录脚本，运行时只需要 Python 标准库。下表的包内路径相对于 `vix30/`。

| 要改的内容 | 从这里开始 |
|---|---|
| 市场、上市日、日表列名、文件名 | `markets.py`。命令行、对照 CSV、图表各有固定顺序 |
| 通达信二进制格式、收盘价缺失和刷新条件 | `sources/tdx.py`，沪深共用 |
| 上交所披露、除息截断、标准合约完整性 | `sources/sse.py` 选取和验证快照，`sources/sse_chain.py` 对照合约生命周期和每日挂牌清单 |
| 深交所挂牌和调整、中金所结算、利率 | `sources/szse.py`、`sources/cffex.py`、`sources/shibor.py` |
| 单期限方差、固定 30 天插值 | `calculations/variance.py`。该层只接受价格、期限和利率 |
| ETF 收盘估计、旧版结算指标和 HO | `calculations/etf.py`、`calculations/ho.py`。同步盘口取价与采样 OHLC 在 `snapshots.py` |
| 期权链解析、交易日合并和历史保护 | `chains.py` 组装当日数据，`history.py` 接受或拒绝整日更新，`files.py` 读写 CSV 和压缩文件 |
| 更新日志 | `progress.py` 控制定时提示和详细输出，`update_vix30.py` 划分运行阶段 |
| 公开报表、图表和离线 ZIP | `reports/ledgers.py`、`reports/charts.py`、`reports/chart.css.in`、根目录 `vix_chart.js` 和 `publication.py` |
| 论坛资料解析、误差统计和本地图 | `references.py`、`reports/comparison.py`，只由 `qvix_compare.py` 使用 |

排查某天的 ETF 读数时，先查该市场日表的 `status`、利率和期限，再看同日期权链里相应的 `close` 或 `settle`。创业板还要查看挂牌覆盖表。`status` 和期限诊断对应新版 QVIX，旧版读数独立计算。HO 的最近期限读数也只作诊断。

**离线重建**从每只 ETF 自己的日表读取 `trade_date` 和 `shibor_1m_pct`。即使某日没有合约，这两列也能保留当天的诊断行。`--from-chains` 和单只 ETF 的 `--chain` 都逐日读取有序期权链文件，只保留每日计算结果。遇到日期交错时，丢弃该市场的临时结果，重读其期权链并按交易日归组后再计算。管道输入（如 `--chain /dev/stdin`）只能读取一次，因此会在内存中按交易日归组请求区间内的全部合约。HO 日表作为独立输入，离线重建不会重新下载中金所数据。

**增量更新**按市场分别暂存。每个交易日只能出现一次。已有指标或整条链会丢失时保留该日原记录。只有通过检查的交易日才会整日替换，日表中的合约数必须与写入的链一致。单个市场失败时，其他成功的市场仍可发布，命令以非零状态退出。如果打包时发现本地 XZ 损坏，成功市场的行情和报表仍会更新，保留上次成功的 ZIP，命令同样以非零状态退出。

在仓库根目录执行以下命令即可离线检查改动。测试使用临时目录，不修改工作区行情。

```sh
python3 -m unittest discover -v
```

测试包含交易所文件样本、缺失数据与换月边界、增量更新失败隔离，以及从 ZIP 解压到新目录后运行 `--from-chains` 的全量回归。后者会逐字节比对仓库里的日表、公开 CSV、两张 HTML 及重复生成的 ZIP。修改图表时，请通过 `python3 update_vix30.py --from-chains` 重新生成产物，核对差异后再运行测试。

**期权链存储**由 `vix30/files.py` 的 `storage_path` 选择。自动重建和增量更新优先使用 XZ，只有 gzip 时沿用 gzip。`merge_slice` 原地合并时写回实际读取的文件。例如，指定的 gzip 不存在而同名 XZ 存在时，会直接更新 XZ。另存时仍使用指定的输出路径。创业板的挂牌数量仍保存在 `159915_chain_coverage.csv`。

**离线 ZIP** 只打包 `vix30/publication.py` 的 `ENTRIES` 中列出的源码和静态资源，以及 `PRODUCTS` 中已有的行情和报表。`PRODUCTS` 使用下载包内的文件名。打包程序会将 XZ 直接转成包内的 gzip，无需在仓库保留两份期权链。新增或重命名运行时模块、脚本或静态资源时，同步更新 `ENTRIES`。打包时会拒绝缺失或通过符号链接引入的源码和静态资源。解压后的重建无需 Git。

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
