
import httpx

RANDOMES_URL = (
    "https://randomes.top/wp-admin/admin-ajax.php"
)

async def get_random_advice() -> str:
    params = {
        "action": "get_advice_ru"
    }

    headers = {
        "User-Agent": "DailyWisdom/1.0"
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            RANDOMES_URL,
            params=params,
            headers=headers
        )

        response.raise_for_status()
        advice = response.text.strip()

    if not advice:
        raise RuntimeError("Randomes вернул пустой совет")

    if advice.startswith("<"):
        raise RuntimeError(
            "Randomes вернул HTML вместо совета"
        )

    return advice
