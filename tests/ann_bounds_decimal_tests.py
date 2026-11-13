#!/usr/bin/env python3
"""Independent high-precision checks of production ANN geometric intervals.

The helper is built from the current db.cpp with test counters and invoked in
its text probe mode. Decimal(prec=512) exactly contains all binary32 subtraction,
square and <=65536-term sums; sqrt adds far less uncertainty than the envelope.
No database or timing claims are made by this focused check.
"""
import argparse
from decimal import Decimal, localcontext
import hashlib
import json
import math
from pathlib import Path
import random
import struct
import subprocess


def f32(bits):
    return struct.unpack('<f', struct.pack('<I', bits))[0]


def real_norm(a, b):
    with localcontext() as ctx:
        ctx.prec = 512
        total = Decimal(0)
        for x, y in zip(a, b):
            d = Decimal.from_float(x) - Decimal.from_float(y)
            total += d * d
        return total.sqrt()


def scalar_norm(a, b):
    total = 0.0
    for x, y in zip(a, b):
        d = x - y
        total += d * d
    return math.sqrt(total)


def call(helper, a, b, radius=0.0):
    tokens = [str(len(a)), radius.hex()]
    tokens.extend(x.hex() for x in a)
    tokens.extend(x.hex() for x in b)
    result = subprocess.run([str(helper), '--probe'], input=' '.join(tokens)+'\n',
                            text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    values = result.stdout.split()
    assert len(values) == 4 and values[0] == '1', result.stdout
    return [float.fromhex(x) for x in values[1:]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--helper', required=True, type=Path)
    parser.add_argument('--work-dir', required=True, type=Path)
    args = parser.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=False)
    helper = args.helper.resolve(strict=True)
    rng = random.Random(2026111305)
    cases = []
    maximum = f32(0x7f7fffff)
    for dim in (1, 2, 4, 5, 7, 8, 15, 16, 17, 19, 20, 31, 32, 63, 64, 65, 127, 128, 4095, 65536):
        for style in ('subnormal', 'cancellation', 'mixed_exponents',
                      'tight_cluster', 'near_boundary'):
            if style == 'subnormal':
                a = [f32(rng.randrange(1, 0x800000)) for _ in range(dim)]
                b = [-f32(rng.randrange(1, 0x800000)) for _ in range(dim)]
                c = [0.0] * dim
            elif style == 'cancellation':
                base = [rng.randrange(1, 0x7f7ffffd) for _ in range(dim)]
                a = [f32(x) for x in base]
                b = [f32(x+1) for x in base]
                c = [f32(x+2) for x in base]
            elif style == 'tight_cluster':
                a = [float(1 + i % 4) for i in range(dim)]
                b = [x / 32.0 for x in a]
                c = [0.0] * dim
            elif style == 'near_boundary':
                a = [f32(0x3f800001)] * dim
                b = [1.0] * dim
                c = [0.0] * dim
            else:
                def sample():
                    bits = rng.randrange(0x7f800000)
                    return f32(bits) * (-1 if rng.randrange(2) else 1)
                a, b, c = ([sample() for _ in range(dim)] for _ in range(3))
                a[0], b[0], c[0] = maximum, -maximum, 0.0
            lo, hi, zero_radius_bound = call(helper, a, b)
            truth = real_norm(a, b)
            assert Decimal.from_float(lo) <= truth <= Decimal.from_float(hi), (dim, style)
            assert 0.0 <= zero_radius_bound <= scalar_norm(a, b)
            _, radius_upper, _ = call(helper, b, c)
            _, _, triangle = call(helper, a, c, radius_upper)
            exact_distance = scalar_norm(a, b)
            assert 0.0 <= triangle <= exact_distance, (dim, style, triangle, exact_distance)
            if style in ('tight_cluster', 'near_boundary'):
                assert triangle > 0.0, (dim, style, 'positive triangle bound lost')
            cases.append({'dimension': dim, 'style': style, 'passed': True,
                          'lower': lo.hex(), 'upper': hi.hex(),
                          'scalar_triangle_lower': triangle.hex()})
    # Explicit zero and signed-zero input: no fake positive lower bound.
    assert call(helper, [0.0, -0.0], [-0.0, 0.0]) == [0.0, 0.0, 0.0]
    report = {'helper_sha256': hashlib.sha256(helper.read_bytes()).hexdigest(),
              'decimal_precision': 512, 'seed': 2026111305,
              'norm_and_triangle_cases': len(cases), 'signed_zero_check': True,
              'scope': 'focused interval containment, not full ANN exactness or performance',
              'cases': cases}
    (args.work_dir/'report.json').write_text(json.dumps(report, indent=2)+'\n')
    print(f'PASS {len(cases)} Decimal norm/triangle cases and signed-zero check')


if __name__ == '__main__':
    main()
