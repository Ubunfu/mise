import pytest

from mise.units import FoodConversions, from_base, parse_amount, round_up_nicely, to_base

CUP = {"name": "cup", "abbreviation": "c"}
TBSP = {"name": "tablespoon", "abbreviation": "tbsp"}
LB = {"name": "pound", "abbreviation": "lb"}


def test_same_kind():
    conv = FoodConversions("ml")
    assert to_base(1, CUP, conv) == pytest.approx(236.588)
    assert to_base(2, TBSP, conv) == pytest.approx(29.57, rel=1e-3)


def test_volume_to_mass_needs_density():
    assert to_base(1, CUP, FoodConversions("g")) is None
    assert to_base(1.5, CUP, FoodConversions("g", grams_per_cup=120)) == pytest.approx(180)


def test_flour_bag_in_cups():
    # A 2 lb bag of flour is about 7.5 cups.
    conv = FoodConversions("g", grams_per_cup=120)
    grams = to_base(2, LB, conv)
    assert grams == pytest.approx(907.18, rel=1e-3)
    assert from_base(grams, CUP, conv) == pytest.approx(7.56, rel=1e-2)


def test_pieces_and_overrides():
    eggs = FoodConversions("piece", grams_per_piece=50)
    assert to_base(3, None, eggs) == 3
    assert to_base(100, {"name": "gram"}, eggs) == pytest.approx(2)
    tomatoes = FoodConversions("g", unit_overrides={"can": 400})
    assert to_base(2, {"name": "can"}, tomatoes) == 800
    assert to_base(2, {"name": "can"}, FoodConversions("g")) is None


def test_standard_unit_field_wins():
    weird = {"name": "Becher", "standardUnit": "cup", "standardQuantity": 1}
    assert to_base(1, weird, FoodConversions("ml")) == pytest.approx(236.588)


@pytest.mark.parametrize(
    "text,expected",
    [("2 lb", (907.184, "g")), ("500g", (500, "g")), ("1.5 l", (1500, "ml")), ("12", (12, "piece")),
     ("1/2 cup", (118.294, "ml")), ("3 cups", (709.764, "ml"))],
)
def test_parse_amount(text, expected):
    value, kind = parse_amount(text)
    assert value == pytest.approx(expected[0], rel=1e-3)
    assert kind == expected[1]


def test_parse_amount_rejects_junk():
    assert parse_amount("a handful") is None
    assert parse_amount("2 bunches") is None


def test_round_up_nicely():
    assert round_up_nicely(0.6) == pytest.approx(2 / 3, rel=1e-2)
    assert round_up_nicely(1.2) == 1.5
    assert round_up_nicely(13.2) == 14
    assert round_up_nicely(431) == 440
