#!/usr/bin/env python3
"""Check the fresh sanitized timing table. This does not execute the CT runner."""
import csv,json,math,statistics
from pathlib import Path
p=Path(__file__).parent
r=json.loads((p/'fresh-recheck-summary.json').read_text()); rows=list(csv.DictReader((p/'fresh-timing.csv').open()))
assert len(rows)==len(r['pairs'])==6
for i,(a,b) in enumerate(zip(rows,r['pairs']),1):
 assert int(a['pair'])==b['pair']==i and a['order']==b['order']
 for x,y in [('reference_seconds','official_s'),('optimized_seconds','v4_s'),('reference_peak_rss_mib','official_rss_mib'),('optimized_peak_rss_mib','v4_rss_mib')]:assert float(a[x])==b[y] and math.isfinite(b[y]) and b[y]>0
 assert int(a['equal_float32_values'])==b['equal_values']==4194304 and int(a['independently_reopened_arrays'])==b['reopened_arrays']==4
 assert float(a['speedup'])==b['official_s']/b['v4_s']
assert sorted(a['order'] for a in rows)==['AB']*3+['BA']*3
q=statistics.median(float(a['optimized_seconds'])/float(a['reference_seconds']) for a in rows); assert abs(1/q-r['median_paired_speedup'])<1e-12 and abs(100*(1-q)-r['elapsed_reduction_pct'])<1e-10
assert r['equal_arrays']==24 and r['signed_correlation_equal'] is True and r['no_network'] is True
print(f'Fresh receipts replay: 6 pairs; median {1/q:.8f}x; elapsed reduction {100*(1-q):.8f}%; 24 reopened arrays recorded.')
