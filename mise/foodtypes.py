"""Food types: what kind of food something is, for grouping the pantry list.

Every food has one. Mise guesses it from the food's name (flour is Baking,
cumin is Spices) until someone picks one, and a picked type always wins. You
can also make up your own ("Baby food"); it shows up as a section like the
built-in ones.

Store aisles are deliberately not here: Mealie's food labels cover those on
the shopping list.
"""

from __future__ import annotations

import re

OTHER = "Other"

TYPES: list[str] = [
    "Baking",
    "Grains & pasta",
    "Canned & jarred",
    "Oils, sauces & condiments",
    "Spices & seasonings",
    "Dairy & eggs",
    "Meat & fish",
    "Produce",
    "Bread",
    "Breakfast",
    "Snacks",
    "Frozen",
    "Drinks",
    OTHER,
]
"""Built-in types, in the order the pantry shows them."""

# Words and phrases in a food's name that say its type. The longest match wins,
# so "garlic powder" is a spice even though "garlic" is produce, and "peanut
# butter" isn't dairy. Words match their plural too ("tomatoes", "noodles").
_RULES: dict[str, list[str]] = {
    "Baking": [
        "flour", "sugar", "brown sugar", "powdered sugar", "icing sugar", "baking soda", "baking powder",
        "yeast", "cocoa", "cocoa powder", "chocolate chip", "baking chocolate", "vanilla", "vanilla extract",
        "almond extract", "extract", "cornstarch", "corn starch", "molasses", "sprinkles", "food coloring",
        "cake mix", "brownie mix", "gelatin", "shortening", "cornmeal", "corn meal", "bread flour",
        "almond flour", "condensed milk", "evaporated milk", "graham cracker", "marshmallow", "pie crust",
    ],
    "Grains & pasta": [
        "rice", "pasta", "spaghetti", "penne", "macaroni", "noodle", "lasagna", "fettuccine", "linguine",
        "orzo", "couscous", "quinoa", "barley", "farro", "lentil", "bulgur", "polenta", "ramen",
        "breadcrumb", "bread crumb", "panko", "egg noodle", "dried bean", "split pea",
    ],
    "Canned & jarred": [
        "canned", "can of", "broth", "stock", "chicken broth", "chicken stock", "beef broth", "beef stock",
        "vegetable broth", "vegetable stock", "bean", "black bean", "kidney bean", "pinto bean", "chickpea",
        "garbanzo", "tomato sauce", "tomato paste", "crushed tomato", "diced tomato", "canned tomato",
        "soup", "coconut milk", "tuna", "pickle", "olive", "artichoke", "roasted red pepper", "salsa",
        "pasta sauce", "marinara", "jam", "jelly", "preserves", "refried bean", "pumpkin puree",
        "green chile", "chipotle", "capers",
    ],
    "Oils, sauces & condiments": [
        "oil", "olive oil", "vegetable oil", "canola oil", "sesame oil", "coconut oil", "cooking spray",
        "vinegar", "soy sauce", "fish sauce", "hot sauce", "sriracha", "worcestershire", "ketchup",
        "mustard", "mayonnaise", "mayo", "honey", "maple syrup", "syrup", "dressing", "barbecue sauce",
        "bbq sauce", "teriyaki", "hoisin", "oyster sauce", "peanut butter", "almond butter", "tahini",
        "nutella", "relish", "sauce", "lemon juice", "lime juice", "miso", "gochujang", "pesto",
    ],
    "Spices & seasonings": [
        "salt", "kosher salt", "sea salt", "pepper", "black pepper", "white pepper", "peppercorn",
        "cumin", "paprika", "smoked paprika", "cinnamon", "nutmeg", "clove", "ground clove", "ginger powder",
        "ground ginger", "turmeric", "oregano", "dried oregano", "dried basil", "dried thyme", "thyme",
        "rosemary", "sage", "bay leaf", "chili powder", "chilli powder", "cayenne", "red pepper flakes",
        "garlic powder", "onion powder", "curry powder", "garam masala", "coriander", "cardamom", "allspice",
        "dill", "dried parsley", "seasoning", "italian seasoning", "taco seasoning", "spice", "bouillon",
        "mustard seed", "fennel seed", "sesame seed", "everything bagel seasoning", "msg", "za'atar", "sumac",
    ],
    "Dairy & eggs": [
        "milk", "whole milk", "butter", "egg", "cheese", "cheddar", "mozzarella", "parmesan", "feta",
        "ricotta", "cream cheese", "cream", "heavy cream", "half and half", "sour cream", "yogurt",
        "buttermilk", "shredded cheese", "cottage cheese", "goat cheese", "whipped cream", "ghee",
        "almond milk", "oat milk", "soy milk", "creamer",
    ],
    "Meat & fish": [
        "chicken", "chicken breast", "chicken thigh", "beef", "ground beef", "steak", "pork", "pork chop",
        "bacon", "sausage", "ham", "turkey", "ground turkey", "lamb", "fish", "salmon", "cod", "tilapia",
        "shrimp", "prosciutto", "pepperoni", "salami", "chorizo", "hot dog", "tofu", "tempeh",
    ],
    "Produce": [
        "onion", "garlic", "shallot", "lemon", "lime", "orange", "potato", "sweet potato", "carrot",
        "tomato", "banana", "apple", "pear", "grape", "berry", "strawberry", "blueberry", "raspberry",
        "avocado", "lettuce", "spinach", "kale", "cabbage", "broccoli", "cauliflower", "celery",
        "cucumber", "zucchini", "squash", "bell pepper", "red pepper", "green pepper", "jalapeno",
        "jalapeño", "garlic clove", "mushroom", "green onion", "scallion", "leek", "corn", "pea", "green bean", "asparagus",
        "ginger", "fresh ginger", "cilantro", "parsley", "fresh parsley", "basil", "fresh basil", "mint",
        "fresh thyme", "fresh rosemary", "eggplant", "radish", "beet", "peach", "plum", "mango",
        "pineapple", "melon", "watermelon", "cherry", "herb", "salad", "arugula",
    ],
    "Bread": [
        "bread", "tortilla", "bagel", "bun", "roll", "pita", "naan", "english muffin", "baguette",
        "sandwich bread", "hamburger bun", "hot dog bun", "croissant",
    ],
    "Breakfast": [
        "oats", "oat", "rolled oats", "oatmeal", "cereal", "granola", "pancake mix", "waffle", "grits",
    ],
    "Snacks": [
        "chip", "potato chip", "tortilla chip", "cracker", "pretzel", "popcorn", "cookie", "nut", "almond",
        "walnut", "pecan", "cashew", "peanut", "pistachio", "trail mix", "granola bar", "raisin",
        "dried fruit", "candy", "chocolate", "dark chocolate", "jerky", "fruit snack",
    ],
    "Frozen": [
        "frozen", "ice cream", "frozen pea", "frozen corn", "frozen vegetable", "frozen fruit",
        "frozen pizza", "pizza",
    ],
    "Drinks": [
        "coffee", "tea", "juice", "orange juice", "soda", "sparkling water", "seltzer", "wine",
        "red wine", "white wine", "beer", "kombucha", "lemonade", "cocoa mix", "hot chocolate",
    ],
}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9'ñé]+", text.lower())


def _singular(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith(("oes", "ches", "shes", "sses")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _key(text: str) -> tuple[str, ...]:
    return tuple(_singular(w) for w in _words(text))


_PHRASES: list[tuple[tuple[str, ...], str]] = sorted(
    {(_key(p), t) for t, phrases in _RULES.items() for p in phrases},
    key=lambda pt: -len(pt[0]),
)


def guess(food_name: str | None) -> str:
    """The most likely type for a food from its name; Other when nothing matches."""
    words = _key(food_name or "")
    if not words:
        return OTHER
    best: tuple[int, int, str] | None = None  # (phrase length, -position of last word, type)
    for phrase, t in _PHRASES:
        n = len(phrase)
        if best and n < best[0]:
            break
        for i in range(len(words) - n + 1):
            if words[i : i + n] == phrase:
                # Same length: the later word is the head noun ("chicken broth" is broth, "almond milk" is milk).
                cand = (n, i + n, t)
                if best is None or cand[:2] > best[:2]:
                    best = cand
    return best[2] if best else OTHER


def clean(name: str | None) -> str | None:
    """A typed type name, tidied: matches a built-in one regardless of case; None when blank."""
    text = " ".join((name or "").split())
    if not text:
        return None
    if len(text) > 40:
        raise ValueError("keep the food type under 40 characters")
    for t in TYPES:
        if t.lower() == text.lower():
            return t
    return text[0].upper() + text[1:]


def ordered(in_use) -> list[str]:
    """Built-in types, then any made-up ones in use (A to Z), with Other last."""
    extra = sorted({t for t in in_use if t and t not in TYPES}, key=str.lower)
    return [t for t in TYPES if t != OTHER] + extra + [OTHER]
