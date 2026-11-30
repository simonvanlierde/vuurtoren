"""Box 1 against the Belastingdienst's published 2026 worked example (golden file).

`tests/golden/box1/*.yaml` holds the example: source, input, published figures. The
Belastingdienst rounds each bracket line to whole euros and adds the rounded lines, so
each engine line is compared after rounding down to the euro, as the Box 3 goldens are.
"""

from pathlib import Path

import numpy as np
import yaml

from vuurtoren.tax.nl.box1 import box1_steps
from vuurtoren.tax.nl.config import NLTaxConfig, defaults_for

CFG = defaults_for("NL", 2026, expect=NLTaxConfig)
EXAMPLE = yaml.safe_load(
    (
        Path(__file__).parent / "golden" / "box1" / "2026-salary-80000-before-kortingen.yaml"
    ).read_text(encoding="utf-8")
)


def test_the_published_80000_example_before_kortingen() -> None:
    """Each bracket's tax on a 80.000 salary equals the published euro figure."""
    income = np.array([float(EXAMPLE["income"])])
    steps = box1_steps(income, labour_income=income, aow_share=0.0, cfg=CFG)
    got = {n: int(steps[f"below_bracket_{n}"][0]) for n in (1, 2, 3)}
    published = EXAMPLE["published"]
    assert got == {n: published[f"bracket_{n}"] for n in (1, 2, 3)}
    assert sum(got.values()) == published["total"]
