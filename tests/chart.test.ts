import assert from 'node:assert/strict';
import { buildOption, chartTitle, latestChange, measuresOf, pickCharts, totalsOf } from '../src/lib/nlsql/chart.ts';
import { columnKind, columnKinds, formatCell, toCsv } from '../src/lib/nlsql/format.ts';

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

for (const c of ['revenue', 'total', 'discount_amount', 'orders_value', 'total_price']) assert.equal(columnKind(c, [12]), 'money', c);
for (const c of ['total_orders', 'total_customers', 'order_count', 'units_sold']) assert.equal(columnKind(c, [12]), 'number', c);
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
