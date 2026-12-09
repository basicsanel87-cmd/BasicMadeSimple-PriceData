"""How well a country is supplied with prices, counted from its feed file.

The app shows this level in the country selection, so the feed states it anew
every day (manifest.json, "coverage" per country):

  compare   current shop prices of several chains: a supermarket comparison works
  offers    current weekly offers of several chains
  partial   some current shop prices
  averages  official average prices only (no shop comparison)
  thin      hardly anything
  none      no prices

"Current" means a shop price at most 30 days old or a retailer offer that is
valid today. Estimates and averages never count as current. Same rules as
tools/prices/country_review.py of the app.
"""
import datetime

BASKET = ['g_apple', 'g_banana', 'g_potato', 'g_onion', 'g_carrot', 'g_tomato',
          'g_milk', 'g_butter', 'g_flour', 'g_sugar', 'g_pasta', 'g_rice',
          'g_oliveoil', 'g_coffee', 'g_yogurt', 'g_cheese', 'g_bread',
          'g_chicken', 'g_water', 'g_orange']
ALIASES = {
    'g_bread': {'g_whitebread', 'g_mixedbread', 'g_ryebread', 'g_toast'},
    'g_chicken': {'g_wholechicken', 'g_chickenleg'},
    'g_milk': {'g_lowfatmilk'},
    'g_cheese': {'g_whitecheese', 'g_gouda', 'g_emmental'},
    'g_flour': {'g_wholewheatflour'},
}
MAX_AGE = 30
MIN_CHAIN_ITEMS = 8
# The app itself fetches the running weekly offers of many chains for these
# countries (PrijsProfeet); they are not part of the feed files.
LIVE_OFFERS = {'BE', 'NL'}


def _in_basket(pids):
    return sum(1 for b in BASKET if b in pids or (ALIASES.get(b, set()) & pids))


def level(doc, today, country=None):
    """doc: feed document of one country; today: ISO date."""
    day = datetime.date.fromisoformat(today)
    priced, fresh, offer_items = set(), set(), set()
    per_chain, offer_chains = {}, set()
    offers = averages = 0
    for r in doc.get('prices', []):
        kind = r[5] if len(r) > 5 else 0
        priced.add(r[0])
        if kind in (5, 6):
            averages += 1
        elif kind == 4:
            if len(r) <= 6 or not r[6] or str(r[6]) >= today:
                offers += 1
                offer_chains.add(r[1])
                offer_items.add(r[0])
                per_chain.setdefault(r[1], set()).add(r[0])
        elif kind in (0, 1, 3):
            try:
                age = (day - datetime.date.fromisoformat(r[4])).days
            except (TypeError, ValueError):
                continue
            if age <= MAX_AGE:
                fresh.add(r[0])
                per_chain.setdefault(r[1], set()).add(r[0])
    any_basket = _in_basket(priced)
    shop_basket = _in_basket(fresh | offer_items)
    cmp_chains = sum(1 for p in per_chain.values() if _in_basket(p) >= MIN_CHAIN_ITEMS)
    if cmp_chains >= 2 and shop_basket >= 12:
        return 'compare'
    if (len(offer_chains) >= 3 and offers >= 300) or country in LIVE_OFFERS:
        return 'offers'
    if shop_basket >= 5:
        return 'partial'
    if averages and any_basket >= 8:
        return 'averages'
    if shop_basket or averages or any_basket:
        return 'thin'
    return 'none'
