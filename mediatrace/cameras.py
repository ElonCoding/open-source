"""First sale dates of common phones. A photo cannot be older than the camera that took it."""

import re
from datetime import date, timedelta

GRACE = timedelta(days=45)  # press samples and early units
RELEASED = {
    "iPhone 6": "2014-09-19", "iPhone 6 Plus": "2014-09-19", "iPhone 6s": "2015-09-25", "iPhone 6s Plus": "2015-09-25",
    "iPhone 7": "2016-09-16", "iPhone 7 Plus": "2016-09-16", "iPhone 8": "2017-09-22", "iPhone 8 Plus": "2017-09-22",
    "iPhone X": "2017-11-03", "iPhone XS": "2018-09-21", "iPhone XS Max": "2018-09-21", "iPhone XR": "2018-10-26",
    "iPhone 11": "2019-09-20", "iPhone 11 Pro": "2019-09-20", "iPhone 11 Pro Max": "2019-09-20",
    "iPhone 12": "2020-10-23", "iPhone 12 Pro": "2020-10-23", "iPhone 12 mini": "2020-11-13", "iPhone 12 Pro Max": "2020-11-13",
    "iPhone 13": "2021-09-24", "iPhone 13 mini": "2021-09-24", "iPhone 13 Pro": "2021-09-24", "iPhone 13 Pro Max": "2021-09-24",
    "iPhone 14": "2022-09-16", "iPhone 14 Pro": "2022-09-16", "iPhone 14 Pro Max": "2022-09-16", "iPhone 14 Plus": "2022-10-07",
    "iPhone 15": "2023-09-22", "iPhone 15 Plus": "2023-09-22", "iPhone 15 Pro": "2023-09-22", "iPhone 15 Pro Max": "2023-09-22",
    "iPhone 16": "2024-09-20", "iPhone 16 Plus": "2024-09-20", "iPhone 16 Pro": "2024-09-20", "iPhone 16 Pro Max": "2024-09-20",
    "Pixel": "2016-10-20", "Pixel XL": "2016-10-20", "Pixel 2": "2017-10-19", "Pixel 3": "2018-10-18", "Pixel 4": "2019-10-24",
    "Pixel 5": "2020-10-15", "Pixel 6": "2021-10-28", "Pixel 7": "2022-10-13", "Pixel 8": "2023-10-12", "Pixel 9": "2024-08-22",
}
_BY_NAME = {name.lower(): date.fromisoformat(day) for name, day in RELEASED.items()}


def first_sold(model: str) -> date | None:
    return _BY_NAME.get(re.sub(r"\s+", " ", model).strip().lower())


def too_early(model: str, day: date) -> bool:
    sold = first_sold(model)
    return sold is not None and day < sold - GRACE
