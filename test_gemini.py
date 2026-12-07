
import os
import httpx

API_KEY = "AQ.Ab8RN6L27AM-6HotZljp_HHT1SLobvxzMuVGahnjIgyEbZYMtw"

if not API_KEY:
    raise RuntimeError("GEMINI_API_KEY не задан")

MODEL = "gemini-3.5-flash-lite"

URL = (
    f"https://generativelanguage.googleapis.com/v1beta/"
    f"models/{MODEL}:generateContent"
)

quote = "The rewards of virtue alone abide secure."

payload = {
    "contents": [{
        "parts": [{
            "text": (
                "Переведи следующую английскую философскую цитату "
                "на естественный русский язык. "
                "Сохрани исходный смысл и стиль. "
                "Не добавляй объяснений, комментариев или кавычек.\n\n"
                f"{quote}"
            )
        }]
    }],
    "generationConfig": {
        "temperature": 0.2
    }
}

response = httpx.post(
    URL,
    headers={
        "x-goog-api-key": API_KEY,
        "Content-Type": "application/json"
    },
    json=payload,
    timeout=60
)

print("HTTP:", response.status_code)

data = response.json()

if response.status_code != 200:
    print(data)
else:
    translated = data["candidates"][0]["content"]["parts"][0]["text"]
    print("Original:", quote)
    print("Gemini:", translated.strip())
