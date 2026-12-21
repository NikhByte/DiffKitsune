"""The same bug, found from a failing test with the pytest plugin.

    pytest examples/shipping

The ounces test fails, and its report ends with the diffkitsune diff command
for the snapshots it recorded. (A DiffKitsune server must be running.)
"""

import shipping


def test_kilograms_quote(diffkitsune_trace):
    result = shipping.quote({"weight": "1", "unit": "kg", "country": "us"}, step=diffkitsune_trace.step)
    assert result["price"] == 7.0


def test_ounces_quote(diffkitsune_trace):
    result = shipping.quote({"weight": "10", "unit": "oz", "country": "us"}, step=diffkitsune_trace.step)
    assert result["price"] == 4.13  # 10 oz is 0.283 kg
