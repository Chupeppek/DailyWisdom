
import httpx


API_URL = "https://api.adviceslip.com/advice"


async def get_random_advice():
    async with httpx.AsyncClient(
        timeout=20,
        headers={"Accept": "application/json"}
    ) as client:

        response = await client.get(API_URL)
        response.raise_for_status()

        data = response.json()

    slip = data.get("slip")

    if not isinstance(slip, dict):
        raise RuntimeError(
            f"Advice Slip вернул некорректный ответ: {data}"
        )

    slip_id = slip.get("slip_id", slip.get("id"))
    advice = slip.get("advice")

    if not slip_id or not isinstance(advice, str):
        raise RuntimeError(
            "Advice Slip не вернул ID или текст совета"
        )

    return {
        "id": str(slip_id),
        "advice": advice.strip()
    }
