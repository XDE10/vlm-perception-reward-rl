import pytest
import sympy as sp

from src.data.geometry_expressions import expression
from src.rewards.claims import parse_claim


def _nested_power(levels):
    value = "10"
    for _ in range(levels):
        value = f"({value}**8)"
    return value


def test_nested_exact_power_is_rejected_by_claim_parser():
    attack = _nested_power(8)
    with pytest.raises(ValueError, match="expression_(?:magnitude|arithmetic)_budget"):
        expression(attack)
    claim = parse_claim(f"Length(A,B)={attack}")
    assert not claim.valid
    assert "expression_" in claim.error and "_budget" in claim.error


@pytest.mark.parametrize(
    "attack",
    [
        f"{_nested_power(3)}*{_nested_power(3)}",
        f"{_nested_power(3)}/({_nested_power(3)}+1)",
    ],
)
def test_exact_product_and_denominator_budgets(attack):
    with pytest.raises(ValueError, match="expression_(?:magnitude|arithmetic)_budget"):
        expression(attack)


def test_ordinary_exact_expression_remains_supported():
    canonical, constant, value = expression(r"\frac{3}{4}+\sqrt{9}+2^3")
    assert canonical == "47/4"
    assert constant is True
    assert value == sp.Rational(47, 4)
