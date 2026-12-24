"""Sample data for a first look: a small shop, invented by a seeded random generator, loaded like any other files."""
import csv
import datetime
import random

from common import config

NAME = "Sample shop"
CITIES = ["Mumbai", "Delhi", "Bengaluru", "Chennai", "Hyderabad", "Pune", "Kolkata", "Ahmedabad"]
PRODUCTS = [("Trail Backpack", "Outdoor", 3499), ("Camp Lantern", "Outdoor", 1299), ("Steel Bottle", "Kitchen", 799),
            ("Chef Knife", "Kitchen", 1899), ("Cast Iron Pan", "Kitchen", 2499), ("Desk Lamp", "Home", 1599),
            ("Cotton Throw", "Home", 1199), ("Wall Clock", "Home", 999), ("Running Shoes", "Sports", 4299),
            ("Yoga Mat", "Sports", 1499), ("Cricket Bat", "Sports", 3899), ("Badminton Set", "Sports", 1799)]


def _tables(today: datetime.date) -> dict[str, list[list]]:
    rnd = random.Random(7)
    start = (today.replace(day=1) - datetime.timedelta(days=540)).replace(day=1)
    days = (today - start).days
    customers = [["customer_id", "customer_name", "city", "customer_type", "joined_on"]] + [
        [i, f"Customer {i:03}", rnd.choice(CITIES), rnd.choices(["retail", "wholesale"], [4, 1])[0],
         start + datetime.timedelta(days=rnd.randrange(days))] for i in range(1, 241)]
    products = [["product_id", "product_name", "category", "unit_price"]] + [
        [i, *p] for i, p in enumerate(PRODUCTS, 1)]
    orders = [["order_id", "order_date", "customer_id", "product_id", "quantity", "discount_amount", "order_amount", "channel", "status"]]
    for i in range(1, 6001):
        day = start + datetime.timedelta(days=int(days * rnd.random() ** 0.75))  # the shop grows
        festive = day.month in (10, 11)
        pid = rnd.choices(range(1, 13), [3, 2, 6, 3, 3, 3, 2, 2, 5, 4, 3 + 3 * festive, 2])[0]
        qty = rnd.choices([1, 2, 3, 6], [60, 25, 10, 5])[0]
        gross = PRODUCTS[pid - 1][2] * qty
        discount = round(gross * rnd.choice([0, 0, 0, 0.05, 0.1]) + (gross * 0.05 if festive else 0), 2)
        orders.append([i, day, rnd.randint(1, 240), pid, qty, discount, round(gross - discount, 2),
                       rnd.choices(["website", "app", "store"], [5, 4, 2])[0],
                       rnd.choices(["delivered", "shipped", "pending", "cancelled", "returned"], [80, 6, 4, 6, 4])[0]])
    return {"customers": customers, "products": products, "orders": orders}


def create(sources, tenant: str) -> dict:
    folder = config.DATA_DIR / "sample"
    folder.mkdir(parents=True, exist_ok=True)
    items = []
    for table, rows in _tables(datetime.date.today()).items():
        path = folder / f"{table}.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(rows)
        items.append({"path": str(path), "file": path.name, "table": table})
    return sources.create_from_files(tenant, NAME, items, False, {"currency": "INR"})
