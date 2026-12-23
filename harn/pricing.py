"""Text token tariffs from https://developers.openai.com/api/docs/pricing.md."""

import re
from decimal import Decimal


# USD per million uncached input, cached input and output tokens.
# A second tuple applies to the whole request above 272,000 input tokens.
RATES = {
    "gpt-6.2-sol": {
        "default": ((2, .1, 10), (4, .2, 15)),
        "priority": ((4, .2, 20), (8, .4, 30)),
        "ultrafast": ((6, .3, 30), (12, .6, 45)),
    },
    "gpt-6.1-terra": {
        "default": ((1, .05, 5), (2, .1, 7.5)),
        "priority": ((2, .1, 10), (4, .2, 15)),
        "flex": ((.5, .025, 2.5), (1, .05, 3.75)),
    },
    "gpt-6-luna": {
        "default": ((.1, .01, .5), (.2, .02, .75)),
        "priority": ((.2, .02, 1), (.4, .04, 1.5)),
        "flex": ((.05, .005, .25), (.1, .01, .375)),
    },
    "gpt-5.5": {
        "default": ((5, .5, 30), (10, 1, 45)),
        "priority": ((12.5, 1.25, 75), None),
        "flex": ((2.5, .25, 15), (5, .5, 22.5)),
    },
    "gpt-5.4": {
        "default": ((2.5, .25, 15), (5, .5, 22.5)),
        "priority": ((5, .5, 30), None),
        "flex": ((1.25, .13, 7.5), (2.5, .25, 11.25)),
    },
    "gpt-5.4-mini": {
        "default": ((.75, .075, 4.5),),
        "priority": ((1.5, .15, 9),),
        "flex": ((.375, .0375, 2.25),),
    },
    "gpt-5.4-nano": {"default": ((.2, .02, 1.25),), "flex": ((.1, .01, .625),)},
    "gpt-5.2": {"default": ((1.75, .175, 14),), "priority": ((3.5, .35, 28),), "flex": ((.875, .0875, 7),)},
    "gpt-5.1": {"default": ((1.25, .125, 10),), "priority": ((2.5, .25, 20),), "flex": ((.625, .0625, 5),)},
}


def estimate(model: str | None, tier: str | None, inputs: int | None, cached: int | None,
             outputs: int | None) -> tuple[int | None, bool]:
    """Return cost in 10^-10 USD units and whether a tariff was available."""
    base = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model or "")
    tier = {"fast": "priority", "standard": "default"}.get(tier, tier)
    bands = RATES.get(base, {}).get(tier)
    if not bands:
        return None, False
    rates = bands[-1] if inputs is not None and inputs > 272_000 else bands[0]
    if not rates:
        return None, False
    if inputs is None or cached is None or outputs is None:
        return None, True
    amounts = inputs - cached, cached, outputs
    cost = sum(n * Decimal(str(rate)) for n, rate in zip(amounts, rates))
    return int(cost * 10_000), True
