"""Benchmark suites: built-in, deterministically generated suites per category and JSONL I/O.

Every built-in item carries a ``reference`` answer that its scorer accepts, so the suites are
self-checking (see ``tests``) and the mock provider can answer "correctly" by returning it.
:func:`wrong_answer` produces a plausible answer that the scorer rejects.
"""
from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .providers import CATEGORIES


@dataclass
class Item:
    id: str
    category: str
    prompt: str
    reference: Any
    scorer: dict[str, Any] = field(default_factory=lambda: {"type": "normalized_exact"})
    system: str | None = None
    wrong: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return {k: v for k, v in d.items() if v not in (None, {}) or k in ("reference",)}

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, default_category: str = "custom") -> "Item":
        if "id" not in data or "prompt" not in data:
            raise ValueError(f"suite item needs 'id' and 'prompt': {str(data)[:120]}")
        scorer = data.get("scorer") or {"type": "normalized_exact"}
        if isinstance(scorer, str):
            scorer = {"type": scorer}
        return cls(id=str(data["id"]), category=str(data.get("category", default_category)),
                   prompt=str(data["prompt"]), reference=data.get("reference"), scorer=scorer,
                   system=data.get("system"), wrong=data.get("wrong"), metadata=dict(data.get("metadata", {})))

    def reference_text(self) -> str:
        if isinstance(self.reference, (dict, list)):
            return json.dumps(self.reference)
        return "" if self.reference is None else str(self.reference)


@dataclass
class Suite:
    name: str
    category: str
    items: list[Item]
    description: str = ""

    def __len__(self) -> int:
        return len(self.items)


# --------------------------------------------------------------------------- generators

def _math(seed: int) -> list[Item]:
    rng = random.Random(f"math-{seed}")
    items: list[Item] = []
    for i in range(20):
        kind = i % 5
        if kind == 0:
            a, b, c = rng.randint(12, 99), rng.randint(3, 19), rng.randint(5, 250)
            expr, val = f"{a} * {b} + {c}", a * b + c
        elif kind == 1:
            a, b, c = rng.randint(200, 999), rng.randint(3, 15), rng.randint(4, 30)
            expr, val = f"{a} - {b} * {c}", a - b * c
        elif kind == 2:
            a, b, c = rng.randint(5, 60), rng.randint(5, 60), rng.randint(2, 12)
            expr, val = f"({a} + {b}) * {c}", (a + b) * c
        elif kind == 3:
            b = rng.randint(3, 25)
            q = rng.randint(4, 80)
            expr, val = f"{b * q} / {b}", q
        else:
            pct = rng.choice([5, 10, 12, 15, 20, 25, 30, 40, 75])
            base = rng.randint(2, 40) * 20
            expr, val = f"{pct}% of {base}", pct * base / 100
        val_s = f"{val:g}" if isinstance(val, float) else str(val)
        items.append(Item(
            id=f"math-{i:02d}", category="math",
            prompt=f"Compute {expr}. Reply with only the final number.",
            reference=val_s, scorer={"type": "numeric", "tolerance": 1e-6},
            metadata={"expression": expr}))
    return items


_FIRST = ["Maria", "James", "Aiko", "Liam", "Fatima", "Noah", "Sofia", "Wei", "Olga", "Diego",
          "Priya", "Lucas", "Amara", "Jonas", "Elena", "Kofi", "Hannah", "Mateo", "Yusuf", "Chloe"]
_LAST = ["Lopez", "Smith", "Tanaka", "Murphy", "Khan", "Becker", "Rossi", "Chen", "Ivanova", "Garcia",
         "Patel", "Martin", "Okafor", "Berg", "Popescu", "Mensah", "Novak", "Silva", "Demir", "Dubois"]
_CITIES = ["Denver", "Lisbon", "Osaka", "Dublin", "Lahore", "Hamburg", "Turin", "Chengdu", "Kazan",
           "Seville", "Pune", "Lyon", "Lagos", "Bergen", "Cluj", "Accra", "Brno", "Recife", "Izmir", "Nantes"]
_VENDORS = ["Acme Supplies", "Northwind Traders", "Globex Logistics", "Initech Software", "Umbrella Paper",
            "Stark Industrial", "Wayne Office", "Cyberdyne Parts"]


def _extraction(seed: int) -> list[Item]:
    rng = random.Random(f"extraction-{seed}")
    person_tpl = [
        "{name}, aged {age}, lives in {city} and works as a nurse.",
        "Our new hire is {name} ({age}), relocating from {city} next month.",
        "Customer record: {name} is {age} years old; shipping address is in {city}.",
        "{name} moved to {city} at the age of {age} to start a bakery.",
        "Spoke with {name} today. They are {age} and currently based in {city}.",
    ]
    person_schema = {"type": "object", "required": ["name", "age", "city"],
                     "properties": {"name": {"type": "string"}, "age": {"type": "integer", "minimum": 0},
                                    "city": {"type": "string"}}}
    inv_schema = {"type": "object", "required": ["invoice_number", "vendor", "total", "currency"],
                  "properties": {"invoice_number": {"type": "string"}, "vendor": {"type": "string"},
                                 "total": {"type": "number"}, "currency": {"enum": ["USD", "EUR", "GBP"]}}}
    items: list[Item] = []
    for i in range(20):
        if i % 2 == 0:
            name = f"{rng.choice(_FIRST)} {rng.choice(_LAST)}"
            age = rng.randint(19, 78)
            city = rng.choice(_CITIES)
            text = rng.choice(person_tpl).format(name=name, age=age, city=city)
            ref = {"name": name, "age": age, "city": city}
            prompt = ("Extract the person's name, age and city from the text below. Respond with a JSON "
                      'object with keys "name" (string), "age" (integer) and "city" (string).\n\n'
                      f"Text: {text}")
            schema = person_schema
        else:
            num = f"INV-{rng.randint(1000, 9999)}"
            vendor = rng.choice(_VENDORS)
            total = round(rng.randint(1500, 980000) / 100, 2)
            cur, sym = rng.choice([("USD", "$"), ("EUR", "€"), ("GBP", "£")])
            text = rng.choice([
                f"Please pay invoice {num} from {vendor}; the amount due is {sym}{total:,.2f} ({cur}).",
                f"{vendor} sent {num} today. Total: {total:,.2f} {cur}, due in 30 days.",
                f"Re: {num} — {vendor} confirms the balance of {cur} {total:,.2f} is outstanding.",
            ])
            ref = {"invoice_number": num, "vendor": vendor, "total": total, "currency": cur}
            prompt = ("Extract the invoice details from the message below. Respond with a JSON object with "
                      'keys "invoice_number" (string), "vendor" (string), "total" (number) and "currency" '
                      '(one of "USD", "EUR", "GBP").\n\n'
                      f"Message: {text}")
            schema = inv_schema
        items.append(Item(id=f"extraction-{i:02d}", category="extraction", prompt=prompt,
                          reference=json.dumps(ref, ensure_ascii=False),
                          scorer={"type": "json", "schema": schema, "fields": ref}))
    return items


_SENTIMENT = [
    ("The checkout was fast and the support team was lovely.", "positive"),
    ("My order arrived broken and nobody answers my emails.", "negative"),
    ("The package was delivered on Tuesday.", "neutral"),
    ("Absolutely love the new dashboard, great work!", "positive"),
    ("This update made the app slower and crashes constantly.", "negative"),
    ("The store opens at nine on weekdays.", "neutral"),
    ("Five stars, would happily buy again.", "positive"),
    ("Worst customer service I have experienced in years.", "negative"),
    ("I received the invoice for March.", "neutral"),
    ("The refund was handled quickly and politely.", "positive"),
]
_INTENT = [
    ("I was charged twice for my subscription this month.", "billing"),
    ("The export button throws an error when I click it.", "bug"),
    ("It would be great if you supported dark mode.", "feature_request"),
    ("I can't log in after resetting my password.", "account"),
    ("Can I get a copy of last year's receipts?", "billing"),
    ("The page freezes whenever I upload a PDF.", "bug"),
    ("Please add an option to schedule reports weekly.", "feature_request"),
    ("How do I change the email address on my profile?", "account"),
    ("Why did my card get declined on renewal?", "billing"),
    ("Could you add keyboard shortcuts to the editor?", "feature_request"),
]


def _classification(seed: int) -> list[Item]:
    rows = [(t, l, ["positive", "negative", "neutral"], "sentiment") for t, l in _SENTIMENT]
    rows += [(t, l, ["billing", "bug", "feature_request", "account"], "intent") for t, l in _INTENT]
    random.Random(f"classification-{seed}").shuffle(rows)
    items = []
    for i, (text, label, choices, task) in enumerate(rows):
        what = "the sentiment of the review" if task == "sentiment" else "the intent of the support ticket"
        prompt = (f"Classify {what} below. Answer with exactly one label from: {', '.join(choices)}.\n\n"
                  f"Text: {text}")
        items.append(Item(id=f"classification-{i:02d}", category="classification", prompt=prompt,
                          reference=label, scorer={"type": "normalized_exact", "choices": choices},
                          metadata={"task": task}))
    return items


_CODE_TASKS: list[tuple[str, str, str, list[str]]] = [
    ("is_palindrome", "Write a Python function `is_palindrome(s)` that returns True if the string reads the same "
     "forwards and backwards ignoring case and non-alphanumeric characters.",
     "def is_palindrome(s):\n    t = [c.lower() for c in s if c.isalnum()]\n    return t == t[::-1]",
     ["assert is_palindrome('A man, a plan, a canal: Panama') is True", "assert is_palindrome('hello') is False",
      "assert is_palindrome('') is True", "assert is_palindrome('No lemon, no melon') is True"]),
    ("fizzbuzz", "Write a Python function `fizzbuzz(n)` returning a list of strings for 1..n where multiples of 3 "
     "are 'Fizz', of 5 'Buzz', of both 'FizzBuzz', otherwise the number as a string.",
     "def fizzbuzz(n):\n    out = []\n    for i in range(1, n + 1):\n        s = ('Fizz' if i % 3 == 0 else '') + ('Buzz' if i % 5 == 0 else '')\n        out.append(s or str(i))\n    return out",
     ["assert fizzbuzz(5) == ['1', '2', 'Fizz', '4', 'Buzz']", "assert fizzbuzz(15)[-1] == 'FizzBuzz'",
      "assert fizzbuzz(0) == []"]),
    ("flatten", "Write a Python function `flatten(items)` that flattens arbitrarily nested lists into a flat list.",
     "def flatten(items):\n    out = []\n    for x in items:\n        if isinstance(x, list):\n            out.extend(flatten(x))\n        else:\n            out.append(x)\n    return out",
     ["assert flatten([1, [2, [3, [4]]], 5]) == [1, 2, 3, 4, 5]", "assert flatten([]) == []",
      "assert flatten([[[]]]) == []"]),
    ("word_count", "Write a Python function `word_count(text)` returning a dict mapping each lower-cased word "
     "(split on whitespace) to its count.",
     "def word_count(text):\n    counts = {}\n    for w in text.lower().split():\n        counts[w] = counts.get(w, 0) + 1\n    return counts",
     ["assert word_count('a b A') == {'a': 2, 'b': 1}", "assert word_count('') == {}",
      "assert word_count('Hi hi HI') == {'hi': 3}"]),
    ("fibonacci", "Write a Python function `fibonacci(n)` returning the n-th Fibonacci number with fibonacci(0) == 0 "
     "and fibonacci(1) == 1.",
     "def fibonacci(n):\n    a, b = 0, 1\n    for _ in range(n):\n        a, b = b, a + b\n    return a",
     ["assert fibonacci(0) == 0", "assert fibonacci(1) == 1", "assert fibonacci(10) == 55", "assert fibonacci(30) == 832040"]),
    ("is_prime", "Write a Python function `is_prime(n)` that returns True when the integer n is prime.",
     "def is_prime(n):\n    if n < 2:\n        return False\n    i = 2\n    while i * i <= n:\n        if n % i == 0:\n            return False\n        i += 1\n    return True",
     ["assert is_prime(2) is True", "assert is_prime(1) is False", "assert is_prime(97) is True",
      "assert is_prime(91) is False", "assert is_prime(-7) is False"]),
    ("reverse_words", "Write a Python function `reverse_words(s)` that reverses the order of whitespace-separated "
     "words and joins them with single spaces.",
     "def reverse_words(s):\n    return ' '.join(reversed(s.split()))",
     ["assert reverse_words('the quick  brown fox') == 'fox brown quick the'", "assert reverse_words('') == ''"]),
    ("merge_intervals", "Write a Python function `merge_intervals(intervals)` that merges overlapping [start, end] "
     "intervals and returns them sorted by start as a list of lists.",
     "def merge_intervals(intervals):\n    out = []\n    for s, e in sorted(intervals):\n        if out and s <= out[-1][1]:\n            out[-1][1] = max(out[-1][1], e)\n        else:\n            out.append([s, e])\n    return out",
     ["assert merge_intervals([[1, 3], [2, 6], [8, 10], [15, 18]]) == [[1, 6], [8, 10], [15, 18]]",
      "assert merge_intervals([[1, 4], [4, 5]]) == [[1, 5]]", "assert merge_intervals([]) == []"]),
    ("roman_to_int", "Write a Python function `roman_to_int(s)` converting a Roman numeral string to an integer.",
     "def roman_to_int(s):\n    v = {'I': 1, 'V': 5, 'X': 10, 'L': 50, 'C': 100, 'D': 500, 'M': 1000}\n    total = 0\n    for i, c in enumerate(s):\n        if i + 1 < len(s) and v[c] < v[s[i + 1]]:\n            total -= v[c]\n        else:\n            total += v[c]\n    return total",
     ["assert roman_to_int('III') == 3", "assert roman_to_int('MCMXCIV') == 1994", "assert roman_to_int('XLII') == 42"]),
    ("two_sum", "Write a Python function `two_sum(nums, target)` returning the indices [i, j] (i < j) of the two "
     "numbers that add up to target.",
     "def two_sum(nums, target):\n    seen = {}\n    for j, x in enumerate(nums):\n        if target - x in seen:\n            return [seen[target - x], j]\n        seen[x] = j\n    return []",
     ["assert two_sum([2, 7, 11, 15], 9) == [0, 1]", "assert two_sum([3, 2, 4], 6) == [1, 2]"]),
    ("rle_encode", "Write a Python function `rle_encode(s)` that run-length encodes a string, e.g. 'aaabcc' -> 'a3b1c2'.",
     "def rle_encode(s):\n    out = []\n    i = 0\n    while i < len(s):\n        j = i\n        while j < len(s) and s[j] == s[i]:\n            j += 1\n        out.append(f'{s[i]}{j - i}')\n        i = j\n    return ''.join(out)",
     ["assert rle_encode('aaabcc') == 'a3b1c2'", "assert rle_encode('') == ''", "assert rle_encode('z') == 'z1'"]),
    ("chunk", "Write a Python function `chunk(items, size)` that splits a list into consecutive sublists of length "
     "size (the last may be shorter).",
     "def chunk(items, size):\n    return [items[i:i + size] for i in range(0, len(items), size)]",
     ["assert chunk([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]", "assert chunk([], 3) == []"]),
    ("gcd", "Write a Python function `gcd(a, b)` returning the greatest common divisor of two non-negative integers.",
     "def gcd(a, b):\n    while b:\n        a, b = b, a % b\n    return a",
     ["assert gcd(48, 18) == 6", "assert gcd(7, 0) == 7", "assert gcd(17, 5) == 1"]),
    ("count_vowels", "Write a Python function `count_vowels(s)` that counts the vowels a, e, i, o, u in s, "
     "case-insensitively.",
     "def count_vowels(s):\n    return sum(1 for c in s.lower() if c in 'aeiou')",
     ["assert count_vowels('Hello World') == 3", "assert count_vowels('') == 0", "assert count_vowels('AEIOU') == 5"]),
    ("dedupe", "Write a Python function `dedupe(items)` that removes duplicates from a list while preserving the "
     "order of first appearance.",
     "def dedupe(items):\n    seen = set()\n    out = []\n    for x in items:\n        if x not in seen:\n            seen.add(x)\n            out.append(x)\n    return out",
     ["assert dedupe([3, 1, 3, 2, 1]) == [3, 1, 2]", "assert dedupe([]) == []"]),
    ("balanced", "Write a Python function `balanced(s)` that returns True if the brackets ()[]{} in s are balanced.",
     "def balanced(s):\n    pairs = {')': '(', ']': '[', '}': '{'}\n    stack = []\n    for c in s:\n        if c in '([{':\n            stack.append(c)\n        elif c in pairs:\n            if not stack or stack.pop() != pairs[c]:\n                return False\n    return not stack",
     ["assert balanced('([]{})') is True", "assert balanced('([)]') is False", "assert balanced('((') is False",
      "assert balanced('') is True"]),
]


def _code(seed: int) -> list[Item]:
    items = []
    for i, (entry, task, solution, tests) in enumerate(_CODE_TASKS):
        prompt = f"{task}\nReturn only the code in a single ```python block."
        items.append(Item(
            id=f"code-{i:02d}-{entry}", category="code", prompt=prompt,
            reference=f"```python\n{solution}\n```",
            scorer={"type": "code_exec", "entry": entry, "tests": tests},
            wrong=f"```python\ndef {entry}(*args, **kwargs):\n    return None\n```",
            metadata={"entry": entry}))
    return items


_SUMMARY_TPL = [
    ("earnings", "{org} reported quarterly revenue of {num} million dollars on Thursday, driven by strong demand "
     "for its {thing} line. Executives told analysts that supply chain pressures had eased. The company also said "
     "it would continue to invest in research. Shares moved modestly in after-hours trading as investors digested "
     "the guidance, which several analysts called cautious but credible.",
     "{org} reported {num} million dollars in quarterly revenue, driven by {thing} demand."),
    ("council", "After a long debate, the {org} city council voted {num} to 2 to approve a new {thing} plan. "
     "Supporters argued the plan would reduce congestion downtown, while opponents raised concerns about cost. "
     "Construction is expected to start next spring, and residents will be invited to public meetings before "
     "the final design is published.",
     "The {org} council voted {num} to 2 to approve a new {thing} plan; construction starts next spring."),
    ("study", "Researchers at {org} published a study of {num} volunteers showing that regular {thing} improved "
     "sleep quality. Participants kept diaries for twelve weeks and wore activity trackers. The authors caution "
     "that the sample was drawn from a single region and call for larger trials before firm recommendations are "
     "made to the public.",
     "A {org} study of {num} volunteers found regular {thing} improved sleep quality."),
    ("launch", "{org} unveiled its new {thing} at an event attended by {num} customers and partners. The product "
     "focuses on battery life and repairability, two features users had requested for years. Pricing will be "
     "announced later this month, and the first units are expected to ship before the holiday season.",
     "{org} launched a new {thing} focused on battery life at an event with {num} attendees."),
    ("weather", "A storm brought {num} millimetres of rain to {org} overnight, flooding several streets near the "
     "river. Emergency crews cleared blocked drains and closed the {thing} as a precaution. Officials said no "
     "injuries were reported and urged residents to avoid unnecessary travel until the water recedes.",
     "A storm dropped {num} mm of rain on {org}, flooding streets and closing the {thing}."),
]
_ORGS = {"earnings": ["Northwind", "Globex", "Initech", "Vandelay", "Soylent"],
         "council": ["Riverton", "Maplewood", "Lakeside", "Fairview", "Oakridge"],
         "study": ["Halden University", "Brightwater Institute", "Kessler College", "Norvik Clinic", "Ashford Lab"],
         "launch": ["Lumio", "Peregrine", "Tessellate", "Orbix", "Quanta"],
         "weather": ["Port Ellis", "Granby", "Westhaven", "Millbrook", "Carrow"]}
_THINGS = {"earnings": ["cloud storage", "solar panel", "electric scooter", "smart thermostat", "headphone"],
           "council": ["cycling lane", "bus rapid transit", "parking", "pedestrian zone", "tram"],
           "study": ["walking", "yoga", "swimming", "gardening", "stretching"],
           "launch": ["laptop", "smartphone", "tablet", "e-reader", "smartwatch"],
           "weather": ["harbour bridge", "ring road", "riverside park", "central tunnel", "ferry terminal"]}


def _summarization(seed: int) -> list[Item]:
    rng = random.Random(f"summarization-{seed}")
    items = []
    for i in range(15):
        key, passage_tpl, summary_tpl = _SUMMARY_TPL[i % len(_SUMMARY_TPL)]
        org = rng.choice(_ORGS[key])
        thing = rng.choice(_THINGS[key])
        num = {"earnings": rng.randint(120, 990), "council": rng.randint(5, 9), "study": rng.randint(200, 2400),
               "launch": rng.randint(300, 5000), "weather": rng.randint(60, 180)}[key]
        passage = passage_tpl.format(org=org, num=num, thing=thing)
        summary = summary_tpl.format(org=org, num=num, thing=thing)
        facts = [org, str(num), thing]
        items.append(Item(
            id=f"summarization-{i:02d}", category="summarization",
            prompt=f"Summarize the following text in at most 40 words, keeping the key facts.\n\n{passage}",
            reference=summary, scorer={"type": "contains_all", "keywords": facts, "max_words": 40},
            metadata={"facts": facts}))
    return items


_TOPICS = ["remote work", "solar energy", "public libraries", "electric bikes", "unit testing",
           "composting", "open source software", "learning a language"]


def _instruction(seed: int) -> list[Item]:
    rng = random.Random(f"instruction-{seed}")
    items = []
    for i in range(16):
        topic = _TOPICS[i % len(_TOPICS)]
        kind = i % 6
        if kind == 0:
            n = rng.randint(3, 5)
            prompt = f"List exactly {n} benefits of {topic} as bullet points starting with '- '. Output nothing else."
            cons = [{"type": "bullet_count", "value": n}, {"type": "only_bullets"}]
            ref = "\n".join(f"- Benefit {k + 1} of {topic}" for k in range(n))
        elif kind == 1:
            n = rng.randint(12, 25)
            prompt = f"Describe {topic} in at most {n} words, using only lowercase letters."
            cons = [{"type": "word_count_max", "value": n}, {"type": "lowercase"}]
            ref = f"{topic} is useful and practical for many people."
        elif kind == 2:
            prompt = f"Write exactly one sentence about {topic} in ALL CAPITAL LETTERS."
            cons = [{"type": "uppercase"}, {"type": "sentence_count", "value": 1}]
            ref = f"{topic.upper()} MAKES DAILY LIFE BETTER."
        elif kind == 3:
            prompt = (f'Return only a JSON object with exactly the keys "topic" and "rating" (an integer from 1 '
                      f"to 5) giving your rating of {topic}. Do not add any prose or code fences.")
            cons = [{"type": "json_only", "keys": ["topic", "rating"]}]
            ref = json.dumps({"topic": topic, "rating": rng.randint(3, 5)})
        elif kind == 4:
            prompt = f"Write exactly 3 short lines about {topic}. The final word of your response must be DONE."
            cons = [{"type": "line_count", "value": 3}, {"type": "ends_with", "value": "DONE"}]
            ref = f"{topic.capitalize()} matters.\nIt saves time.\nThat is all DONE"
        else:
            lo, hi = 10, rng.randint(25, 35)
            prompt = f"Explain {topic} in {lo} to {hi} words without using any commas."
            cons = [{"type": "word_count_between", "value": [lo, hi]}, {"type": "no_commas"}]
            ref = f"{topic.capitalize()} helps people work better and save money over time in many practical everyday situations."
        items.append(Item(id=f"instruction-{i:02d}", category="instruction", prompt=prompt, reference=ref,
                          scorer={"type": "constraints", "constraints": cons}))
    return items


def _reasoning(seed: int) -> list[Item]:
    rng = random.Random(f"reasoning-{seed}")
    names = ["Ava", "Ben", "Chen", "Dina", "Eli", "Femi", "Gita", "Hugo"]
    items = []
    for i in range(20):
        kind = i % 5
        n1 = rng.choice(names)
        if kind == 0:
            a, b, c, d = rng.randint(3, 20), rng.randint(2, 6), rng.randint(4, 12), rng.randint(1, 9)
            q = (f"{n1} has {a} apples. {n1} buys {b} bags with {c} apples in each bag, then gives {d} apples to a "
                 f"friend. How many apples does {n1} have now?")
            ans = a + b * c - d
        elif kind == 1:
            s1, t1, s2, t2 = rng.randint(40, 90), rng.randint(2, 5), rng.randint(30, 70), rng.randint(1, 4)
            q = (f"A train travels at {s1} km/h for {t1} hours, then at {s2} km/h for {t2} hours. "
                 f"How many kilometres does it travel in total?")
            ans = s1 * t1 + s2 * t2
        elif kind == 2:
            price, n, pct = rng.randint(2, 20) * 5, rng.randint(2, 6), rng.choice([10, 20, 25, 50])
            q = (f"A shirt costs ${price}. {n1} buys {n} shirts and gets {pct}% off the total. "
                 f"How many dollars does {n1} pay?")
            ans = price * n * (100 - pct) / 100
        elif kind == 3:
            b = rng.randint(4, 15)
            k, extra = rng.randint(2, 3), rng.randint(1, 7)
            q = (f"Ben is {b} years old. Ann is {k} times as old as Ben. Tom is {extra} years older than Ann. "
                 f"How old is Tom?")
            ans = k * b + extra
        else:
            m, rate, h, defect = rng.randint(2, 8), rng.randint(5, 30), rng.randint(2, 10), rng.choice([10, 20, 25])
            total = m * rate * h
            q = (f"A factory has {m} machines. Each machine makes {rate} widgets per hour. They run for {h} hours, "
                 f"and {defect}% of the widgets are defective. How many good widgets are produced?")
            ans = total * (100 - defect) / 100
        ans_s = f"{ans:g}"
        items.append(Item(
            id=f"reasoning-{i:02d}", category="reasoning",
            prompt=q + " Think step by step, then give the final answer on the last line as 'Answer: <number>'.",
            reference=ans_s, scorer={"type": "numeric", "tolerance": 1e-6}, metadata={"answer": ans_s}))
    return items


_TOOLS = [
    {"name": "get_weather", "description": "Current weather for a city",
     "parameters": {"city": "string", "unit": "celsius | fahrenheit"}},
    {"name": "search_flights", "description": "Find flights",
     "parameters": {"origin": "IATA code", "destination": "IATA code", "date": "YYYY-MM-DD"}},
    {"name": "send_email", "description": "Send an email",
     "parameters": {"to": "email address", "subject": "string"}},
    {"name": "convert_currency", "description": "Convert money between currencies",
     "parameters": {"amount": "number", "from": "ISO code", "to": "ISO code"}},
    {"name": "create_event", "description": "Create a calendar event",
     "parameters": {"title": "string", "date": "YYYY-MM-DD", "duration_minutes": "integer"}},
]


def _tool_call(seed: int) -> list[Item]:
    rng = random.Random(f"tool_call-{seed}")
    airports = ["LHR", "JFK", "CDG", "NRT", "SFO", "FRA", "SIN", "MAD"]
    people = ["dana@example.com", "ops@example.org", "lee@example.net", "finance@example.com"]
    tool_text = "\n".join(f"- {t['name']}: {t['description']}; arguments: " +
                          ", ".join(f"{k} ({v})" for k, v in t["parameters"].items()) for t in _TOOLS)
    items = []
    for i in range(16):
        kind = i % 5
        day = f"2027-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
        if kind == 0:
            city, unit = rng.choice(_CITIES), rng.choice(["celsius", "fahrenheit"])
            req = f"What's the weather like in {city} right now? Give it to me in {unit}."
            call = {"tool": "get_weather", "arguments": {"city": city, "unit": unit}}
        elif kind == 1:
            o, d = rng.sample(airports, 2)
            req = f"Find me flights from {o} to {d} on {day}."
            call = {"tool": "search_flights", "arguments": {"origin": o, "destination": d, "date": day}}
        elif kind == 2:
            to = rng.choice(people)
            subj = rng.choice(["Quarterly report", "Lunch on Friday", "Invoice reminder", "Server maintenance"])
            req = f"Email {to} with the subject '{subj}'."
            call = {"tool": "send_email", "arguments": {"to": to, "subject": subj}}
        elif kind == 3:
            amt = rng.randint(10, 5000)
            f, t = rng.sample(["USD", "EUR", "GBP", "JPY", "CHF"], 2)
            req = f"How much is {amt} {f} in {t}?"
            call = {"tool": "convert_currency", "arguments": {"amount": amt, "from": f, "to": t}}
        else:
            title = rng.choice(["Design review", "1:1 with Sam", "Budget planning", "Team retro"])
            dur = rng.choice([15, 30, 45, 60, 90])
            req = f"Put '{title}' on my calendar for {day}, {dur} minutes long."
            call = {"tool": "create_event", "arguments": {"title": title, "date": day, "duration_minutes": dur}}
        prompt = (f"You can call these tools:\n{tool_text}\n\nUser request: {req}\n\n"
                  'Respond with only a JSON object of the form {"tool": "<name>", "arguments": {...}}.')
        schema = {"type": "object", "required": ["tool", "arguments"],
                  "properties": {"tool": {"enum": [t["name"] for t in _TOOLS]}, "arguments": {"type": "object"}}}
        items.append(Item(id=f"tool_call-{i:02d}", category="tool_call", prompt=prompt, reference=json.dumps(call),
                          scorer={"type": "json", "schema": schema, "fields": call}))
    return items


GENERATORS: dict[str, tuple[Callable[[int], list[Item]], str]] = {
    "math": (_math, "Arithmetic expressions and percentages, numeric answer"),
    "extraction": (_extraction, "Structured extraction of people and invoices to JSON"),
    "classification": (_classification, "Sentiment and support-ticket intent labels"),
    "code": (_code, "Python functions checked by executing unit tests"),
    "summarization": (_summarization, "Short summaries scored by key-fact recall and length"),
    "instruction": (_instruction, "Format constraints: bullets, word counts, case, JSON-only, endings"),
    "reasoning": (_reasoning, "Multi-step word problems with a final numeric answer"),
    "tool_call": (_tool_call, "Choose a tool and format its JSON call correctly"),
}
assert set(GENERATORS) == set(CATEGORIES)


def builtin_suite(name: str, seed: int = 0) -> Suite:
    if name not in GENERATORS:
        raise KeyError(f"unknown suite {name!r}; built-in suites: {', '.join(GENERATORS)}")
    gen, desc = GENERATORS[name]
    return Suite(name=name, category=name, items=gen(seed), description=desc)


def builtin_suites(names: Iterable[str] | None = None, seed: int = 0) -> list[Suite]:
    return [builtin_suite(n, seed) for n in (list(names) if names else list(GENERATORS))]


def load_jsonl(path: str | Path, *, name: str | None = None) -> Suite:
    """Load a custom suite. Each line is an item dict; blank lines and ``#`` comments are skipped."""
    path = Path(path)
    items: list[Item] = []
    seen: set[str] = set()
    default_cat = name or path.stem
    for lineno, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        item = Item.from_dict(data, default_category=default_cat)
        if item.id in seen:
            raise ValueError(f"{path}:{lineno}: duplicate item id {item.id!r}")
        seen.add(item.id)
        items.append(item)
    cats = {i.category for i in items}
    return Suite(name=name or path.stem, category=cats.pop() if len(cats) == 1 else "mixed", items=items,
                 description=f"custom suite from {path.name}")


def save_jsonl(items: Iterable[Item], path: str | Path) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with p.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item.to_dict(), ensure_ascii=False) + "\n")
            n += 1
    return n


# --------------------------------------------------------------------------- wrong answers


def wrong_answer(item: Item) -> str:
    """A plausible but incorrect answer for *item* (used by mock providers and self-tests)."""
    if item.wrong is not None:
        return item.wrong
    kind = item.scorer.get("type")
    if kind == "numeric":
        try:
            val = float(item.metadata.get("answer", item.reference))
        except (TypeError, ValueError):
            val = 0.0
        off = max(1.0, round(abs(val) * 0.1))
        return f"Answer: {val + off:g}"
    if kind == "json":
        fields = dict(item.scorer.get("fields") or {})
        if "tool" in fields:
            args = dict(fields.get("arguments", {}))
            if args:
                args.pop(sorted(args)[0])
            return json.dumps({"tool": fields["tool"], "arguments": args})
        for k, v in fields.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                fields[k] = v + 3
                break
            if isinstance(v, str):
                fields[k] = v + " Jr" if k == "name" else "Unknown"
                break
        return json.dumps(fields)
    if kind == "normalized_exact" and item.scorer.get("choices"):
        choices = item.scorer["choices"]
        ref = str(item.reference)
        idx = choices.index(ref) if ref in choices else -1
        return choices[(idx + 1) % len(choices)]
    if kind == "contains_all":
        return "The text discusses recent developments and what they might mean for the people involved."
    if kind == "constraints":
        return ("Sure, here is a detailed answer about the topic, covering several aspects in depth, with extra "
                "commentary that was not requested, plus a few more remarks to make it long enough to exceed the "
                "strict limits that were requested in the prompt and then some more words for good measure.")
    if kind == "code_exec":
        entry = item.scorer.get("entry", "solution")
        return f"```python\ndef {entry}(*args, **kwargs):\n    return None\n```"
    return "I am not sure."
