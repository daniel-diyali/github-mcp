"""
github-mcp — my tiny GitHub server for Claude.

What I'm building here:
This is a small program I wrote that lets Claude ask GitHub questions
on my behalf. It uses MCP (Model Context Protocol) — basically a
standard way for AI assistants to talk to outside tools.

How the whole thing fits together (so I don't forget):
  1. Claude Desktop launches this script in the background.
  2. When I ask Claude something like "what's daniel-diyali's profile?",
     Claude figures out one of the tools below can answer it.
  3. Claude calls the tool, my code hits the GitHub API, and I send
     back a nice text summary.
  4. Claude reads my reply and shows it in the chat.

I never have to start this thing manually — Claude Desktop runs it
for me as long as I've added it to claude_desktop_config.json.
"""

from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

# Pulling this out as a constant so I'm not retyping the URL in every tool.
# If GitHub ever changes their API host, I only fix it here.
GITHUB_API = "https://api.github.com"

# This is the actual MCP server object. The string "github-stats" is the
# name Claude will show me in the tools list.
mcp = FastMCP("github-stats")


# ---------------------------------------------------------------------------
# Helper functions — I refactored these out so my tools stay short.
# ---------------------------------------------------------------------------

def _headers() -> dict[str, str]:
    """Headers I send with every GitHub request.

    Why each one:
      Accept     — tells GitHub I want the v3 JSON format. If I leave
                   this off I sometimes get HTML back, which is a pain.
      User-Agent — GitHub's API actually rejects requests with no
                   User-Agent. Found that out the hard way.

    No Authorization header here — I'm running unauthenticated, which
    caps me at 60 requests per hour. That's plenty for my use case.
    """
    return {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "github-mcp/0.1",
    }


async def _get(path: str, params: dict[str, Any] | None = None) -> tuple[int, Any]:
    """One async GET request, returned as (status_code, body).

    I made this helper because I noticed I was about to copy/paste the
    exact same httpx block in every tool — DRY principle. Now each tool
    is just one call to `_get` plus a bit of formatting.

    `path` is the part after the API host, e.g. "/users/daniel-diyali".
    """
    # `async with` makes sure the HTTP client is closed cleanly even if
    # something raises. The 15-second timeout is so my tool doesn't hang
    # forever if GitHub is slow.
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(
            f"{GITHUB_API}{path}",
            headers=_headers(),
            params=params,
        )
        # GitHub almost always returns JSON, but on weird errors it
        # sometimes returns plain text. I try .json() first and fall
        # back to .text so my code doesn't crash on those edge cases.
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, response.text


# ---------------------------------------------------------------------------
# Tools — each @mcp.tool() function below shows up as a tool inside Claude.
# The decorator does the registration for me; I just write the function.
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_github_user(username: str) -> str:
    """Look up a GitHub user's public profile.

    Example: get_github_user("daniel-diyali") returns my profile info.

    Args:
        username: The GitHub login from the URL bar
                  (e.g. "daniel-diyali" from github.com/daniel-diyali).

    Returns:
        A friendly text summary, or an error message if something fails.
    """
    status, data = await _get(f"/users/{username}")

    # I'm checking 404 separately because that error is on me (typo'd a
    # username), versus a 500 which means GitHub itself is having a bad
    # day. Different problems, different messages.
    if status == 404:
        return f"Hmm, I couldn't find a user called '{username}' on GitHub."
    if status != 200:
        return f"Something went wrong fetching '{username}'. GitHub said: {status}"

    # Reminder to self: `data.get('name') or data.get('login', 'N/A')`
    # means "use full name if it exists, otherwise the login, otherwise
    # N/A". GitHub stores `name` as null if the user never filled it in,
    # and `or` treats null as falsy so it falls through cleanly.
    return (
        f"User: {data.get('name') or data.get('login', 'N/A')}\n"
        f"Bio: {data.get('bio', 'N/A')}\n"
        f"Public Repositories: {data.get('public_repos', 'N/A')}\n"
        f"Followers: {data.get('followers', 'N/A')}\n"
        f"Following: {data.get('following', 'N/A')}\n"
        f"Location: {data.get('location', 'N/A')}\n"
        f"Profile URL: {data.get('html_url', 'N/A')}"
    )


@mcp.tool()
async def get_github_repos(username: str, limit: int = 5) -> str:
    """List a user's most recently updated public repositories.

    Example: get_github_repos("daniel-diyali", 3) gives me my 3 most
    recently touched repos.

    Args:
        username: The GitHub login to look up.
        limit:    How many repos to show. Default 5, capped at 10
                  so I don't dump 100 repos into a Claude reply.

    Returns:
        A formatted block of repo info, or an error message.
    """
    # Clamping `limit` so Claude can't accidentally send me a giant
    # number (or a negative one) and break things. max() handles too-low,
    # min() handles too-high — combined, it forces 1 ≤ limit ≤ 10.
    limit = max(1, min(limit, 10))

    # `sort=updated` makes GitHub return the most recently pushed-to
    # repos first. `per_page` controls how many it sends back.
    status, repos = await _get(
        f"/users/{username}/repos",
        params={"sort": "updated", "per_page": limit},
    )

    if status == 404:
        return f"Hmm, I couldn't find a user called '{username}' on GitHub."
    if status != 200:
        return f"Couldn't fetch repos for '{username}'. GitHub said: {status}"
    if not repos:
        # Empty list = the user exists but has no public repos.
        return f"'{username}' doesn't have any public repositories yet."

    # Building each repo as its own text block, then joining with blank
    # lines so the output is easy to read in Claude's chat window.
    blocks = []
    for repo in repos:
        blocks.append(
            f"Repo Name: {repo.get('name', 'N/A')}\n"
            f"Description: {repo.get('description', 'N/A')}\n"
            f"Language: {repo.get('language', 'N/A')}\n"
            f"Stars: {repo.get('stargazers_count', 'N/A')}\n"
            f"Forks: {repo.get('forks_count', 'N/A')}\n"
            f"Repo URL: {repo.get('html_url', 'N/A')}"
        )
    return "\n\n".join(blocks)


@mcp.tool()
async def get_repo_details(owner: str, repo: str) -> str:
    """Get detailed info about one specific repository.

    Example: get_repo_details("daniel-diyali", "github-mcp") gets the
    details on this very project.

    Args:
        owner: The user or org that owns the repo.
        repo:  The repo name itself.

    Returns:
        A summary of stars, license, language, etc.
    """
    status, data = await _get(f"/repos/{owner}/{repo}")

    if status == 404:
        return f"Couldn't find the repo '{owner}/{repo}'. Did I spell it right?"
    if status != 200:
        return f"Couldn't fetch '{owner}/{repo}'. GitHub said: {status}"

    # `license` is a nested object that can be null when a repo has no
    # license set. If I just did data.get("license").get(...) it would
    # crash on None. The `or {}` swaps the None for an empty dict so
    # the second .get() returns "N/A" instead of crashing.
    license_info = (data.get("license") or {}).get("spdx_id", "N/A")

    return (
        f"Repository: {data.get('full_name', 'N/A')}\n"
        f"Description: {data.get('description', 'N/A')}\n"
        f"Language: {data.get('language', 'N/A')}\n"
        f"Stars: {data.get('stargazers_count', 'N/A')}\n"
        f"Forks: {data.get('forks_count', 'N/A')}\n"
        f"Open Issues: {data.get('open_issues_count', 'N/A')}\n"
        f"Default Branch: {data.get('default_branch', 'N/A')}\n"
        f"License: {license_info}\n"
        f"Created: {data.get('created_at', 'N/A')}\n"
        f"Last Push: {data.get('pushed_at', 'N/A')}\n"
        f"URL: {data.get('html_url', 'N/A')}"
    )


@mcp.tool()
async def search_repos(query: str, limit: int = 5) -> str:
    """Search GitHub for repos matching a keyword, sorted by most stars.

    Example: search_repos("language:python topic:mcp") finds the
    most-starred Python projects tagged with the "mcp" topic.

    GitHub supports "qualifiers" like `language:python` or `stars:>1000`
    inside the query string. Full list of qualifiers I can use:
    https://docs.github.com/en/search-github

    Args:
        query: What I want to search for.
        limit: Max results to return (capped at 10).

    Returns:
        A list of matching repos with their star counts and URLs.
    """
    limit = max(1, min(limit, 10))

    # Hitting the search endpoint with sort=stars and order=desc so I
    # get the most popular matches first. That's almost always what I
    # actually want when searching.
    status, data = await _get(
        "/search/repositories",
        params={"q": query, "sort": "stars", "order": "desc", "per_page": limit},
    )

    if status != 200:
        return f"Search failed. GitHub said: {status}"

    # The search endpoint wraps the results in an `items` array (unlike
    # the `/users/:user/repos` endpoint which returns a list directly).
    # That's a GitHub quirk I had to learn. The isinstance check is just
    # paranoia in case `data` came back as a string (error case).
    items = data.get("items", []) if isinstance(data, dict) else []
    if not items:
        return f"No repositories matched the search: {query!r}"

    blocks = []
    for repo in items:
        blocks.append(
            f"{repo.get('full_name', 'N/A')}  ({repo.get('stargazers_count', 0)} stars)\n"
            f"  {repo.get('description', 'N/A')}\n"
            f"  {repo.get('html_url', 'N/A')}"
        )
    return "\n\n".join(blocks)


@mcp.tool()
async def get_user_events(username: str, limit: int = 5) -> str:
    """Show a user's recent public activity on GitHub.

    "Activity" = pushes, PRs, opened issues, starred repos, etc.
    Basically the public feed on someone's profile. Useful when I
    want to ask Claude "what's daniel-diyali been working on lately?"

    Args:
        username: Whose activity I want to see.
        limit:    Max events to show (capped at 10).

    Returns:
        A short, dated list of recent events.
    """
    limit = max(1, min(limit, 10))

    status, events = await _get(
        f"/users/{username}/events/public",
        params={"per_page": limit},
    )

    if status == 404:
        return f"Hmm, I couldn't find a user called '{username}' on GitHub."
    if status != 200:
        return f"Couldn't fetch activity for '{username}'. GitHub said: {status}"
    if not events:
        return f"No recent public activity for '{username}'."

    lines = []
    for ev in events[:limit]:
        # GitHub event types all end in "Event" — like "PushEvent",
        # "PullRequestEvent", etc. Stripping that suffix off so my
        # output reads "Push on repo" instead of "PushEvent on repo".
        ev_type = ev.get("type", "Event").replace("Event", "")
        repo = (ev.get("repo") or {}).get("name", "N/A")
        when = ev.get("created_at", "N/A")
        lines.append(f"- [{when}] {ev_type} on {repo}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Start the server
# ---------------------------------------------------------------------------
# `stdio` = standard input/output. Claude Desktop pipes messages into my
# program's stdin and reads my replies from stdout. It's the simplest
# transport and what Claude Desktop expects by default.
#
# Other options I could swap in if I ever wanted: "sse" or
# "streamable-http" — but those are for running this as a web server,
# which isn't what I need right now.
if __name__ == "__main__":
    mcp.run(transport="stdio")
