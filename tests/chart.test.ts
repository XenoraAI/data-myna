import assert from 'node:assert/strict';
import { buildOption, chartTitle, latestChange, measuresOf, pickCharts, totalsOf } from '../src/lib/nlsql/chart.ts';
import { columnKind, columnKinds, formatCell, toCsv, withForecast } from '../src/lib/nlsql/format.ts';

// Newest month first must still draw left to right in time.
const cols = ['month', 'revenue'];
const desc = [['2026-03', 30], ['2026-02', 20], ['2026-01', 10]];
assert.equal(pickCharts(cols, desc)[0], 'line');
const theme = { cats: [] as string[] } as Parameters<typeof buildOption>[3];
const xAxis = (rows: (string | number)[][]) => (buildOption('line', cols, rows, theme) as any).option.xAxis.data;
assert.deepEqual(xAxis(desc), ['2026-01', '2026-02', '2026-03']);
assert.deepEqual(desc[0], ['2026-03', 30], 'the table keeps the query order');
// A ranking of months is bars; year + month columns have no single time axis.
assert.equal(pickCharts(cols, [['2026-03', 30], ['2026-01', 20], ['2026-02', 10]])[0], 'bar');
assert.deepEqual(pickCharts(['year', 'month', 'revenue'], [[2025, 1, 5], [2025, 2, 6], [2026, 1, 7]]), []);
// Rates are not stacked.
const rate = pickCharts(['region', 'channel', 'return_rate'], [['N', 'web', 4], ['N', 'app', 5], ['S', 'web', 6], ['S', 'app', 7]]);
assert.ok(!rate.includes('stacked') && rate[0] === 'grouped');

// A currency only for what is clearly an amount.
const kindsAre = (kind: string, names: string, value = 12) => { for (const c of names.split(' ')) assert.equal(columnKind(c, [value]), kind, c); };
kindsAre('money', 'revenue total_revenue revenue_2025 rev_2025 revenue_last_month revenue_online revenue_per_customer total_amount amount_usd amount_due discount_amount orders_value avg_order_value total_value'
  + ' total_price unit_price price_per_unit share_price order_total subtotal grossSales net_sales total_sales sales_total total_tax sales_tax total_discount total_paid total_cost cost_of_goods_sold shipping_fee profit gross_margin aov avg_salary total_expenses');
kindsAre('number', 'total total_tenants Total_Tenants totalTenants tenants_total tenant_total tenants_with_admin_email tenants_without_admin_email tenants_with_revenue total_orders total_customers total_emails total_logins total_active'
  + ' order_count orders_total sum_of_users number_of_payments number_of_sales num_fees total_payments payments total_invoices units_sold sales_reps total_sales_reps sales_orders cost_centers sales_count price_changes'
  + ' max_value value distinct_values total_channels number_of_payment_methods days_in_stock revenue_rank reviews percentile shares share_count exchange_rate hourly_rate');
assert.equal(columnKind('Total tenants', [2]), 'number');
kindsAre('money', 'total grand_total total_payments total_refunds', 12.5);
kindsAre('number', 'total_tenants total_weight avg_age max_value', 12.5);
kindsAre('percent', 'return_rate conversion_rate revenue_share share_of_total discount_pct percent_of_revenue percentage profitPercent');
assert.equal(columnKind('status', [1]), 'badge');
// The same in a chart, its labels and its heading.
const counts = [['2026-01', 2], ['2026-02', 3]];
assert.deepEqual(chartTitle('line', ['month', 'total_tenants'], counts, 1, 'USD'), { title: 'Total tenants by month', subtitle: 'Jan 26 to Feb 26' });
assert.equal(latestChange(['month', 'total_tenants'], counts, 1, 'USD')?.value, '3');
assert.equal(formatCell(2, columnKind('total_tenants', [2]), 'USD', true), '2');
const split = ['o25', 'rev_2025', 'aov_effect', 'volume_effect', 'orders_effect'];
assert.deepEqual(columnKinds(split, [[678, 2531702.55, 911232.97, 4144822.76, 12.5]]), ['number', 'money', 'money', 'money', 'number']);
assert.deepEqual(columnKinds(['aov_effect', 'volume_effect'], [[10.5, 1110]]), ['money', 'number'], 'a count stays a count');
assert.equal(columnKind('reviews', [12]), 'number');
assert.match(formatCell('2026-08-15', 'date'), /^15/); // run with TZ=America/New_York too
assert.equal(columnKind('created_at', ['2026-08-15T10:00:00.123']), 'date');
assert.equal(toCsv(['a'], [['=1+1'], ['-5'], [-5], ['@x,y']]), "a\n'=1+1\n-5\n-5\n\"'@x,y\"");
// The chart opens on what was asked, not on a column that happens to grow every month.
const m = ['month', 'net_revenue', 'orders'];
const mr = [['2026-01', 100, 10], ['2026-02', 90, 11], ['2026-03', 108, 12]];
assert.equal(measuresOf(m, mr, 'Monthly revenue').initial, 1);
assert.equal(measuresOf(m, mr, 'Orders per month').initial, 2);
assert.equal(measuresOf(m, mr).initial, 1);
assert.equal(measuresOf(['region', 'net_revenue', 'orders'], [['N', 9, 30], ['S', 12, 20], ['E', 7, 10]]).initial, 2, 'ranked rows keep their measure');
assert.deepEqual(chartTitle('line', m, mr, 1, 'USD'), { title: 'Net revenue by month', subtitle: 'Jan 26 to Mar 26, USD' });
assert.deepEqual(latestChange(m, [...mr].reverse(), 1, 'USD'), { period: 'Mar 26', value: '$108', change: '+20.0% from Feb 26' });
assert.equal(latestChange(m, [['2026-01', 0, 1], ['2026-02', 5, 1]], 1)?.change, null, 'no percentage from zero');
assert.equal(latestChange(['region', 'revenue'], [['N', 1], ['S', 2]], 1), undefined);
// Totals only where a sum is true.
assert.deepEqual(totalsOf(['region', 'revenue', 'unit_price', 'return_rate', 'customers'], [['N', 1, 2, 3, 4], ['S', 5, 6, 7, 8]]), [null, 6, null, null, null]);
assert.equal(totalsOf(['region', 'revenue'], [['N', 1], ['Total', 1]]), undefined);
assert.equal(totalsOf(['region', 'revenue'], [['N', 1], [null, 1]]), undefined);
assert.equal(formatCell(1500000, 'money', 'INR', true), '₹15,00,000');
assert.equal(formatCell(1500000.5, 'money', 'INR'), '₹15,00,000.50');

// A cut result says so in the file too.
assert.equal(toCsv(['a'], [[1], [2]], true).split('\n').at(-1), '"Only the first 2 rows are included. There are more."');
assert.equal(toCsv(['a'], [[1], [2]]), 'a\n1\n2');

// A forecast in the file: marked as one, with its range.
const forecast = { measure: 'orders', column: 'orders', method: 'x', range: '', backtest_mape_pct: 5, notes: [], history: [{ period: '2026-01', value: 10 }], forecast: [{ period: '2026-02', value: 11, lo: 9, hi: 13 }] };
assert.equal(toCsv(...withForecast(['month', 'orders'], forecast)), 'month,orders,likely_low,likely_high,kind\n2026-01,10,,,past\n2026-02,11,9,13,forecast');
