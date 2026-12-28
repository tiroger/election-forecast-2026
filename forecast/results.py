"""How the forecast did: the result of every 2026 race, scored against the last forecast made before the polls closed.

  python -m forecast.pipeline results            score using the saved result pages (data/results/)
  python -m forecast.pipeline results --force    download the result pages again first

Results come from the race tables on Wikipedia's 2026 Senate and House election pages. The forecast scored is
data/history/<FINAL_FORECAST>/ exactly as it was stored on Election Day; nothing is re-run. The step also puts that
day's files back in site/data/, so the page shows the forecast that was scored and not one made after the election."""
from __future__ import annotations
import json, logging, re, shutil
from datetime import date
from . import config as C
from .export import mlabel
from .parse_wiki import nz

log = logging.getLogger(__name__)
PAGES = {'senate': '2026 United States Senate elections', 'house': '2026 United States House of Representatives elections'}
DIR = C.DATA / 'results'
DEM_NOT_UP = 34                         # Senate Democrats, and independents who caucus with them, whose seats were not up in 2026
EXPECTED = {'Senate': 35, 'House': 435}
BINS = [(0, 5), (5, 20), (20, 40), (40, 60), (60, 80), (80, 95), (95, 100.1)]

def fetch():
    from .fetch import wiki
    for k, title in PAGES.items():
        if not wiki(title, DIR / f'{k}.txt', force=True): raise SystemExit(f'could not download "{title}"')
    (DIR / 'FETCHED').write_text(date.today().isoformat())

# ---------------------------------------------------------------- reading the pages
def _clean(t):
    return re.sub(r'<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->', '', t.replace('&nbsp;', ' '), flags=re.S)

def _party(stripe):
    s = stripe.lower()
    return 'D' if 'democratic' in s and 'republican' not in s else 'R' if s.startswith('republican') else 'I' if s.startswith('independent') else 'O'

def candidates(row):
    """Every '{{Party stripe|...}} [{{aye}}] Name (Party) 12.3%' in a table row. If the race went to a runoff or a ranked-choice
    final round, only that round, so two rounds are never mixed."""
    row = re.split(r"'''[^'\n]*runoff[^'\n]*'''", row, flags=re.I)[-1]
    out = []
    for stripe, rest in re.findall(r'\{\{party stripe\|([^}]*)\}\}(.*?)(?=\{\{party stripe\||\n[*|]|\Z)', row, flags=re.I | re.S):
        won = bool(re.search(r'\{\{\s*aye\s*\}\}', rest, re.I))
        rest = re.sub(r'\[\[(?:[^|\]]+\|)?([^\]]+)\]\]', r'\1', rest)
        rest = re.sub(r"\{\{[^{}]*\}\}|'''|<[^>]+>", '', rest)
        pct = re.search(r'(\d+(?:\.\d+)?)\s*%', rest)
        out.append(dict(name=re.sub(r'\s*\(.*$', '', rest, flags=re.S).strip(), party=_party(stripe), pct=float(pct.group(1)) if pct else None, won=won))
    return out

def parse_senate(txt):
    t = _clean(txt); out = {}
    t = t[t.index('=== Special elections during the preceding Congress ==='):t.index('\n== Alabama ==')]
    for row in re.split(r'\n\|-[^\n]*', t):
        m = re.search(r'^!\s*\[\[2026 United States Senate (special )?election in ([^|\]]+)', row, re.M)
        if m: out['senate-' + m.group(2).lower().replace(' ', '-') + ('-special' if m.group(1) else '')] = candidates(row)
    return out

def parse_house(txt):
    t = _clean(txt); out, cur = {}, None
    t = t[re.search(r'\n== ?Alabama ?==', t).start():re.search(r'\n== ?Non-voting delegates ?==', t).start()]
    for row in re.split(r'\n\|-[^\n]*', t):
        m = re.search(r'^!\s*(?:rowspan="?\d+"?\s*\|\s*)?\{\{ushr\|([A-Z]{2})\|([^|}]+)\|X\}\}', row, re.M)
        if m: cur = f"{m.group(1)}-{'AL' if m.group(2).upper() in ('AL', 'AT-LARGE') else m.group(2)}"; out[cur] = ''
        if cur: out[cur] += row + '\n'
    return {k: candidates(v) for k, v in out.items()}

# ---------------------------------------------------------------- scoring
def _side(cands, label):
    """The candidate on one side of a forecast row, e.g. 'Mary Peltola (D)' or 'Dan Osborn (I)'. For a party's side this is the
    party's best finisher, which is not always the name the forecast listed (Louisiana had several candidates per party)."""
    if not label: return None
    party = label[-2]; name = nz(label[:-4])
    named = [c for c in cands if nz(c['name']) == name]
    pool = [c for c in cands if c['party'] == party] if party in 'DR' else named
    return max(pool or named, key=lambda c: (c['won'], c['pct'] or 0), default=None)

def _pts(s): return 0.0 if s == 'Even' else float(s[2:]) * (1 if s[0] == 'D' else -1)

def score(races, results):
    """Add the result to every forecast row. Returns the rows and a list of anything that could not be placed."""
    rows, problems = [], []
    for f in races:
        cands = results.get(f['id']) or []
        win = [c for c in cands if c['won']]
        if len(win) != 1: problems.append(f"{f['id']}: {len(win)} winners found"); continue
        w = win[0]; d, r = _side(cands, f['dem_side']), _side(cands, f['gop_side'])
        if w is d or w is r: dem_won = w is d
        elif w['party'] in 'DR': dem_won = w['party'] == 'D'
        else: problems.append(f"{f['id']}: cannot place the winner, {w['name']}"); continue
        both = d and r and d is not r and d['pct'] is not None and r['pct'] is not None
        margin = round(d['pct'] - r['pct'], 1) if both else None
        if margin is not None and (margin > 0) != dem_won: problems.append(f"{f['id']}: margin {margin} disagrees with the winner"); continue
        lo_hi = [_pts(x) for x in f['range_80'].split(' to ')] if f['range_80'] else None
        rows.append(dict(f, winner=f"{w['name']} ({w['party']})", dem_won=dem_won, actual_margin=margin,
                         result=mlabel(margin) if both else 'D (no Republican)' if dem_won else 'R (no Democrat)',
                         favorite_won='Yes' if (f['dem_win_pct'] >= 50) == dem_won else 'No',
                         miss=round(margin - f['projected_margin'], 1) if both and f['projected_margin'] is not None else None,
                         in_range=('Yes' if lo_hi[0] <= margin <= lo_hi[1] else 'No') if both and lo_hi else None,
                         favorite_pct=round(max(f['dem_win_pct'], 100 - f['dem_win_pct']), 1)))
    return rows, problems

def _avg(x): return round(sum(x) / len(x), 1) if x else None

def summarize(rows, summary, dist, fetched):
    out = []
    for ch in ('Senate', 'House'):
        x = [r for r in rows if r['chamber'] == ch]; m = [r for r in x if r['miss'] is not None]; s = next(c for c in summary if c['chamber'] == ch)
        comp = [r for r in x if 5 <= r['dem_win_pct'] <= 95]; polled = [r for r in m if r['poll_avg'] is not None]
        seats = sum(r['dem_won'] for r in x) + (DEM_NOT_UP if ch == 'Senate' else 0); total = 100 if ch == 'Senate' else 435
        out.append(dict(chamber=ch, dem_seats=seats, gop_seats=total - seats, forecast_median=s['dem_median'], forecast_p10=s['dem_p10'], forecast_p90=s['dem_p90'],
                        in_range=s['dem_p10'] <= seats <= s['dem_p90'],
                        chance_this_many_pct=round(sum(d['prob_pct'] for d in dist if d['chamber'] == ch and d['dem_seats'] >= seats), 1),
                        races=len(x), called_right=sum(r['favorite_won'] == 'Yes' for r in x), wrong_dem_wins=sum(r['favorite_won'] == 'No' and r['dem_won'] for r in x),
                        wrong_gop_wins=sum(r['favorite_won'] == 'No' and not r['dem_won'] for r in x),
                        competitive=len(comp), competitive_right=sum(r['favorite_won'] == 'Yes' for r in comp),
                        races_with_margin=len(m), avg_miss=round(sum(abs(r['miss']) for r in m) / len(m), 1), avg_lean=_avg([r['miss'] for r in m]),
                        in_range_pct=round(100 * sum(r['in_range'] == 'Yes' for r in m) / len(m)),
                        polled=len(polled), poll_lean=_avg([r['actual_margin'] - r['poll_avg'] for r in polled]),
                        forecast_as_of=s['as_of'], results_as_of=fetched))
    n = lambda k: sum(o[k] for o in out); m = [r for r in rows if r['miss'] is not None]; polled = [r for r in m if r['poll_avg'] is not None]
    out.append(dict(chamber='Both', **{k: n(k) for k in ('races', 'called_right', 'wrong_dem_wins', 'wrong_gop_wins', 'competitive', 'competitive_right', 'races_with_margin', 'polled')},
                    called_wrong=n('races') - n('called_right'), avg_miss=round(sum(abs(r['miss']) for r in m) / len(m), 1), avg_lean=_avg([r['miss'] for r in m]),
                    in_range_pct=round(100 * sum(r['in_range'] == 'Yes' for r in m) / len(m)), poll_lean=_avg([r['actual_margin'] - r['poll_avg'] for r in polled]),
                    forecast_as_of=out[0]['forecast_as_of'], results_as_of=fetched))
    return out

def chance_table(rows):
    out = []
    for lo, hi in BINS:
        x = [r for r in rows if lo <= r['dem_win_pct'] < hi]
        if x: out.append(dict(bin=f'{lo}–{min(hi, 100):.0f}%', races=len(x), forecast_pct=_avg([r['dem_win_pct'] for r in x]),
                              expected_wins=f"{sum(r['dem_win_pct'] for r in x) / 100:.1f}", actual_wins=sum(r['dem_won'] for r in x),
                              actual_pct=round(100 * sum(r['dem_won'] for r in x) / len(x), 1)))
    return out

def write():
    snap = C.HISTORY / C.FINAL_FORECAST
    load = lambda n: json.loads((snap / f'{n}.json').read_text())
    results = {**parse_senate((DIR / 'senate.txt').read_text()), **parse_house((DIR / 'house.txt').read_text())}
    rows, problems = score(load('races'), results)
    for ch, n in EXPECTED.items():
        k = sum(r['chamber'] == ch for r in rows)
        if k != n: problems.append(f'{k} {ch} races scored, expected {n}')
    if problems: raise SystemExit('Not writing results: ' + '; '.join(problems))
    for f in snap.glob('*.json'): shutil.copy(f, C.SITE_DATA / f.name)
    s = summarize(rows, load('chamber_summary'), load('seat_distribution'), (DIR / 'FETCHED').read_text().strip())
    for name, data in {'races': rows, 'results_summary': s, 'results_chances': chance_table(rows)}.items():
        (C.SITE_DATA / f'{name}.json').write_text(json.dumps(data, ensure_ascii=False))
    return s
