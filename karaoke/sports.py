"""Radio sports desk. Read scores and start times, never speak a feed's prose."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import georgia as g
from .radio import fa_number

log = logging.getLogger(__name__)
TEAMS = json.loads(Path(__file__).with_name("sports_teams.json").read_text("utf-8"))
GAMES = {"بسکتبال", "والیبال", "بِیسبال", "تنیس", "فوتبال", "فوتبال آمریکایی"}
# The season name uses the year in which the league starts playing.
LEAGUES = {
    "nba": ("بسکتبال", "بسکتبالِ اِن بی اِی", "Atlanta Hawks"),
    "nfl": ("فوتبال آمریکایی", "فوتبال آمریکایی", "Atlanta Falcons"),
    "mls": ("فوتبال", "لیگِ فوتبال آمریکا", "Atlanta United"),
    "champions-league": ("فوتبال", "لیگِ قهرمانان اروپا", ""),
    "epl": ("فوتبال", "لیگِ برتر انگلیس", ""),
}
BULLDOGS = {
    "football": ("فوتبال آمریکایی", "تیم فوتبال آمریکایی دانشگاه جورجیا"),
    "mens-basketball": ("بسکتبال", "تیم بسکتبالِ مردان دانشگاه جورجیا"),
    "womens-basketball": ("بسکتبال", "تیم بسکتبالِ زنان دانشگاه جورجیا"),
}
# Arena nicknames overlap other sports (San Antonio Spurs vs Tottenham).
NBA_CLUBS = {k.rsplit(" ", 1)[1]: v for k, v in TEAMS.items() if k in {
    "Boston Celtics", "Brooklyn Nets", "Charlotte Hornets", "Chicago Bulls",
    "Cleveland Cavaliers", "Dallas Mavericks", "Denver Nuggets", "Detroit Pistons",
    "Golden State Warriors", "Houston Rockets", "Indiana Pacers", "LA Clippers",
    "Los Angeles Lakers", "Memphis Grizzlies", "Miami Heat", "Milwaukee Bucks",
    "Minnesota Timberwolves", "New Orleans Pelicans", "New York Knicks",
    "Oklahoma City Thunder", "Orlando Magic", "Philadelphia 76ers", "Phoenix Suns",
    "Portland Trail Blazers", "Sacramento Kings", "San Antonio Spurs", "Toronto Raptors",
    "Utah Jazz", "Washington Wizards",
}}
NBA_CLUBS.update({"Cavs": TEAMS["Cavs"], "Mavs": TEAMS["Mavs"],
                  "Trail Blazers": TEAMS["Portland Trail Blazers"]})
BRAVES = "Atlanta Braves"
# League identifiers, not team nicknames guessed from a venue title.
BRAVES_ID = 144
SCORE = "با نتیجهٔ "


def sources(at: datetime) -> dict[str, str]:
    # NBA, NFL, EPL and the Champions League cross New Year.
    season = at.year if at.month >= 7 else at.year - 1
    feeds = {
        f"UGA {sport}": f"https://georgiadogs.com/sports/{sport}/schedule"
        for sport in BULLDOGS
    }
    feeds["MLB"] = ("https://statsapi.mlb.com/api/v1/schedule?"
                    f"sportId=1&teamId={BRAVES_ID}&season={at.year}")
    for league in LEAGUES:
        year = at.year if league == "mls" else season
        feeds[league.upper()] = f"https://fixturedownload.com/feed/json/{league}-{year}"
    return feeds


def number(score: int) -> str:
    if score < 200:
        return fa_number(score)
    hundreds, rest = divmod(score, 100)
    head = ("", "صد", "دویست", "سیصد", "چهارصد", "پانصد", "ششصد", "هفتصد", "هشتصد",
            "نهصد")[hundreds]
    return head + (" و " + fa_number(rest) if rest else "")


def score_pair(a: Any, b: Any) -> tuple[int, int] | None:
    if not all(re.fullmatch(r"[0-9]{1,3}", str(x)) for x in (a, b)):
        return None
    return int(a), int(b)


def game(source: str, url: str, sport: str, league: str, team: str, opponent: str,
         start: datetime, edition: datetime, *, local: bool,
         score: tuple[int, int] | None = None) -> g.Story:
    prefix = f"در {league}، " if league else ""
    if score is None:
        when = "امروز" if start.date() == edition.date() else "فردا"
        clock = g.time_of(start).split("، ")[-1].replace("سهٔ ", "سه ").replace("چهارِ ", "چهار ")
        slot = f"{when} {clock}"
        short = f"{slot}، {team} با {opponent} بازی می‌کند."
        if source == "NBA":
            text = f"تیم بسکتبال {team} {slot} با {opponent} بازی دارد."
        elif not league:
            text = short
            short = f"{team} {slot} با {opponent} بازی دارد."
        else:
            text = prefix + short
    else:
        a, b = score
        if b > a:
            team, opponent, a, b = opponent, team, b, a
        points = f"{SCORE}{number(a)} بر {number(b)}"
        if a == b:
            short = f"بازیِ {team} و {opponent} {points} مساوی شد."
        else:
            short = f"{team} {points}، {opponent} را شکست داد."
        when = "امروز" if start.date() == edition.date() else "دیروز"
        if when == "دیروز" and g.time_of(start).endswith(" شب"):
            when = "دیشب"
        text = f"{prefix}{when} {short}"
        short = f"{when} {short}"
    # Keep game identity stable as 'tomorrow' becomes 'today'. A final is new news.
    key = f"{source} {int(start.timestamp())} {team} {opponent} {score}"
    return g.Story(key, source, url, text, activity=sport, event_at=int(start.timestamp()),
                   shorter=(short,) if short != text else (), local_team=local)


def fixtures(source: str, url: str, data: str, now: datetime, at: datetime,
             end: datetime, last: date) -> Iterator[g.Story]:
    sport, league, club = LEAGUES[source.lower()]
    rows = json.loads(data)
    if not isinstance(rows, list):
        raise ValueError("Missing fixture list")
    for row in rows:
        stamp = row["DateUtc"]
        if not stamp or not stamp.endswith("Z") or row.get("Cancelled") or row.get("Postponed"):
            continue
        start = datetime.fromisoformat(stamp).astimezone(g.ATL)
        home, away = row["HomeTeam"], row["AwayTeam"]
        if (home not in TEAMS or away not in TEAMS or home == away
                or row.get("Status") not in (None, "Scheduled", "Final")):
            continue
        local = bool(club and club in (home, away))
        if club == "Atlanta United" and not local:
            continue
        a, b = row.get("HomeTeamScore"), row.get("AwayTeamScore")
        scores = score_pair(a, b)
        winner = row.get("Winner")
        if scores is not None:
            if row.get("Status") == "Scheduled":
                continue
            if not at.date() - timedelta(days=1) <= start.date() <= at.date() or start >= now:
                continue
            x, y = scores
            if winner != (home if x > y else away if y > x else "Draw"):
                continue
            if x == y and source == "NBA":
                continue
        elif (a is not None or b is not None or winner or start <= end or start.date() > last
              or not row.get("Location") or row.get("Status", "Scheduled") != "Scheduled"):
            continue
        # Unassigned NFL week 18 fixtures can be dated midnight UTC before flex scheduling.
        if scores is None and source == "NFL" and stamp.endswith("00:00:00Z"):
            continue
        if club == away:
            home, away = away, home
            if scores:
                scores = scores[::-1]
        yield game(source, url, sport, league, TEAMS[home], TEAMS[away], start, at,
                   local=local, score=scores)


def braves(url: str, raw: str, now: datetime, at: datetime, end: datetime,
           last: date) -> Iterator[g.Story]:
    for day in json.loads(raw)["dates"]:
        for row in day["games"]:
            start = datetime.fromisoformat(row["gameDate"]).astimezone(g.ATL)
            state = row["status"]
            side, other = row["teams"]["home"], row["teams"]["away"]
            if side["team"]["id"] != BRAVES_ID:
                side, other = other, side
            opponent = other["team"]["name"]
            if side["team"]["id"] != BRAVES_ID or opponent not in TEAMS:
                continue
            scores = None
            if state["abstractGameState"] == "Final" and state["detailedState"] in (
                "Final", "Game Over", "Completed Early"
            ):
                if not at.date() - timedelta(days=1) <= start.date() <= at.date() or start >= now:
                    continue
                scores = score_pair(side.get("score"), other.get("score"))
                if not scores or scores[0] == scores[1]:
                    continue
            elif (state["abstractGameState"] != "Preview" or state["detailedState"] != "Scheduled"
                  or state.get("startTimeTBD") or start <= end or start.date() > last):
                continue
            yield game("MLB", url, "بِیسبال", "بِیسبال", TEAMS[BRAVES], TEAMS[opponent],
                       start, at, local=True, score=scores)


def bulldogs(source: str, url: str, raw: str, now: datetime, at: datetime,
             end: datetime, last: date) -> Iterator[g.Story]:
    """Georgia Athletics' Nuxt payload is a table. Fields refer to other rows by index."""
    tag = re.search(r'<script [^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
    if not tag:
        raise ValueError("Missing Georgia Athletics schedule")
    rows = json.loads(tag[1])

    def read(item, field):
        index = item.get(field) if isinstance(item, dict) else None
        return rows[index] if type(index) is int and 0 <= index < len(rows) else None

    sport, team = BULLDOGS[source.removeprefix("UGA ")]
    found = False
    required = {"opponent", "date", "game_state_display"}
    for row in rows:
        if not isinstance(row, dict) or not required <= row.keys():
            continue
        found = True
        state = read(row, "game_state_display")
        if read(row, "tbd") or read(row, "noplay_text") or state not in (
            "SCHEDULED", "PREGAME", "GAMECOMPLETE"
        ):
            continue
        stamp = datetime.fromisoformat(read(row, "date"))
        start = stamp.astimezone(g.ATL) if stamp.tzinfo else stamp.replace(tzinfo=g.ATL)
        name = read(read(row, "opponent"), "title") or ""
        name = re.sub(r"^(?:.* Bowl - )?(?:#\d+ )?", "", name.strip())
        if name not in TEAMS:
            continue
        scores = None
        if state == "GAMECOMPLETE":
            if not at.date() - timedelta(days=1) <= start.date() <= at.date() or start >= now:
                continue
            result = read(row, "result")
            scores = score_pair(read(result, "team_score"), read(result, "opponent_score"))
            if not scores or scores[0] == scores[1]:
                continue
            if read(result, "status") != ("W" if scores[0] > scores[1] else "L"):
                continue
        elif (start <= end or start.date() > last
              or not re.search(r"\d", read(row, "time") or "")):
            continue
        yield game(source, url, sport, "", team, TEAMS[name], start, at,
                   local=True, score=scores)
    if not found:
        raise ValueError("No structured games in Georgia Athletics schedule")


def collect(read: Callable, s: Any, now: datetime, at: datetime, end: datetime,
            skipped: list[str]) -> list[g.Story]:
    last = at.date() + timedelta(days=int(s["radio_news_tomorrow"]))
    feeds = sources(at)
    if not s["radio_news_national"]:
        for key in ("EPL", "CHAMPIONS-LEAGUE"):
            del feeds[key]

    def one(source):
        url = feeds[source]
        raw = read(url)
        if source == "MLB":
            return list(braves(url, raw, now, at, end, last))
        parser = bulldogs if source.startswith("UGA ") else fixtures
        return list(parser(source, url, raw, now, at, end, last))

    result = []
    with ThreadPoolExecutor(max_workers=s["radio_news_sports_workers"]) as pool:
        tasks = {name: pool.submit(one, name) for name in feeds}
        for name, task in tasks.items():
            try:
                result.extend(x for x in task.result() if x.local_team or s["radio_news_national"])
            except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                log.error("Sports source unavailable", extra={
                    "source": name, "cause": type(exc).__name__, "fallback": True})
                skipped.append(name)
    return result
