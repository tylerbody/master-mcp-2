import os
import sys
import time
import httpx
from mcp.server.fastmcp import FastMCP
from fastapi import FastAPI

# Initialize FastMCP
mcp = FastMCP("Master Sports Aggregator")

ODDS_API_KEY = os.environ.get("ODDS_API_KEY")
API_SPORTS_KEY = os.environ.get("API_SPORTS_KEY")

# 10-Minute Caching engine to keep your free tiers alive
ODDS_CACHE = {}
CACHE_DURATION_SECS = 600

def get_cached_odds(sport_key: str) -> str:
    now = time.time()
    if sport_key in ODDS_CACHE:
        entry = ODDS_CACHE[sport_key]
        if now - entry["timestamp"] < CACHE_DURATION_SECS:
            return entry["data"]
    return None

def set_odds_cache(sport_key: str, data: str):
    ODDS_CACHE[sport_key] = {"timestamp": time.time(), "data": data}

# =====================================================================
# 1. LIVE ODDS TOOL (TEAM LEVEL FOR NFL, NHL, AND TENNIS H2H MATCHES)
# =====================================================================
@mcp.tool()
async def get_live_odds(sport: str) -> str:
    """
    Fetches real-time head-to-head (h2h) moneyline team odds.
    Args:
        sport: Use 'americanfootball_nfl', 'icehockey_nhl', 'tennis_atp', or 'tennis_wta'
    """
    if not ODDS_API_KEY:
        return "Error: ODDS_API_KEY is not configured on the server."

    sport_clean = sport.lower().strip()
    cached = get_cached_odds(sport_clean)
    if cached:
        return f"[CACHED DATA]\n{cached}"

    url = f"https://api.the-odds-api.com/v4/sports/{sport_clean}/odds/"
    params = {"apiKey": ODDS_API_KEY, "regions": "us", "markets": "h2h", "oddsFormat": "decimal"}

    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(url, params=params, timeout=10.0)
            if response.status_code != 200:
                return f"Odds API Error: {response.status_code}"
            
            data = response.json()
            if not data:
                return f"No live or upcoming lines found for {sport_clean}."

            lines = [f"=== Live {sport_clean.upper()} Lines ==="]
            for match in data[:10]:
                home = match.get("home_team")
                away = match.get("away_team")
                lines.append(f"\nMatch: {home} vs {away}")
                
                for book in match.get("bookmakers", [])[:2]:
                    market = next((m for m in book.get("markets", []) if m.get("key") == "h2h"), None)
                    if market:
                        odds = ", ".join([f"{o.get('name')}: {o.get('price')}" for o in market.get("outcomes", [])])
                        lines.append(f"  * {book.get('title')} -> {odds}")

            summary = "\n".join(lines)
            set_odds_cache(sport_clean, summary)
            return summary
        except Exception as e:
            return f"Failed fetching odds data: {str(e)}"

# =====================================================================
# 2. TENNIS HISTORICAL PLAYER HIT RATES (API-SPORTS)
# =====================================================================
@mcp.tool()
async def get_tennis_player_hit_rate(player_name: str, surface: str = None) -> str:
    """
    Calculates historical win percentage for a tennis player using API-Sports.
    Args:
        player_name: Name of player (e.g., 'Carlos Alcaraz')
        surface: Optional court filter ('Hard', 'Clay', 'Grass')
    """
    if not API_SPORTS_KEY:
        return "Error: API_SPORTS_KEY is missing."

    headers = {"x-rapidapi-key": API_SPORTS_KEY, "x-rapidapi-host": "v3.tennis.api-sports.io"}
    
    async with httpx.AsyncClient() as client:
        try:
            search = await client.get("https://v3.tennis.api-sports.io/players", params={"search": player_name}, headers=headers)
            res_data = search.json().get("response", [])
            if not res_data:
                return f"Tennis player '{player_name}' not found."
            
            p_id = res_data[0].get("id")
            name = f"{res_data[0].get('firstname')} {res_data[0].get('lastname')}"

            matches_res = await client.get("https://v3.tennis.api-sports.io/matches", params={"player": p_id, "season": "2025"}, headers=headers)
            matches = matches_res.json().get("response", [])
            
            wins, total = 0, 0
            for m in matches:
                if m.get("status", {}).get("short") != "FT":
                    continue
                if surface and surface.lower() not in m.get("tournament", {}).get("surface", "").lower():
                    continue
                
                is_home = (m.get("players", {}).get("home", {}).get("id") == p_id)
                winner = m.get("results", {}).get("winner")
                
                if (is_home and winner == "home") or (not is_home and winner == "away"):
                    wins += 1
                total += 1

            if total == 0:
                return f"No completed matches found matching filters for {name}."
            
            return f"Tennis Player: {name}\nSurface: {surface or 'All'}\nRecord: {wins}-{total-wins}\nHit Rate: {(wins/total)*100:.2f}%"
        except Exception as e:
            return f"Error computing tennis metrics: {str(e)}"

# =====================================================================
# 3. TEAM & PLAYER STATS ENGINE (NFL & NHL FREE ESPN PUBLIC API)
# =====================================================================
@mcp.tool()
async def get_team_or_player_stats(sport: str, query_name: str, mode: str = "player") -> str:
    """
    Retrieves player season logs or team summary snapshots using free public ESPN endpoints.
    Args:
        sport: 'nfl' or 'nhl'
        query_name: Name of the team or player (e.g., 'Patrick Mahomes', 'Connor McDavid', 'Chiefs', 'Oilers')
        mode: 'player' or 'team'
    """
    sport_map = {"nfl": ("football", "nfl"), "nhl": ("hockey", "nhl")}
    if sport.lower() not in sport_map:
        return "Invalid sport. Choose 'nfl' or 'nhl'."
    
    espn_sport, espn_league = sport_map[sport.lower()]

    async with httpx.AsyncClient() as client:
        try:
            if mode == "team":
                # Get total scoreboard overview context or team endpoints
                url = f"https://site.api.espn.com/apis/site/v2/sports/{espn_sport}/{espn_league}/teams"
                res = await client.get(url)
                teams_list = res.json().get("sports", [{}])[0].get("leagues", [{}])[0].get("teams", [])
                
                matched = None
                for t in teams_list:
                    team_obj = t.get("team", {})
                    if query_name.lower() in team_obj.get("displayName", "").lower():
                        matched = team_obj
                        break
                
                if not matched:
                    return f"Could not find {sport.upper()} team named '{query_name}'"
                
                return f"=== Team Snapshot: {matched.get('displayName')} ===\nAbbreviation: {matched.get('abbreviation')}\nID: {matched.get('id')}\nLink: {matched.get('links', [{}])[0].get('href')}"

            else:
                # Player Hit Rate / Statistics Log parsing
                search_url = f"https://site.web.api.espn.com/apis/search/v2?query={query_name}&sport={espn_sport}&league={espn_league}"
                search_res = await client.get(search_url)
                results = search_res.json().get("results", [])
                
                if not results or results[0].get("type") != "athlete":
                    return f"No active {sport.upper()} athlete found matching '{query_name}'."
                
                athlete_id = results[0].get("id")
                official_name = results[0].get("displayName")

                gamelog_url = f"https://site.api.espn.com/apis/common/v3/sports/{espn_sport}/{espn_league}/athletes/{athlete_id}/gamelog"
                gamelog_res = await client.get(gamelog_url)
                events = gamelog_res.json().get("events", {})
                regular_logs = events.get("2", {}).get("gamelogs", []) # 2 is standard for regular season split logs

                if not regular_logs:
                    return f"No game logs available for {official_name} right now."

                output = [f"=== Recent Stats Game Log for {official_name} ==="]
                for log in regular_logs[:6]: # Return the latest 6 games concisely
                    game_lbl = log.get("game", {}).get("displayName", "Game")
                    labels = log.get("labels", [])
                    stats = log.get("stats", [])
                    stat_line = ", ".join([f"{labels[i]}: {stats[i]}" for i in range(min(len(labels), len(stats)))])
                    output.append(f"* {game_lbl} -> {stat_line}")

                return "\n".join(output)

        except Exception as e:
            return f"An exception occurred pulling stats details: {str(e)}"

# Mount on ASGI standard configuration for Render deployment pipelines
app = FastAPI()
app.mount("/", mcp.sse_app())

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("server:app", host="0.0.0.0", port=port)