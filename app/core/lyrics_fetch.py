import httpx
from bs4 import BeautifulSoup


async def fetch_lyrics_text(url: str) -> str:
    """Fetches a URL and extracts plain text as a rough draft for the lyrics
    textarea - not a lyrics-site-specific scraper, just generic HTML-to-text.

    Deliberately not trying to be smarter than this: many lyrics sites
    abbreviate repeated choruses ("[Chorus x2]" instead of typing it out
    twice), which no scraper can fix - that's why this is a starting point
    the user edits by hand afterward, not something fed straight into the
    pipeline. See CLAUDE.md.
    """
    async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
        response = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
        response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()

    lines = [line.strip() for line in soup.get_text(separator="\n").splitlines()]
    return "\n".join(line for line in lines if line)
