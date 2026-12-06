"""Benchmark the pipeline on public normalization corpora.

    python -m benchmarks list
    python -m benchmarks run --split dev                       # prepare + pipeline + score, all datasets
    python -m benchmarks run --datasets bc5cdr_chemical,ncbi_disease --split test --workdir benchmarks/runs/final
    python -m benchmarks prepare --split dev --sample 12 --workdir benchmarks/runs/smoke
    python -m benchmarks score --workdir benchmarks/runs/smoke
    python -m benchmarks walkthrough --workdir benchmarks/runs/smoke   # real prompts and answers for a few mentions
    python -m benchmarks errors --workdir benchmarks/runs/smoke        # error categories and alternative scores

run = prepare, then `python run.py all --profile literature --input <workdir>/input --output <workdir>/output`, then
score. The work folder defaults to benchmarks/runs/<split>. Use the dev split while improving the pipeline and the
test split once, for the final number.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from benchmarks.catalog import DATASETS  # noqa: E402
from benchmarks.errors import analyse  # noqa: E402
from benchmarks.prepare import prepare  # noqa: E402
from benchmarks.score import score  # noqa: E402
from benchmarks.walkthrough import walkthrough  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m benchmarks', description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list', help='list the datasets')
    wt = sub.add_parser('walkthrough', help='write real prompts, answers and decisions for a few mentions')
    wt.add_argument('--workdir', type=Path, required=True)
    wt.add_argument('--mentions', help='comma-separated mention_ids (default: four picked examples)')
    wt.add_argument('--out', type=Path, help='output file (default <workdir>/WALKTHROUGH.md)')
    er = sub.add_parser('errors', help='error categories and scores under alternative rules')
    er.add_argument('--workdir', type=Path, required=True)
    er.add_argument('--review', type=Path, help='CSV judging the not-evaluable cases (see benchmarks/not_evaluable_review.csv)')
    for name in ('prepare', 'run', 'score'):
        p = sub.add_parser(name)
        p.add_argument('--workdir', type=Path, help='work folder (default benchmarks/runs/<split>)')
        if name != 'score':
            p.add_argument('--datasets', default=','.join(DATASETS), help='comma-separated dataset names (default: all)')
            p.add_argument('--split', default='dev', choices=['train', 'dev', 'test'])
            p.add_argument('--sample', type=int, default=0, help='keep N unique names per dataset (0 = all)')
            p.add_argument('--seed', type=int, default=13)
            p.add_argument('--expand-abbreviations', action='store_true',
                           help='replace abbreviations defined in the same abstract by their long form')
        if name == 'run':
            p.add_argument('--profile', default='literature', help='pipeline profile (default literature)')
            p.add_argument('--workers', type=int, default=6)
        if name == 'score':
            p.add_argument('--output', type=Path, help='pipeline output folder (default <workdir>/output)')
    a = ap.parse_args(argv)

    if a.cmd == 'list':
        for k, d in DATASETS.items():
            print(f'{k:<16} {d["entity"]:<8} gold: {d["id_space"]:<14} splits: {",".join(d["splits"]):<15} {d["description"]}')
        return
    if a.cmd == 'errors':
        analyse(a.workdir, a.review)
        return
    if a.cmd == 'walkthrough':
        walkthrough(a.workdir, [m.strip() for m in a.mentions.split(',') if m.strip()] if a.mentions else None, a.out)
        return
    if a.cmd == 'score':
        if not a.workdir:
            ap.error('score needs --workdir')
        score(a.workdir, a.output)
        return
    datasets = [d.strip() for d in a.datasets.split(',') if d.strip()]
    unknown = [d for d in datasets if d not in DATASETS]
    if unknown:
        ap.error(f'unknown datasets {unknown}; see `python -m benchmarks list`')
    workdir = a.workdir or ROOT / 'benchmarks/runs' / a.split
    prepare(datasets, a.split, workdir, a.sample, a.seed, a.expand_abbreviations)
    if a.cmd == 'run':
        import run as pipeline
        entities = {DATASETS[d]['entity'] for d in datasets}
        entity = 'all' if len(entities) == 2 else entities.pop()
        pipeline.main([entity, '--profile', a.profile, '--input', str(workdir / 'input'), '--output', str(workdir / 'output'),
                       '--workers', str(a.workers)])
        score(workdir)


if __name__ == '__main__':
    main()
