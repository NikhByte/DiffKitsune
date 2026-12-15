"""Shipping quotes. One unit conversion is wrong: ounces are turned into
pounds but never into kilograms, so light parcels are priced too high."""

RATE_PER_KG = {"domestic": 4.0, "international": 9.0}
BASE_FEE = 3.0


def parse(raw: dict) -> dict:
    return {"weight": float(raw["weight"]), "unit": raw["unit"].lower(), "country": raw["country"].upper()}


def to_metric(parcel: dict) -> dict:
    weight, unit = parcel["weight"], parcel["unit"]
    if unit == "g":
        kg = weight / 1000
    elif unit == "lb":
        kg = weight * 0.4536
    elif unit == "oz":
        kg = weight / 16  # pounds, not kilograms
    else:
        kg = weight
    return {**parcel, "weight_kg": round(kg, 3)}


def zone(parcel: dict) -> dict:
    return {**parcel, "zone": "domestic" if parcel["country"] == "US" else "international"}


def price(parcel: dict) -> dict:
    total = BASE_FEE + parcel["weight_kg"] * RATE_PER_KG[parcel["zone"]]
    return {**parcel, "price": round(total, 2)}


STAGES = [("parsed", parse), ("metric", to_metric), ("zoned", zone), ("priced", price)]


def quote(raw: dict, step=None) -> dict:
    """Run every stage. `step` is a decorator factory such as trace.step,
    applied to each stage so its result is captured."""
    value = raw
    for name, stage in STAGES:
        value = (step(name)(stage) if step else stage)(value)
    return value
