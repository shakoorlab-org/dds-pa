#!/usr/bin/env python3
"""Recompute corrected H9 v2 analyses while preserving the frozen archive."""
from pathlib import Path
import argparse
import hashlib
import json
import analyze_h9_v2

ROOT = Path(__file__).resolve().parents[1]

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--archive', type=Path, default=ROOT.parent / 'dds-qa/testbed/results/h9')
    parser.add_argument('--tables', type=Path, default=ROOT.parent / 'dds-qa/testbed/h9/policy')
    args = parser.parse_args()
    plan = json.loads((ROOT / 'evidence/h9-trial-plan.json').read_text())['trials']
    changes = []
    totals = {'consistent_samples_v1': 0, 'consistent_samples_v2': 0,
              'end_record_violation_ids': 0}
    provenance = {}
    for item in plan:
        source = args.archive / 'trials' / item['name']
        before = json.loads((source / 'analysis.json').read_text())
        after = analyze_h9_v2.analyze(source, args.tables)
        assert after['complete'], (item['name'], after['problems'])
        changed = [key for key in before if before[key] != after[key]]
        assert set(changed) <= {'consistent_samples'}, (item['name'], changed)
        if changed:
            changes.append({'trial': item['name'], 'before': before['consistent_samples'],
                            'after': after['consistent_samples']})
        for key, value in [('consistent_samples_v1', before['consistent_samples']),
                           ('consistent_samples_v2', after['consistent_samples']),
                           ('end_record_violation_ids', after['end_record_violation_ids'])]:
            totals[key] += value
        target = ROOT / 'evidence/h9-analysis-v2/trials' / item['name'] / 'analysis.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(after, indent=1, sort_keys=True) + '\n')
        provenance[item['name']] = {name: sha(source / name) for name in
                                   ['manifest.json', 'publisher.jsonl', 'consumer.jsonl', 'analysis.json']}
        provenance[item['name']]['analysis_v2_sha256'] = sha(target)
    record = {'schema': 'dds-pa-h9-analysis-correction/v2', 'trials': len(plan),
              'reason': 'Exclude end-record violation IDs from the received-data-sample denominator.',
              'original_archive_modified': False, 'detection_counts_unchanged': True,
              'analyzer_v2_sha256': sha(Path(analyze_h9_v2.__file__)),
              'totals': totals, 'changed_trials': changes, 'provenance': provenance}
    (ROOT / 'evidence/h9-analysis-correction.json').write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps({'trials': len(plan), 'changed_trials': len(changes), **totals}, indent=2))

if __name__ == '__main__':
    main()
