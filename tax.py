"""Danish tax per calendar year, from the trades in the portfolio.

Two kinds of account, taxed separately:
  depot  ordinary custody account: gains when sold (average cost) + gross dividends + the year's
         value change of funds taxed mark-to-market. 27 % up to a yearly limit, 42 % above it.
  ask    aktiesparekonto: 17 % of the year's return, sold or not. A loss is carried forward.
An estimate for information only; the bank and Skat have the final figures.
"""
from collections import defaultdict
from datetime import date

ASK_RATE = 0.17
LOW, HIGH = 0.27, 0.42
WITHHELD = 0.27                                 # tax already taken from dividends paid to the depot
LIMITS = {2025: 67500, 2026: 79400}             # share income taxed at the low rate, per person


def limit_for(year):
    """(limit, known). Later years use the latest known limit until it is added above."""
    known = max((y for y in LIMITS if y <= year), default=min(LIMITS))
    return LIMITS[known], year in LIMITS


def share_tax(income, year):
    if income <= 0:
        return 0.0
    limit = limit_for(year)[0]
    return LOW * min(income, limit) + HIGH * max(income - limit, 0)


def _year_flows(txs, opening, years):
    """Per year and security: money in and out, realised gain, and shares/cost held at year end."""
    pos = {n: [float(o.get("shares") or 0), o.get("cost_dkk")] for n, o in opening.items()}
    out = {}
    for y in years:
        flow = defaultdict(lambda: {"bought": 0.0, "sold": 0.0, "dividends": 0.0, "realised": 0.0})
        start = {n: p[0] for n, p in pos.items() if p[0] > 1e-9}
        for t in (t for t in txs if t["date"].year == y):
            f = flow[t["name"]]
            if t["type"] == "Udbytte":
                f["dividends"] += t["amount"]
                continue
            p = pos.setdefault(t["name"], [0.0, 0.0])
            if t["qty"] > 0:
                p[0] += t["qty"]
                p[1] = None if p[1] is None else p[1] - t["amount"]
                f["bought"] -= t["amount"]
            elif t["qty"] < 0:
                qty = -t["qty"]
                f["sold"] += t["amount"]
                if p[1] is not None and p[0] > 0:
                    cost = p[1] * qty / p[0]
                    f["realised"] += t["amount"] - cost
                    p[1] -= cost
                p[0] -= qty
                if p[0] < 1e-9:
                    p[0], p[1] = 0.0, 0.0
        out[y] = {"flow": flow, "start": start,
                  "end": {n: tuple(p) for n, p in pos.items() if p[0] > 1e-9}}
    return out


def _values(held, day, price):
    """Value in DKK per security on a day, plus the names without a price."""
    vals, missing = {}, []
    for n, shares in held.items():
        px = price(n, day)
        if px is None:
            missing.append(n)
        else:
            vals[n] = shares * px
    return vals, missing


def overview(txs, opening, mtm, price, today):
    """price(name, day) -> DKK per share at that day's close; the live price when day is today."""
    if not txs:
        return None
    years = range(min(t["date"] for t in txs).year, today.year + 1)
    res = {"year": today.year, "since": min(t["date"] for t in txs).isoformat()}
    for account in ("depot", "ask"):
        mine = [t for t in txs if t.get("account", "depot") == account]
        opened = opening if account == "depot" else {}
        if not mine and not opened:
            continue
        flows = _year_flows(mine, opened, years)
        rows, carry, unsure = [], 0.0, set()
        for y in years:
            fl = flows[y]
            if not (fl["flow"] or fl["start"] or fl["end"]):
                continue
            day = min(date(y, 12, 31), today)
            v0, miss0 = _values(fl["start"], date(y - 1, 12, 31), price)
            v1, miss1 = _values({n: p[0] for n, p in fl["end"].items()}, day, price)
            row = (_ask_year if account == "ask" else _depot_year)(y, fl, v0, v1, mtm, carry)
            relevant = miss0 + miss1 if account == "ask" else [n for n in miss0 if n in mtm] + miss1
            row.update(year=y, final=y < today.year, missing=sorted(set(relevant) | unsure))
            # A year without a price also makes the loss carried into later years unknown.
            unsure |= {n for n in relevant if account == "ask" or n in mtm}
            carry = row["carry_out"]
            rows.append(row)
        res[account] = rows
    return res


def _ask_year(y, fl, v0, v1, mtm, carry):
    names = set(fl["flow"]) | set(v0) | set(v1)
    by = {}
    for n in names:
        f = fl["flow"].get(n) or {"bought": 0, "sold": 0, "dividends": 0}
        by[n] = v1.get(n, 0) - v0.get(n, 0) - f["bought"] + f["sold"] + f["dividends"]
    ret = sum(by.values())
    base = ret + carry                          # carry is a loss from earlier years (<= 0)
    tot = lambda k: sum(f[k] for f in fl["flow"].values())
    return {"start": sum(v0.values()), "end": sum(v1.values()), "bought": tot("bought"),
            "sold": tot("sold"), "dividends": tot("dividends"), "return": ret, "carry_in": carry,
            "taxable": max(base, 0.0), "tax": ASK_RATE * max(base, 0.0), "carry_out": min(base, 0.0),
            "by": by}


def _depot_year(y, fl, v0, v1, mtm, carry):
    gains = losses = div = funds = unreal = 0.0
    by = defaultdict(float)
    for n in set(fl["flow"]) | set(v0) | set(v1):
        f = fl["flow"].get(n) or {"bought": 0, "sold": 0, "dividends": 0, "realised": 0}
        gross = f["dividends"] / (1 - WITHHELD)
        div += gross
        by[n] += gross
        if n in mtm:
            g = v1.get(n, 0) - v0.get(n, 0) - f["bought"] + f["sold"]
            funds += g
            by[n] += g
            continue
        gains += max(f["realised"], 0)
        losses += min(f["realised"], 0)
        by[n] += f["realised"]
        if n in v1 and fl["end"][n][1] is not None:
            unreal += v1[n] - fl["end"][n][1]
    income = gains + losses + div + funds + carry
    tax = share_tax(income, y)
    limit, known = limit_for(y)
    return {"gains": gains, "losses": losses, "dividends": div, "funds": funds, "carry_in": carry,
            "taxable": income, "tax": tax, "withheld": div * WITHHELD, "to_pay": tax - div * WITHHELD,
            "carry_out": min(income, 0.0), "unrealised": unreal,
            "tax_if_sold": share_tax(income + unreal, y) - tax,
            "limit": limit, "limit_known": known, "by": {n: v for n, v in by.items() if abs(v) > 0.005}}
