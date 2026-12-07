
import httpx


async def get_random_quotes(api_url: str, count: int = 50):
    count = max(1, min(count, 50))

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            api_url,
            params={"count": count}
        )
        response.raise_for_status()
        data = response.json()

    quotes = data.get("data", [])

    if not isinstance(quotes, list):
        return []

    result = []

    for quote in quotes:
        result.append({
            "external_id": str(quote.get("id", "")),
            "text": quote.get("quote", ""),
            "original_text": quote.get("quote", ""),
            "author": quote.get("author") or "Неизвестный автор",
            "language": "en",
            "source_url": quote.get("page_url")
        })

    return result


async def get_random_quote(api_url: str):
    quotes = await get_random_quotes(api_url, count=1)

    if not quotes:
        return None

    return quotes[0]
