# A 股三市场：固定 30 天结算价版类 VIX / 近平值 IV

直接用浏览器打开 `three_markets_vix30.html`，对比三只 ETF 期权的 30 天类 VIX：上证 50ETF（510050）、创业板 ETF（159915）和科创 50ETF（588000）。无需服务器或网络；更新后刷新页面。三只 ETF 的类 VIX 和近平值 IV 数值在 `three_markets_vix30.csv`，单位为年化百分数。`ho_vix30.html` 单独比较上证 50 股指期权 HO 的两项指标，不进入 ETF 对照表。

在图内按住鼠标左键横向拖动，放开后只看选定的交易日区间；点「重置缩放」恢复全区间。点击图例只显示对应曲线，点「全部曲线」恢复叠加，切换时保留当前日期区间。悬停显示对应交易日和可见曲线的年化百分数；缺失值显示「无数据」，曲线仍保持断开。

## 更新

在 Linux 上用 Python 3.10+ 标准库，不需要 API 密钥。命令在仓库目录下运行，输出回到脚本所在目录。

```sh
python3 update_vix30.py                       # 单日：UTC 昨天，不是上一个交易日
python3 update_vix30.py --end 2024-09-30     # 重取指定一天
python3 update_vix30.py --start 2000-01-01   # 从可用的最早一日回填至 UTC 昨天
# --start 和 --end 可以一起用，两端都包含
```

按品种、交易日合并，不用新切片覆盖整段历史；重复运行不会添加重复日期。交易日不由 HO 决定。三只 ETF 对照表取各自日期的并集；某个指标算不出就留空，六项都无值的日期不写入对照表。分市场 `*_vix30_daily.csv` 保留缺失原因以及最近实际期限的辅助列。休市、上市前不生成数值；不跨日填充或做期限外推。上游晚发的日期可用 `--start/--end` 重取。成功取得数据后同步更新两份 HTML、CSV、ETF 原始标准化链和 `etf_volatility_bundle.zip`。

### GitHub Actions / Pages

`Update data` 每天 00:05 UTC（北京时间 08:05）运行 `python3 update_vix30.py`，也可在 Actions 手动运行。仅将有变动的历史数据和报表提交到默认分支，不提交本地 ZIP。若部分数据源失败，已成功合并的市场仍会提交并发布，更新任务会标记为失败。定时任务可能延迟；漏跑日期可用上面的起止日期补算。

首次在仓库的 **Settings → Pages → Build and deployment** 中将 **Source** 设为 **GitHub Actions**，然后在默认分支手动运行 **Deploy GitHub Pages**。此后，定时更新提交数据时会直接调用发布流程；`master` 上的报表变动也会触发发布。若分支保护禁止 Actions 直接推送，更新任务将无法保存历史。

Pages 根路径展示三只 ETF 图表；`ho_vix30.html` 是 HO 图表，`three_markets_vix30.csv` 是 ETF 对照数据。

## 能回到哪一天

| 市场 | 期权上市日（理论下限，不保证当天有有效 30 天值） | 期权输入 |
|---|---|---|
| 上证 50ETF `510050` | 2015-02-09 | [上交所标准 ETF 期权](https://www.sse.com.cn/lawandrules/sselawsrules2025/option/c/c_20250611_10781552.shtml) |
| 创业板 ETF `159915` | 2022-09-19 | 深交所标准 ETF 期权 |
| 上证50 `HO` | 2022-12-19 | 中金所上证50股指期权，不是 50ETF 期权或 IH 期货 |
| 科创50 ETF `588000` | 2023-06-05 | 上交所标准 ETF 期权 |

结算价不是收盘价或买卖中价。本项目用同期 1M Shibor、真实到期日及同一期限的期权结算价，分别计算整条虚值链的方差及近平值 Black IV，再对**总方差**插值到 30 个自然日。某天没有跨越 30 天的两个期限或足够档位，就没有对应的固定期限读数。`nearest_term_*` 不是替代值。创业板的 `missing_in_used_terms` 为用于 30 天计算的期限缺少的标准合约数；`0` 才表示已核对无缺档。上市前不能用该产品回算隐含波动率，不拼接现货历史波动率、其他 ETF 或美国 VIX。

510050 的 [基金除息日](https://fundf10.eastmoney.com/fhsp_510050.html) 用于选择上交所的当日及前一交易日快照。标准合约调整后沿用原合约编码，结算数据只使用调整前的标准段和新挂牌的标准合约。

来源：[中金所历史行情](http://www.cffex.com.cn/cn/lssjxz.html)、[通达信两市期权日线](https://www.tdx.com.cn/article/alldata.html)、[深交所合约变更](https://www.szse.cn/option/quotation/contract/contractchange/index.html)、[上交所期权风险指标](https://www.sse.com.cn/assortment/options/risk/)、[1M Shibor](https://data.eastmoney.com/shibor/shibor/001,CNY,201.html)。
